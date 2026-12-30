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

第二轮真站语料(20 份 PDF)调优: 经理名双序锚定(布局A"基金经理<名>开始担任…"
/ 布局B"开始担任…日期<值>基金经理<名>", 两列布局顺序随排版而变)、经理块日期
双形态(ISO/中文年月日, 缺任职日期"-"→None)、费率行三形态(年费率/固定费率/
裸百分比)、下属基金交易代码标签、业绩比较基准正文引述不误切。
"""
from __future__ import annotations
import json
import re

# 页脚页码行: PyMuPDF 对 " 2 / 4 " 型页脚的提取整行仅含 N / M
_PAGE_MARK = re.compile(r"^\s*\d+\s*/\s*\d+\s*$")

# 键值对: 值夹在两标准标签之间(compact 相邻); 顺序无关, 各自独立 search
_KV_PATTERNS = {
    "MAIN_NAME":          r"基金简称(.+?)基金代码",
    "MAIN_CODE":          r"基金代码(\d{6})",
    # 下属块两种真实标签: "下属基金代码" 与 ETF/REITs/联接概要的 "下属基金交易代码"
    "CLASS_NAME":         r"下属基金简称(.+?)下属基金(?:交易)?代码",
    "CLASS_CODE":         r"下属基金(?:交易)?代码(\d{6})",
    "ORGAN_NAME":         r"基金管理人(.+?)基金托管人",
    "CUSTODIAN_NAME":     r"基金托管人(.+?)基金合同生效日",
    "INCEPT_DATE":        r"基金合同生效日(\d{4}-\d{2}-\d{2})",
    "FUND_TYPE":          r"基金类型(.+?)交易币种",
    "CURRENCY":           r"交易币种(.+?)运作方式",
    "OPERATION_MODE":     r"运作方式(.+?)开放频率",
    # ETF/LOF 概要的上市信息块(563130 实证: 上市交易所 上海证券交易所/上市日期 -)
    "EXCHANGE_RAW":       r"上市交易所(.+?)上市日期",
    # 终止符带负向断言: "基金经理"若属"开始担任本基金基金经理的日期"内嵌子串
    # 则越过(布局B), 取到真经理标签前的完整开放频率文本
    "OPEN_FREQ":          r"开放频率(.+?)(?:开始担任|基金经理(?!的日期))",
    "SECURITY_START_DATE": r"证券从业日期(\d{4}-\d{2}-\d{2})",
}
# 经理块日期双形态: ISO(2016-10-20) 与 中文(2016年10月20日); 缺日期("-")→None
_DATE_ISO = r"(\d{4}-\d{2}-\d{2})"
_DATE_CN = r"(\d{4})年(\d{1,2})月(\d{1,2})日"
_MANAGER_DATE = re.compile(
    rf"开始担任本基金基金经理的日期(?:{_DATE_ISO}|{_DATE_CN})?")
_SECURITY_DATE = re.compile(rf"证券从业日期(?:{_DATE_ISO}|{_DATE_CN})?")
# 经理名双序锚定(真站两列布局顺序不一):
#   布局A 名在前: …开放频率基金经理<名>开始担任…/证券从业… (000032/110022/166025/028272)
#   布局B 名在后: …开始担任本基金基金经理的日期<值>基金经理<名>证券从业… (002656/005215/288101/512690)
# 布局A 先试: "开始担任…日期"内嵌的"基金经理"子串后跟"的日期"+数字, 字符类
# [一-龥·] 跨不过数字 → 该假锚点必然失配, 引擎自然前进到真标签。
_MANAGER_NAME_PATS = (
    r"基金经理([一-龥·]{2,8}?)(?:开始担任|证券从业)",
    r"开始担任本基金基金经理的日期[\d年月日\-]{0,30}?基金经理"
    r"([一-龥·]{2,8}?)(?:证券从业|开始担任)",
    # 布局C(新基金概要, 563130 实证): 标签前置值后置 —— …证券从业日期<名><日期>
    # (A/B 版式 证券从业日期 后承日期值, 仅 C 版承人名, 以 (?=\d{4}) 区分)
    r"证券从业日期([一-龥·]{2,8}?)(?=\d{4}(?:年|\-))",
)
# 捕获段含这些碎片 = 锚到了标签文本而非人名 → 拒收(宁缺勿脏)
_MANAGER_BAD_FRAGS = ("的日期", "基金经理", "证券从业", "担任", "本基金")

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
# 业绩比较基准真标签恒承句读之后(前节策略段落收尾); 正文引述("与/的/及…业绩
# 比较基准")恒居句中, 前邻汉字 —— 句读前缀区分真标签与正文引述(028272/002656 观测)
_HEADING_PUNCT = "。；：！？"

# 费率行三形态(真站观测): "管理费年费率0.21%"(F1) / "管理费固定费率0.15%"(F3,
# 货基) / "管理费0.15%"(F2 裸百分比); 销售服务费值为 "-"(该份额不收)或他份额
# 限定名(如 "销售服务费中欧远见…混合C0.60%")时字符类跨不过 → None, 不误捕。
_FEE_FORM = r"(?:年费率|固定费率)?([\d.]+)%"
_MGMT_FEE = re.compile(rf"管理费{_FEE_FORM}")
_CUSTODY_FEE = re.compile(rf"托管费{_FEE_FORM}")
_SALES_FEE = re.compile(rf"销售服务费{_FEE_FORM}")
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


def _date_groups(m: re.Match) -> str | None:
    """经理块日期双形态归一: ISO 直取; 中文(年月日)补零转 ISO; 缺日期("-")→None。"""
    if m.group(1):
        return m.group(1)
    if m.group(2):
        return f"{m.group(2)}-{int(m.group(3)):02d}-{int(m.group(4)):02d}"
    return None


def _manager_name(compact_text: str) -> str | None:
    """经理名: 双序锚定依序试捕; 首个干净捕获即返回(多经理时首个=现任)。
    捕获含标签碎片(的日期/基金经理/…)或仅剩拟任前缀 → 视为脏, 弃用该锚点。"""
    for pat in _MANAGER_NAME_PATS:
        m = re.search(pat, compact_text)
        if not m:
            continue
        name = m.group(1)
        if any(frag in name for frag in _MANAGER_BAD_FRAGS):
            continue
        return name.removeprefix("拟任") or None
    return None


def _kv(compact_text: str) -> dict:
    """标准键值标签 → 值(缺标签 None)。"""
    out: dict[str, str | None] = {}
    for key, pat in _KV_PATTERNS.items():
        m = re.search(pat, compact_text)
        out[key] = m.group(1) if m else None
    m = _MANAGER_DATE.search(compact_text)
    out["MANAGER_START_DATE"] = _date_groups(m) if m else None
    m = _SECURITY_DATE.search(compact_text)
    out["SECURITY_START_DATE"] = _date_groups(m) if m else None
    out["MANAGER_NAME"] = _manager_name(compact_text)
    # 上市交易所 → 交易所码(仅场内基金披露; 未披露/值'-' → None)
    raw = out.pop("EXCHANGE_RAW", None)
    if raw:
        mm = re.search(r"(上海|深圳|北京)证券交易所", raw)
        out["EXCHANGE"] = {"上海": "SSE", "深圳": "SZSE",
                           "北京": "BSE"}.get(mm.group(1)) if mm else None
    else:
        out["EXCHANGE"] = None
    return out


def _find_heading(text: str, heading: str, start: int) -> int:
    """节标题定位: 跳过父级大标题"(一)投资目标与投资策略"中的"投资目标"前缀
    (其后紧跟"与投资策略"即为父标题, 非独立节标签)。未命中返回 -1。

    业绩比较基准特例: 正文引述居句中(前邻汉字), 真标签承句读之后 —— 句读前缀
    命中优先; 全部命中均无句读前缀时退回首命中(与旧口径一致, 不回退变差)。"""
    i = start
    first = -1
    while i >= 0:
        i = text.find(heading, i)
        if i < 0:
            break
        if heading == "投资目标" and text.startswith("与投资策略", i + len(heading)):
            i += len(heading)
            continue
        if heading != "业绩比较基准":
            return i
        if first < 0:
            first = i
        if i == 0 or text[i - 1] in _HEADING_PUNCT:
            return i
        i += len(heading)
    return first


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
    m = _COMPILE_DATE.search(compact_text)
    if m:
        out["GAIYAO_DATE"] = (f"{m.group(1)}-{int(m.group(2)):02d}-"
                              f"{int(m.group(3)):02d}")
    else:
        # ISO 形态(编制日期：2026-12-01, 交银施罗德系概要实证)——曾统一按中文
        # 版式取 group(2)/(3) 致 IndexError('no such group')批量 FAILED
        m2 = _COMPILE_DATE_ISO.search(compact_text)
        out["GAIYAO_DATE"] = m2.group(1) if m2 else None
    return out


_M_AMT = re.compile(r"([\d,]+(?:\.[\d]+)?)万?元?(?:≤|<)(?:M)?[^\d]*([\d,]+(?:\.[\d]+)?)?")
_FEE_NAME_TYPE = {"赎回费": 2, "申购费": 1, "认购费": 1, "销售服务费": 4}
_FEE_NAME_TYPE["超额收益费"] = 3
_FEE_NAME_TYPE["超额收益"] = 3
_FEE_TOKEN = re.compile(
    r"(赎回费|申购费|认购费|销售服务费|超额收益费?|超额收益|同上)"
    r"|(个人投资者|机构投资者)"
    r"|((?:\d+(?:\.\d+)?[天年]|N)\s*[<≤]\s*N(?:\s*[≤<]\s*\d+(?:\.\d+)?[天年])?"
    r"|N\s*[≥≤<]\s*\d+(?:\.\d+)?[天年]"
    r"|\d+(?:\.\d+)?[天年]\s*[≤<]\s*N(?:\s*[≤<]\s*\d+(?:\.\d+)?[天年])?"
    r"|M\s*[<≤]\s*[\d,]+(?:\.\d+)?万?元?"
    r"|M\s*≥\s*[\d,]+(?:\.\d+)?万?元?"
    r"| ?[\d,]+(?:\.\d+)?万?元?\s*[≤<]\s*M(?:\s*[≤<]\s*[\d,]+(?:\.\d+)?万?元?)?)"
    r"|(\d+(?:\.\d+)?\s*%)"
    r"|((?:每笔)?\s*[\d,]+(?:\.\d+)?\s*元(?:\s*/笔|\s*每笔)?)"
)


def _tier_range(s: str) -> tuple:
    """期限阶梯串 → (单位, 下限, 上限): 天('0天<N≤6天'/'N≥7天'/…)=1;
    年('N≤1年'/'1年<N≤3年'/'5年<N')=2。无法识别 → (None, None, None)。"""
    m = (re.match(r"(\d+(?:\.\d+)?)天\s*<\s*N(?:\s*≤\s*(\d+(?:\.\d+)?)天)?", s)
         or re.match(r"N\s*≥\s*(\d+(?:\.\d+)?)天", s)
         or re.match(r"(\d+(?:\.\d+)?)天\s*≤\s*N(?:\s*≤\s*(\d+(?:\.\d+)?)天)?", s)
         or re.match(r"N\s*[≤<]\s*(\d+(?:\.\d+)?)天", s))
    if m:
        lo = float(m.group(1))
        hi = (float(m.group(2)) if m.lastindex == 2 and m.group(2) else None)
        return 1, lo, hi
    m = (re.match(r"(\d+(?:\.\d+)?)年\s*[<≤]\s*N(?:\s*[≤<]\s*(\d+(?:\.\d+)?)年)?", s)
         or re.match(r"N\s*[≤<]\s*(\d+(?:\.\d+)?)年", s)
         or re.match(r"N\s*≥\s*(\d+(?:\.\d+)?)年", s))
    if m:
        lo = float(m.group(1))
        hi = (float(m.group(2)) if m.lastindex == 2 and m.group(2) else None)
        return 2, lo, hi
    return None, None, None


def _fee_tiers(text: str | None) -> list[dict]:
    """概要「(一)基金销售相关费用」阶梯块 → 费率阶梯行列表。
    每行: {fee_type, investor_type, tier_unit, tier_min, tier_max,
           amt_min, amt_max, rate, fixed_amt}。
    费用类型归属: 每档费率的 fee_type = 区域内【距离最近的费用名标签】
    (申购费/赎回费, 前后均可)——兼容标签前置(000032)/后置(519692)/
    中置(PyMuPDF cell order)全部版式。无费率档不产行(宁缺勿脏);
    无该块 → 空列表。"""
    c = compact(text or "")
    i0 = c.find("基金销售相关费用")
    i1 = c.find("基金运作相关费用", i0 + 1) if i0 >= 0 else -1
    if i0 < 0 or i1 <= i0:
        return []
    region = (c[i0:i1].split("注：")[0]
              .replace("＜", "<").replace("＞", ">")
              .replace("（", "(").replace("）", ")"))
    # ---- 扫描: 费用名(位置/类型) 与 费率阶梯档(位置/区间/费率/固定) ----
    pairs: list[dict] = []       # 阶梯档: {pos, range, rate, fixed, inv}
    names: list[tuple] = []      # (pos, fee_type)
    cur_inv = 0
    pend = None                  # (amt_min, amt_max, tier_unit, tier_min, tier_max)
    pend_is_amt = False
    for m in _FEE_TOKEN.finditer(region):
        name, inv_t, rng, rate_t, fixed_t = m.groups()
        if name:
            ft = _FEE_NAME_TYPE.get(name)
            if ft is not None:
                names.append((m.start(), ft))
            continue
        if inv_t:
            cur_inv = {"个人投资者": 1, "机构投资者": 2}[inv_t]
            continue
        if rng:
            if pend:
                pairs.append({"pos": m.start(), "inv": cur_inv, **pend})
            m_amt = (re.fullmatch(r"M\s*[≤<]\s*([\d,]+(?:\.[\d]+)?)万?元?", rng)
                     or re.fullmatch(r"M\s*≥\s*([\d,]+(?:\.[\d]+)?)万?元?", rng)
                     or re.fullmatch(r"([\d,]+(?:\.[\d]+)?)万?元?\s*[≤<]\s*M\s*[≤<]\s*([\d,]+(?:\.[\d]+)?)万?元?", rng))
            if m_amt:
                v1 = float(m_amt.group(1).replace(",", "")) * 10000
                v2 = (float(m_amt.group(2).replace(",", "")) * 10000
                      if m_amt.lastindex == 2 and m_amt.group(2) else None)
                pend = {"amt_min": v1, "amt_max": v2, "tier_unit": 0,
                        "tier_min": 0, "tier_max": None}
                pend_is_amt = True
            else:
                m_tier = _tier_range(rng.replace(" ", ""))
                if m_tier:
                    pend = {"tier_unit": m_tier[0], "tier_min": m_tier[1],
                            "tier_max": m_tier[2], "amt_min": 0, "amt_max": None}
                    pend_is_amt = False
                else:
                    pend = None
                    pend_is_amt = False
            continue
        if rate_t and pend is not None:
            pend["rate"] = float(rate_t.replace("%", "").strip())
            pairs.append({"pos": m.start(), "inv": cur_inv, **pend})
            pend = None
            continue
        if fixed_t and pend is not None:
            mm = re.search(r"([\d,]+(?:\.[\d]+)?)", fixed_t)
            pend["fixed_amt"] = (float(mm.group(1).replace(",", "")) if mm else None)
            pairs.append({"pos": m.start(), "inv": cur_inv, **pend})
            pend = None
            continue
    if pend is not None:
        pairs.append({"pos": m.start() if 'm' in dir() else 0, "inv": cur_inv, **pend})
    # ---- 费用类型归属: 每档 → 最近的费用名标签 ----
    TYPE = {1: "申购费", 2: "赎回费", 3: "超额收益费", 4: "销售服务费"}
    rows: list[dict] = []
    for x in pairs:
        if x.get("rate") is None and x.get("fixed_amt") is None:
            continue
        pos = x["pos"]
        ft = None
        best_d = 10**9
        for npos, nft in names:
            d = abs(npos - pos)
            if d < best_d:
                best_d = d
                ft = nft
        if ft is None:
            ft = 1 if x.get("amt_min") or x.get("amt_max") else 2
        rows.append({"fee_type": ft, "investor_type": x["inv"],
                     "tier_unit": x["tier_unit"], "tier_min": x["tier_min"],
                     "tier_max": x["tier_max"], "amt_min": x["amt_min"],
                     "amt_max": x["amt_max"], "rate": x.get("rate"),
                     "fixed_amt": x.get("fixed_amt")})
    return rows


_INCEPT_ADD = re.compile(
    r"(\d{4})年(\d{1,2})月(\d{1,2})日\s*起[^。]{0,30}增设\s*([^。.,，\n]{2,40}?)(?:[。.]|\n|$)"
)


def _parse_incept_additions(text: str | None) -> list[dict]:
    """概要增设叙述 → [{date, class_name_suffix}]。
    '注：2026年11月30日起，本基金增设易方达信用债债券T' → T份额增设于
    2026-11-30; 用于修正多份额基金后增设类别的 inception_date
    (000032 T份额 030524 实证)。"""
    c = compact(text or "")
    out = []
    for m in _INCEPT_ADD.finditer(c):
        iso = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        suffix = m.group(4).strip()
        if suffix:
            out.append({"date": iso, "class_name_suffix": suffix})
    return out


def parse_gaiyao(text: str | None) -> dict:
    """产品资料概要标准化解析(键集见模块 docstring); 缺标签 → None, 不抛异常。"""
    c = compact(text)
    out: dict = _kv(c)
    out["CLASS_SEQ"] = _class_seq(out["MAIN_NAME"], out["CLASS_NAME"])
    out.update(_sections(c))
    out.update(_fees(c))
    out["FEE_TIERS"] = _fee_tiers(text)
    out["INCEPT_ADDITIONS"] = _parse_incept_additions(text)
    return out
