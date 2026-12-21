"""Journalisation : fichier tournant dans logs/ + console."""

from __future__ import annotations

import logging
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOGGER_NAME = "1day1clip"


class _TzFormatter(logging.Formatter):
    """Horodatage dans le fuseau configuré (heure de Paris), pas celui du PC."""

    def formatTime(self, record, datefmt=None):
        from .state import now_local
        tz = now_local().tzinfo
        return datetime.fromtimestamp(record.created, tz).strftime(datefmt or "%Y-%m-%d %H:%M:%S")


def setup_logging(logs_dir: Path, verbose: bool = False) -> logging.Logger:
    logs_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()
    fmt = _TzFormatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")

    fh = RotatingFileHandler(logs_dir / "1day1clip.log", maxBytes=2_000_000, backupCount=5,
                             encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    # pythonw (tâche planifiée) n'a pas de console : sys.stdout vaut alors None.
    if sys.stdout is not None:
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
        sh = logging.StreamHandler(sys.stdout)
        sh.setLevel(logging.DEBUG if verbose else logging.INFO)
        sh.setFormatter(fmt)
        logger.addHandler(sh)
    return logger


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)
