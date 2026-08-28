"""Statistical and unsupervised anomaly detection.

There are no labelled fraud cases in this evidence, and there almost never are
in a real audit branch at the start. That rules out supervised classification,
and it also rules out honestly calling any output a probability of fraud.

So the approach is layered, cheapest and most explainable first:

  layer 1  data quality rules      handled in validation.py
  layer 2  business rules          handled in validation.py
  layer 3  robust statistics       here
  layer 4  unsupervised model      here, and only where it adds something

Robust statistics are used rather than mean and standard deviation because the
outliers are the thing being looked for, and they contaminate the very estimates
used to find them. A median and a median absolute deviation do not move when one
value in twenty is extreme.

Isolation Forest runs only where there are enough rows for the result to mean
anything, and its output is treated as a ranking signal, never as a verdict. Its
contribution to the final risk score is capped at ten points for that reason.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

# Iglewicz and Hoaglin's constant: makes the MAD a consistent estimator of the
# standard deviation for normally distributed data.
_MAD_SCALE = 0.6745


def robust_z(series: pd.Series) -> pd.Series:
    """Modified z-score based on the median absolute deviation.

    Falls back to an IQR-derived scale when more than half the values are
    identical, which makes the MAD zero and the plain formula undefined.
    """
    s = pd.to_numeric(series, errors="coerce")
    med = s.median()
    mad = (s - med).abs().median()
    if mad and mad > 0:
        return _MAD_SCALE * (s - med) / mad
    iqr = s.quantile(0.75) - s.quantile(0.25)
    if iqr and iqr > 0:
        return (s - med) / (iqr / 1.349)
    return pd.Series(np.zeros(len(s)), index=s.index)


def iqr_bounds(series: pd.Series, k: float = 1.5) -> tuple:
    s = pd.to_numeric(series, errors="coerce")
    q1, q3 = s.quantile(0.25), s.quantile(0.75)
    iqr = q3 - q1
    return q1 - k * iqr, q3 + k * iqr


def statistical_outliers(df: pd.DataFrame, columns: List[str], cfg,
                         id_col: str) -> pd.DataFrame:
    """Flag values that are extreme relative to the rest of their own column."""
    thr = float(cfg["anomaly"]["robust_z_threshold"])
    k = float(cfg["anomaly"]["iqr_multiplier"])
    rows: List[Dict[str, Any]] = []
    for col in columns:
        if col not in df.columns:
            continue
        s = pd.to_numeric(df[col], errors="coerce")
        if s.notna().sum() < 5:
            # Too few observations for a distribution-based statement to mean
            # anything. Saying so is more useful than producing a number.
            continue
        z = robust_z(s)
        lo, hi = iqr_bounds(s, k)
        for idx, val in s.items():
            if pd.isna(val):
                continue
            zi = z.loc[idx]
            if abs(zi) >= thr or val < lo or val > hi:
                rows.append({
                    "record_id": df.loc[idx, id_col],
                    "feature": col,
                    "value": float(val),
                    "robust_z": round(float(zi), 2),
                    "iqr_low": round(float(lo), 3), "iqr_high": round(float(hi), 3),
                    "method": "robust_z" if abs(zi) >= thr else "iqr",
                    "population_median": round(float(s.median()), 3),
                    "population_n": int(s.notna().sum()),
                })
    return pd.DataFrame(rows)


def isolation_forest_scores(df: pd.DataFrame, columns: List[str], cfg,
                            id_col: str) -> pd.DataFrame:
    """Unsupervised outlier ranking over several features at once.

    Isolation Forest is chosen over a density or boundary method for three
    practical reasons: it needs no assumption about the shape of the data, it
    handles the mixed scales here without tuning, and the reason a point scores
    highly can be explained to a non-specialist as "it took very few questions to
    separate this record from the rest", which survives being read out in an
    audit report.
    """
    conf = cfg["anomaly"]["isolation_forest"]
    if not conf.get("enabled", True):
        return pd.DataFrame()
    usable = [c for c in columns if c in df.columns and pd.to_numeric(df[c], errors="coerce").notna().sum() >= 5]
    work = df[usable].apply(pd.to_numeric, errors="coerce")
    work = work.dropna(axis=1, how="all")
    if work.empty or len(df) < int(conf["min_rows"]):
        log.info("skipping isolation forest: %d rows, %d usable features (minimum %d rows)",
                 len(df), work.shape[1], conf["min_rows"])
        return pd.DataFrame()

    # Median imputation keeps a record in the model when one feature is missing.
    # The imputation is recorded so a high score driven by imputed values can be
    # discounted rather than acted on.
    imputed = work.isna()
    work = work.fillna(work.median())

    from sklearn.ensemble import IsolationForest

    model = IsolationForest(
        n_estimators=int(conf["n_estimators"]),
        contamination=float(conf["contamination"]),
        random_state=int(conf["random_state"]),
    )
    # Fit on the underlying array rather than the frame: sklearn 1.0 emits a
    # feature-name warning from IsolationForest's inner estimators otherwise, and
    # the column order is captured explicitly below anyway.
    matrix = work.to_numpy(dtype=float)
    model.fit(matrix)
    raw = model.score_samples(matrix)        # higher is more normal
    outlier = model.predict(matrix) == -1
    # Map to 0-100 where higher means more anomalous, so it reads the same way
    # round as every other score in the output.
    lo, hi = raw.min(), raw.max()
    scaled = (hi - raw) / (hi - lo) * 100 if hi > lo else np.zeros(len(raw))

    return pd.DataFrame({
        "record_id": df[id_col].values,
        "isolation_forest_score": np.round(scaled, 1),
        "isolation_forest_outlier": outlier,
        "features_used": ",".join(work.columns),
        "imputed_feature_count": imputed.sum(axis=1).values,
    })


def top_contributing_features(df: pd.DataFrame, columns: List[str], id_col: str,
                              record_id: str) -> List[str]:
    """Explain a model score in plain terms.

    Reports which of the record's features sit furthest from the population
    median, in median-absolute-deviation units. This is what actually gets
    written into an audit note, so it has to be a sentence a person can check by
    hand rather than an attribution from inside the model.
    """
    row = df[df[id_col] == record_id]
    if row.empty:
        return []
    out = []
    for col in columns:
        if col not in df.columns:
            continue
        s = pd.to_numeric(df[col], errors="coerce")
        v = pd.to_numeric(row[col], errors="coerce").iloc[0]
        if pd.isna(v) or s.notna().sum() < 5:
            continue
        z = robust_z(s).loc[row.index[0]]
        if abs(z) >= 2:
            direction = "above" if v > s.median() else "below"
            out.append(f"{col} is {abs(z):.1f} deviations {direction} the usual value "
                       f"({v:,.2f} against a typical {s.median():,.2f})")
    return sorted(out, key=lambda t: -float(t.split(" is ")[1].split(" ")[0]))[:4]
