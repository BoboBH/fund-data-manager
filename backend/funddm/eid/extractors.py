"""五类事件提取：标题+PDF文本规则。CONFIDENCE: HIGH=标题+文本命中 / MEDIUM=仅文本 / LOW=仅标题兜底。"""
from __future__ import annotations
import re

_CN = r"[\u4e00-\u9fa5]{2,4}"
_RE_MGR_NAME_NEW = re.compile(r"聘任([\u4e00-\u9fa5]{2,4})(?:先生|女士)?(?:担任)")
_RE_MGR_NAME_OFF = re.compile(r"解聘([\u4e00-\u9fa5]{2,4})(?:先生|女士)?(?:的)?(?:本基金)?(?:基金经理)?职务?")
_RE_MGR_OFF = re.compile(r"离任|解聘")
_FEE_PAT = re.compile(r"(管理费|托管费|销售服务费|申购费|赎回费)[^。；]{0,30}?由\s*([\d.]+)\s*%[^。；]{0,10}?调整为\s*([\d.]+)\s*%")
_DIV_CASH = re.compile(r"每\s*(\d+)\s*份基金份额派发现金红利\s*([\d.]+)\s*元")
_DIV_1 = re.compile(r"每份基金份额派发现金红利\s*([\d.]+)\s*元")
_DIV_DATE = re.compile(r"除息日(?:为|[:：])?\s*(\d{4}-\d{2}-\d{2})")
_DIV_DATE_REV = re.compile(r"(\d{4}-\d{2}-\d{2})\s*为\s*除息日")
_SPLIT = re.compile(r"按\s*([\d.]+)\s*:\s*1\s*的比例(?:进行)?份额拆分")
_SPLIT_DATE = re.compile(r"拆分日(?:为|[:：])?\s*(\d{4}-\d{2}-\d{2})")

def extract_events(report_code: str, title: str, text: str | None) -> list[dict]:
    """入口：按 report_code 分派。返回的业务行不含 ANNOUNCE_DETAIL_ID/FUND_*(Task 16 组装)。"""
    if report_code == "FC100050":
        return _manager(title, text)
    if report_code == "FC140010":
        return _fee(title, text)
    if report_code in ("FC130050", "FC130060"):
        return _dividend(code=report_code, title=title, text=text)
    if report_code == "FC200040":
        return _split(title, text)
    return []

def _manager(title, text):
    has_title = "基金经理" in title and ("变更" in title or "解聘" in title or "增聘" in title)
    out = []
    for m in _RE_MGR_NAME_NEW.finditer(text or ""):
        out.append({"MANAGER_NAME": m.group(1), "CHANGE_TYPE": "新任", "CONFIDENCE": "HIGH"})
    for m in _RE_MGR_NAME_OFF.finditer(text or ""):
        out.append({"MANAGER_NAME": m.group(1), "CHANGE_TYPE": "离任", "CONFIDENCE": "HIGH"})
    if out:
        return out
    if text and (_RE_MGR_OFF.search(text) or "聘任" in text):
        return [{"MANAGER_NAME": _CN_unknown(text), "CHANGE_TYPE": "其他", "CONFIDENCE": "MEDIUM"}]
    if has_title:
        return [{"MANAGER_NAME": "待人工确认", "CHANGE_TYPE": "其他", "CONFIDENCE": "LOW"}]
    return [{"MANAGER_NAME": "待人工确认", "CHANGE_TYPE": "其他", "CONFIDENCE": "LOW"}] \
        if "基金经理" in title else []

def _CN_unknown(text):
    m = re.search(r"([\u4e00-\u9fa5]{2,4})(?:先生|女士)?(?:担任|的?职务)", text)
    return m.group(1) if m else "待人工确认"

def _fee(title, text):
    out = []
    for m in _FEE_PAT.finditer(text or ""):
        out.append({"FEE_TYPE": m.group(1), "OLD_RATE": float(m.group(2)),
                    "NEW_RATE": float(m.group(3)), "CONFIDENCE": "MEDIUM"})
    return out

def _dividend(code, title, text):
    out = []
    dtype = "货币收益支付" if code == "FC130060" else "CASH"
    amount, ex = None, None
    m = _DIV_CASH.search(text or "")
    if m:
        amount = float(m.group(2)) / float(m.group(1))
    else:
        m1 = _DIV_1.search(text or "")
        amount = float(m1.group(1)) if m1 else None
    md = _DIV_DATE.search(text or "") or _DIV_DATE_REV.search(text or "")
    ex = md.group(1) if md else None
    if amount or ex or dtype == "货币收益支付":
        out.append({"DIVIDEND_TYPE": dtype, "RECORD_DATE": None, "EX_DATE": ex,
                    "PAY_DATE": None, "PER_UNIT_AMOUNT": amount,
                    "CONFIDENCE": "MEDIUM" if (amount or ex) else "LOW"})
    return out

def _split(title, text):
    m = _SPLIT.search(text or "")
    md = _SPLIT_DATE.search(text or "")
    if not m and not md:
        return [{"ACTION_TYPE": "OTHER", "SPLIT_RATIO": None, "BASE_DATE": None,
                 "EFFECT_DATE": None, "CONFIDENCE": "LOW"}] if "拆分" in title else []
    return [{"ACTION_TYPE": "SPLIT", "SPLIT_RATIO": float(m.group(1)) if m else None,
             "BASE_DATE": None, "EFFECT_DATE": md.group(1) if md else None,
             "CONFIDENCE": "MEDIUM"}]
