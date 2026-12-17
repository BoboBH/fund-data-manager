import logging
import os
import time

import funddm.utils.logger as logger_mod
from funddm.utils.logger import DailySizeRotatingHandler, get_logger


def _make_logger(tmp_path, monkeypatch, name: str, max_bytes: int = 100) -> logging.Logger:
    """构造小阈值 handler 的独立 logger,便于离线触发滚动。"""
    monkeypatch.setattr(logger_mod, "_MAX_BYTES", max_bytes)
    log = logging.getLogger(name)
    log.handlers.clear()
    h = DailySizeRotatingHandler(str(tmp_path / "funddm.log"), when="midnight", encoding="utf-8")
    log.addHandler(h)
    log.setLevel(logging.INFO)
    log.propagate = False
    return log


def test_single_handler_per_file(tmp_path):
    l1 = get_logger("t1", str(tmp_path))
    l2 = get_logger("t2", str(tmp_path))
    assert l1.handlers[0] is l2.handlers[0]  # 同一文件共享同一 handler
    l1.info("hello")
    assert (tmp_path / "funddm.log").exists()


def test_size_trigger_rotates(tmp_path, monkeypatch):
    log = _make_logger(tmp_path, monkeypatch, "size1", max_bytes=100)
    log.info("%s", "x" * 300)  # %-args 展开后按格式化内容计量,超 100B → 立即滚动出归档
    log.handlers[0].close()
    archives = list(tmp_path.glob("funddm.log.*"))
    assert len(archives) == 1, [p.name for p in archives]


def test_same_day_double_rollover_keeps_both_archives(tmp_path, monkeypatch):
    """Critical 回归:同日两次滚动(均为尺寸触发)必须保留两份归档,不得同名互删。"""
    log = _make_logger(tmp_path, monkeypatch, "double", max_bytes=100)
    log.info("%s", "a" * 300)  # 滚动 #1
    log.info("%s", "b" * 300)  # 滚动 #2(通常落在同一秒,触发同秒序号兜底)
    archives = sorted(p.name for p in tmp_path.glob("funddm.log.*"))
    log.handlers[0].close()
    assert len(archives) == 2, archives


def test_rollover_prunes_files_older_than_keep_days(tmp_path, monkeypatch):
    log = _make_logger(tmp_path, monkeypatch, "prune", max_bytes=100)
    stale = tmp_path / "funddm.log.2020-01-01_00-00-00"  # 秒级后缀格式的过期归档
    stale.write_text("stale", encoding="utf-8")
    old = time.time() - 8 * 86400  # 8 天前 → 超出 7 天保留期
    os.utime(stale, (old, old))
    log.info("%s", "c" * 300)  # 触发滚动 → 顺带 mtime 清理
    log.handlers[0].close()
    assert not stale.exists()
    assert len(list(tmp_path.glob("funddm.log.*"))) == 1  # 新归档保留,过期归档被删
