"""Structured logging with structlog.

Development: pretty console output.
Production: JSON lines, ready for any log aggregator.
Every log line automatically includes request_id / company_id / user_id
bound by the RequestContextMiddleware.

Format exceptions before redaction so credential-bearing traceback text is
scrubbed before either renderer receives it.
"""
import logging
import sys

import structlog

from app.core.config import settings
from app.core.redaction import redaction_processor


def configure_logging() -> None:
    shared_processors: list = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.format_exc_info,
        redaction_processor,
    ]

    renderer = (
        structlog.processors.JSONRenderer()
        if settings.is_production
        else structlog.dev.ConsoleRenderer(colors=True)
    )

    structlog.configure(
        processors=[*shared_processors, renderer],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.DEBUG if settings.DEBUG else logging.INFO
        ),
        logger_factory=structlog.PrintLoggerFactory(sys.stdout),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)
