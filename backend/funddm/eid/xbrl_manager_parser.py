"""XBRL 结构化 HTML 经理变更解析(纯函数, HTML→行 dict 列表, 无 IO 无新依赖)。

背景: FC100050 经理变更公告在 EID 站内有 XBRL 实例视图(结构化 XHTML 表格),
与 PDF 文字层相比标签/值天然分格, 不依赖 compact 相邻猜测。真实证据(2026-12-19
探针实测, tests/fixtures/manager_change_xbrl_002656.html = 002656 南方创业板
ETF联接增聘公告, 25192B):

    <tr class="dd"><td><p>基金经理变更类型</p></td><td><p>增聘基金经理</p></td></tr>
    <tr class="dd"><td><p>新任基金经理姓名</p></td><td><p>仇泽民</p></td></tr>
    <tr class="dd"><td><p>共同管理本基金的其他基金经理姓名</p></td><td><p>孙伟</p></td></tr>
    <tr class="dd"><td><p>离任基金经理姓名</p></td><td><p>-</p></td></tr>   ← '-'=空
    ... 新任基金经理的相关信息 节: 新任基金经理姓名/任职日期=2026-10-30
    ... 其中:管理过公募基金的名称及期间 子表: 4~5 列明细行(非 label:value)

三列模型: IN(新任) / OUT(离任) / OTHER(共同管理本基金的其他基金经理=留任共同
经理, 不是新任)。标签变体全识别: 新任(的)?基金经理(姓名)? / (离任|原任)(的)?
基金经理(姓名)? / (共同管理本基金的)?其他(的)?基金经理(姓名)?。

提取管线: stdlib html.parser HTMLParser 收集文档序 <tr> 行(单元格文本去空白
compact)→ 每行恰好 2 格且首格命中标签 → label:value 对(4~5 列明细行天然排除)
→ 按文档序聚合为变更段: 每个 基金经理变更类型 行开新段, 其后经理标签/日期行
归当前段(无类型行时首个经理标签隐式开段) → 每段产出:
{CHANGE_DATE, OUT_MANAGERS, IN_MANAGERS, OTHER_MANAGERS, CONFIDENCE='HIGH',
PARSE_NOTE}。日期优先级与 PDF 解析器一致: 生效日期 → 新任任职日期 → 离任日期;
ISO/中文日期归一 ISO。三列全空段丢弃; 全部段丢弃 → 返回 [](调用方回退 PDF)。

CONFIDENCE 恒 'HIGH': 结构化表格来源, 姓名/角色由表格标签直接给出(标题门禁
由调用方 pipeline 保证)。姓名纯度校验复用 manager_change_parser._clean_names
(角色词黑名单 + 2~4 纯汉字全匹配 + 敬称剥离), 多经理顿号/逗号/和 分隔合并。

落地策略(pipelines/manager_change): FC100050 一公告一基金一行(UK
ANNOUNCE_DETAIL_ID+FUND_CODE 不变), 多段时合并为一行(OUT/IN/OTHER 并集顿号、
CHANGE_DATE 取首个非空、PARSE_NOTE 注明 多段xN)—— 段级明细不另拆行, 公告
原文(XBRL_PATH/PDF)可回溯。
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

from funddm.eid.manager_change_parser import _clean_names

_DATE_F = re.compile(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?")

# ---------- 标签(cell0)识别, compact 后全匹配 ----------

_RE_TYPE = re.compile(r"基金经理变更类型")
_RE_IN = re.compile(r"新任(?:的)?基金经理(?:姓名)?")
_RE_OUT = re.compile(r"(?:离任|原任)(?:的)?基金经理(?:姓名)?")
_RE_OTHER = re.compile(r"(?:共同管理本基金的)?其他(?:的)?基金经理(?:姓名)?")
_RE_DATE_IN = re.compile(r"任职日期")
_RE_DATE_OUT = re.compile(r"离任日期")
_RE_DATE_EFF = re.compile(r"生效(?:日期|日)")

# XBRL 视图有效性标记: 命中任一才当经理变更 XBRL 解析(404 页/他类报告排除)
MARKERS = ("基金经理变更类型", "新任基金经理", "离任基金经理", "其他基金经理")


def looks_like_manager_xbrl(text: str) -> bool:
    """HTML 文本是否含经理变更表格标记(pipeline 下载校验用, 与解析标签同源)。"""
    return any(m in text for m in MARKERS)


class _RowCollector(HTMLParser):
    """文档序收集 <tr> 行 → 每行单元格文本列表(逐格 compact)。

    容错: 未闭合的 <tr>/<td> 在 close()/嵌套开行时冲刷缓冲; 非表格文本忽略;
    嵌套表格的内层行自然成为独立行(外层包裹行不含裸文本, 不产垃圾对)。
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._cells: list[str] = []   # 当前行已完结单元格
        self._buf: list[str] | None = None  # 当前单元格文本缓冲(None=不在格内)

    def _flush_row(self) -> None:
        if self._buf is not None:  # 未闭合单元格随行冲刷
            self._cells.append(re.sub(r"\s+", " ", "".join(self._buf)).strip())
            self._buf = None
        if self._cells:
            self.rows.append(self._cells)
        self._cells = []

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._flush_row()
        elif tag in ("td", "th"):
            if self._buf is not None:  # 上一格未闭合(坏 HTML): 先收格
                self._cells.append(re.sub(r"\s+", " ", "".join(self._buf)).strip())
            self._buf = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._buf is not None:
            self._cells.append(re.sub(r"\s+", " ", "".join(self._buf)).strip())
            self._buf = None
        elif tag == "tr":
            self._flush_row()

    def handle_data(self, data):
        if self._buf is not None:
            self._buf.append(data)

    def close(self):
        super().close()
        self._flush_row()


def _row_pairs(rows: list[list[str]]) -> list[tuple[str, str]]:
    """恰 2 格的行视为 label:value 对(信息表实证形状; 4~5 列明细行/表头排除)。"""
    return [(r[0], r[1]) for r in rows if len(r) == 2]


def _val(cell: str) -> str | None:
    """值单元格 → 非空文本或 None('-'/空白=空值, XBRL 表单占位)。"""
    return cell if cell and cell != "-" else None


def _norm_date(v: str | None) -> str | None:
    """值文本 → ISO 日期或 None(ISO/中文/斜杠归一; 无日期为 None)。"""
    if not v:
        return None
    m = _DATE_F.search(v)
    if not m:
        return None
    return "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _seg_row(seg: dict, type_val: str | None) -> dict:
    """段 → 行 dict(三列全空 → {}, 调用方丢弃)。日期优先级: 生效日期 →
    (有新任)任职日期 → (有离任)离任日期; 任职日期兜底(无新任但有值时也认)。"""
    ins, outs, oth = seg["IN"], seg["OUT"], seg["OTHER"]
    if not (ins or outs or oth):
        return {}
    notes: list[str] = []
    if type_val:
        notes.append(f"type={type_val}")
    if ins:
        notes.append("in=表式新任姓名")
    if outs:
        notes.append("out=表式离任姓名")
    change_date, date_rule = None, ""
    if seg["DATE_EFF"]:
        change_date, date_rule = seg["DATE_EFF"], "生效日期"
    elif ins and seg["DATE_IN"]:
        change_date, date_rule = seg["DATE_IN"], "任职日期"
    elif outs and seg["DATE_OUT"]:
        change_date, date_rule = seg["DATE_OUT"], "离任日期"
    elif seg["DATE_IN"]:
        change_date, date_rule = seg["DATE_IN"], "任职日期"
    elif seg["DATE_OUT"]:
        change_date, date_rule = seg["DATE_OUT"], "离任日期"
    if change_date:
        notes.append(f"date={date_rule}")
    if oth:
        notes.append("共同管理=" + "、".join(oth))
    if ins and outs:
        notes.append("增解并存")
    return {"CHANGE_DATE": change_date,
            "OUT_MANAGERS": "、".join(outs) or None,
            "IN_MANAGERS": "、".join(ins) or None,
            "OTHER_MANAGERS": "、".join(oth) or None,
            "CONFIDENCE": "HIGH",
            "PARSE_NOTE": ";".join(notes)[:500] or None}


def parse_manager_change_xbrl(html) -> list[dict]:
    """XBRL 实例视图 HTML → 经理变更段列表(文档序)。无经理标签/三列全空/
    坏输入 → [](调用方回退 PDF 解析)。每段:
    {CHANGE_DATE, OUT_MANAGERS, IN_MANAGERS, OTHER_MANAGERS, CONFIDENCE='HIGH',
    PARSE_NOTE}, 姓名顿号分隔(纯度校验复用 manager_change_parser)。"""
    if not isinstance(html, str):
        return []
    try:
        p = _RowCollector()
        p.feed(html)
        p.close()
    except Exception:  # noqa: BLE001 — 坏 HTML 不抛, 调用方回退 PDF
        return []
    segs: list[dict] = []
    cur: dict | None = None
    for k, v in _row_pairs(p.rows):
        if _RE_TYPE.fullmatch(k):
            cur = {"IN": [], "OUT": [], "OTHER": [], "DATE_IN": None,
                   "DATE_OUT": None, "DATE_EFF": None}
            segs.append(cur)
            m = re.search(r"(增聘|解聘|转聘|恢复|离任|变更|其他)", v)
            cur["_TYPE"] = m.group(1) if m else None
            continue
        if _RE_IN.fullmatch(k):
            names = _clean_names(v or "")
            if cur is None:  # 无类型行的隐式段
                cur = {"IN": [], "OUT": [], "OTHER": [], "DATE_IN": None,
                       "DATE_OUT": None, "DATE_EFF": None}
                segs.append(cur)
            for n in names:
                if n not in cur["IN"]:
                    cur["IN"].append(n)
        elif _RE_OUT.fullmatch(k):
            names = _clean_names(v or "")
            if cur is None:
                cur = {"IN": [], "OUT": [], "OTHER": [], "DATE_IN": None,
                       "DATE_OUT": None, "DATE_EFF": None}
                segs.append(cur)
            for n in names:
                if n not in cur["OUT"]:
                    cur["OUT"].append(n)
        elif _RE_OTHER.fullmatch(k):
            names = _clean_names(v or "")
            if cur is not None:
                for n in names:
                    if n not in cur["OTHER"]:
                        cur["OTHER"].append(n)
        elif _RE_DATE_EFF.fullmatch(k):
            d = _norm_date(_val(v))
            if cur is not None and d:
                cur["DATE_EFF"] = d
        elif _RE_DATE_IN.fullmatch(k):
            d = _norm_date(_val(v))
            if cur is not None and d:
                cur["DATE_IN"] = d
        elif _RE_DATE_OUT.fullmatch(k):
            d = _norm_date(_val(v))
            if cur is not None and d:
                cur["DATE_OUT"] = d
    rows = []
    for i, seg in enumerate(segs):
        r = _seg_row(seg, seg.pop("_TYPE", None))
        if r:
            rows.append(r)
    return rows
