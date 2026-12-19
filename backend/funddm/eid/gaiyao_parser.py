"""基金产品资料概要(标准化法定披露文件)解析。纯函数 text→dict, 无 I/O。

概要为证监会标准化模板, 全部基金同构: 文件头(编制/送出日期) → 一、产品概况
(两列键值表) → 二、基金投资与净值表现((一)投资目标与投资策略段落块 + 图表节)
→ 三、投资本基金涉及的费用(费率行) → 四、风险揭示与重要提示 → 五、资料查询。

手法: PDF 提取文本先行预处理 —— 整行剔除页脚页码(" 2 / 4 "), 再去全部空白
(compact: re.sub(r'\\s+','',text)), 使表格标签与值相邻; 之后按标准标签正则
切片。键值对取"前标签→后标签之间"(非贪婪, 首次命中); 段落块按节标题在
compact 中的先后位置顺序切片(投资目标→投资范围→主要投资策略→业绩比较基准
→风险收益特征), 末节(风险收益特征)终止于模板尾注/下一大节标题。

返回 dict 键即 landing 口径(日期为 ISO 字符串, 费率为 float 的百分数):
MAIN_CODE/MAIN_NAME 主份额代码与简称; CLASS_CODE/CLASS_NAME/CLASS_SEQ 下属
份额(当前概要对应份额)三件套; MANAGER_NAME/MANAGER_START_DATE/SECURITY_
START_DATE 经理三件套; INCEPT_DATE/FUND_TYPE/CURRENCY/OPERATION_MODE/OPEN_
FREQ 概况; MGMT/CUSTODY/SALES_FEE_RATE/ALL_IN_FEE 费率四项(无对应行=None);
BENCHMARK/INVESTMENT_OBJECTIVE/INVESTMENT_SCOPE/INVESTMENT_STRATEGY/RISK_
PROFILE 五段原文(去空白, ≤2000 字符); 另附 ORGAN_NAME/CUSTODIAN_NAME(管理
人/托管人全称)与 GAIYAO_DATE(编制日期, 字段新鲜度)。缺标签一律 None, 不抛异常。
"""
from __future__ import annotations
import re

# 页脚页码行: PyMuPDF 对 " 2 / 4 " 型页脚的提取整行仅含 N / M
_PAGE_MARK = re.compile(r"^\s*\d+\s*/\s*\d+\s*$")

# 键值对: 值夹在两标准标签之间(compact 相邻); 顺序无关, 各自独立 search
_KV_PATTERNS = {
    "MAIN_NAME":          r"基金简称(.+?)基金代码",
    "MAIN_CODE":          r"基金代码(\d{6})",
    "CLASS_NAME":         r"下属基金简称(.+?)下属基金代码",
    "CLASS_CODE":         r"下属基金代码(\d{6})",
    "ORGAN_NAME":         r"基金管理人(.+?)基金托管人",
    "CUSTODIAN_NAME":     r"基金托管人(.+?)基金合同生效日",
    "INCEPT_DATE":        r"基金合同生效日(\d{4}-\d{2}-\d{2})",
    "FUND_TYPE":          r"基金类型(.+?)交易币种",
    "CURRENCY":           r"交易币种(.+?)运作方式",
    "OPERATION_MODE":     r"运作方式(.+?)开放频率",
    "OPEN_FREQ":          r"开放频率(.+?)基金经理",
    "SECURITY_START_DATE": r"证券从业日期(\d{4}-\d{2}-\d{2})",
}
_MANAGER_DATE = r"开始担任本基金基金经理的日期(\d{4}-\d{2}-\d{2})"
_MANAGER_FALLBACKS = (  # 开始担任行缺失时经理名退而取到下一标签
    r"基金经理(.{1,40}?)开始担任本基金基金经理的日期",
    r"基金经理(.{1,40}?)证券从业日期",
)

# 段落块: 节标题在 (一)投资目标与投资策略 内恒按此序出现 → 顺序位置切片
_SECTIONS = ("投资目标", "投资范围", "主要投资策略", "业绩比较基准", "风险收益特征")
_SECTION_KEYS = {
    "投资目标": "INVESTMENT_OBJECTIVE", "投资范围": "INVESTMENT_SCOPE",
    "主要投资策略": "INVESTMENT_STRATEGY", "业绩比较基准": "BENCHMARK",
    "风险收益特征": "RISK_PROFILE",
}
# 末段终止符(风险收益特征之后无后继节标题时): 模板尾注优先, 其次下一大节标题
_SECTION_TERMINATORS = (
    "注：投资者可阅读", "投资组合资产配置图表", "基金销售相关费用",
    "三、投资本基金涉及的费用", "风险揭示与重要提示", "（二）",
)
_SLICE_CAP = 2000

_MGMT_FEE = re.compile(r"管理费年费率([\d.]+)%")
_CUSTODY_FEE = re.compile(r"托管费年费率([\d.]+)%")
_SALES_FEE = re.compile(r"销售服务费年费率([\d.]+)%")
_ALL_IN_FEE = re.compile(r"基金运作综合费率[（(]年化[）)]([\d.]+)%")
_COMPILE_DATE = re.compile(r"编制日期[：:]?(\d{4})年(\d{1,2})月(\d{1,2})日")
_COMPILE_DATE_ISO = re.compile(r"编制日期[：:]?(\d{4}-\d{2}-\d{2})")
_PAREN_NOTE = re.compile(r"[（(][^（）()]*[）)]")  # 份额名括注(如 (QDII))
_CLASS_SEQ = re.compile(r"([A-Z]{1,3})$")


def compact(text: str | None) -> str:
    """页脚页码行整行剔除 + 去全部空白: 标签与值相邻的切片底稿。"""
    lines = [ln for ln in (text or "").splitlines() if not _PAGE_MARK.match(ln)]
    return re.sub(r"\s+", "", "".join(lines))


def _class_seq(main_name: str | None, class_name: str | None) -> str | None:
    """下属简称尾部份额序列: 剥主简称前缀(再去括注)后取尾部 1-3 位大写字母。"""
    if not class_name:
        return None
    tail = class_name
    if main_name and tail.startswith(main_name):
        tail = tail[len(main_name):]
    tail = _PAREN_NOTE.sub("", tail)
    m = _CLASS_SEQ.search(tail)
    return m.group(1) if m else None


def _kv(compact_text: str) -> dict:
    """标准键值标签 → 值(缺标签 None)。"""
    out: dict[str, str | None] = {}
    for key, pat in _KV_PATTERNS.items():
        m = re.search(pat, compact_text)
        out[key] = m.group(1) if m else None
    m = re.search(_MANAGER_DATE, compact_text)
    out["MANAGER_START_DATE"] = m.group(1) if m else None
    out["MANAGER_NAME"] = None
    for pat in _MANAGER_FALLBACKS:  # 经理名: 首个命中"基金经理"标签到后继标签
        m = re.search(pat, compact_text)
        if m:
            out["MANAGER_NAME"] = m.group(1)
            break
    return out


def _find_heading(text: str, heading: str, start: int) -> int:
    """节标题定位: 跳过父级大标题"(一)投资目标与投资策略"中的"投资目标"前缀
    (其后紧跟"与投资策略"即为父标题, 非独立节标签)。未命中返回 -1。"""
    i = start
    while i >= 0:
        i = text.find(heading, i)
        if i < 0:
            return -1
        if heading == "投资目标" and text.startswith("与投资策略", i + len(heading)):
            i += len(heading)
            continue
        return i
    return -1


def _sections(compact_text: str) -> dict:
    """五段原文: 节标题按模板顺序定位, 值=本标题尾到后继已命中标题头;
    无后继命中(尤其末节)时终止于 _SECTION_TERMINATORS 最先出现处, 再无则到文末。"""
    pos: dict[str, int] = {}
    start = 0
    for h in _SECTIONS:
        i = _find_heading(compact_text, h, start)
        pos[h] = i
        if i >= 0:
            start = i + len(h)
    out: dict[str, str | None] = {}
    for idx, h in enumerate(_SECTIONS):
        if pos[h] < 0:
            out[_SECTION_KEYS[h]] = None
            continue
        s = pos[h] + len(h)
        e = next((pos[h2] for h2 in _SECTIONS[idx + 1:] if pos[h2] >= 0), None)
        if e is None:
            cands = [compact_text.find(t, s) for t in _SECTION_TERMINATORS]
            cands = [c for c in cands if c >= 0]
            e = min(cands) if cands else len(compact_text)
        out[_SECTION_KEYS[h]] = compact_text[s:e][: _SLICE_CAP] or None
    return out


def _fees(compact_text: str) -> dict:
    """费率四项 + 编制日期(ISO)。无对应行 → None。"""
    out: dict[str, float | None] = {}
    for key, pat in (("MGMT_FEE_RATE", _MGMT_FEE), ("CUSTODY_FEE_RATE", _CUSTODY_FEE),
                     ("SALES_FEE_RATE", _SALES_FEE), ("ALL_IN_FEE", _ALL_IN_FEE)):
        m = pat.search(compact_text)
        out[key] = float(m.group(1)) if m else None
    m = _COMPILE_DATE.search(compact_text) or _COMPILE_DATE_ISO.search(compact_text)
    out["GAIYAO_DATE"] = (f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
                          if m else None)
    return out


def parse_gaiyao(text: str | None) -> dict:
    """产品资料概要标准化解析(键集见模块 docstring); 缺标签 → None, 不抛异常。"""
    c = compact(text)
    out: dict = _kv(c)
    out["CLASS_SEQ"] = _class_seq(out["MAIN_NAME"], out["CLASS_NAME"])
    out.update(_sections(c))
    out.update(_fees(c))
    return out
