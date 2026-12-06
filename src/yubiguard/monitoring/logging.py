"""Structured JSON logging with correlation IDs and PII scrubbing (INV-014)."""
import contextvars
import json
import logging
import time

from yubiguard.normalization.redaction import redact

correlation_id: contextvars.ContextVar[str] = contextvars.ContextVar("correlation_id", default="-")


class PIIFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = ()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        d = {"ts": round(time.time(), 3), "level": record.levelname, "logger": record.name,
             "msg": record.getMessage(), "correlation_id": correlation_id.get()}
        extra = getattr(record, "ctx", None)
        if extra:
            d.update({k: redact(str(v)) if isinstance(v, str) else v for k, v in extra.items()})
        if record.exc_info:
            d["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(d)


def setup_logging(level=logging.INFO):
    h = logging.StreamHandler()
    h.setFormatter(JsonFormatter())
    h.addFilter(PIIFilter())
    root = logging.getLogger()
    root.handlers[:] = [h]
    root.setLevel(level)
