from __future__ import annotations
import logging, os, time
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

_MAX_BYTES = 50 * 1024 * 1024
_KEEP_DAYS = 7
_registry: dict[str, TimedRotatingFileHandler] = {}

class DailySizeRotatingHandler(TimedRotatingFileHandler):
    """按天滚动 + 超 50MB 立即滚动；滚动后清理 7 天前文件。"""
    def shouldRollover(self, record: logging.LogRecord) -> bool:
        if super().shouldRollover(record):
            return True
        if self.stream is None:
            self.stream = self._open()
        self.stream.seek(0, 2)
        return self.stream.tell() + len((record.msg or "").encode("utf-8", "ignore")) >= _MAX_BYTES
    def doRollover(self):
        super().doRollover()
        base = Path(self.baseFilename)
        for f in base.parent.glob(base.name + ".*"):
            if time.time() - f.stat().st_mtime > _KEEP_DAYS * 86400:
                f.unlink(missing_ok=True)

def get_logger(name: str = "funddm", log_dir: str = "./logs") -> logging.Logger:
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    h = _registry.get(log_dir)
    if h is None:
        h = DailySizeRotatingHandler(str(Path(log_dir) / "funddm.log"),
                                     when="midnight", backupCount=_KEEP_DAYS, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        _registry[log_dir] = h
    logger.addHandler(h)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger
