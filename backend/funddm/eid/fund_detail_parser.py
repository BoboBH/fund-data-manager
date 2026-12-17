"""fund_detail.do 服务端渲染页 → 字段抽取(best-effort 正则, 容忍标签系不齐)。

标签词表跨两个页族: 理想系(基金全称/基金类型/基金成立日期)与真实系
(基金名称/基金类别/基金合同生效日期 — 见 tests/fixtures/fund_detail.html
157KB 实抓页), 两者按优先序合并为别名链, 命中即取, 未命中留 None。
全称或成立日任一命中才置 FULL(余字段可后轮补齐)。
托管人先试全称标签"基金托管人", "托管人"兜底可能误抓"托管费率"附近文本
— acceptable (fallback only)。真页"基金名称"标签在页头备注区会先出现一次
(值为空), 正则因值组至少 1 字符而自然跳过、命中概况区第二处(带真值)。
硬化: 日期值先锚定 ISO 形状再取('2004年06月22日'[:10] 是坏 DATE 会炸库);
费率只认 \d+(.\d+)? — ([\d.]+) 会放行 '1.2.3' 炸 float; 空值单元格归 None。
"""
from __future__ import annotations
import re


def _grab(html: str, label: str, maxlen: int = 200) -> str | None:
    m = re.search(label + r"[^<]*</[^>]+>\s*<[^>]+>\s*([^<]{1," + str(maxlen) + r"})", html)
    if not m:
        return None
    v = m.group(1).strip()
    return v or None


def parse_fund_detail(html: str) -> dict:
    full = _grab(html, "基金全称") or _grab(html, "基金名称")
    found = _grab(html, "基金成立日期") or _grab(html, "成立日期") \
        or _grab(html, "基金合同生效日期")
    if found:  # 盲截前先锚定 ISO 形状, 非法串('2004年06月22日')归 None
        m = re.search(r"\d{4}-\d{2}-\d{2}", found)
        found = m.group(0) if m else None
    custodian = _grab(html, "基金托管人") or _grab(html, "托管人")
    organ = _grab(html, "基金管理人")
    manager = _grab(html, "现任基金经理") or _grab(html, "基金经理")
    type_name = _grab(html, "基金类型") or _grab(html, "基金类别")

    def rate(label):
        m = re.search(label + r"[^<]*</[^>]+>\s*<[^>]+>\s*(\d+(?:\.\d+)?)\s*%", html)
        return float(m.group(1)) if m else None

    status = "FULL" if (full or found) else "SKELETON"
    return {"FULL_NAME": full, "FOUND_DATE": found, "CUSTODIAN_NAME": custodian,
            "ORGAN_NAME": organ, "MANAGER_NAME": manager, "FUND_TYPE_NAME": type_name,
            "MGMT_FEE_RATE": rate("管理费率"), "CUSTODY_FEE_RATE": rate("托管费率"),
            "INFO_STATUS": status}
