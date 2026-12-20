"""FC100050 语料盘点(dump): 全量扫描本地归档 document_pdf/*.pdf 的文字层,
按内容识别基金经理变更类公告(FC100050), 逐份导出经理相关语段供解析规则调优。

用法: .venv/Scripts/python.exe scripts/dump_manager_corpus.py [--pages N]
输出: data/tmp/manager_corpus/manifest.json (全量分类清单)
      data/tmp/manager_corpus/<udid>.txt    (经理变更公告的全文)
      data/tmp/manager_corpus/segments.txt  (逐份经理相关语段, 调优用)

注: 只读本地归档, 不发任何真站请求。
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import os
import re

import fitz

ARCHIVE = os.path.join("data", "raw", "document_pdf")
OUT = os.path.join("data", "tmp", "manager_corpus")

# 标题门禁(FC100050 家族): 标题含 基金经理 且含变更类词
TITLE_SIG = re.compile(r"基金经理.*(变更|解聘|增聘|离任|聘任|免任|恢复|辞去)|"
                       r"(变更|解聘|增聘|离任|聘任|免任).{0,6}基金经理")
# 经理相关语段关键词(导出前后文窗口)
SEG_KEYS = re.compile(r"聘任|解聘|离任|增聘|不再担任|免任|恢复|辞去|新任|原任|"
                      r"基金经理|生效|自\d{4}|投资决策|撤销")

def page_text(path: str, max_pages: int | None = None) -> str:
    try:
        with fitz.open(path) as doc:
            pages = doc if max_pages is None else doc[:max_pages]
            return "\n".join(pg.get_text() for pg in pages)
    except Exception as e:  # noqa: BLE001 — 损坏件跳过留痕
        return f"\x00ERROR: {e}"

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", type=int, default=None,
                    help="每份只取前 N 页(缺省全文)")
    args = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)

    pdfs = sorted(g for g in os.listdir(ARCHIVE) if g.endswith(".pdf"))
    manifest, variants = [], collections.Counter()
    seg_out = open(os.path.join(OUT, "segments.txt"), "w", encoding="utf-8")
    n_err = 0
    for i, name in enumerate(pdfs, 1):
        udid = name[:-4]
        text = page_text(os.path.join(ARCHIVE, name), args.pages)
        if text.startswith("\x00ERROR"):
            n_err += 1
            continue
        # 标题取文字层前 120 字符(PDF 首行通常是标题)
        head = re.sub(r"\s+", "", text[:120])
        is_mgr = bool(TITLE_SIG.search(head))
        if is_mgr:
            full = page_text(os.path.join(ARCHIVE, name))  # 命中后取全文
            with open(os.path.join(OUT, f"{udid}.txt"), "w", encoding="utf-8") as f:
                f.write(full)
            segs = [ln.strip() for ln in full.splitlines()
                    if ln.strip() and SEG_KEYS.search(ln)]
            seg_out.write(f"===== {udid} | {head[:60]}\n")
            for s in segs:
                seg_out.write(s + "\n")
            seg_out.write("\n")
            variants[head[:24]] += 1
        manifest.append({"udid": udid, "is_manager_change": is_mgr,
                         "head": head[:60]})
        if i % 400 == 0:
            print(f"...{i}/{len(pdfs)}", flush=True)
    seg_out.close()

    n_mgr = sum(1 for m in manifest if m["is_manager_change"])
    summary = {
        "scanned": len(pdfs), "errors": n_err, "manager_change": n_mgr,
        "generated": dt.datetime.now().isoformat(),
        "head_variants": variants.most_common(),
    }
    with open(os.path.join(OUT, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "items": manifest}, f, ensure_ascii=False, indent=1)
    print(json.dumps(summary, ensure_ascii=False, indent=1)[:3000])

if __name__ == "__main__":
    main()
