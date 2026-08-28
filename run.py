#!/usr/bin/env python3
"""Single entry point: run the whole IFTA pipeline with no setup.

    python3 run.py

That's it. No PYTHONPATH, no `pip install -e .`, no make. This file exists only
to put src/ on sys.path before importing the package, which is the one thing a
plain `python3 something.py` cannot do on its own when the code lives under src/.

Everything else, meaning extraction, normalization, validation, reconciliation,
confidence scoring, feature engineering, anomaly detection, audit risk scoring,
and writing the curated tables and outputs, is unchanged. This just calls the
real pipeline in src/ifta/pipeline.py.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from ifta.config import load_config, setup_logging  # noqa: E402
from ifta.pipeline import run  # noqa: E402

if __name__ == "__main__":
    cfg = load_config(ROOT / "config" / "config.yaml")
    setup_logging(cfg.root)
    run(cfg)
