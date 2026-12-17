"""五类事件提取：标题+PDF文本规则。

CONFIDENCE 实际阶梯:
- HIGH: 仅 FC100050 —— 文本固定句式(聘任X担任/解聘X职务)提取到姓名,不要求标题命中
- MEDIUM: 文本提取到数值/日期,或含 离任/解聘/聘任 事件词但姓名未解析出
- LOW: 无有效数据时的占位行(标题信号或 code 门禁触发),交人工复核,不静默丢失
已知局限: 否定句式(如"不予解聘")中的"解聘"会被当正向离任事件,靠人工复核兜底。

真实语料调优(2026-12 归档 277 份公告实测): PyMuPDF get_text 的文本空白原样保留
—— 表格单元格标签独占一行、值在相邻行(权益登记日\\n2026 年12 月14 日),日期/金额
内部也有空格("2026 年12 月16 日"),直接对原文匹配大量漏抽(198 份分红仅 20 份抽到
除息日)。修法(经典中文 PDF 技巧): compact = 去全部空白后匹配,所有模式一律在
compact 文本上跑;compact 上标签与数值直接相邻,日期自然止于下一标签首字(非数字),
无需额外防跨标签捕获。
"""
from __future__ import annotations
import re

_NUM = r"(\d+(?:\.\d+)?)"
_DATE = r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?"
_RE_MGR_NAME_NEW = re.compile(r"聘任([一-龥]{2,4}?)(?:先生|女士)?(?:担任)")
_RE_MGR_NAME_OFF = re.compile(r"解聘([一-龥]{2,4}?)(?:先生|女士)?(?:的)?(?:本基金)?(?:基金经理)?职务?")
_RE_MGR_OFF = re.compile(r"离任|解聘")
_RE_MGR_UNKNOWN_BLOCK = re.compile(r"不再|先生|女士|经理|基金|暂|拟")
_FEE_PAT = re.compile(r"(管理费|托管费|销售服务费|申购费|赎回费)[^。；]{0,30}?由\s*(?<![\d.])" + _NUM + r"\s*%[^。；]{0,10}?调整为\s*(?<![\d.])" + _NUM + r"\s*%")
# 分红金额模式族(compact 上匹配; per-N 优先于 per-1, 均不命中才看 REIT 总额):
# - 每10份基金份额所分配金额/派发现金红利X.XX元 → 每份 = X/n
_DIV_PER_N = re.compile(r"每(\d+(?:\.\d+)?)份(?:基金份额)?(?:所分配金额|派发现金红利|分红|派现)(?:为)?" + _NUM + r"元")
# - 每份基金份额派发现金红利/分红/所分配金额X元 → 每份 = X
_DIV_PER_1 = re.compile(r"每份基金份额(?:派发现金红利|分红|所分配金额)(?:为)?" + _NUM + r"元")
# - 表格单元格: 本次分红方案（单位：元/10份基金份额）0.1070 → 每份 = 值/份数
_DIV_PLAN = re.compile(r"分红方案[（(]单位[：:]?元/(\d+)份(?:基金份额)?[）)]" + _NUM)
# - 公募REIT总额: 拟分配人民币40,450,000.00元(逗号分组) → 不得当每份金额,
#   PER_UNIT_AMOUNT 置 None, PARSE_NOTE 留痕(每份需份额数, ETL侧计算)
_DIV_REIT = re.compile(r"拟分配人民币([\d,，]+(?:\.[\d,，]+)?)元")
# - 无"红利发放日"标签时的划款句兜底: 现金红利款将于X日自托管账户划出
_RE_PAY_FALLBACK = re.compile(r"红利款(?:将于|于)" + _DATE)
_SPLIT = re.compile(r"按\s*(?<![\d.])" + _NUM + r"\s*[：:]\s*1\s*的比例(?:进行)?份额拆分")

def extract_events(report_code: str, title: str, text: str | None) -> list[dict]:
    """入口：按 report_code 分派。返回的业务行不含 ANNOUNCE_DETAIL_ID/FUND_*(Task 16 组装)。
    REIT 总额行带 PARSE_NOTE 键(组装层与 title 注释拼接, 见 collectors/events.py)。"""
    if report_code == "FC100050":
        return _manager(title, text)
    if report_code == "FC140010":
        return _fee(title, text)
    if report_code in ("FC130050", "FC130060"):
        return _dividend(code=report_code, title=title, text=text)
    if report_code == "FC200040":
        return _split(title, text)
    return []

def _compact(text):
    """去全部空白(含全角空格/换行): 真实 PDF 表格单元格换行与日期内空格由此消除。"""
    return re.sub(r"\s+", "", text or "")

def _fmt_date(m, i):
    return "%04d-%02d-%02d" % (int(m.group(i)), int(m.group(i + 1)), int(m.group(i + 2)))

def _search_date(labels, text):
    """label在前('除息日：X'/'除息日为X'/'除息日X')或日期在前('X为除息日')两种语序;
    日期支持 ISO(2026-01-02、2026/1/2)与中文年月日(2026年1月2日)。返回零填充 ISO 或 None。
    在 compact 文本上匹配: 分隔符仅容 为/：/: 直接相邻(不再需要 16 字窗口——不相邻即 None,
    避免跨单元格误联); 日期止于下一标签首字(非数字), 不会被 '日除息日' 等连续标签带跑。
    labels 可为单个标签或候选组(如 ('权益登记日','股权登记日')), 任一命中即返回。"""
    t = text or ""
    for label in [labels] if isinstance(labels, str) else labels:
        m = re.search(re.escape(label) + r"(?:为|[:：])?" + _DATE, t)
        if m:
            return _fmt_date(m, 1)
        m = re.search(_DATE + r"为" + re.escape(label), t)
        if m:
            return _fmt_date(m, 1)
    return None

def _manager(title, text):
    t = _compact(text)
    out = []
    for m in _RE_MGR_NAME_NEW.finditer(t):
        out.append({"MANAGER_NAME": m.group(1), "CHANGE_TYPE": "新任", "CONFIDENCE": "HIGH"})
    for m in _RE_MGR_NAME_OFF.finditer(t):
        out.append({"MANAGER_NAME": m.group(1), "CHANGE_TYPE": "离任", "CONFIDENCE": "HIGH"})
    if out:
        return out
    if t and (_RE_MGR_OFF.search(t) or "聘任" in t):
        return [{"MANAGER_NAME": _CN_unknown(t), "CHANGE_TYPE": "其他", "CONFIDENCE": "MEDIUM"}]
    if "基金经理" in title:
        return [{"MANAGER_NAME": "待人工确认", "CHANGE_TYPE": "其他", "CONFIDENCE": "LOW"}]
    return []

def _CN_unknown(text):
    m = re.search(r"([一-龥]{2,4})(?:先生|女士)?(?:担任|的?职务)", text)
    if not m:
        return "待人工确认"
    name = m.group(1)
    if _RE_MGR_UNKNOWN_BLOCK.search(name):
        return "待人工确认"
    return name

def _fee(title, text):
    t = _compact(text)
    out = [{"FEE_TYPE": m.group(1), "OLD_RATE": float(m.group(2)),
            "NEW_RATE": float(m.group(3)), "CONFIDENCE": "MEDIUM"}
           for m in _FEE_PAT.finditer(t)]
    if out:
        return out
    if "费率" in title or "收费" in title:
        return [{"FEE_TYPE": "其他", "OLD_RATE": None, "NEW_RATE": None, "CONFIDENCE": "LOW"}]
    return []

def _dividend(code, title, text):
    dtype = "货币收益支付" if code == "FC130060" else "CASH"
    t = _compact(text)
    amount = None
    m = _DIV_PER_N.search(t)  # per-N 优先, 其次 per-1, 再次表格"分红方案"单元格
    if m:
        amount = round(float(m.group(2)) / float(m.group(1)), 10)
    else:
        m1 = _DIV_PER_1.search(t)
        if m1:
            amount = float(m1.group(1))
        else:
            mp = _DIV_PLAN.search(t)
            if mp:
                amount = round(float(mp.group(2)) / float(mp.group(1)), 10)
    note = None  # REIT 总额兜底: 不冒充每份金额, 留痕交 ETL 侧按份额数折算
    if amount is None:
        mr = _DIV_REIT.search(t)
        if mr and ("REIT" in t.upper() or "REIT" in (title or "").upper()):
            total = float(re.sub(r"[,，]", "", mr.group(1)))
            note = f"REIT总额分配 total={total}元"
    record = _search_date(("权益登记日", "股权登记日"), t)
    ex = _search_date("除息日", t)
    pay = _search_date("红利发放日", t)
    if pay is None:  # 真实语料: 无发放日标签时的划款句("现金红利款将于X日...划出")
        mf = _RE_PAY_FALLBACK.search(t)
        pay = _fmt_date(mf, 1) if mf else None
    hit = bool(amount or record or ex or pay or note)
    # code 门禁已限定本事件: 无任何有效数据也产出 LOW 占位行,不静默丢失
    row = {"DIVIDEND_TYPE": dtype, "RECORD_DATE": record, "EX_DATE": ex,
           "PAY_DATE": pay, "PER_UNIT_AMOUNT": amount,
           "CONFIDENCE": "MEDIUM" if hit else "LOW"}
    if note:
        row["PARSE_NOTE"] = note
    return [row]

def _split(title, text):
    t = _compact(text)
    m = _SPLIT.search(t)
    eff = _search_date("拆分日", t)
    if not m and not eff:
        return [{"ACTION_TYPE": "OTHER", "SPLIT_RATIO": None, "BASE_DATE": None,
                 "EFFECT_DATE": None, "CONFIDENCE": "LOW"}] if "拆分" in title else []
    return [{"ACTION_TYPE": "SPLIT", "SPLIT_RATIO": float(m.group(1)) if m else None,
             "BASE_DATE": None, "EFFECT_DATE": eff, "CONFIDENCE": "MEDIUM"}]
