"""分红 XBRL 实例 HTML 解析器(2026-12-20)。

实例页(/xbrl/REPORT/HTML/{年}/{码}/CN_{机构id}_{基金码}_{码}_{年}{序号}/同名.html)
是标注型表格: 基金主代码 / 下属N级基金的基金简称 / 下属N级基金的交易代码 /
本次下属分级基金分红方案(单位:人民币元/10份基金份额) / 权益登记日 / 除息日 /
现金红利发放日 / 收益分配基准日, 每类的值按列对齐。

输出:
{"CONFIDENCE": "HIGH", "MAIN_FUND_CODE": "016481", "DIVIDEND_TYPE": "CASH",
 "RECORD_DATE": "2026-01-29", "EX_DATE": "2026-01-29", "PAY_DATE": "2026-01-30",
 "BASE_DATE": "2026-01-19",
 "classes": [{"FUND_CODE": "016481", "SHORT_NAME": "兴全恒信债券A", "PER_10": 0.35}, ...]}

PER_10 = 元/10份; 落地时 PER_UNIT_AMOUNT = PER_10 / 10 (每份)。
日期单元格可能混入场内/场外标注("-（场内） 2026-01-29（场外）") → 取文本中
最后一个 ISO 日期(场外为主口径); 单类基金无"下属分级"三行时退回 基金主代码 +
单值方案行。
"""
import logging
import re

log = logging.getLogger("funddm.xbrl_dividend")

MARKERS = ("分红方案", "收益分配")
_MIN_BYTES = 1024
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_NUM_RE = re.compile(r"^\d{1,6}(?:\.\d{1,6})?$")


def looks_like_dividend_xbrl(text: str) -> bool:
    """实例视图有效性: 任一分红标记存在(404 页 ~1KB 无标记)。"""
    return any(m in text for m in MARKERS)


def _rows_of(text: str) -> list[tuple[str, list[str]]]:
    """<tr> → (首格标签, 其余单元格文本列表)。单元格按出现序, 空格归一。"""
    out = []
    for m in re.finditer(r"<tr[^>]*>(.*?)</tr>", text, re.S | re.I):
        cells = []
        for td in re.finditer(r"<t[dh][^>]*>(.*?)</t[dh]>", m.group(1), re.S | re.I):
            t = re.sub(r"<[^>]+>", " ", td.group(1))
            t = re.sub(r"\s+", " ", t).strip()
            if t:
                cells.append(t)
        if cells:
            out.append((cells[0], cells[1:]))
    return out


def _last_date(text: str) -> str | None:
    ds = _DATE_RE.findall(text or "")
    return ds[-1] if ds else None


def _nums(cells: list[str]) -> list[float | None]:
    vals = []
    for c in cells:
        c = c.strip()
        m = _NUM_RE.match(c)
        vals.append(float(c) if m else None)
    return vals


def parse_dividend_xbrl(text: str) -> dict | None:
    """解析分红实例 HTML → 结构化 dict(见模块 docstring); 非分红页/缺方案行 → None。"""
    if not text or not looks_like_dividend_xbrl(text):
        return None
    rows = _rows_of(text)
    label_map = {lbl: vals for lbl, vals in rows}

    plan_label = plan_vals = None
    for lbl, vals in rows:
        if "分红方案" in lbl and "元/10份" in lbl:
            plan_label, plan_vals = lbl, vals
            break
    if plan_label is None:  # 份额再投资型(份/10份)暂不入现金分红域, 记 NOTE 由调用方回退 PDF
        log.info("dividend xbrl: no per-10-CNY plan row, likely unit distribution")
        return None

    per10 = _nums(plan_vals)
    if not per10 or all(v is None for v in per10):
        return None
    n = len(per10)

    main_code = None
    for lbl, vals in rows:
        if lbl.startswith("基金主代码") and vals:
            main_code = vals[0].strip()
            break
    class_codes = None
    for lbl, vals in rows:
        if "交易代码" in lbl:
            class_codes = [v.strip() for v in vals]
            break
    if not class_codes and main_code:
        class_codes = [main_code]
    if not class_codes or len(class_codes) != n:
        log.warning("dividend xbrl: class codes(%s) misalign with plan(%d)", class_codes, n)
        return None

    short_names = None
    for lbl, vals in rows:
        if "基金简称" in lbl and "下属" in lbl:
            short_names = [v.strip() for v in vals]
            break
    if not short_names or len(short_names) != n:
        short_names = [""] * n

    def _lbl_date(*keys: str) -> str | None:
        for lbl, vals in rows:
            if any(k in lbl for k in keys):
                for v in vals:
                    d = _last_date(v)
                    if d:
                        return d
        return None

    dividend_type = "CASH" if "元/10份" in plan_label else "UNIT"
    classes = [{"FUND_CODE": code, "SHORT_NAME": nm, "PER_10": v}
               for code, nm, v in zip(class_codes, short_names, per10) if v is not None]
    if not classes:
        return None
    return {
        "CONFIDENCE": "HIGH",
        "MAIN_FUND_CODE": main_code,
        "DIVIDEND_TYPE": dividend_type,
        "RECORD_DATE": _lbl_date("权益登记日"),
        "EX_DATE": _lbl_date("除息日"),
        "PAY_DATE": _lbl_date("红利发放日"),
        "BASE_DATE": _lbl_date("收益分配基准日", "基准日"),
        "classes": classes,
    }
