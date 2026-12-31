"""FC100050 基金经理变更公告解析(纯函数, 无 IO)。

真实语料证据(2026-12 归档 document_pdf 域两份实测: 1434943 中欧远见增聘 /
1616049 南方创业板ETF联接增聘): FC100050 主流版式为**结构化表格**而非散文句
—— PyMuPDF 文字层里标签独占一行、值在相邻行(去空白 compact 后标签与值直接
相邻):

    基金经理变更类型 / 增聘基金经理
    新任基金经理姓名 / 柳世庆
    共同管理本基金的其他基金经理姓名 / 成雨轩   ← 留任共同经理, 不是新任!
    任职日期 / 2026-02-10

散文版式(聘任X担任/解聘X职务/不再担任)并存于解聘类公告。故 IN/OUT 双路提取:
表格标签(新任/离任基金经理姓名) + 散文触发词(聘任/解聘/离任/不再担任),
捕获 span 过纯度校验(角色词黑名单 + 2~4 纯汉字全匹配)后顿号合并多值。

CONFIDENCE 阶梯(标题=FC100050 门禁已保证经理变更族):
- HIGH:   标题含 基金经理+变更词 且 正文解析出姓名(双命中)
- MEDIUM: 仅正文命中(姓名/事件词/日期, 标题未命中或姓名未解析)
- LOW:    仅标题信号(正文无任何经理信号)或全空 —— 占位行不静默丢失

parse_manager_change 返回 dict(CHANGE_DATE/OUT_MANAGERS/IN_MANAGERS/CONFIDENCE/
PARSE_NOTE + CO_MANAGERS 附注键); extractors._manager 经 manager_rows() 把同一
解析结果拆成 eid_event_manager 逐姓名行(新任/离任), 两落地口径共享一套规则。
"""
from __future__ import annotations

import re

# ---------- 基础 ----------

def _compact(text: str | None) -> str:
    """去全部空白(含全角空格/换行): 表格标签行与值行相邻化, 日期/姓名内部
    空格消除 —— 与 extractors 同一经典技巧(逐字实现避免模块环导入)。"""
    return re.sub(r"\s+", "", text or "")

_DATE_F = r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?"

# 标题门禁: 基金经理 与 变更词 同时出现(语序不限 —— "X基金基金经理变更公告"
# 与 "关于X基金变更基金经理的公告" 均真语料实测)
_TITLE_CHANGE = re.compile(r"变更|解聘|增聘|离任|聘任|免任|辞去|转聘|恢复")

# ---------- 表格版式(标签行+值行, compact 后相邻) ----------

_RE_TYPE_VAL = re.compile(r"基金经理变更类型(增聘|解聘|转聘|恢复|离任|变更|其他)")
_RE_IN_LABEL = re.compile(r"新任(?:的)?基金经理姓名?")           # 值紧随其后
_RE_OUT_LABEL = re.compile(r"(?:离任|原任)(?:的)?基金经理姓名?")
_RE_CO_LABEL = re.compile(r"共同管理本基金的其他基金经理姓名?")

# 表格值行截断: 值后紧跟的下一标签/数字前必须截断, 防姓名后缘粘上标签字
_SPAN_CUT = re.compile(r"任职日期|离任日期|共同管理|证券从业|国籍|学历|过往|是否|"
                       r"其中|取得|基金主代码|基金名称|基金管理人|公告依据|"
                       r"变更类型|[\d。；;，,]")

# ---------- 散文版式 ----------

# IN: 聘任/增聘 X 担任/出任/为(多经理顿号/和); X 先生/女士后缀可去
_RE_IN_PROSE = re.compile(r"(?:聘任|增聘|新聘)([^。；]{0,40}?)(?:担任|出任|为)")
# OUT 姓名后置: 解聘/免去/免任 X (的)?(本基金)?(基金经理)?(的)?职务
_RE_OUT_PROSE_A = re.compile(r"(?:解聘|免去|免任)([^。；]{0,40}?)(?:的)?(?:本基金)?(?:基金经理)?(?:的)?职务")
# OUT 姓名前置: X (先生|女士)?(因...)? 不再担任/离任/辞去 —— 因句捕获姓名不受
# 中间原因从句干扰("王某某因工作变动离任" → 王某某)
_RE_OUT_PROSE_B = re.compile(
    r"([一-龥]{2,4})(?:先生|女士)?(?:因[^。；，,]{0,24})?(?:不再担任|不再负责|离任|辞去)")

# ---------- 纯度校验 ----------

# 角色词黑名单(dividend/gaiyao 调优轮经验: 命中即整词拒收): 任务核心四词 +
# 模板标签字 —— 正常人名不含这些子串
_BLOCK = re.compile(
    r"的日期|基金经理|本基金|证券从业|基金|经理|职务|担任|聘任|解聘|离任|增聘|"
    r"辞去|不再|免|变更|工作|变动|因|从业|年限|国籍|学历|公告|管理|研究|助理|"
    r"资格|监管|处罚|该|本公|本文|公司|委员会|其他|原任|新任|上述|期间|现任|"
    r"任职|日期|姓名|类型|经历|基本|送出|信息|发生|原因|理由|个人|事项|兹|决定|"
    r"有关|相关")
_NAME_OK = re.compile(
    r"(?:[一-龥]{2,4}|[A-Za-z][A-Za-z .·''-]{1,39})")
# 拉丁名(2026-12-31): 外资系基金经理以护照拼名披露(如 IKEDA KAE / HAN YILING),
# 原 [一-龥]{2,4} 全拒 → IN/OUT 双 NULL。拉丁分支: 字母开头, 允许空格/点/间隔点/
# 连字符/撇号(缩写), 至少含一个字母; 纯符号/'-'(空标记)不匹配。
# 令牌尾部可剥离的粘着字(表格标签溢出/敬称/连词)
_TRAIL_HONOR = re.compile(r"(?:先生|女士|博士|共同|等的?)+$")
_TRAIL_CHARS = "的等共了士先女"

_STOP_NAMES = {"待人工确认"}


def _clean_names(span: str) -> list[str]:
    """捕获 span → 合法人名列表(顺序保序去重): 顿号/逗号/和 与 分词 → 敬称
    剥离 → 2~4 纯汉字全匹配 → 黑名单拒收。"""
    names: list[str] = []
    for tok in re.split(r"[、,，;；/和与及]", span):
        tok = _TRAIL_HONOR.sub("", tok.strip())
        while tok and tok[-1] in _TRAIL_CHARS:  # 逐字剥尾部粘着字(标签溢出)
            tok = tok[:-1]
        if not (_NAME_OK.fullmatch(tok) and not _BLOCK.search(tok)
                and tok not in _STOP_NAMES):
            continue
        if tok not in names:
            names.append(tok)
    return names


def _value_span(t: str, m: re.Match, window: int = 40) -> str:
    """表格标签命中后的值 span: compact 值紧邻标签, 截到下一标签/数字/标点。"""
    tail = t[m.end(): m.end() + window]
    cut = _SPAN_CUT.search(tail)
    return tail[: cut.start()] if cut else tail


# ---------- 提取 ----------

def _prose_all(regex, t: str) -> list[str]:
    """散文触发全量捕获(保序去重): 每个触发命中要么产出姓名(越过本命中继续,
    分句多触发各出各的姓名)要么是垃圾命中(纯度校验拒收 → 从触发词后 2 字重试
    —— 假触发("经聘任委员会决定，聘任王五担任...")的匹配区间会吞掉后面的
    真触发, 不得因首个垃圾命中而放弃)。"""
    names: list[str] = []
    pos = 0
    while True:
        m = regex.search(t, pos)
        if not m:
            return names
        got = _clean_names(m.group(1))
        if got:
            for n in got:
                if n not in names:
                    names.append(n)
            pos = m.end()
        else:
            pos = m.start() + 2  # 跳过本触发词(2字), 找下一个触发


def _capture_in(t: str) -> tuple[list[str], str]:
    """IN(新任)双路: 表格 新任基金经理姓名 标签 优先; 散文 聘任X担任 兜底
    (全量触发, 多分句多经理)。返回 (names, 命中规则名)。"""
    m = _RE_IN_LABEL.search(t)
    if m:
        names = _clean_names(_value_span(t, m))
        if names:
            return names, "表式新任姓名"
    names = _prose_all(_RE_IN_PROSE, t)
    if names:
        return names, "聘任担任"
    return [], ""


def _capture_out(t: str) -> tuple[list[str], str]:
    """OUT(离任)三路并集: 表格 离任基金经理姓名 标签; 散文 解聘X职务(姓名后置);
    散文 X不再担任/离任(姓名前置) —— 双散文路都跑(分句并存), 去重合并。
    返回 (names, 命中规则名)。"""
    m = _RE_OUT_LABEL.search(t)
    if m:
        names = _clean_names(_value_span(t, m))
        if names:
            return names, "表式离任姓名"
    names = _prose_all(_RE_OUT_PROSE_A, t)
    rule = "解聘职务" if names else ""
    for n in _prose_all(_RE_OUT_PROSE_B, t):
        if n not in names:
            names.append(n)
    if names:
        return names, rule or "不再担任"
    return [], ""


def _capture_co(t: str) -> list[str]:
    """留任共同经理(增聘表格的"共同管理本基金的其他基金经理姓名"值) —— 不是
    新任, 单独捕获供快照派生(现任=留任+新任)与 PARSE_NOTE 留痕。"""
    m = _RE_CO_LABEL.search(t)
    if m:
        return _clean_names(_value_span(t, m))
    return []


def _norm_date(m: re.Match, i: int = 1) -> str:
    return "%04d-%02d-%02d" % (int(m.group(i)), int(m.group(i + 1)), int(m.group(i + 2)))


def _capture_date(t: str) -> tuple[str | None, str]:
    """变更生效日期, 优先级: 生效日期标签 → 自X日起 → 新任任职日期(表格) →
    离任日期(表格解聘块)。CN/ISO 均归一 ISO。"""
    m = re.search(r"生效(?:日期|日)?(?:为|[:：])?" + _DATE_F, t)
    if m:
        return _norm_date(m), "生效日期"
    m = re.search(r"自(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日起", t)
    if m and m.group(1):  # 缺年份的"自X月X日起"不猜年, 放弃该规则
        return _norm_date(m), "自X日起"
    m = re.search(r"新任(?:的)?基金经理姓名?.{0,100}?任职日期" + _DATE_F, t)
    if m:
        return _norm_date(m), "新任任职日期"
    m = re.search(r"(?:离任|原任)(?:的)?基金经理姓名?.{0,160}?离任日期" + _DATE_F, t)
    if m:
        return _norm_date(m), "离任日期"
    return None, ""


def _title_gate(title: str | None) -> bool:
    t = _compact(title)
    return "基金经理" in t and bool(_TITLE_CHANGE.search(t))


def parse_manager_change(text: str | None, title: str) -> dict:
    """FC100050 公告解析 → {CHANGE_DATE, OUT_MANAGERS, IN_MANAGERS, CONFIDENCE,
    PARSE_NOTE, CO_MANAGERS}。多经理顿号分隔; CONFIDENCE: HIGH=标题+正文姓名
    双命中 / MEDIUM=正文单命中 / LOW=仅标题兜底(占位行, 不静默丢失)。"""
    t = _compact(text)
    gate = _title_gate(title)
    in_names, in_rule = _capture_in(t)
    out_names, out_rule = _capture_out(t)
    change_date, date_rule = _capture_date(t)
    co = _capture_co(t)
    type_m = _RE_TYPE_VAL.search(t)

    notes: list[str] = []
    if in_rule:
        notes.append(f"in={in_rule}")
    if out_rule:
        notes.append(f"out={out_rule}")
    if type_m:
        notes.append(f"type={type_m.group(1)}")
    if date_rule and change_date:
        notes.append(f"date={date_rule}")
    if co:
        notes.append("共同管理=" + "、".join(co))
    if in_names and out_names:
        notes.append("增解并存")

    body_hit = bool(in_names or out_names)
    if body_hit:
        conf = "HIGH" if gate else "MEDIUM"
    elif re.search(r"聘任|增聘|解聘|离任|免任|不再担任|辞去|新任|转聘", t):
        conf = "MEDIUM"
        notes.append("正文事件词;姓名未解析")
    elif change_date:
        conf = "MEDIUM"
        notes.append("仅解析到生效日期")
    elif gate:
        conf = "LOW"
        notes.append("仅标题信号;正文无经理信号")
    else:
        conf = "LOW"
        notes.append("无正文无标题信号;占位行")

    return {"CHANGE_DATE": change_date,
            "OUT_MANAGERS": "、".join(out_names) or None,
            "IN_MANAGERS": "、".join(in_names) or None,
            "CO_MANAGERS": "、".join(co) or None,
            "CONFIDENCE": conf,
            "PARSE_NOTE": ";".join(notes)[:500] or None}


def manager_rows(text: str | None, title: str) -> list[dict]:
    """同一解析结果拆成 eid_event_manager 逐姓名行(extractors._manager 调优用):
    新任/离任各姓名一行, 共享公告级 CONFIDENCE; 无姓名时回退 其他/待人工确认
    占位行(MEDIUM=正文事件词, LOW=标题兜底), 与旧契约一致。"""
    parsed = parse_manager_change(text, title)
    rows = [{"MANAGER_NAME": n, "CHANGE_TYPE": "新任", "CONFIDENCE": parsed["CONFIDENCE"],
             "CHANGE_DATE": parsed["CHANGE_DATE"]}
            for n in (parsed["IN_MANAGERS"] or "").split("、") if n]
    rows += [{"MANAGER_NAME": n, "CHANGE_TYPE": "离任", "CONFIDENCE": parsed["CONFIDENCE"],
              "CHANGE_DATE": parsed["CHANGE_DATE"]}
             for n in (parsed["OUT_MANAGERS"] or "").split("、") if n]
    if rows:
        return rows
    if parsed["CONFIDENCE"] == "MEDIUM":  # 正文事件词/日期但姓名未解析
        return [{"MANAGER_NAME": "待人工确认", "CHANGE_TYPE": "其他",
                 "CONFIDENCE": "MEDIUM", "CHANGE_DATE": parsed["CHANGE_DATE"]}]
    if "基金经理" in _compact(title):
        return [{"MANAGER_NAME": "待人工确认", "CHANGE_TYPE": "其他",
                 "CONFIDENCE": "LOW", "CHANGE_DATE": None}]
    return []
