"""天天基金网响应解析纯函数(无网络, 单测主对象)。

响应为 JS 变量体而非 JSON:
- 净值: var db={chars:[...],datas:[...],count:[...],record:"26294",pages:"53",
  curpage:"1",indexsy:[0.10,-0.05,-0.84,],showday:["2026-12-18","2026-12-17"]}
  —— indexsy 带尾逗号, 整体 json.loads 必败; 按字段分段提取(括号平衡)后各自解析。
- 分红: var pageinfo = [589, 100, 1]; var jjfh_data=[[...],...]; (体干净)

字段布局实证(设计文档 §2): 净值行 data[0..10]=代码/简称/拼音/单位净值/累计净值/
前日单位/前日累计/日增长值/日增长率/申购状态/赎回状态(7/8 用户指定不入库);
分红行 [0..5]=代码/简称/权益登记日/除息日/每份分红(元/份)/发放日。
"""
from __future__ import annotations

import datetime as dt
import json
import re
from decimal import Decimal, InvalidOperation


def decode_body(content: bytes) -> str:
    """utf-8 优先; 出现替换符回退 gbk(防源站换编码静默污染)。"""
    text = content.decode("utf-8", errors="replace")
    if "\ufffd" in text:
        try:
            return content.decode("gbk")
        except UnicodeDecodeError:
            pass
    return text


def _scan_balanced(text: str, open_idx: int) -> int:
    """从 open_idx 的 '[' 起括号平衡扫描, 跳过引号字符串(含 \\" 转义), 返回闭合']'下标。"""
    depth = 0
    in_str = False
    quote = ""
    i = open_idx
    while i < len(text):
        ch = text[i]
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                in_str = False
        else:
            if ch in "\"'":
                in_str, quote = True, ch
            elif ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    return i
        i += 1
    raise ValueError("unbalanced brackets in response body")


def extract_array(text: str, anchor: str) -> str:
    """提取 anchor 之后第一个 '[' 起的括号平衡数组文本, 如 'datas'→'[[...],[...]]'。"""
    i = text.find(anchor)
    if i < 0:
        raise ValueError(f"anchor not found: {anchor}")
    j = text.find("[", i)
    if j < 0:
        raise ValueError(f"no array after anchor: {anchor}")
    return text[j:_scan_balanced(text, j) + 1]


def parse_date(s: str | None) -> dt.date | None:
    """'YYYY-MM-DD'→date; 空串/None→None。异常向上抛(坏日期炸页不静默)。"""
    s = (s or "").strip()
    return dt.date.fromisoformat(s) if s else None


def _num(s):
    """数值串→Decimal; ''/'-'→None; 非法数值→None(源偶发空串)。"""
    if s is None:
        return None
    s = s.strip()
    if not s or s == "-":
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def parse_nav_body(content: bytes) -> dict:
    """净值列表响应 → {rows, record, pages, showday}。rows=原始行 list[list[str]]。

    结构校验(防源改版静默污染): 'var db=' 信封、showday、行宽≥11 缺一即 ValueError。"""
    text = decode_body(content)
    if "var db=" not in text:
        raise ValueError("nav body missing 'var db=' envelope")
    rows = json.loads(extract_array(text, "datas"))
    bad = [i for i, r in enumerate(rows) if len(r) < 11]
    if bad:
        raise ValueError(f"nav rows too narrow (<11 cols): first at {bad[:5]} of {len(rows)}")
    record = re.search(r'record:"(\d+)"', text)
    pages = re.search(r'pages:"(\d+)"', text)
    showday = re.search(r'showday:\["([^"]*)","([^"]*)"\]', text)
    if not (record and pages and showday):
        raise ValueError("nav body missing record/pages/showday scalars")
    return {"rows": rows, "record": int(record.group(1)), "pages": int(pages.group(1)),
            "showday": [showday.group(1), showday.group(2)]}


def parse_div_body(content: bytes) -> dict:
    """分红列表响应 → {rows, total_pages, per_page, cur_page}。

    无 jjfh_data(如该年无数据)→rows=[]; 连 pageinfo 都没有(非法参数实测响应
    'var r = [];')→ValueError(参数/改版信号, 不静默当空)。行宽≥7 校验同上。"""
    text = decode_body(content)
    m = re.search(r"pageinfo\s*=\s*\[(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\]", text)
    if not m:
        raise ValueError("div body missing pageinfo (invalid params or layout change)")
    info = {"total_pages": int(m.group(1)), "per_page": int(m.group(2)),
            "cur_page": int(m.group(3))}
    if "jjfh_data" not in text:
        return {"rows": [], **info}
    rows = json.loads(extract_array(text, "jjfh_data"))
    bad = [i for i, r in enumerate(rows) if len(r) < 7]
    if bad:
        raise ValueError(f"div rows too narrow (<7 cols): first at {bad[:5]} of {len(rows)}")
    return {"rows": rows, **info}


def map_nav_row(row: list, showday: list, pull_date: dt.date) -> dict:
    """data 行 → em_fund_nav 行 dict。日增长值/日增长率(data[7]/[8])用户指定不入库。"""
    return {
        "FUND_CODE": row[0],
        "FUND_NAME": row[1] or None,
        "UNIT_NAV": _num(row[3]),
        "ACC_NAV": _num(row[4]),
        "PRE_UNIT_NAV": _num(row[5]),
        "PRE_ACC_NAV": _num(row[6]),
        "SUBS_STATUS": row[9] or None,
        "REDEEM_STATUS": row[10] or None,
        "VAL_DATE": parse_date(showday[0]),   # 批次级净值日期(QDII 滞后见设计文档 §2.1)
        "PULL_DATE": pull_date,
    }


def map_div_row(row: list, year: int | None) -> dict:
    """jjfh_data 行 → em_fund_div 行 dict(元/份口径)。EX_DATE 是 UK 支柱, 空值抛错炸页。"""
    ex = parse_date(row[3])
    if ex is None:
        raise ValueError(f"blank EX_DATE (UK pillar): code={row[0]!r}")
    return {
        "FUND_CODE": row[0],
        "FUND_NAME": row[1] or None,
        "RECORD_DATE": parse_date(row[2]),
        "EX_DATE": ex,
        "PER_UNIT_DIV": _num(row[4]),
        "PAY_DATE": parse_date(row[5]),
        "SOURCE_YEAR": year,
    }


def parse_split_body(content: bytes) -> dict:
    """拆分列表响应(dt=9, jjcf_data) → {rows, total_pages, per_page, cur_page}。

    无 jjcf_data(如该年无数据)→rows=[]; 连 pageinfo 都没有(非法参数实测响应
    'var r = [];')→ValueError(参数/改版信号, 不静默当空)。行宽≥6 校验同 div。"""
    text = decode_body(content)
    m = re.search(r"pageinfo\s*=\s*\[(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\]", text)
    if not m:
        raise ValueError("split body missing pageinfo (invalid params or layout change)")
    info = {"total_pages": int(m.group(1)), "per_page": int(m.group(2)),
            "cur_page": int(m.group(3))}
    if "jjcf_data" not in text:
        return {"rows": [], **info}
    rows = json.loads(extract_array(text, "jjcf_data"))
    bad = [i for i, r in enumerate(rows) if len(r) < 6]
    if bad:
        raise ValueError(f"split rows too narrow (<6 cols): first at {bad[:5]} of {len(rows)}")
    return {"rows": rows, **info}


def map_split_row(row: list, year: int | None) -> dict:
    """jjcf_data 行 → em_fund_split 行 dict。SPLIT_DATE 是 UK 支柱, 空值抛错炸页。
    比例源端为数值(1份拆N份)或'暂未披露'(未来事件)→None; 第6字段语义未定原样留痕。"""
    d = parse_date(row[2])
    if d is None:
        raise ValueError(f"blank SPLIT_DATE (UK pillar): code={row[0]!r}")
    stype = (row[3] or "").strip()
    if not stype:
        raise ValueError(f"blank SPLIT_TYPE: code={row[0]!r}")
    raw = row[4]
    if isinstance(raw, str):
        ratio = _num(raw)  # '暂未披露'/''/非法→None
    else:
        ratio = None if raw is None else Decimal(str(raw))
    extra = str(row[5]).strip() if row[5] is not None and str(row[5]).strip() else None
    return {
        "FUND_CODE": row[0],
        "FUND_NAME": row[1] or None,
        "SPLIT_DATE": d,
        "SPLIT_TYPE": stype,
        "SPLIT_RATIO": ratio,
        "EXTRA_TEXT": extra,
        "SOURCE_YEAR": year,
    }
