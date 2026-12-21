# 分红金额提取优化实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修复 PDF 回退路径分红金额提取正则（98.4% 实测可提取）、修 pdf_backlog 命名冲突根因、修复 10 份受损 PDF、存量空金额行重跑。

**Architecture:** extractors.py 金额模式族从单一 `_DIV_PLAN` 升级为 L1A/L1B/L1C/L2 四级阶梯（单位短语锚定 + 邻近取值，全部护栏经全量回归验证 0 不一致）；pdf_backlog 落盘命名从 uid 改 udid 与文档 pipeline 对齐；数据修复走 NULL PDF_PATH → 定向重下 → 台账重置 → dividend-pipeline 重跑。

**Tech Stack:** Python 3.12 + venv（`backend/.venv`）、PyMuPDF(fitz)、SQLAlchemy/MySQL、pytest。

**规格:** `docs/superpowers/specs/2026-12-21-dividend-amount-extraction-design.md`

**实证基线（2026-12-21 预验证）:**
- 存量 NULL 重放（剔除受损 10）: 62 份可提取 61（98.4%），唯一 MISS=华泰柏瑞联接（值后断裂 N 丢失，已知局限）
- 回归: 305 份有金额 ANNOUNCE 行重放 0 不一致
- 受损清单 SQL 实证 10 份全为分红公告

**约束:**
- 全程用 `backend/.venv/Scripts/python.exe`；工作目录 `backend/`
- 升级任务（dividend XBRL 升级）运行中：Task 4 前必须确认其结束
- 数据操作（Task 3/4）用户已批准；执行时如遇 409（任务单飞行）说明 dividend 任务仍在跑，等待

---

### Task 1: extractors.py 金额提取阶梯（TDD）

**Files:**
- Modify: `backend/funddm/eid/extractors.py`（模式族 + `_compact` + `_dividend`）
- Test: `backend/tests/test_extractors.py`
- Create: `backend/tests/fixtures/dividend_plans/*.txt`（真实语料 fixture，Task 1 Step 5 生成）

- [ ] **Step 1: 写失败测试（内联紧凑文本，覆盖全部版式形态）**

追加到 `backend/tests/test_extractors.py` 末尾：

```python
# ---- 分红金额宽松阶梯(2026-12-21 实证 405 份空金额公告失败形态) ----

def test_plan_renbizhi_prefix():
    # 真实语料: "单位:"与"元/"之间有"人民币"(1487395 中欧红利智选) — 旧 _DIV_PLAN 卡死
    rows = extract_events("FC130050", "分红公告",
                          "本次下属分类基金分红方案（单位：人民币元/10份基金份额）0.1500.149")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.015  # 0.150/10

def test_plan_reit_suffix():
    # 真实语料: 份额后缀是"公募REITs份额"(1522643 华夏华电清洁能源REIT)
    rows = extract_events("FC130050", "收益分配公告",
                          "本次公募REITs分红方案（单位：元/10份公募REITs份额）1.0699")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.10699

def test_plan_fenpei_wording():
    # 真实语料: 措辞是"分配方案"非"分红方案"(1628780 方正富邦禾利)
    rows = extract_events("FC130050", "分红公告",
                          "本次下属基金分配方案（单位：元/10份基金份额）0.3680.337")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.0368

def test_plan_dash_placeholder_ascii():
    # 真实语料: 值单元格"--"占位后才是有值类别(1511007 新华安享惠金)
    rows = extract_events("FC130050", "分红公告",
                          "本次下属分级基金分红方案（单位：元/10份基金份额）--0.101")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.0101

def test_plan_dash_placeholder_ascii_single():
    # 真实语料: 单个"-"占位(1572407 交银双轮动)
    rows = extract_events("FC130050", "分红公告",
                          "本次下属分级基金分红方案（单位：元/10份基金份额）-0.0700")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.007

def test_plan_dash_placeholder_fullwidth():
    # 真实语料: 全角"－－"占位(1571846 富国国有企业债)
    rows = extract_events("FC130050", "分红公告",
                          "本次下属分级基金分红方案（单位：元/10份基金份额）－－0.016")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.0016

def test_plan_value_before_label():
    # 真实语料: 值跑到标签前(1541005 天弘鑫利, PyMuPDF 列序)
    rows = extract_events("FC130050", "分红公告",
                          "准日基金可供分配利润（单位：人民币元）423,840,599.18本次基金分红方案0.040（单位：元/10份基金份额）有关年度分红次数")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.004

def test_plan_net_value_in_window_guarded():
    # 护栏: 前向窗内净值(带"净值"上下文)必须跳过, 不得当方案值
    rows = extract_events("FC130050", "分红公告",
                          "基金份额净值（单位：元）1.0936本次下属基金分配方案（单位：元/10份基金份额）0.1070")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.0107  # 取 0.1070, 非 0.10936

def test_plan_no_anchor_valueless_sentinel():
    # 哨兵(1597992 华泰柏瑞联接形态): 单位短语断裂为"（单位：元"+值, /10份 丢失
    # → N 不可证 → 金额必须 None(宁可空不可错), 也不得抓净值/利润总额
    rows = extract_events("FC130050", "分红公告",
                          "利润（单位：元）33,077,023.57本次下属分级基金分红方案（单位：元0.05000.05000.0500华泰柏瑞中证红利低波动交易型开放式指数证券投资基金联接基金分红公告第4页共4页基金份额净值1.6541元")
    assert rows[0]["PER_UNIT_AMOUNT"] is None

def test_no_plan_low_placeholder_unchanged():
    # 哨兵: 无单位短语无散文金额 → LOW 占位, 金额 None(现行行为不变)
    rows = extract_events("FC130050", "分红公告", "基金份额净值1.0863元，运作正常。")
    assert rows[0]["PER_UNIT_AMOUNT"] is None and rows[0]["CONFIDENCE"] == "LOW"

def test_reit_total_amount_wei_relaxed():
    # 真实语料: "拟分配金额为人民币"(1626089 等受损前文本) — 旧模式要求"拟分配人民币"直连
    text = "本次拟分配金额为人民币53,495,000.00元，占可供分配金额的99.9958%。本基金为公募REITs。"
    rows = extract_events("FC130050", "收益分配公告", text)
    assert rows[0]["PER_UNIT_AMOUNT"] is None  # 仅总额无每份, 不冒充
    assert "REIT总额分配" in rows[0]["PARSE_NOTE"]

def test_l1c_split_unit_n10():
    # 真实语料: N 与值交错断裂 "元/10" + "0.100" + "0.100" + "份"(1632439 海富通悦享)
    rows = extract_events("FC130050", "分红公告",
                          "本次下属分级基金分红方案（单位：元/100.1000.100份基金份额）注：")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.01
```

- [ ] **Step 2: 跑测试确认失败**

```bash
cd /d/git/fund-data-manager/backend && .venv/Scripts/python.exe -m pytest tests/test_extractors.py -k "plan or reit_total_amount_wei or no_anchor_valueless" -v
```
预期: 新增 12 个用例中除 `test_no_plan_low_placeholder_unchanged` 外全 FAIL（现行正则提不出/错位版式抓不到）。

- [ ] **Step 3: 实现（替换 extractors.py 金额模式族）**

`backend/funddm/eid/extractors.py` 三处修改：

(a) 模式族区（原 30-40 行区域）整段替换：

```python
_NUM = r"(\d+(?:\.\d+)?)"
_DATE = r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?"
_FEE_PAT = re.compile(r"(管理费|托管费|销售服务费|申购费|赎回费)[^。；]{0,30}?由\s*(?<![\d.])" + _NUM + r"\s*%[^。；]{0,10}?调整为\s*(?<![\d.])" + _NUM + r"\s*%")
# 分红金额模式族(compact 上匹配; per-N 优先于 per-1, 再方案行阶梯, 均不命中才看 REIT 总额):
# - 每10份基金份额所分配金额/派发现金红利X.XX元 → 每份 = X/n
_DIV_PER_N = re.compile(r"每(\d+(?:\.\d+)?)份(?:基金份额)?(?:所分配金额|派发现金红利|分红|派现)(?:为)?" + _NUM + r"元")
# - 每份基金份额派发现金红利/分红/所分配金额X元 → 每份 = X
_DIV_PER_1 = re.compile(r"每份基金份额(?:派发现金红利|分红|所分配金额)(?:为)?" + _NUM + r"元")
# 方案行四级阶梯(2026-12-21 实证 405 份空金额公告失败形态; 旧单一 _DIV_PLAN 为 L1A 子集):
# L1A 值在")"后: 兼容"人民币"前缀/任意份额后缀(公募REITs份额等)/--占位(含全角), N=元/N份
_DIV_PLAN_A = re.compile(r"[单]?位[：:]?(?:人民币)?元/(\d+)份[^0-9.（）]{0,16}?[）)] ?[-—－]*" + _NUM)
# L1B 值在"）"前(列序错位/标签内嵌): 锚同 L1A 但值紧随份数字段
_DIV_PLAN_B = re.compile(r"[单]?位[：:]?(?:人民币)?元/(\d+)份[^0-9.（）]{0,16}?" + _NUM)
# L1C N=10 断裂: 值插在"10"与"份"之间("元/10"+"0.100"+"份") — 仅当 L1A/L1B 锚失败时可达
# (intact "元/100份" 由 L1B 正确按 N=100 处理; N=100 断裂型语料未见, 存在 10 倍误算理论风险)
_DIV_PLAN_C = re.compile(r"元/10(\d\.\d{2,6})")
# L2 前向邻近: 单位短语前 60 字窗取独立小数(页脚剥离后), 需窗内"方案|分红|分配"语境
_DIV_PLAN_ANCHOR = re.compile(r"[单]?位[：:]?(?:人民币)?元/(\d+)份")
_DEC_ISOLATED = re.compile(r"(?<![\d,.，])\d{1,4}\.\d{2,6}(?!\.)")   # 独立小数; 逗号分组利润总额尾段被 lookbehind 排除
_DEC_BAD_CTX = re.compile(r"(?:净值|市价|市值|总额|资产)[^0-9.]{0,12}$")  # 前 12 字含净值类标签 → 非方案值
_PAGE_FOOT = re.compile(r"第\d+页共\d+页")                            # 页脚剥除(L2 窗口用)
# 公募REIT总额: 兼容"拟分配金额为人民币/拟分配金额/拟分配人民币"(总额≥百万, {7,}位防小额误配)
_DIV_REIT = re.compile(r"拟分配(?:金额)?(?:为)?(?:人民币)?([\d,，]{7,}(?:\.[\d,，]+)?)元")
# - 无"红利发放日"标签时的划款句兜底: 现金红利款将于X日自托管账户划出
_RE_PAY_FALLBACK = re.compile(r"红利款(?:将于|于)" + _DATE)
_SPLIT = re.compile(r"按\s*(?<![\d.])" + _NUM + r"\s*[：:]\s*1\s*的比例(?:进行)?份额拆分")
```

(b) `_compact` 增加页脚剥离：

```python
def _compact(text):
    """去全部空白(含全角空格/换行)并剥除页脚"第N页共M页": 真实 PDF 表格单元格
    换行与日期内空格由此消除; 页脚数字会挤占 L2 邻近窗口, 先行剥除。"""
    return _PAGE_FOOT.sub("", re.sub(r"\s+", "", text or ""))
```

(c) `_dividend` 金额段替换（原 `amount = None` 至 `note = ...` 块）：

```python
    dtype = "货币收益支付" if code == "FC130060" else "CASH"
    t = _compact(text)
    amount = None
    per10_note = None  # 方案行阶梯命中时记原始每10份值(PARSE_NOTE 审计用)
    m = _DIV_PER_N.search(t)  # per-N 优先, 其次 per-1, 再次方案行四级阶梯
    if m:
        amount = round(float(m.group(2)) / float(m.group(1)), 10)
    else:
        m1 = _DIV_PER_1.search(t)
        if m1:
            amount = float(m1.group(1))
        else:
            for pat, div in ((_DIV_PLAN_A, True), (_DIV_PLAN_B, True), (_DIV_PLAN_C, True)):
                mp = pat.search(t)
                if mp:
                    n = 10.0 if pat is _DIV_PLAN_C else float(mp.group(1))
                    raw = mp.group(2) if pat is not _DIV_PLAN_C else mp.group(1)
                    v = float(raw)
                    if 0 < v < 100:  # 元/10份值域护栏
                        amount = round(v / n, 10)
                        per10_note = raw
                    break
            if amount is None:  # L2 前向邻近: 窗口需分红语境, 净值/总额上下文跳过
                ma = _DIV_PLAN_ANCHOR.search(t)
                if ma:
                    w = t[max(0, ma.start() - 60):ma.start()]
                    if re.search("方案|分红|分配", w):
                        for dm in _DEC_ISOLATED.finditer(w):
                            if _DEC_BAD_CTX.search(w[:dm.start()]):
                                continue
                            v = float(dm.group(0))
                            if 0 < v < 100:
                                amount = round(v / float(ma.group(1)), 10)
                                per10_note = dm.group(0)
                            break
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
    if per10_note:
        row["PARSE_NOTE"] = f"{row.get('PARSE_NOTE')};per10={per10_note}".lstrip(";")
    return [row]
```

同步更新模块 docstring 的 CONFIDENCE 阶梯说明（在 MEDIUM 行后补一句"分红方案行四级阶梯 L1A/L1B/L1C/L2 兜住 人民币前缀/REIT后缀/分配方案措辞/--占位/值前错位/断裂标签 版式"）。

- [ ] **Step 4: 跑全部 extractors 测试确认通过（含旧用例零回归）**

```bash
.venv/Scripts/python.exe -m pytest tests/test_extractors.py -v
```
预期: 全 PASS。

- [ ] **Step 5: 生成真实语料 fixture + fixture 测试**

生成命令（从 data/raw PDF 提取紧凑文本, 工作目录 backend/）:

```bash
.venv/Scripts/python.exe -c "
import fitz, re, sqlalchemy as sa, os, pathlib
e = sa.create_engine('mysql+pymysql://root:123456@127.0.0.1:3306/funddm?charset=utf8mb4')
out = pathlib.Path('tests/fixtures/dividend_plans'); out.mkdir(parents=True, exist_ok=True)
with e.connect() as c:
    for udid in (1487395, 1522643, 1681230, 1628780, 1511007, 1572407, 1571846, 1541005, 1555636, 1544174, 1632439, 1597992):
        pdf = list(c.execute(sa.text('SELECT PDF_PATH FROM eid_bulletin WHERE UPLOAD_INFO_DETAIL_ID=:u'), {'u': udid}))[0][0]
        doc = fitz.open(os.path.join('data/raw', pdf))
        t = re.sub(r'第\d+页共\d+页', '', re.sub(r'\s+', '', ''.join(p.get_text() for p in doc)))
        (out / f'{udid}.txt').write_text(t, encoding='utf-8')
        print(udid, len(t))
"
```

追加 fixture 测试到 test_extractors.py：

```python
PLAN_FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "dividend_plans"

def test_plan_fixtures_real_corpus():
    # 真实语料 fixture: (udid, 期望每份金额); 1597992 为"宁可空不可错"哨兵
    expected = {1487395: 0.015, 1522643: 0.10699, 1681230: 0.0385, 1628780: 0.0368,
                1511007: 0.0101, 1572407: 0.007, 1571846: 0.0016, 1541005: 0.004,
                1555636: 0.07889, 1544174: 0.002, 1632439: 0.01, 1597992: None}
    for udid, want in expected.items():
        text = (PLAN_FIXTURES / f"{udid}.txt").read_text(encoding="utf-8")
        rows = extract_events("FC130050", "分红公告", text)
        got = rows[0]["PER_UNIT_AMOUNT"]
        assert got == want, f"udid={udid}: want {want}, got {got}"
```

```bash
.venv/Scripts/python.exe -m pytest tests/test_extractors.py::test_plan_fixtures_real_corpus -v
```
预期: PASS（若有 FAIL, 单份核对原文后修阶梯或修期望值, 不得放宽护栏）。

- [ ] **Step 6: 全量重放验证（≥95%）**

```bash
.venv/Scripts/python.exe -c "
import sqlalchemy as sa, fitz, re, os
from funddm.eid.extractors import extract_events
e = sa.create_engine('mysql+pymysql://root:123456@127.0.0.1:3306/funddm?charset=utf8mb4')
with e.connect() as c:
    q = sa.text('''SELECT d.ANNOUNCE_DETAIL_ID, d.PER_UNIT_AMOUNT, b.REPORT_NAME, b.PDF_PATH
        FROM eid_event_dividend d JOIN eid_bulletin b ON b.UPLOAD_INFO_DETAIL_ID=d.ANNOUNCE_DETAIL_ID
        WHERE d.SOURCE_TYPE='ANNOUNCE' AND d.EX_DATE > '2026-01-01' ''')
    rows = list(c.execute(q))
null_rows = [r for r in rows if r[1] is None]
rec = 0
for udid, old, name, path in null_rows:
    doc = fitz.open(os.path.join('data/raw', path))
    t = ''.join(p.get_text() for p in doc)
    ev = extract_events('FC130050', name or '', t)
    if ev and ev[0]['PER_UNIT_AMOUNT'] is not None: rec += 1
print(f'NULL重放: {len(null_rows)} 份, 可提取 {rec} ({rec*100/max(1,len(null_rows)):.1f}%)')
"
```
预期: ≥95%（受损 10 份重下前会拖低 1-2 个百分点, 记录数字即可, Task 3 修复后自然补齐）。

- [ ] **Step 7: Commit**

```bash
cd /d/git/fund-data-manager && git add backend/funddm/eid/extractors.py backend/tests/test_extractors.py backend/tests/fixtures/dividend_plans/ && git commit -m "feat(extractors): 分红金额四级方案行阶梯——人民币前缀/REIT后缀/分配方案/--占位/值前错位/断裂标签全形态覆盖

实证: 存量空金额公告重放98.4%可提取, 305份有金额行回归零不一致

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 2: pdf_backlog 命名修复（TDD）

**Files:**
- Modify: `backend/funddm/collectors/document_pdf.py:166`（stem 参数）与模块 docstring
- Test: `backend/tests/test_document_pdf.py`（先查现有测试文件名: `Glob backend/tests/test_*pdf*`; 若无则新建）

- [ ] **Step 1: 查现有 pdf_backlog 测试**

```bash
cd /d/git/fund-data-manager/backend && ls tests/ | grep -i pdf
```
无测试文件则本步同时创建 `tests/test_document_pdf.py`（参考 tests/test_events.py 的 fake client/store 模式）。

- [ ] **Step 2: 写失败测试**

```python
def test_pdf_backlog_names_by_udid(monkeypatch, tmp_path):
    """pdf_backlog 落盘必须按 udid(公告唯一)命名 — uid 与文档 pipeline 的 udid
    命名空间重叠会互相覆盖(2026-12-21 实证: document_pdf/1596107.pdf 被渤海汇金
    经理公告内容覆盖, 受损 10 份分红公告)。"""
    # fake client 返回合法 PDF 最小件; store 走 RawStore(tmp_path)
    ...  # 按 test_events.py 既有 fake 模式构造 engine/client/store/settings
    stats = pdf_backlog(engine, client, str(tmp_path), settings, limit=10)
    # 断言: 归档文件名为 {UPLOAD_INFO_DETAIL_ID}.pdf 而非 {UPLOAD_INFO_ID}.pdf
```

fake 构造参考 `tests/test_events.py` 顶部既有 helper（FakeClient 返回 `%PDF-1.4` + 填充字节至 >10KB, FakeEngine 用内存 SQLite 或既有 test fake）。核心断言一行：

```python
    assert (tmp_path / "document_pdf" / f"{UDID}.pdf").is_file()
    assert not (tmp_path / "document_pdf" / f"{UID}.pdf").is_file()
```

- [ ] **Step 3: 跑失败**

```bash
.venv/Scripts/python.exe -m pytest tests/test_document_pdf.py -v
```
预期: FAIL（现行 stem=r["uid"] 落盘 {UID}.pdf）。

- [ ] **Step 4: 修复**

`document_pdf.py:166`: `stem=r["uid"]` → `stem=r["udid"]`。
docstring 第 76 行区域补一句: "pdf_backlog 亦按 udid 命名(2026-12-21: uid 命名与文档 pipeline
的 udid 命名空间重叠互覆, 实证受损 10 份分红公告)"。

- [ ] **Step 5: 全绿 + Commit**

```bash
.venv/Scripts/python.exe -m pytest tests/test_document_pdf.py tests/test_extractors.py -v
cd /d/git/fund-data-manager && git add backend/funddm/collectors/document_pdf.py backend/tests/test_document_pdf.py && git commit -m "fix(pdf): pdf_backlog 落盘改 udid 命名——uid/udid 命名空间重叠互覆致 10 份分红公告 PDF 被覆盖

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 3: 修复 10 份受损 PDF（数据操作, 用户已批准）

**Files:** 无代码变更；数据库 eid_bulletin 10 行 PDF_PATH 置 NULL + 重下。

- [ ] **Step 1: 产出受损清单留档**

```bash
.venv/Scripts/python.exe -c "
import sqlalchemy as sa
e = sa.create_engine('mysql+pymysql://root:123456@127.0.0.1:3306/funddm?charset=utf8mb4')
with e.connect() as c:
    q = sa.text('''SELECT a.UPLOAD_INFO_DETAIL_ID, a.FUND_CODE, a.FUND_SHORT_NAME, a.PDF_PATH,
        b.UPLOAD_INFO_DETAIL_ID cover_id, b.REPORT_NAME cover_name
        FROM eid_bulletin a JOIN eid_bulletin b ON b.UPLOAD_INFO_DETAIL_ID = a.UPLOAD_INFO_ID
        WHERE a.PDF_PATH = CONCAT('document_pdf/', a.UPLOAD_INFO_ID, '.pdf')
          AND b.PDF_PATH = CONCAT('document_pdf/', b.UPLOAD_INFO_DETAIL_ID, '.pdf')''')
    for r in c.execute(q): print(r)
"
```
预期: 10 行, 全 FC130050。记录输出。

- [ ] **Step 2: NULL 受损行 PDF_PATH（逐行带 WHERE 的普通 UPDATE）**

```bash
.venv/Scripts/python.exe -c "
import sqlalchemy as sa
e = sa.create_engine('mysql+pymysql://root:123456@127.0.0.1:3306/funddm?charset=utf8mb4')
DAMAGED = [<Step1 输出的 id 列表>]
with e.begin() as c:
    n = c.execute(sa.text('UPDATE eid_bulletin SET PDF_PATH=NULL WHERE UPLOAD_INFO_DETAIL_ID=:u AND PDF_PATH=:p'),
                  [{'u': u, 'p': p} for u, p in DAMAGED])
    print('置空行数:', n.rowcount)
"
```
预期: rowcount=10。碰撞文件本身保留（内容属覆盖方公告, 其 PDF_PATH 指向它, 不得删）。

- [ ] **Step 3: 定向重下**

```bash
.venv/Scripts/python.exe -m funddm.cli pdf-backlog --limit 200 --report-code FC130050 FC130060
```
若 CLI pdf-backlog 无 --report-code 参数（cli.py:62 仅 --limit）, 则直接调用:

```bash
.venv/Scripts/python.exe -c "
from funddm.config import load_settings
from funddm.eid.client import EidClient
from funddm.raw_store import RawStore
from funddm.db.db import get_engine
from funddm.collectors.document_pdf import pdf_backlog
s = load_settings(); engine = get_engine(s)
stats = pdf_backlog(engine, EidClient(s), s.data_root, s, limit=50, report_codes=['FC130050','FC130060'])
print(stats)
"
```
（实现时先确认 `funddm.config`/`funddm.db.db` 的实际模块名与构造方式, 参考 cli.py main 中 pdf-backlog 分支 line 222-223 的装配代码照抄。）
预期: done≥10。

- [ ] **Step 4: 验证修复**

```bash
.venv/Scripts/python.exe -c "
import sqlalchemy as sa, fitz, re, os
e = sa.create_engine('mysql+pymysql://root:123456@127.0.0.1:3306/funddm?charset=utf8mb4')
with e.connect() as c:
    for udid in (<DAMAGED ids>):
        r = list(c.execute(sa.text('SELECT PDF_PATH, FUND_CODE FROM eid_bulletin WHERE UPLOAD_INFO_DETAIL_ID=:u'), {'u': udid}))[0]
        doc = fitz.open(os.path.join('data/raw', r[0]))
        t = re.sub(r'\s+', '', ''.join(p.get_text() for p in doc))
        print(udid, 'OK' if r[1] in t else 'STILL-WRONG', r[0])
"
```
预期: 全 OK（新路径形如 document_pdf/{udid}.pdf）。

---

### Task 4: 存量空金额行台账重置 + 分红重跑（须等升级任务结束）

**Files:** 无代码变更；台账与事件表数据操作（用户已批准）。

- [ ] **Step 1: 确认 dividend 升级任务已结束**

```bash
tasklist //FI "IMAGENAME eq python.exe" | tail -3
.venv/Scripts/python.exe -c "
import sqlalchemy as sa
e = sa.create_engine('mysql+pymysql://root:123456@127.0.0.1:3306/funddm?charset=utf8mb4')
with e.connect() as c:
    q = sa.text(\"SELECT MAX(TIME_UPDATE) FROM eid_process_log WHERE PROCESS_TYPE='dividend_parse'\")
    print('dividend台账最新活动:', list(c.execute(q))[0][0])
"
```
判定: 无 python 进程在跑 dividend（或台账 30 分钟无新写入）→ 继续; 否则告知用户等待。

- [ ] **Step 2: 重置空金额行台账**

```bash
.venv/Scripts/python.exe -c "
import sqlalchemy as sa
e = sa.create_engine('mysql+pymysql://root:123456@127.0.0.1:3306/funddm?charset=utf8mb4')
with e.begin() as c:
    q = sa.text('''DELETE l FROM eid_process_log l
        JOIN eid_event_dividend d ON CAST(d.ANNOUNCE_DETAIL_ID AS CHAR) = l.TARGET_ID
        WHERE l.PROCESS_TYPE='dividend_parse' AND l.STATUS='DONE'
          AND d.SOURCE_TYPE='ANNOUNCE' AND d.EX_DATE > '2026-01-01'
          AND d.PER_UNIT_AMOUNT IS NULL''')
    n = c.execute(q); print('重置台账行数:', n.rowcount)
"
```
预期: ~60 行（数值随升级任务消化进度浮动）。

- [ ] **Step 3: 重跑分红 pipeline（全年窗口）**

```bash
.venv/Scripts/python.exe -m funddm.cli dividend-pipeline --start 2026-01-01 --report-code FC130050 FC130060
```
预期: stats DONE, events>0。

- [ ] **Step 4: 复盘统计**

```bash
.venv/Scripts/python.exe -c "
import sqlalchemy as sa
e = sa.create_engine('mysql+pymysql://root:123456@127.0.0.1:3306/funddm?charset=utf8mb4')
with e.connect() as c:
    q = sa.text('''SELECT SOURCE_TYPE, CONFIDENCE, COUNT(*) n, SUM(PER_UNIT_AMOUNT IS NULL) null_amt
        FROM eid_event_dividend WHERE EX_DATE > '2026-01-01' GROUP BY SOURCE_TYPE, CONFIDENCE''')
    for r in c.execute(q): print(r)
"
```
预期: ANNOUNCE MEDIUM 的 null_amt 大幅下降（残余=华泰柏瑞联接型 N 丢失 1-4 份 + 个别真无金额公告）。

---

### Task 5: 收尾汇报

- [ ] 汇总: 修复前后 NULL 行数对比 / 重放可提取率 / 受损 PDF 修复验证 / 剩余已知局限（华泰柏瑞联接型断裂、N=100 断裂理论风险）
- [ ] 更新 memory（em_fund_source 或新建 dividend 提取规则的经验条目）
