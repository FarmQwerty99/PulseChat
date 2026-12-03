from __future__ import annotations

import logging
import sys


class _ColorFormatter(logging.Formatter):
    _COLORS = {
        logging.DEBUG: "\033[90m",
        logging.INFO: "\033[36m",
        logging.WARNING: "\033[33m",
        logging.ERROR: "\033[31m",
        logging.CRITICAL: "\033[1;31m",
    }

    def __init__(self) -> None:
        super().__init__(
            "%(asctime)s %(levelname)s [%(name)s] [%(module_context)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )

    def format(self, record: logging.LogRecord) -> str:
        if not hasattr(record, "module_context"):
            record.module_context = "-"
        rendered = super().format(record)
        if sys.stderr.isatty():
            return f"{self._COLORS.get(record.levelno, '')}{rendered}\033[0m"
        return rendered


def configure_logging() -> None:
    root_logger = logging.getLogger()
    if any(getattr(handler, "_pulsechat_handler", False) for handler in root_logger.handlers):
        return
    handler = logging.StreamHandler()
    handler.setFormatter(_ColorFormatter())
    handler._pulsechat_handler = True  # type: ignore[attr-defined]
    root_logger.addHandler(handler)
    root_logger.setLevel(logging.INFO)


def get_logger(name: str) -> logging.Logger:
    configure_logging()
    return logging.getLogger(name)
