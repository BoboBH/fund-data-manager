from __future__ import annotations
import logging, os, time
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

_MAX_BYTES = 50 * 1024 * 1024
_KEEP_DAYS = 7
_registry: dict[str, TimedRotatingFileHandler] = {}

class DailySizeRotatingHandler(TimedRotatingFileHandler):
    """按天滚动 + 超 50MB 立即滚动；滚动后清理 7 天前文件。

    归档名以"当前时刻"生成秒级后缀：stdlib TimedRotatingFileHandler 用
    rolloverAt-interval(即当日零点)命名归档，同日"尺寸触发+午夜触发"多次滚动
    会得到完全相同的备份名，且 stdlib 在重命名前会 os.remove 同名旧归档，
    导致同日滚动互相覆盖丢档——故此处必须重写 doRollover 按当前时间命名。
    跨进程并发滚动保护(按进程独立日志文件名或 OS 文件锁)在 Plan 2 落地。
    """

    def __init__(self, filename: str, **kwargs) -> None:
        # 数量清理(getFilesToDelete)的 extMatch 与秒级后缀不匹配,固定 backupCount=0；
        # 7 天保留由 doRollover 的 mtime 清理显式负责
        kwargs["backupCount"] = 0
        super().__init__(filename, **kwargs)
        # 后缀精确到秒,防同日覆盖(用户全局日志规范)
        self.suffix = "%Y-%m-%d_%H-%M-%S"

    def shouldRollover(self, record: logging.LogRecord) -> bool:
        if super().shouldRollover(record):
            return True
        if self.stream is None:
            self.stream = self._open()
        # 按"格式化后完整一行"(含 %-args 展开与 formatter 前缀)计量,同 stdlib RotatingFileHandler
        msg = "%s\n" % self.format(record)
        self.stream.seek(0, 2)
        return self.stream.tell() + len(msg.encode("utf-8", "ignore")) >= _MAX_BYTES

    def doRollover(self):
        if self.stream:
            self.stream.close()
            self.stream = None
        # 用当前时间生成秒级归档名(而非 stdlib 的 rolloverAt-interval=当日零点)
        suffix = time.strftime(self.suffix, time.localtime(int(time.time())))
        target = f"{self.baseFilename}.{suffix}"
        seq = 1
        while os.path.exists(target):  # 同一秒内多次滚动的兜底:追加序号防覆盖
            target = f"{self.baseFilename}.{suffix}.{seq}"
            seq += 1
        if os.path.exists(self.baseFilename):
            try:
                os.rename(self.baseFilename, target)
            except OSError:
                pass  # 归档被其他进程占用时放弃本次重命名,继续写主文件
        # 7 天保留策略(按 mtime 清理,不依赖 stdlib getFilesToDelete)
        base = Path(self.baseFilename)
        for f in base.parent.glob(base.name + ".*"):
            if time.time() - f.stat().st_mtime > _KEEP_DAYS * 86400:
                f.unlink(missing_ok=True)
        if not self.delay:
            self.stream = self._open()
        # 重新计算下一个按天滚动时间点
        current_time = int(time.time())
        new_rollover_at = self.computeRollover(current_time)
        while new_rollover_at <= current_time:
            new_rollover_at += self.interval
        self.rolloverAt = new_rollover_at

def get_logger(name: str = "funddm", log_dir: str | None = None) -> logging.Logger:
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    if log_dir is None:
        # 延迟导入,避免 config ↔ logger 循环依赖
        from funddm.config import get_settings
        log_dir = get_settings().log_dir
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    h = _registry.get(log_dir)
    if h is None:
        h = DailySizeRotatingHandler(str(Path(log_dir) / "funddm.log"),
                                     when="midnight", encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        _registry[log_dir] = h
    logger.addHandler(h)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger
