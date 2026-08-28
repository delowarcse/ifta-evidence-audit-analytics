"""Configuration loading.

Everything tunable lives in config/*.yaml. Nothing in this package hardcodes a
threshold, a weight or a bucket name. Environment placeholders of the form
${VAR} are expanded at load time so the same file works locally and in AWS,
where the values come from the task definition rather than from the repo.
"""

from __future__ import annotations

import logging
import logging.config
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict

import yaml

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

log = logging.getLogger(__name__)


def _expand_env(value: Any) -> Any:
    """Recursively replace ${VAR} with the environment value, or leave the
    placeholder in place when the variable is unset. Leaving it visible is
    deliberate: an unresolved ${IFTA_RAW_BUCKET} in a log line is far easier to
    diagnose than a silent empty string."""
    if isinstance(value, str):
        return _ENV_PATTERN.sub(lambda m: os.environ.get(m.group(1), m.group(0)), value)
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    return value


@dataclass
class Config:
    """Parsed configuration plus the project root every relative path hangs off."""

    root: Path
    settings: Dict[str, Any]
    reference: Dict[str, Any]

    def __getitem__(self, key: str) -> Any:
        return self.settings[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.settings.get(key, default)

    def path(self, key: str) -> Path:
        """Resolve one of the configured directories to an absolute path."""
        p = self.root / self.settings["paths"][key]
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def seed(self) -> int:
        return int(self.settings["project"]["random_seed"])

    @property
    def pipeline_version(self) -> str:
        return str(self.settings["project"]["pipeline_version"])

    @property
    def transformation_version(self) -> str:
        return str(self.settings["project"]["transformation_version"])


def load_config(config_path: str | Path = "config/config.yaml") -> Config:
    config_path = Path(config_path).resolve()
    root = config_path.parent.parent
    settings = _expand_env(yaml.safe_load(config_path.read_text()))
    ref_path = config_path.parent / "reference_data.yaml"
    reference = yaml.safe_load(ref_path.read_text()) if ref_path.exists() else {}
    return Config(root=root, settings=settings, reference=reference)


def setup_logging(root: Path, logging_path: str = "config/logging.yaml") -> None:
    p = root / logging_path
    if not p.exists():
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s %(message)s")
        return
    cfg = yaml.safe_load(p.read_text())
    for handler in cfg.get("handlers", {}).values():
        if "filename" in handler:
            fp = root / handler["filename"]
            fp.parent.mkdir(parents=True, exist_ok=True)
            handler["filename"] = str(fp)
    logging.config.dictConfig(cfg)
