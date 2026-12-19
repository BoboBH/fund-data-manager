"""FC190 申赎状态公告规则(纯函数, 无 IO)—— shareclass-enrich 与 SubsPipeline 共用。

原 funddm/collectors/shareclass_enrich.py 内联规则原样迁出(行为保持,
test_shareclass_enrich.test_state_rules_units 锚定), 两个消费方:
- shareclass_enrich: _subs_state 逐公告按日期升序重放 → 份额表当前状态快照;
- SubsPipeline: derive_action → eid_fund_subs_ann 事件时序落地行。

状态语义门禁(FC190100 内部按标题+正文关键词细分, 避免误标; EID 会在该码下混入
恢复/调整类公告, 真库实测 145 行含 10 行"恢复大额"与 18 行"调整大额"):
- FC190110 恢复(大额)申购 → OPEN(真库标题 44/44 含"恢复", 代码门禁即恢复语义);
- FC190090 仅"开放"+"申购"同时出现才 OPEN(纯"开放赎回及转换转出"公告不动申购状态);
- FC190100: 含"恢复" → OPEN(优先于暂停判定 —— 恢复类公告正文常引用"此前暂停"
  表述); 含"暂停大额" → STOP_LARGE(正文提取单日限额); 含"暂停申购"(无大额) →
  STOP 全停; 仅"调整大额"/其他 → None(方向不明, 不冒标, 限额亦不采)。

关键词判定在 标题+正文 联合文本上, 限额仅取正文(compact 消除 PDF 表格换行);
万元模式优先 ×10000 折算, 元模式直取, 均支持逗号分组:
"申购(金额)?(不得超过|不超过|不高于|上限为|限额为)(人民币)?N万元/元"。

derive_action 落地口径(ACTION_TYPE 枚举: OPEN/STOP/STOP_LARGE/RESUME):
- OPEN=FC190090 开放申购; RESUME=恢复(FC190110 及 FC190100 混入的恢复类,
  快照侧两者同为 OPEN+清限额, 事件侧按公告本义记 RESUME);
  STOP/STOP_LARGE=FC190100 暂停申购全停/暂停大额;
- EFFECT_DATE: 生效正文四路提取(CN/ISO 归一 ISO), 自X日起 → 日期+起 →
  生效日期(排除"基金合同生效日"陷阱 —— 开放类公告基本信息表常含该字段) →
  起始日标签(FC190100 信息表格"暂停大额申购起始日X"栏); 无正文/未解析 NULL;
- MAX_PURCHASE: 仅 STOP_LARGE 从正文提取, 其余动作 NULL(对齐 _subs_state 口径);
- CONFIDENCE: HIGH=标题+正文双命中 / MEDIUM=正文单命中 / LOW=仅标题。
  注: FC190110 代码门禁已锁定恢复语义, 正文非空即计正文命中;
- 语义不明 derive_action 返回 None(不产事件行, 调用方记 noevent 不静默丢失)。
"""
from __future__ import annotations

import re

# 三类申赎公告代码(shareclass_enrich 全窗口重放与 SubsPipeline 扫描同源)
SUBS_REPORT_CODES = ("FC190090", "FC190100", "FC190110")

# 限额模式(万元优先; "万元"尾缀不会被元模式误吃 —— 元模式要求数字后紧跟"元")
_NUM = r"([\d,，]+(?:\.[\d,，]+)?)"
_MAX_WAN = re.compile(r"申购(?:金额)?(?:不得超过|不超过|不高于|上限为|限额为)(?:人民币)?" + _NUM + r"万元")
_MAX_YUAN = re.compile(r"申购(?:金额)?(?:不得超过|不超过|不高于|上限为|限额为)(?:人民币)?" + _NUM + r"元")

_DATE_F = r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?"


def _compact(text: str | None) -> str:
    """去全部空白(含全角空格/换行): 同 extractors 口径, PDF 表格换行不再切断模式。"""
    return re.sub(r"\s+", "", text or "")


def _extract_max_purchase(t: str) -> float | None:
    """compact 正文 → 单日限额(元); 两模式均未命中返回 None。"""
    m = _MAX_WAN.search(t)
    if m:
        return round(float(re.sub(r"[,，]", "", m.group(1))) * 10000.0, 2)
    m = _MAX_YUAN.search(t)
    if m:
        return round(float(re.sub(r"[,，]", "", m.group(1))), 2)
    return None


def _subs_state(report_code: str, title: str, text: str | None):
    """单公告 → (status, max_purchase) 或 None(语义不明, 不改状态)。

    text 为 compact 正文(可为 None); 关键词判定在 标题+正文 上, 限额仅取正文。
    """
    hay = (title or "") + (text or "")
    if report_code == "FC190110":  # 恢复公告(真库标题 44/44 含"恢复")
        return ("OPEN", None)
    if report_code == "FC190090":  # 开放申购; 纯开放赎回/转换公告不动申购状态
        return ("OPEN", None) if ("开放" in hay and "申购" in hay) else None
    if report_code == "FC190100":
        if "恢复" in hay:  # 优先于暂停: 恢复类公告正文常引用此前暂停表述
            return ("OPEN", None)
        if "暂停大额" in hay:
            return ("STOP_LARGE", _extract_max_purchase(text) if text else None)
        if "暂停申购" in hay:  # 全停(无大额限定), 不涉限额
            return ("STOP", None)
    return None  # 调整大额/其他: 方向不明不冒标


def _norm_date(m: re.Match) -> str:
    return "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _capture_effect_date(t: str) -> tuple[str | None, str]:
    """限制生效起始日, 优先级: 自X日起 → 日期+起 → 生效日期标签(排除"基金合同
    生效日"陷阱—— 开放类公告基本信息表常含该字段, 非申赎限制生效日) → 起始日
    标签(FC190100 信息表格"暂停大额申购起始日X"栏)。CN/ISO 归一 ISO。"""
    m = re.search(r"自" + _DATE_F + r"起", t)
    if m:
        return _norm_date(m), "自X日起"
    m = re.search(_DATE_F + r"起", t)
    if m:
        return _norm_date(m), "日期+起"
    m = re.search(r"(?<!合同)(?<!同》)生效(?:日期|日)?(?:为|[:：])?" + _DATE_F, t)
    if m:
        return _norm_date(m), "生效日期"
    m = re.search(r"起始日" + _DATE_F, t)
    if m:
        return _norm_date(m), "起始日"
    return None, ""


def derive_action(report_code: str, title: str, text: str | None = None) -> dict | None:
    """FC190 公告 → 事件落地行 dict {ACTION_TYPE, EFFECT_DATE, MAX_PURCHASE,
    CONFIDENCE, PARSE_NOTE}; 语义不明(调整大额/纯赎回开放等)返回 None。

    title 为公告标题(REPORT_NAME), text 为 PDF 全文原文(非 compact, 可为 None
    —— 未下载/扫描件无文本层时走标题口径)。CONFIDENCE: 标题与正文各自过一遍
    语义门禁, 双命中 HIGH / 仅正文 MEDIUM / 仅标题 LOW(正文缺席或正文无信号)。
    """
    title_c = _compact(title)
    body = _compact(text) if text else None
    title_state = _subs_state(report_code, title_c, None)
    final = _subs_state(report_code, title_c, body)  # 标题+正文联合门禁(行为保持)
    if final is None:
        return None
    status, max_purchase = final
    if status == "OPEN":
        # FC190090 的 OPEN 是"开放申购"; FC190110 / FC190100 混入恢复类是"恢复"
        action = "OPEN" if report_code == "FC190090" else "RESUME"
    else:
        action = status  # STOP / STOP_LARGE(仅 FC190100)
    body_hit = bool(body) and _subs_state(report_code, "", body) is not None
    conf = "HIGH" if (title_state and body_hit) else ("MEDIUM" if body_hit else "LOW")
    effect_date, date_rule = _capture_effect_date(body) if body else (None, "")
    notes = [f"src={'标题+正文' if conf == 'HIGH' else '正文' if conf == 'MEDIUM' else '标题'}"]
    if status == "OPEN" and "暂停" in title_c:
        notes.append("恢复覆盖暂停")  # 恢复类公告正文常引用此前暂停, 门禁已按恢复优先
    if date_rule:
        notes.append(f"date={date_rule}")
    if max_purchase is not None:
        notes.append("limit=" + ("万元" if _MAX_WAN.search(body) else "元"))
    return {"ACTION_TYPE": action,
            "EFFECT_DATE": effect_date,
            "MAX_PURCHASE": max_purchase,
            "CONFIDENCE": conf,
            "PARSE_NOTE": ";".join(notes)[:500] or None}
