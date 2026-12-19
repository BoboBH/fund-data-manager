"""测试隔离卫生哨兵(2026-12-20 事故后新增)。

事故背景: test_bulletin._clean 按 REPORT_CODE IN 真实码删除、test_bootstrap 按
真实 EID 键删除、test_dao/test_fund_detail 按真实基金键删除 — 每跑一次 pytest
即破坏 dev 库真实数据(最大一次清空真站 FC100050 全部 4,862 行)。

本测试静态扫描 tests/*.py 源码: 任何 `.delete()` / `.delete().where` 调用的
参数文本中不得出现"真实形状字面量":
- 真实公告类型码: 'FB030030' 形 (FA|FB|FC|FD + 6 位数字)
- 真实基金代码:   '050004' 形 ('0' + 5 位数字, 6 位且 0 开头)
- 真实基金/小整数键: 与字符串数字比较 (== "88" 形; 哨兵键一律 ZZ 段或 99 万段)

哨兵约定: 类型码 ZZ[A-Z0-9]{6} 段 / 基金码 ZZ 段 / 主键 99 万段(990101+) /
簿记域清理加 TIME_ADD >= _T0 时间护栏。
"""
import pathlib
import re

TESTS = pathlib.Path(__file__).parent

# 真实形状字面量(出现在 delete 调用参数里即违规)
PATTERNS = [
    (re.compile(r"['\"](?:FA|FB|FC|FD)\d{6}['\"]"), "真实公告类型码字面量"),
    (re.compile(r"['\"]0\d{5}['\"]"), "真实基金代码字面量"),
    (re.compile(r"==\s*['\"]\d{1,6}['\"]"), "字符串数字键比较(真实键形状)"),
    (re.compile(r"in_\(\s*\[[^\]]*['\"]\d{1,6}['\"]"), "字符串数字键 in 列表"),
]

DELETE_RE = re.compile(r"\.delete\(\)")
# delete 调用向后看 6 行(条件通常跨 1-5 行)
LOOKAHEAD = 6


def _flagged_blocks():
    hits = []
    for py in sorted(TESTS.glob("test_*.py")):
        if py.name == "test_test_hygiene.py":
            continue
        lines = py.read_text(encoding="utf-8", errors="replace").splitlines()
        for i, line in enumerate(lines):
            if not DELETE_RE.search(line):
                continue
            window = "\n".join(lines[i:i + LOOKAHEAD])
            for pat, label in PATTERNS:
                m = pat.search(window)
                if m:
                    hits.append(f"{py.name}:{i + 1} {label}: {m.group(0)!r}")
    return hits


def test_no_real_shaped_literals_in_test_deletes():
    """测试里的 delete 条件不得含真实形状字面量(哨兵纪律回归哨兵)。"""
    hits = _flagged_blocks()
    assert not hits, (
        "测试 delete 条件含真实形状字面量 — 会误删 dev 库真实数据!\n"
        "改用 ZZ 哨兵码 / 99 万段主键 / TIME_ADD 时间护栏:\n  " + "\n  ".join(hits))


def test_hygiene_detector_itself_works():
    """哨兵自检: 构造违规样例必须能被检出(防检测器静默失效)。"""
    bad = '''
def _clean(engine):
    with engine.begin() as c:
        c.execute(t_bulletin.delete().where(
            t_bulletin.c.REPORT_CODE.in_(["FB030030", "FC100050"])))
        c.execute(t_fund_nav.delete().where(t_fund_nav.c.EID_FUND_ID == "88"))
'''
    lines = bad.splitlines()
    found = []
    for i, line in enumerate(lines):
        if not DELETE_RE.search(line):
            continue
        window = "\n".join(lines[i:i + LOOKAHEAD])
        for pat, _label in PATTERNS:
            if pat.search(window):
                found.append(i + 1)
                break
    assert found, "检测器失效: 违规样例未被识别"
