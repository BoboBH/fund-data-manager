"""funddm CLI。真站操作只允许人工执行；测试不打真站。"""
import argparse
import datetime as dt
import sys
from funddm.config import get_settings
from funddm.db.engine import get_engine
from funddm.coord.ratelimit import LocalRateLimiter
from funddm.eid.client import EidClient
from funddm.raw_store import RawStore
from funddm.utils.logger import get_logger

def _make_on_health(engine):
    """EID/EM 共用健康回调 → eid_endpoint_health 簿记。独立短连接, 失败不影响采集。"""
    def _on_health(domain, endpoint, ok, note):
        try:
            with engine.begin() as conn:
                from funddm.db.dao import record_health
                record_health(conn, domain, endpoint, ok, note)
        except Exception:  # noqa: BLE001
            get_logger().exception("record_health failed: %s %s", domain, endpoint)
    return _on_health

def make_runtime(settings=None):
    s = settings or get_settings()
    engine = get_engine(s.db_url)
    limiter = LocalRateLimiter(s.min_interval, s.max_interval)
    client = EidClient(s, limiter, on_health=_make_on_health(engine))
    store = RawStore(s.data_root)
    return s, engine, client, store

def split_codes(values: list[str]) -> list[str]:
    """--fund-code 兼容逗号分隔: ["000032,110022"] / ["000032","110022"] 皆可,
    去重保序(API params 传单值逗号串时由 task_runner 模板直传)。"""
    out: list[str] = []
    for part in values:
        for c in part.split(","):
            c = c.strip()
            if c and c not in out:
                out.append(c)
    return out


def main():
    ap = argparse.ArgumentParser("funddm")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p1 = sub.add_parser("bootstrap-funds")
    p1.add_argument("--dates", nargs="+", required=True,
                    help="快照日期 YYYY-MM-DD，如最近交易日与前一交易日")
    p1b = sub.add_parser("nav-daily",
                         help="bootstrap-funds 的别名——每日净值主拉(快照端点 publicDailyReportData, "
                              "单日全量 ~3.6 万行/122 页, T+1 拉取即全量)。窗口补漏端点(nav-catchup)多日"
                              "窗口实证残缺(12-20), 日常全量勿用")
    p1b.add_argument("--dates", nargs="+", required=True,
                     help="快照日期 YYYY-MM-DD，空格多值或逗号串均可(通常 T 与 T-1)")
    p2 = sub.add_parser("nav-catchup",
                        help="净值区间补漏(nav_more 端点)——内部按【单日】循环(端点多日窗口实证 total "
                             "缩水, 12-20)。每天 ~126 页全市场 ~3.7 万行, 约 14 分钟/日; 周末空日秒级跳过")
    p2.add_argument("--start", required=True); p2.add_argument("--end", required=True)
    p2.add_argument("--keep-going", action="store_true",
                    help="区间内某日失败记 FAILED 后继续拉次日(缺省失败即停, 防空烧限流请求)")
    p3 = sub.add_parser("bulletin-daily"); p3.add_argument("--start", required=True); p3.add_argument("--end", required=True)
    p3.add_argument("--fund-code", default=None,
                    help="定向单基金代码(按基金处理), 如 110022; 缺省不过滤(全量)")
    p4 = sub.add_parser("pdf-backlog"); p4.add_argument("--limit", type=int, default=200)
    p4.add_argument("--report-code", nargs="*", default=None,
                    help="定向事件类公告代码, 如 FC130050 FC130060 FC100050 FC140010 FC200040")
    p4.add_argument("--fund-code", nargs="*", default=None,
                    help="定向基金代码(可多个), 如 110022 863001; 缺省不过滤")
    p4.add_argument("--order-desc", action="store_true",
                    help="最新优先(ID 降序)下载——申赎状态类公告(FC190系)定向补抓时保证"
                         "limit 截断下每只基金的最新状态先入库")
    p5 = sub.add_parser("xbrl-backlog"); p5.add_argument("--limit", type=int, default=200)
    p6 = sub.add_parser("fund-info-backfill"); p6.add_argument("--limit", type=int, default=200)
    p6.add_argument("--days", type=int, default=None,
                    help="增量窗口天数(仅近 N 天有公告活动的骨架基金); 缺省 None=全量骨架")
    p7 = sub.add_parser("events-parse"); p7.add_argument("--lookback", type=int, default=3)
    p8 = sub.add_parser("weekly-dict")
    p9 = sub.add_parser("shareclass-refresh",
                        help="扫描 raw nav_snapshot 重建 eid_fund_shareclass_info 份额主档(无真站请求)")
    p10 = sub.add_parser("manager-info-refresh",
                         help="从 eid_event_manager 派生 eid_fund_manager_info 经理人员行(无真站请求)")
    p11 = sub.add_parser("company-refresh",
                         help="拉取 EID 公募管理公司名单端点落地 eid_fund_mgmt_company(单次真站请求)")
    p12 = sub.add_parser("shareclass-enrich",
                         help="富化 eid_fund_shareclass_info: 申赎状态/大额限额(FC190系公告规则)+费率(FC140010事件派生, 无真站请求)")
    p13 = sub.add_parser("gaiyao-refresh",
                         help="单基金产品资料概要全流程: 索引FA010070/80概要公告(月度切片)→按份额取最新→下载PDF→解析→"
                              "落地份额费率/经理/基准/投资文本/运作方式等(真站请求)")
    p13.add_argument("--fund-code", required=True, help="单基金代码, 如 000032")
    p13.add_argument("--start", default="2025-06-01", help="索引回溯起点 YYYY-MM-DD(缺省 2025-06-01)")
    p13.add_argument("--end", default=None, help="索引终点 YYYY-MM-DD(缺省今日)")
    p14 = sub.add_parser("fund-info-pipeline",
                         help="多基金信息域统一编排(真站, 逐基金节流): validate在架探测→"
                              "概要全流程(主档经理基准投资文本/份额费率)→FC100050经理公告"
                              "月度切片索引; 收尾整批一次: PDF定向清仓→事件解析→人员派生→"
                              "份额主档重建")
    p14.add_argument("--codes", nargs="+", required=True, help="基金代码清单, 如 110022 166025")
    p14.add_argument("--start", default="2025-06-01", help="窗口起点 YYYY-MM-DD(缺省 2025-06-01)")
    p14.add_argument("--end", default=None, help="窗口终点 YYYY-MM-DD(缺省今日)")
    p15 = sub.add_parser("gaiyao-pipeline",
                         help="市场全量概要解析pipeline(真站): 扫描eid_bulletin近N天FA010070/80公告"
                              "(eid_process_log台账防重复, FAILED下轮重试)→逐份下载/复用PDF→"
                              "解析→落地份额费率/经理/基准/投资文本→台账DONE; 损坏件FAILED后继续")
    p15.add_argument("--days", type=int, default=7, help="回看天数(缺省7, 起点缺省 today-days)")
    p15.add_argument("--limit", type=int, default=None, help="本次最多处理份数(最新优先, 分夜跑)")
    p15.add_argument("--start", default=None, help="显式窗口起点 YYYY-MM-DD(缺省 today-days)")
    p15.add_argument("--end", default=None, help="显式窗口终点 YYYY-MM-DD(月度切片用; 缺省今日)")
    p15.add_argument("--fund-code", nargs="*", default=None,
                     help="定向基金代码(可多个, 补数用); 缺省全市场")
    p16 = sub.add_parser("dividend-pipeline",
                         help="分红pipeline(真站): 扫描eid_bulletin近N天FC130050/FC130060分红公告"
                              "(eid_process_log台账防重复, FAILED下轮重试)→逐份确保PDF已下载/复用→"
                              "文本提取→事件解析→按公告先删后插eid_event_dividend→台账DONE; "
                              "单份失败后继续")
    p16.add_argument("--days", type=int, default=7, help="回看天数(缺省7, 起点缺省 today-days)")
    p16.add_argument("--limit", type=int, default=None,
                     help="扫描截断条数(UPLOAD_DATE DESC 最新优先, 分夜跑)")
    p16.add_argument("--start", default=None, help="显式窗口起点 YYYY-MM-DD(缺省 today-days)")
    p16.add_argument("--end", default=None, help="显式窗口终点 YYYY-MM-DD(月度切片用; 缺省今日)")
    p16.add_argument("--report-code", nargs="*", default=None,
                     help="公告代码(可多个), 如 FC130050 FC130060; 缺省 FC130050")
    p17 = sub.add_parser("manager-change-pipeline",
                         help="经理变更公告pipeline(真站): 扫描eid_bulletin近N天FC100050公告"
                              "(eid_process_log台账防重复, FAILED下轮重试)→逐份确保PDF已下载/复用→"
                              "解析(双源: XBRL结构化HTML三列模型优先, PDF文本表格/散文双路回退)→UK先删后插"
                              "eid_fund_manager_change_ann→HIGH新任行派生fund_info现任经理快照→"
                              "台账DONE; 大范围回溯建议按月切片(--start逐月推进)控制单窗口体量")
    p17.add_argument("--days", type=int, default=7, help="回看天数(缺省7, 起点缺省 today-days)")
    p17.add_argument("--limit", type=int, default=None,
                     help="本次最多处理份数(最新优先, 分夜跑; 不下推SQL, DONE行不占名额)")
    p17.add_argument("--start", default=None, help="显式窗口起点 YYYY-MM-DD(缺省 today-days)")
    p17.add_argument("--end", default=None, help="显式窗口终点 YYYY-MM-DD(月度切片用; 缺省 today)")
    p18 = sub.add_parser("subs-pipeline",
                         help="申赎状态公告pipeline(真站): 扫描eid_bulletin近N天FC190090/FC190100/FC190110公告"
                              "(eid_process_log台账防重复, FAILED下轮重试)→逐份确保PDF已下载/复用→"
                              "derive_action状态规则(与shareclass-enrich共用subs_rules)→"
                              "按UK(公告,基金)ODKU落地eid_fund_subs_ann事件时序→台账DONE; "
                              "语义不明公告(如调整大额)不产事件行只记台账; 大范围回溯按月切片(--start逐月推进)")
    p18.add_argument("--days", type=int, default=7, help="回看天数(缺省7, 起点缺省 today-days)")
    p18.add_argument("--limit", type=int, default=None,
                     help="本次最多处理份数(最新优先, 分夜跑; 不下推SQL, DONE行不占名额)")
    p18.add_argument("--start", default=None, help="显式窗口起点 YYYY-MM-DD(缺省 today-days)")
    p18.add_argument("--end", default=None, help="显式窗口终点 YYYY-MM-DD(月度切片用; 缺省今日)")
    p19 = sub.add_parser("em-nav-daily",
                         help="天天基金网全市场净值快照(真站, 限流4.5~7.5s/请求): 页宽500翻页, "
                              "全市场~2.6万行/53页约5分钟; 行ODKU幂等(UK 基金+批次净值日); "
                              "VAL_DATE=源批次日(QDII类滞后1-2天, 用户已确认该口径)")
    p19.add_argument("--date", default=None,
                     help="采集批次日 YYYY-MM-DD(缺省今日; 惯例T+1晚间跑)")
    p20 = sub.add_parser("em-div-daily",
                         help="天天基金网分红增量(真站, 限流): 当年除息日降序翻页至"
                              "回看水位线; 行ODKU幂等(UK 基金+除息日)")
    p20.add_argument("--lookback", type=int, default=10, help="回看天数(缺省10)")
    p21 = sub.add_parser("em-div-backfill",
                         help="天天基金网分红指定年份全量回补(真站, 限流; 2026约67页7分钟)")
    p21.add_argument("--year", nargs="+", type=int, required=True,
                     help="年份可多个, 如 2026 2025")
    p21b = sub.add_parser("em-split-daily",
                          help="天天基金网拆分/份额折算增量(dt=9, 限流): 当年拆分日降序"
                               "翻页至回看水位线; 行ODKU幂等(UK 基金+拆分日+类型)")
    p21b.add_argument("--lookback", type=int, default=10, help="回看天数(缺省10)")
    p21d = sub.add_parser("fund-rpt-parse",
                          help="EID 季报/年报解析(XBRL优先): 扫描FB030020/30定期报告公告"
                               "(台账防重)→XBRL实例页结构化解析→落地eid_fund_rpt_*五表"
                               "(statement/metric/holding/alloc/perf); 无XBRL实例→noevent留痕")
    p21d.add_argument("--fund-code", nargs="*", default=None,
                      help="定向基金代码(可多个, E2E默认9只类型覆盖基金); 缺省=全市场窗口模式")
    p21d.add_argument("--report-code", nargs="*", default=None,
                      help="定向公告码(缺省六码: 季报4+中报+年报; 全市场年报补齐用 FB010010)")
    p21d.add_argument("--start", default="2026-01-01", help="扫描窗口起点 YYYY-MM-DD")
    p21d.add_argument("--end", default=None, help="扫描窗口终点 YYYY-MM-DD(缺省今日)")
    p21d.add_argument("--limit", type=int, default=None, help="本次最多处理份数")
    p21d.add_argument("--no-backfill", action="store_true",
                      help="跳过 XBRL 实例 id 回填(用既有 id)")
    p21c = sub.add_parser("em-split-backfill-all",
                          help="天天基金网拆分/折算全量回补(权威模式): 无 year 过滤完整视图"
                               "单遍爬取(按年过滤与拆分日不对齐会漏, 2026-12-22 对账实证)")
    p21c.add_argument("--max-pages", type=int, default=None, help="页数上限(调试用)")
    p22 = sub.add_parser("em-nav-history",
                         help="天天基金网按基金历史净值(真站, 限流): f10/lsjz 逐基金翻页(20行/页"
                              "服务端钳), 窗口 [--start,--end]; 逐行真实日期+当日申赎状态, 可升级"
                              "前日转行的无状态行; 成本≈80s/基金/年, 大列表请分批")
    p22.add_argument("--fund-code", nargs="+", required=True,
                     help="基金代码列表(可多个), 如 000001 270042")
    p22.add_argument("--start", required=True, help="窗口起点 YYYY-MM-DD(含)")
    p22.add_argument("--end", default=None, help="窗口终点 YYYY-MM-DD(含, 缺省今日)")
    p23 = sub.add_parser("em-div-history",
                         help="天天基金网按基金历史分红(真站, 限流): fhsp_<码> 静态页单请求全史"
                              "(每10份→每份换算), 窗口 [--start,--end]; 重跑ODKU幂等")
    p23.add_argument("--fund-code", nargs="+", required=True,
                     help="基金代码列表(可多个), 如 000032 110022")
    p23.add_argument("--start", required=True, help="窗口起点 YYYY-MM-DD(含)")
    p23.add_argument("--end", default=None, help="窗口终点 YYYY-MM-DD(含, 缺省今日)")
    args = ap.parse_args()
    # --dates 归一: 兼容空格多值(nargs="+")与逗号串(调度链单参数传递, 2026-12-21
    # 实证注册表 'dates 如 2026-12-19,2026-12-18' 逗号形式从未被 CLI 支持, 首跑即炸)
    raw_dates = getattr(args, "dates", ()) or []
    args.dates = [d.strip() for chunk in raw_dates for d in str(chunk).split(",")
                  if d.strip()]
    # 先验格式(getattr 守护: 无该参数的子命令不受影响), 拼写错误在发出首个节流真站请求前即退出
    for d in args.dates:
        try:
            dt.datetime.strptime(d, "%Y-%m-%d")
        except ValueError:
            ap.error(f"--dates 无效日期 {d!r}，期望 YYYY-MM-DD")
    # --start/--end/--date 同口径先验(nav-catchup/bulletin-daily/em-nav-daily)
    for flag, d in (("--start", getattr(args, "start", None)),
                    ("--end", getattr(args, "end", None)),
                    ("--date", getattr(args, "date", None))):
        if d is None:
            continue
        try:
            dt.datetime.strptime(d, "%Y-%m-%d")
        except ValueError:
            ap.error(f"{flag} 无效日期 {d!r}，期望 YYYY-MM-DD")
    s, engine, client, store = make_runtime()
    log = get_logger()
    if args.cmd in ("bootstrap-funds", "nav-daily"):
        from funddm.collectors.bootstrap import bootstrap_funds
        stats = bootstrap_funds(engine=engine, client=client, store=store, settings=s,
                                dates=args.dates)
    elif args.cmd == "nav-catchup":
        # nav_more 端点多日窗口实证 total 缩水(12-20: 7 日窗报 7,200 vs 实际 ~14 万),
        # 单日窗口完全正常(total 准 + 300 行/页, 全市场 ~37k 行/126 页/日) →
        # 在此按单日循环, 端点永远只见单日窗口。nav_daily(快照端点)页宽被钳 20 行/页
        # 不可用, 已弃用于 NAV 场景。
        from funddm.collectors.nav_snapshot import NavSnapshotCollector
        import datetime as _dt
        _d0 = _dt.date.fromisoformat(args.start)
        _d1 = _dt.date.fromisoformat(args.end)
        stats = {"days": {}, "rows": 0, "status": "DONE", "error": None}
        _d = _d0
        while _d <= _d1:
            _ds = _d.isoformat()
            r = NavSnapshotCollector(client=client, store=store, engine=engine, settings=s,
                                     mode="catchup", start_date=_ds,
                                     end_date=_ds).run_reconciled()
            stats["days"][_ds] = {"rows": r.get("rows"), "status": r.get("status"),
                                  "error": r.get("error")}
            stats["rows"] += r.get("rows", 0) or 0
            if r.get("status") != "DONE":
                stats["status"] = "FAILED"
                stats["error"] = f"{_ds}: {r.get('error')}"
                if not getattr(args, "keep_going", False):
                    break  # 缺省失败即停(后续页/日无增量价值, 防空烧限流请求)
                log.warning("nav-catchup day %s failed, keep-going next day", _ds)
            log.info("nav-catchup day %s done: rows=%s", _ds, r.get("rows"))
            _d += _dt.timedelta(days=1)
    elif args.cmd == "bulletin-daily":
        from funddm.collectors.bulletin_index import BulletinIndexCollector
        stats = BulletinIndexCollector(client=client, store=store, engine=engine, settings=s,
                                       start_date=args.start, end_date=args.end,
                                       fund_code=args.fund_code).run()
    elif args.cmd == "pdf-backlog":
        from funddm.collectors.document_pdf import pdf_backlog
        stats = pdf_backlog(engine, client, s.data_root, s, limit=args.limit,
                            report_codes=args.report_code, fund_codes=args.fund_code,
                            order_desc=args.order_desc)
    elif args.cmd == "xbrl-backlog":
        from funddm.collectors.xbrl_instance import xbrl_backlog
        stats = xbrl_backlog(engine, client, s.data_root, s, limit=args.limit)
    elif args.cmd == "fund-info-backfill":
        from funddm.collectors.fund_info import fund_info_backlog
        stats = fund_info_backlog(engine, client, s.data_root, s, limit=args.limit,
                                  days=args.days)
    elif args.cmd == "events-parse":
        from funddm.collectors.events import parse_recent_events
        stats = parse_recent_events(engine, client, lookback_days=args.lookback, data_root=s.data_root)
    elif args.cmd == "weekly-dict":
        from funddm.collectors.dictionary import weekly_dict
        stats = weekly_dict(engine, client, s.data_root)
    elif args.cmd == "shareclass-refresh":
        from funddm.collectors.shareclass import shareclass_refresh
        stats = shareclass_refresh(engine, s.data_root)
    elif args.cmd == "manager-info-refresh":
        from funddm.collectors.manager_info import manager_info_refresh
        stats = manager_info_refresh(engine)
    elif args.cmd == "company-refresh":
        from funddm.collectors.mgmt_company import company_refresh
        stats = company_refresh(engine, client)
    elif args.cmd == "shareclass-enrich":
        from funddm.collectors.shareclass_enrich import shareclass_enrich
        stats = shareclass_enrich(engine, client, s.data_root)
    elif args.cmd == "gaiyao-refresh":
        from funddm.collectors.gaiyao import gaiyao_refresh
        stats = gaiyao_refresh(engine, client, store, s, fund_code=args.fund_code,
                               start_date=args.start, end_date=args.end)
    elif args.cmd == "fund-info-pipeline":
        from funddm.pipelines.fund_info import fund_info_pipeline
        stats = fund_info_pipeline(engine, client, store, s, codes=args.codes,
                                   start_date=args.start, end_date=args.end)
    elif args.cmd == "gaiyao-pipeline":
        from funddm.pipelines.gaiyao_market import gaiyao_market_pipeline
        stats = gaiyao_market_pipeline(engine, client, store, s, days=args.days,
                                       start_date=args.start, end_date=args.end,
                                       limit=args.limit, fund_codes=args.fund_code)
    elif args.cmd == "dividend-pipeline":
        from funddm.pipelines.dividend import dividend_pipeline
        stats = dividend_pipeline(engine, client, store, s, days=args.days,
                                  start_date=args.start, end_date=args.end,
                                  limit=args.limit, report_codes=args.report_code)
    elif args.cmd == "manager-change-pipeline":
        from funddm.pipelines.manager_change import manager_change_pipeline
        stats = manager_change_pipeline(engine, client, store, s, days=args.days,
                                        start_date=args.start, end_date=args.end, limit=args.limit)
    elif args.cmd == "fund-rpt-parse":
        from funddm.pipelines.fund_rpt import EidFundRptPipeline, REPORT_CODES
        # 无 --fund-code → fund_codes=None → 全市场窗口模式(按公告码+日期窗);
        # 有 --fund-code → 定向模式(9 基金用法)
        codes = split_codes(args.fund_code) if args.fund_code else None
        rcodes = args.report_code or list(REPORT_CODES)
        pipe = EidFundRptPipeline(engine, client, store, s,
                                  codes=rcodes, fund_codes=codes)
        stats = pipe.run(start_date=args.start, end_date=args.end,
                         limit=args.limit)
    elif args.cmd == "subs-pipeline":
        from funddm.pipelines.subs import subs_pipeline
        stats = subs_pipeline(engine, client, store, s, days=args.days,
                              start_date=args.start, end_date=args.end, limit=args.limit)
    elif args.cmd in ("em-nav-daily", "em-div-daily", "em-split-daily",
                      "em-split-backfill-all", "em-div-backfill",
                      "em-nav-history", "em-div-history"):
        from funddm.coord.ratelimit import LocalRateLimiter
        from funddm.em.client import EmClient
        em = EmClient(s, LocalRateLimiter(s.min_interval, s.max_interval),
                      on_health=_make_on_health(engine))
        if args.cmd == "em-nav-daily":
            from funddm.em.nav import em_nav_daily
            stats = em_nav_daily(engine, em, store, s, pull_date=args.date)
        elif args.cmd == "em-div-daily":
            from funddm.em.div import em_div_daily
            stats = em_div_daily(engine, em, store, s, lookback_days=args.lookback)
        elif args.cmd == "em-split-daily":
            from funddm.em.split import em_split_daily
            stats = em_split_daily(engine, em, store, s, lookback_days=args.lookback)
        elif args.cmd == "em-split-backfill-all":
            from funddm.em.split import em_split_backfill_all
            stats = em_split_backfill_all(engine, em, store, s, max_pages=args.max_pages)
        elif args.cmd == "em-div-backfill":
            from funddm.em.div import em_div_backfill
            stats = em_div_backfill(engine, em, store, s, years=args.year)
        elif args.cmd == "em-div-history":
            from funddm.em.div_history import API_BASE, em_div_history
            # fhsp 静态页在 fundf10.eastmoney.com 域——与默认 em 客户端不同源,
            # 同 lsjz 口径按主机另建客户端(错域即 404)
            em_f10 = EmClient(s, LocalRateLimiter(s.min_interval, s.max_interval),
                              on_health=_make_on_health(engine), base_url=API_BASE)
            stats = em_div_history(engine, em_f10, store, s,
                                   codes=split_codes(args.fund_code),
                                   start_date=args.start, end_date=args.end)
        elif args.cmd == "em-nav-history":
            from funddm.em.nav_history import API_BASE, em_nav_history
            # lsjz 在 api.fund.eastmoney.com 域——与默认 em 客户端(fund.eastmoney.com)
            # 不同源, 须按主机另建客户端(2026-12-20 E2E 实证: 错域 404 HTML → 解析炸)
            em_api = EmClient(s, LocalRateLimiter(s.min_interval, s.max_interval),
                              on_health=_make_on_health(engine), base_url=API_BASE)
            stats = em_nav_history(engine, em_api, store, s,
                                   codes=split_codes(args.fund_code),
                                   start_date=args.start, end_date=args.end)
    log.info("%s result: %s", args.cmd, stats)
    print(stats)
    # 退出码约定(Task 16 起所有子命令沿用): 各 handler 返回含 "status" 的 stats dict, main 统一转退出码
    sys.exit(0 if stats.get("status") == "DONE" else 1)

if __name__ == "__main__":
    main()
