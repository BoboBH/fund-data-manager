"""subs pipeline + FC190 状态规则测试: fake client 全链路, dev MySQL, 无 HTTP。

链路: 扫描 eid_bulletin 近 N 天(或显式 start_date)FC190090/FC190100/FC190110
申赎状态公告(eid_process_log LEFT JOIN 只排除 DONE 台账, FAILED 下轮重试) →
PDF 确保已下载(PDF_PATH 在盘直接复用零下载 / 缺失则下载归档回填) →
subs_rules.derive_action(标题+正文状态规则, 与 shareclass-enrich 共用) →
按 UK(ANNOUNCE_DETAIL_ID, FUND_CODE) ODKU 幂等落地 eid_fund_subs_ann 事件时序
→ 台账 DONE。语义不明公告(调整大额/纯赎回开放)derive_action 返回 None: 不产
事件行不冒标, 台账 DONE(noevent) 留痕防重扫。份额表当前状态快照不在 pipeline
写入(归 ETL 统一处理层/shareclass-enrich 维护)。

真实语料哨兵(归档实测, fixtures 按公告 UDID 命名):
- subs_real_1479742.pdf = 易方达信用债(UDID 1479742, FC190100): 标题"暂停机构
  客户大额申购"无连续"暂停大额"→仅正文命中 → MEDIUM/STOP_LARGE; 正文
  "决定自2026年2月6日起暂停"→EFFECT_DATE 2026-02-06; 限额为表格"限制申购金额
  (单位:元)1,500,000.00"与散文"...的金额不超过150万元"两形态, 均不合
  "申购(金额)?不得超过/不超过...N万元"毗邻模式 → MAX_PURCHASE NULL(诚实 NULL
  优于错报);
- subs_real_1480714.pdf = 同基金恢复(UDID 1480714, FC190110): 标题+正文双命中
  → HIGH/RESUME, 正文"决定自2026年2月11日起...取消...限制"→2026-02-11。
解析输出按归档件原文 pin 死。

真实库行标题锚(按精确 UPLOAD_INFO_DETAIL_ID 查 eid_bulletin): FC190100
1705742(暂停申购→STOP)/FC190110 1705670(恢复大额→RESUME)/FC190090 1705180
(开放日常申购→OPEN)/FC190100 1705582(调整大额→None 不产行), text=None 走标题
口径(LOW)。若语料行被 EID 更正导致断言失败, 按新语料重新观察后再 pin。

隔离纪律: pipeline 以 fund_codes=哨兵码 定向扫描(FC190 全市场 2026 约 1.1 万行
且尚无 subs_parse 台账 —— 若全市场扫描, 重跑轮会把真站行送进处理集触发真站
下载); 哨兵公告 UPLOAD_DATE 一律置未来(今日+365d)恒排最前, 且 pipeline 调用
一律用显式窗口 SD_WIN~ED_WIN(今日+364~+370)恰覆盖哨兵邻域 —— 扫描上下界双
收口, 真站行(<=今日)不进窗; limit 恰取哨兵行数 → announcements 精确断言 ==3。
哨兵与清理纪律: FUND_CODE='ZZSB01'~
'ZZSB03', ANNOUNCE_DETAIL_ID 999301~999304 / UPLOAD_INFO_ID 999401~999404,
前后条件 DELETE(公告/落地表/台账/批次) + 收尾 0 残留断言; RAW 落盘 tmp_path,
FakeClient 不发真站请求(任何调用即失败)。
"""
import datetime as dt
import pathlib

import fitz
import pytest
import sqlalchemy as sa

from funddm.db.dao import insert_rows
from funddm.db.engine import get_engine
from funddm.db.models import (t_bulletin, t_crawl_batch, t_process_log,
                              t_subs_ann)
from funddm.eid.subs_rules import (_capture_effect_date, _extract_max_purchase,
                                   derive_action)
from funddm.pipelines.subs import SubsPipeline, subs_pipeline
from funddm.raw_store import RawStore

FIX = pathlib.Path(__file__).parent / "fixtures"
CODES = ["ZZSB01", "ZZSB02", "ZZSB03"]
UDIDS = [999301, 999302, 999303, 999304]
UIDS = [999401, 999402, 999403, 999404]
TARGETS = [str(u) for u in UDIDS]
PTYPE = "subs_parse"
BATCH_DOM = "subs_pipeline"
BASE = "https://eid.csrc.gov.cn"
UDATE = dt.date.today() + dt.timedelta(days=365)  # 未来日期: 哨兵恒排扫描最前
# 显式窗口(今日+364~+370)恰覆盖哨兵邻域: 扫描上下界双收口, 真站行(<=今日)不进窗
SD_WIN = (UDATE - dt.timedelta(days=1)).isoformat()
ED_WIN = (UDATE + dt.timedelta(days=5)).isoformat()
START = "2000-01-01"

# 真实库行锚(标题于 2026-12-19 观察 pin 死)
REAL_100_STOP = (1705742, "关于华银鼎盛中短债债券型证券投资基金暂停申购（含转换转入、定期定额投资）业务的公告")
REAL_110_RESUME = (1705670, "南方泽元债券型证券投资基金恢复大额申购、定投和转换转入业务的公告")
REAL_090_OPEN = (1705180, "国联安上证科创板芯片设计主题交易型开放式指数证券投资基金发起式联接基金开放日常申购赎回、转换、定期定额投资业务公告")
REAL_100_ADJUST = (1705582, "中信建投中证同业存单AAA指数7天持有期证券投资基金调整大额申购（含大额定期定额投资）、大额转换转入业务的公告")


class S:
    base_url = BASE


def _make_pdf(text: str) -> bytes:
    """fitz 现制 PDF(逐行插入, china-s 中文字体, 小号字防溢出页宽)。"""
    doc = fitz.open()
    page = doc.new_page()
    for i, line in enumerate(text.splitlines()):
        page.insert_text((40, 72 + 12 * i), line, fontname="china-s", fontsize=7)
    data = doc.tobytes()
    doc.close()
    return data


def _fixture_text(name: str) -> str:
    with fitz.open(str(FIX / name)) as doc:
        return "\n".join(pg.get_text() for pg in doc)


class FakeClient:
    """EidClient.get 契约模拟; 测试全流程零下载, 任何调用即失败(哨兵纪律)。"""

    def get(self, path, params=None):
        raise AssertionError(f"unexpected real-site download: {params}")


def _brow(udid, uid, code, rc, rname, udate=UDATE, pdf_path=None):
    return {"UPLOAD_INFO_DETAIL_ID": udid, "UPLOAD_INFO_ID": uid,
            "XBRL_INSTANCE_ID": None, "FUND_ID": "ZZFIDSB", "FUND_CODE": code,
            "FUND_SHORT_NAME": "ZZSB测试基金", "ORGAN_NAME": "ZZSB测试机构",
            "REPORT_CODE": rc, "REPORT_NAME": rname,
            "REPORT_DESC": None, "REPORT_YEAR": None, "UPLOAD_DATE": udate,
            "REPORT_SEND_DATE": udate, "TABLE_NAME": "PDF",
            "CORRECTIONS_NUM": 0, "PDF_PATH": pdf_path, "XBRL_PATH": None,
            "FETCH_ID": 1}


# 批次哨兵条件: 测试批次 scope.start=未来哨兵窗(SD_WIN), 真站批次 start≤今日
# —— 12-22 起容器日链在此共享库写真 subs_parse 台账/subs_pipeline 批次行,
#    清理/残留必须按哨兵条件收口, 否则删真行/误报残留(dev 隔离纪律)
BATCH_PAT = f'%"{SD_WIN}"%'


def _wipe(engine):
    """哨兵条件清理(前后各一次); 批次按专域+哨兵窗(不碰真站批次行)。"""
    with engine.begin() as c:
        c.execute(t_bulletin.delete().where(sa.or_(
            t_bulletin.c.FUND_CODE.in_(CODES),
            t_bulletin.c.UPLOAD_INFO_DETAIL_ID.in_(UDIDS))))
        c.execute(t_subs_ann.delete().where(
            t_subs_ann.c.ANNOUNCE_DETAIL_ID.in_(UDIDS)))
        c.execute(t_process_log.delete().where(
            t_process_log.c.PROCESS_TYPE == PTYPE,
            t_process_log.c.TARGET_ID.in_(TARGETS)))
        c.execute(t_crawl_batch.delete().where(
            sa.and_(t_crawl_batch.c.DOMAIN == BATCH_DOM,
                    t_crawl_batch.c.SCOPE_JSON.like(BATCH_PAT))))


def _residual(engine) -> int:
    """残留哨兵行数(公告/落地表/台账/批次四个落点全查, 全部哨兵条件收口)。"""
    with engine.begin() as c:
        return sum(
            c.execute(sa.text(q)).scalar() for q in (
                f"SELECT COUNT(*) FROM eid_bulletin WHERE FUND_CODE IN "
                f"('{CODES[0]}','{CODES[1]}','{CODES[2]}') OR "
                f"UPLOAD_INFO_DETAIL_ID IN (999301,999302,999303,999304)",
                "SELECT COUNT(*) FROM eid_fund_subs_ann "
                "WHERE ANNOUNCE_DETAIL_ID IN (999301,999302,999303,999304)",
                f"SELECT COUNT(*) FROM eid_process_log WHERE PROCESS_TYPE='{PTYPE}' "
                "AND TARGET_ID IN (999301,999302,999303,999304)",
                f"SELECT COUNT(*) FROM eid_crawl_batch WHERE DOMAIN='{BATCH_DOM}' "
                f"AND SCOPE_JSON LIKE '{BATCH_PAT}'",
            ))


@pytest.fixture
def clean_db():
    engine = get_engine()
    _wipe(engine)
    yield engine
    _wipe(engine)
    assert _residual(engine) == 0  # 0 残留断言


def _seed(engine, rows):
    with engine.begin() as c:
        insert_rows(c, t_bulletin, rows, ["PDF_PATH", "XBRL_PATH"])


# ============================ 纯规则: 合成变体 ============================

def test_derive_open_090():
    """FC190090 开放: 标题+正文双命中 HIGH; 纯赎回开放(无'申购')→ None 不产行。"""
    r = derive_action("FC190090", "ZZSB01基金开放日常申购、赎回业务的公告",
                      "本基金自2026年7月23日起开放日常申购、赎回、转换和定期定额投资业务。")
    assert r["ACTION_TYPE"] == "OPEN"
    assert r["CONFIDENCE"] == "HIGH"
    assert r["EFFECT_DATE"] == "2026-07-23" and "date=自X日起" in r["PARSE_NOTE"]
    assert r["MAX_PURCHASE"] is None  # 开放类无限额
    assert derive_action("FC190090", "ZZSB01基金开放赎回及转换转出业务的公告", None) is None


def test_derive_stop_100():
    """FC190100 暂停申购全停: STOP 无限额; 标题+正文双命中 HIGH。"""
    r = derive_action("FC190100", "ZZSB01基金暂停申购业务的公告",
                      "为保护持有人利益，本基金管理人决定自2026年3月1日起暂停申购。")
    assert r["ACTION_TYPE"] == "STOP"
    assert r["CONFIDENCE"] == "HIGH" and r["MAX_PURCHASE"] is None
    assert r["EFFECT_DATE"] == "2026-03-01"


def test_derive_stop_large_max_purchase():
    """FC190100 暂停大额: 万元/元/逗号分组限额; EFFECT_DATE 自X日起。"""
    r = derive_action("FC190100", "ZZSB01基金暂停大额申购业务的公告",
                      "本基金自2026年4月2日起暂停大额申购，"
                      "单日单个基金账户累计申购金额不得超过10万元。")
    assert r["ACTION_TYPE"] == "STOP_LARGE" and r["CONFIDENCE"] == "HIGH"
    assert r["MAX_PURCHASE"] == 100000.0 and "limit=万元" in r["PARSE_NOTE"]
    assert r["EFFECT_DATE"] == "2026-04-02" and "date=自X日起" in r["PARSE_NOTE"]
    r2 = derive_action("FC190100", "ZZSB01基金暂停大额申购业务的公告",
                       "单日单个基金账户累计申购金额不得超过1,000万元")
    assert r2["MAX_PURCHASE"] == 10000000.0
    r3 = derive_action("FC190100", "ZZSB01基金暂停大额申购业务的公告",
                       "单日单个基金账户累计申购金额不得超过50000元")
    assert r3["MAX_PURCHASE"] == 50000.0 and "limit=元" in r3["PARSE_NOTE"]


def test_derive_resume_110_and_100_recover():
    """恢复: FC190110 → RESUME; FC190100 混入恢复类(标题含恢复)亦 RESUME;
    恢复优先于暂停(标题暂停/正文恢复 → 正文覆盖)。"""
    r = derive_action("FC190110", "ZZSB01基金恢复大额申购业务的公告", None)
    assert r["ACTION_TYPE"] == "RESUME" and r["CONFIDENCE"] == "LOW"
    assert r["MAX_PURCHASE"] is None and r["EFFECT_DATE"] is None
    r2 = derive_action("FC190100", "ZZSB01基金恢复大额申购业务的公告",
                       "自2026年5月6日起恢复办理大额申购业务。")
    assert r2["ACTION_TYPE"] == "RESUME" and r2["CONFIDENCE"] == "HIGH"
    assert r2["EFFECT_DATE"] == "2026-05-06"
    r3 = derive_action("FC190100", "ZZSB01基金暂停申购业务的公告",
                       "前述暂停措施自2026年6月1日起恢复，恢复办理申购业务。")
    assert r3["ACTION_TYPE"] == "RESUME"          # 正文恢复覆盖标题暂停
    assert "恢复覆盖暂停" in r3["PARSE_NOTE"]


def test_derive_confidence_ladder():
    """置信度阶梯: HIGH=标题+正文双命中 / MEDIUM=正文单命中(标题'调整'方向不明,
    正文明确暂停+限额) / LOW=仅标题(无正文 或 正文无信号)。"""
    med = derive_action("FC190100", "ZZSB01基金调整大额申购业务的公告",
                        "本基金暂停大额申购，单日单个基金账户累计申购金额不得超过100万元。")
    assert med["ACTION_TYPE"] == "STOP_LARGE" and med["CONFIDENCE"] == "MEDIUM"
    assert med["MAX_PURCHASE"] == 1000000.0
    assert med["EFFECT_DATE"] is None and "src=正文" in med["PARSE_NOTE"]
    low = derive_action("FC190100", "ZZSB01基金暂停大额申购业务的公告", None)
    assert low["ACTION_TYPE"] == "STOP_LARGE" and low["CONFIDENCE"] == "LOW"
    assert low["MAX_PURCHASE"] is None and "src=标题" in low["PARSE_NOTE"]
    low2 = derive_action("FC190100", "ZZSB01基金暂停大额申购业务的公告",
                         "为保护基金份额持有人利益，加强基金投资组合风险管理。")
    assert low2["CONFIDENCE"] == "LOW"  # 正文在但无状态信号 → 仅标题口径


def test_derive_semantic_unclear_returns_none():
    """语义不明 → None(不产事件行): 调整大额仅标题 / 方向不明无任何信号。"""
    assert derive_action("FC190100", "ZZSB01基金调整大额申购业务的公告", None) is None
    assert derive_action("FC190100", "ZZSB01基金调整大额申购业务的公告", "加强风险管理。") is None


def test_effect_date_rules():
    """EFFECT_DATE 四路优先级 + '基金合同生效日'陷阱排除 + 起始日表格栏。"""
    assert _capture_effect_date("自2026年2月6日起暂停") == ("2026-02-06", "自X日起")
    assert _capture_effect_date("2026年4月2日起，暂停") == ("2026-04-02", "日期+起")
    assert _capture_effect_date("生效日期：2026年5月20日") == ("2026-05-20", "生效日期")
    assert _capture_effect_date("基金合同生效日2026年7月9日") == (None, "")
    assert _capture_effect_date("暂停大额申购起始日2026年2月6日暂停") == ("2026-02-06", "起始日")
    assert _extract_max_purchase("暂无限额表述") is None


# ============================ 真实语料锚定 ============================

def test_real_pdf_body_anchor_medium_and_high():
    """真实归档件(2026 语料)解析输出 pin 死:
    1479742 易方达暂停机构大额 → 标题'暂停机构客户大额申购'无连续'暂停大额',
    仅正文命中 MEDIUM/STOP_LARGE/EFFECT 2026-02-06/限额两形态均不合毗邻模式
    → 诚实 NULL; 1480714 同基金恢复 → HIGH/RESUME/EFFECT 2026-02-11。"""
    t = _fixture_text("subs_real_1479742.pdf")
    r = derive_action("FC190100",
                      "易方达信用债债券型证券投资基金暂停机构客户大额申购及大额转换转入业务的公告", t)
    assert r["ACTION_TYPE"] == "STOP_LARGE" and r["CONFIDENCE"] == "MEDIUM"
    assert r["EFFECT_DATE"] == "2026-02-06" and "date=自X日起" in r["PARSE_NOTE"]
    assert r["MAX_PURCHASE"] is None and "limit=" not in r["PARSE_NOTE"]
    t2 = _fixture_text("subs_real_1480714.pdf")
    r2 = derive_action("FC190110",
                       "易方达信用债债券型证券投资基金恢复机构客户大额申购及大额转换转入业务的公告", t2)
    assert r2["ACTION_TYPE"] == "RESUME" and r2["CONFIDENCE"] == "HIGH"
    assert r2["EFFECT_DATE"] == "2026-02-11" and r2["MAX_PURCHASE"] is None


def test_real_db_rows_title_anchor(clean_db):
    """真实库行标题锚(按精确 UPLOAD_INFO_DETAIL_ID 查 eid_bulletin, text=None
    标题口径): 暂停申购→STOP / 恢复大额→RESUME / 开放日常申购→OPEN / 调整大额
    →None。行缺失或标题被更正时以明确报错暴露(重新观察后再 pin)。"""
    engine = clean_db
    anchors = (REAL_100_STOP, REAL_110_RESUME, REAL_090_OPEN, REAL_100_ADJUST)
    with engine.begin() as c:
        rows = c.execute(sa.text(
            "SELECT UPLOAD_INFO_DETAIL_ID udid, REPORT_CODE rc, REPORT_NAME rn "
            "FROM eid_bulletin WHERE UPLOAD_INFO_DETAIL_ID IN "
            "(1705742, 1705670, 1705180, 1705582)")).mappings().all()
    by = {r["udid"]: r for r in rows}
    missing = sorted(set(a[0] for a in anchors) - set(by))
    assert len(by) == 4, f"真实锚行缺失: {missing}"
    for udid, title in anchors:
        assert by[udid]["rn"] == title, f"UDID {udid} 标题已变化: {by[udid]['rn']!r}"
    a = derive_action(by[1705742]["rc"], by[1705742]["rn"], None)
    assert a["ACTION_TYPE"] == "STOP" and a["CONFIDENCE"] == "LOW"
    assert a["MAX_PURCHASE"] is None and a["EFFECT_DATE"] is None
    b = derive_action(by[1705670]["rc"], by[1705670]["rn"], None)
    assert b["ACTION_TYPE"] == "RESUME" and b["CONFIDENCE"] == "LOW"
    c_ = derive_action(by[1705180]["rc"], by[1705180]["rn"], None)
    assert c_["ACTION_TYPE"] == "OPEN" and c_["CONFIDENCE"] == "LOW"
    assert derive_action(by[1705582]["rc"], by[1705582]["rn"], None) is None  # 不冒标


# ============================ pipeline(dev MySQL) ============================

T_STOP_LARGE = "ZZSB测试基金暂停大额申购业务的公告"
T_OPEN = "ZZSB测试基金开放日常申购、赎回业务的公告"
T_ADJUST = "ZZSB测试基金调整大额申购业务的公告"
BODY_STOP_LARGE = ("根据法律法规和基金合同的规定，本基金管理人决定"
                   "自2026年4月2日起暂停大额申购业务，"
                   "单日单个基金账户累计申购金额不得超过10万元。")


def _seed_sentinels(engine, store):
    """三哨兵: 999301 在盘合成件(暂停大额+限额, HIGH) / 999302 无PDF无UID
    (开放, LOW 标题口径) / 999303 无PDF无UID(调整大额, noevent)。"""
    stored = store.save("document_pdf", "999301.pdf", _make_pdf(BODY_STOP_LARGE),
                        meta={"src": "test"})
    _seed(engine, [
        _brow(999301, 999401, CODES[0], "FC190100", T_STOP_LARGE, pdf_path=stored.rel_path),
        _brow(999302, None, CODES[1], "FC190090", T_OPEN),
        _brow(999303, None, CODES[2], "FC190100", T_ADJUST),
    ])


def test_flow_landing_ledger_rerun(clean_db, tmp_path):
    """全链路: 落地行(ODKU 翻新预置陈旧行) + 台账 DONE(含 noevent) + 重跑
    skipped_done 防重复; 语义不明的调整大额不产行不静默。"""
    engine = clean_db
    store = RawStore(str(tmp_path))
    _seed_sentinels(engine, store)
    # 预置陈旧落地行(同 UK): ODKU 应整体翻新为重解析值, 不残留旧行
    with engine.begin() as c:
        insert_rows(c, t_subs_ann,
                    [{"ANNOUNCE_DETAIL_ID": 999301, "FUND_CODE": CODES[0],
                      "REPORT_CODE": "FC190100", "ACTION_TYPE": "OPEN",
                      "CONFIDENCE": "LOW", "PARSE_NOTE": "stale"}],
                    ["REPORT_CODE", "ACTION_TYPE", "CONFIDENCE", "PARSE_NOTE"])

    stats = subs_pipeline(engine, FakeClient(), store, S, start_date=SD_WIN,
                          end_date=ED_WIN, limit=3, fund_codes=CODES)

    assert stats["status"] == "DONE" and stats["failed"] == []
    assert stats["announcements"] == 3              # fund_codes 定向: 恰哨兵行
    assert stats["processed"] == 3 and stats["skipped_done"] == 0
    assert stats["events"] == 2 and stats["noevent"] == 1
    assert stats["high"] == 1 and stats["low"] == 1 and stats["medium"] == 0

    with engine.begin() as c:
        ann = {r["ANNOUNCE_DETAIL_ID"]: r for r in c.execute(
            t_subs_ann.select().where(
                t_subs_ann.c.ANNOUNCE_DETAIL_ID.in_(UDIDS))).mappings().all()}
        led = {r["TARGET_ID"]: r for r in c.execute(t_process_log.select().where(
            t_process_log.c.PROCESS_TYPE == PTYPE,
            t_process_log.c.TARGET_ID.in_(TARGETS))).mappings().all()}
    assert sorted(ann) == [999301, 999302]          # 调整大额(999303)不产行
    a = ann[999301]
    assert a["FUND_CODE"] == CODES[0] and a["REPORT_CODE"] == "FC190100"
    assert a["ACTION_TYPE"] == "STOP_LARGE" and a["CONFIDENCE"] == "HIGH"
    assert float(a["MAX_PURCHASE"]) == 100000.0
    assert a["EFFECT_DATE"] == dt.date(2026, 4, 2)
    assert a["ANNOUNCE_DATE"] == UDATE
    assert "src=标题+正文" in a["PARSE_NOTE"] and "date=自X日起" in a["PARSE_NOTE"]
    assert "stale" not in (a["PARSE_NOTE"] or "")   # ODKU 翻新预置陈旧行
    b = ann[999302]
    assert (b["ACTION_TYPE"], b["CONFIDENCE"]) == ("OPEN", "LOW")   # 无PDF标题口径
    assert b["MAX_PURCHASE"] is None and b["EFFECT_DATE"] is None
    assert led["999301"]["STATUS"] == "DONE" and led["999301"]["DETAIL"].startswith("high action=STOP_LARGE")
    assert "pdf:有" in led["999301"]["DETAIL"] and "pdf:无" in led["999302"]["DETAIL"]
    assert led["999302"]["STATUS"] == "DONE"
    assert led["999303"]["STATUS"] == "DONE" and led["999303"]["DETAIL"].startswith("noevent")

    # 重跑: 台账防重复, 全 skipped, 落地行数不翻倍(ODKU 幂等)
    stats2 = subs_pipeline(engine, FakeClient(), store, S, start_date=SD_WIN,
                           end_date=ED_WIN, limit=3, fund_codes=CODES)
    assert stats2["announcements"] == 3 and stats2["skipped_done"] == 3
    assert stats2["processed"] == 0 and stats2["events"] == 0 and stats2["failed"] == []
    with engine.begin() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM eid_fund_subs_ann "
                              "WHERE ANNOUNCE_DETAIL_ID IN (999301,999302,999303)")).scalar()
    assert n == 2


def test_stats_shape_and_budget_stop(clean_db, tmp_path):
    """stats 键形状(gaiyao/manager_change 同构) + 预算护栏: budget_min=0 首份
    处理前即停(正常收尾: status DONE + budget_stop=True), 零落地零台账。"""
    engine = clean_db
    store = RawStore(str(tmp_path))
    _seed_sentinels(engine, store)

    pipe = SubsPipeline(engine, FakeClient(), store, S, fund_codes=CODES)
    stats = pipe.run(START, ED_WIN, limit=3,
                     order_desc=True, budget_min=0)

    assert stats["status"] == "DONE" and stats["budget_stop"] is True
    assert stats["processed"] == 0 and stats["events"] == 0
    assert set(stats) >= {"status", "announcements", "processed", "failed",
                          "skipped_done", "error", "events", "high", "medium",
                          "low", "noevent"}
    with engine.begin() as c:  # 预算停: 未处理 → 无落地行; 台账无记录(下轮重扫)
        assert c.execute(sa.text("SELECT COUNT(*) FROM eid_fund_subs_ann "
                                 "WHERE ANNOUNCE_DETAIL_ID IN (999301,999302,999303)")).scalar() == 0
        assert c.execute(sa.text("SELECT COUNT(*) FROM eid_process_log "
                                 "WHERE PROCESS_TYPE='subs_parse' AND TARGET_ID "
                                 "IN (999301,999302,999303)")).scalar() == 0
    stats2 = subs_pipeline(engine, FakeClient(), store, S, start_date=SD_WIN,
                           end_date=ED_WIN, limit=3,
                           fund_codes=CODES)     # 护栏放开: 恢复常规处理路径
    assert stats2["status"] == "DONE" and stats2["processed"] == 3
    assert "budget_stop" not in stats2           # 键仅在超预算时出现
    with engine.begin() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM eid_fund_subs_ann "
                              "WHERE ANNOUNCE_DETAIL_ID IN (999301,999302)")).scalar()
    assert n == 2


def test_failed_isolation_bad_pdf(clean_db, tmp_path):
    """下载炸(无在盘件且 UID 非空 → ensure_pdf 走下载 → FakeClient 抛) → 台账
    FAILED 独立补记, 在盘好份 DONE 继续(单份失败不中止整批), 炸份不落地。"""
    engine = clean_db
    store = RawStore(str(tmp_path))
    stored = store.save("document_pdf", "999303.pdf", _make_pdf(BODY_STOP_LARGE),
                        meta={"src": "test"})
    _seed(engine, [
        _brow(999303, 999403, CODES[2], "FC190100", T_STOP_LARGE, pdf_path=stored.rel_path),
        _brow(999304, 999404, CODES[2], "FC190100", T_STOP_LARGE),  # 无在盘件 → 下载炸
    ])

    class BoomClient:
        def get(self, path, params=None):
            raise RuntimeError(f"boom download {params['instanceid']}")

    stats = subs_pipeline(engine, BoomClient(), store, S, start_date=SD_WIN,
                          end_date=ED_WIN, limit=2, fund_codes=CODES)

    assert stats["status"] == "DONE"                # 单份失败不中止整批
    assert [u for u, _ in stats["failed"]] == ["999304"]
    assert stats["processed"] == 1 and stats["events"] == 1
    with engine.begin() as c:
        rows = {r["ANNOUNCE_DETAIL_ID"]: r for r in c.execute(
            t_subs_ann.select().where(
                t_subs_ann.c.ANNOUNCE_DETAIL_ID.in_([999303, 999304]))).mappings().all()}
        led = {r["TARGET_ID"]: r for r in c.execute(t_process_log.select().where(
            t_process_log.c.PROCESS_TYPE == PTYPE,
            t_process_log.c.TARGET_ID.in_(TARGETS))).mappings().all()}
        p = c.execute(sa.text("SELECT PDF_PATH FROM eid_bulletin "
                              "WHERE UPLOAD_INFO_DETAIL_ID=999304")).scalar()
    assert sorted(rows) == [999303]                 # 炸份无落地行(FAILED 下轮重试)
    assert (rows[999303]["ACTION_TYPE"], rows[999303]["CONFIDENCE"]) == ("STOP_LARGE", "HIGH")
    assert led["999303"]["STATUS"] == "DONE" and led["999304"]["STATUS"] == "FAILED"
    assert "boom download" in led["999304"]["DETAIL"]
    assert p is None                                # 下载炸: 不回填 PDF_PATH


def test_null_fund_code_skipped_not_failed(clean_db, tmp_path):
    """无 FUND_CODE 公告(公司级/索引行缺基金码, 实证 1705629 等): skip_doc
    → 台账 DONE(skip:) 留痕, 不产事件行不进 failed, 不触发 PDF 下载; 重跑
    DONE_SEEN 反连接排除 —— 修复前撞 NOT NULL 记 FAILED 每日重试每日败。"""
    engine = clean_db
    store = RawStore(str(tmp_path))
    _seed(engine, [_brow(999304, 999404, None, "FC190100",
                         "ZZSB公司级申赎公告(无基金码)")])

    stats = subs_pipeline(engine, FakeClient(), store, S, start_date=SD_WIN,
                          end_date=ED_WIN)         # 全市场扫窗: 哨兵未来日期恰唯一

    assert stats["status"] == "DONE" and stats["error"] is None
    assert stats["announcements"] == 1 and stats["skipped_precheck"] == 1
    assert stats["processed"] == 0 and stats["failed"] == []
    assert stats["events"] == 0
    with engine.begin() as c:
        led = c.execute(sa.text("SELECT STATUS, DETAIL FROM eid_process_log "
                                "WHERE PROCESS_TYPE='subs_parse' "
                                "AND TARGET_ID='999304'")).mappings().one()
        n_ann = c.execute(sa.text("SELECT COUNT(*) FROM eid_fund_subs_ann "
                                  "WHERE ANNOUNCE_DETAIL_ID=999304")).scalar()
    assert led["STATUS"] == "DONE" and led["DETAIL"].startswith("skip:")
    assert n_ann == 0                               # 不产事件行

    # 重跑: 跳过份已 DONE_SEEN → 反连接排除, 不再重试(修复前 FAILED 循环)
    stats2 = subs_pipeline(engine, FakeClient(), store, S, start_date=SD_WIN,
                           end_date=ED_WIN)
    assert stats2["announcements"] == 1 and stats2["skipped_done"] == 1
    assert stats2["processed"] == 0 and stats2["failed"] == []
    assert "skipped_precheck" not in stats2
