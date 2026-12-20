"""EM 任务注册表与 CLI codes 逗号分隔单测(纯格式/纯函数, 无网络)。

task_runner.TASK_REGISTRY 的 EM 4 条目是 API 调度的接入面(argv 模板+占位符);
cli.split_codes 让 --fund-code 兼容逗号分隔(API params 传单值字符串)。
"""
from funddm.cli import split_codes
from funddm.task_runner import TASK_REGISTRY


def test_em_registry_entries_present():
    for name in ("em_nav_daily", "em_div_daily", "em_nav_history", "em_div_history"):
        assert name in TASK_REGISTRY, f"注册表缺 EM 任务: {name}"


def test_registry_argv_formatting():
    """占位符填充后 argv 形状正确; codes 逗号串保持单元素(由 CLI 内部拆分)。"""
    fmt = {"python": "PY", "date": "2026-12-18", "lookback": "10",
           "codes": "000032,110022", "start": "2026-01-01", "end": "2026-12-20"}
    argv = [a.format(**fmt) for a in TASK_REGISTRY["em_nav_history"]["argv"]]
    assert argv == ["PY", "-m", "funddm.cli", "em-nav-history",
                    "--fund-code", "000032,110022",
                    "--start", "2026-01-01", "--end", "2026-12-20"]
    argv = [a.format(**fmt) for a in TASK_REGISTRY["em_nav_daily"]["argv"]]
    assert argv == ["PY", "-m", "funddm.cli", "em-nav-daily", "--date", "2026-12-18"]
    argv = [a.format(**fmt) for a in TASK_REGISTRY["em_div_daily"]["argv"]]
    assert argv == ["PY", "-m", "funddm.cli", "em-div-daily", "--lookback", "10"]


def test_split_codes_comma_mixed_dedupe():
    assert split_codes(["000032,110022"]) == ["000032", "110022"]
    assert split_codes(["000032", "110022"]) == ["000032", "110022"]   # 原有空格分隔仍可用
    assert split_codes(["000032, 110022", "110022, 000032"]) == ["000032", "110022"]
    assert split_codes([" 000032 "]) == ["000032"]
