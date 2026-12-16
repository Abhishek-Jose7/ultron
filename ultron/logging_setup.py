"""Structured, thread-safe logging configuration (never clears terminal)."""

from __future__ import annotations

import logging
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path


def setup_logging(logs_dir: Path, level: str = "INFO", debug: bool = False) -> logging.Logger:
    """Configure root 'ultron' logger cleanly without duplicate handlers."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_level = logging.DEBUG if debug else getattr(logging, level.upper(), logging.INFO)

    logger = logging.getLogger("ultron")
    logger.setLevel(log_level)
    logger.propagate = False

    if logger.handlers:
        return logger

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console = logging.StreamHandler()
    console.setLevel(log_level)
    console.setFormatter(fmt)

    file_handler = TimedRotatingFileHandler(
        filename=str(logs_dir / "ultron.log"),
        when="midnight",
        backupCount=14,
        encoding="utf-8",
    )
    file_handler.setLevel(log_level)
    file_handler.setFormatter(fmt)

    logger.addHandler(console)
    logger.addHandler(file_handler)
    return logger


def get_logger(name: str = "ultron") -> logging.Logger:
    return logging.getLogger(name)
