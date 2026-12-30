"""SQLAlchemy Core 表定义(11 张 eid_* 镜像表 + 份额主档 + 经理人员/管理公司落地表
+ 通用处理台账 + 经理变更/申赎状态公告解析表 + 任务运行台账 + EM 拆分表,
与 alembic 0001-0015 DDL 一一对应)。

约定:
- 列名用数据库大写原名;
- 类型对照:BIGINT UNSIGNED→BIGINT, TINYINT/SMALLINT→SmallInteger, INT→Integer,
  DECIMAL→Numeric, DATE→Date, TEXT→Text, TIMESTAMP→TIMESTAMP, CHAR/VARCHAR→String;
- 唯一键/索引不在此声明(都在 DDL 层,由 alembic migration 维护)。
"""
from sqlalchemy import BIGINT, Column, Date, Integer, MetaData, Numeric, SmallInteger, String, Table, Text, TIMESTAMP

metadata = MetaData()

# ---------- 簿记表 ----------

t_raw_fetch = Table("eid_raw_fetch_catalog", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("BATCH_ID", String(32), nullable=False),
    Column("DOMAIN", String(32), nullable=False),
    Column("ENDPOINT", String(128), nullable=False),
    Column("PARAM_JSON", Text),
    Column("PARAM_SHA256", String(64), nullable=False),
    Column("URL", String(512), nullable=False),
    Column("HTTP_STATUS", SmallInteger, nullable=False),
    Column("CONTENT_TYPE", String(128)),
    Column("CONTENT_BYTES", BIGINT, nullable=False),
    Column("CONTENT_SHA256", String(64)),
    Column("RAW_PATH", String(512)),
    Column("META_PATH", String(512)),
    Column("DATA_DATE", Date),
    Column("ETL_STATUS", String(16), nullable=False),
    Column("ETL_PROCESSED_AT", TIMESTAMP),
    Column("FETCHED_AT", TIMESTAMP),
    Column("ERROR_MSG", String(1024)),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)

t_crawl_batch = Table("eid_crawl_batch", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("BATCH_ID", String(32), nullable=False),
    Column("DOMAIN", String(32), nullable=False),
    Column("SCOPE_JSON", Text, nullable=False),
    Column("SCOPE_SHA256", String(64), nullable=False),
    Column("PRIORITY", SmallInteger, nullable=False),
    Column("STATUS", String(16), nullable=False),
    Column("CURSOR_JSON", Text),
    Column("ROWS_TOTAL", BIGINT), Column("ROWS_DONE", BIGINT),
    Column("REQUESTS_DONE", Integer),
    Column("STARTED_AT", TIMESTAMP), Column("FINISHED_AT", TIMESTAMP),
    Column("ERROR_MSG", String(1024)),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)

t_fund_registry = Table("eid_fund_registry", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("EID_FUND_ID", String(16), nullable=False),
    Column("FUND_CODE", String(16), nullable=False),
    Column("FUND_NAME", String(256)),
    Column("SOURCE_DOMAIN", String(32), nullable=False),
    Column("SOURCE_BATCH_ID", String(32), nullable=False),
    Column("DETAIL_LAST_FETCH", Date),
    Column("TRACK_FLAG", SmallInteger, nullable=False),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)

t_endpoint_health = Table("eid_endpoint_health", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("DOMAIN", String(32), nullable=False),
    Column("ENDPOINT", String(128), nullable=False),
    Column("LAST_SUCCESS_AT", TIMESTAMP),
    Column("LAST_FAILURE_AT", TIMESTAMP),
    Column("CONSECUTIVE_FAILURES", Integer, nullable=False),
    Column("BACKOFF_UNTIL", TIMESTAMP),
    Column("NOTES", String(512)),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)

# ---------- 业务表 ----------

t_fund_info = Table("eid_fund_info", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("EID_FUND_ID", String(16), nullable=False),
    Column("FUND_CODE", String(16), nullable=False),
    Column("SHORT_NAME", String(256)),
    Column("FULL_NAME", String(512)),
    Column("FUND_TYPE_CODE", String(16)),
    Column("FUND_TYPE_NAME", String(64)),
    Column("OPERATION_TYPE_CODE", String(16)),
    Column("OPERATION_TYPE_NAME", String(64)),
    Column("FOUND_DATE", Date),
    Column("ORGAN_NAME", String(256)),
    Column("CUSTODIAN_NAME", String(256)),
    Column("MGMT_FEE_RATE", Numeric(10, 6)),
    Column("CUSTODY_FEE_RATE", Numeric(10, 6)),
    Column("SALES_FEE_RATE", Numeric(10, 6)),
    Column("MANAGER_NAME", String(256)),
    Column("INFO_STATUS", String(16), nullable=False),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
    # 概要富化列(0007 ALTER 追加, 物理列序在 TIMESTAMP 审计列之后; gaiyao-refresh 刷新):
    # 基金产品资料概要(FA010070/FA010080)标准化解析原样落地, GAIYAO_DATE=编制日期
    # (字段新鲜度)。
    Column("OPERATION_MODE", String(30)),
    Column("OPEN_FREQ", String(30)),
    Column("CURRENCY", String(3)),
    Column("BENCHMARK", String(500)),
    Column("INVESTMENT_OBJECTIVE", String(2000)),
    Column("INVESTMENT_SCOPE", String(2000)),
    Column("INVESTMENT_STRATEGY", String(2000)),
    Column("RISK_PROFILE", String(500)),
    Column("GAIYAO_DATE", Date),
)

t_fund_nav = Table("eid_fund_nav", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("EID_FUND_ID", String(16), nullable=False),
    Column("FUND_CODE", String(16), nullable=False),
    Column("CLASS_CODE", String(16), nullable=False),
    Column("VALUATION_DATE", Date, nullable=False),
    Column("SHARE_NAV", Numeric(20, 8)),
    Column("TOTAL_NAV", Numeric(20, 8)),
    Column("ASSET_NAV", Numeric(20, 4)),
    Column("GAIN_PER", Numeric(12, 6)),
    Column("GAIN_PER_WAN", Numeric(20, 8)),
    Column("SEVEN_DAY_YIELD", Numeric(12, 6)),
    Column("UPLOAD_DATE", Date),
    Column("FETCH_ID", BIGINT, nullable=False),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)

t_bulletin = Table("eid_bulletin", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("UPLOAD_INFO_DETAIL_ID", BIGINT, nullable=False),
    Column("UPLOAD_INFO_ID", BIGINT),
    Column("XBRL_INSTANCE_ID", BIGINT),
    Column("FUND_ID", String(16)),
    Column("FUND_CODE", String(16)),
    Column("FUND_SHORT_NAME", String(256)),
    Column("ORGAN_NAME", String(256)),
    Column("REPORT_CODE", String(16), nullable=False),
    Column("REPORT_NAME", String(512), nullable=False),
    Column("REPORT_DESC", String(128)),
    Column("REPORT_YEAR", String(8)),
    Column("UPLOAD_DATE", Date),
    Column("REPORT_SEND_DATE", Date),
    Column("TABLE_NAME", String(8)),
    Column("CORRECTIONS_NUM", Integer, nullable=False),
    Column("PDF_PATH", String(512)),
    Column("XBRL_PATH", String(512)),
    Column("FETCH_ID", BIGINT),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)

t_event_manager = Table("eid_event_manager", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("ANNOUNCE_DETAIL_ID", BIGINT, nullable=False),
    Column("EID_FUND_ID", String(16)),
    Column("FUND_CODE", String(16)),
    Column("FUND_SHORT_NAME", String(256)),
    Column("CHANGE_TYPE", String(16), nullable=False),
    Column("MANAGER_NAME", String(128), nullable=False),
    Column("CHANGE_DATE", Date),
    Column("CONFIDENCE", String(8), nullable=False),
    Column("PARSE_NOTE", String(256)),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)

t_event_fee = Table("eid_event_fee", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("ANNOUNCE_DETAIL_ID", BIGINT, nullable=False),
    Column("EID_FUND_ID", String(16)),
    Column("FUND_CODE", String(16)),
    Column("FUND_SHORT_NAME", String(256)),
    Column("FEE_TYPE", String(16), nullable=False),
    Column("OLD_RATE", Numeric(12, 6)),
    Column("NEW_RATE", Numeric(12, 6)),
    Column("EFFECT_DATE", Date),
    Column("CONFIDENCE", String(8), nullable=False),
    Column("PARSE_NOTE", String(256)),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)

t_event_dividend = Table("eid_event_dividend", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("ANNOUNCE_DETAIL_ID", BIGINT, nullable=False),
    Column("SOURCE_TYPE", String(16), nullable=False),
    Column("EID_FUND_ID", String(16), nullable=False),
    Column("FUND_CODE", String(16), nullable=False),
    Column("FUND_SHORT_NAME", String(256)),
    Column("DIVIDEND_TYPE", String(16), nullable=False),
    Column("RECORD_DATE", Date),
    Column("EX_DATE", Date, nullable=False),
    Column("PAY_DATE", Date),
    Column("PER_UNIT_AMOUNT", Numeric(20, 10)),
    Column("CONFIDENCE", String(8), nullable=False),
    Column("PARSE_NOTE", String(256)),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)

t_event_split = Table("eid_event_split", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("ANNOUNCE_DETAIL_ID", BIGINT, nullable=False),
    Column("EID_FUND_ID", String(16), nullable=False),
    Column("FUND_CODE", String(16), nullable=False),
    Column("FUND_SHORT_NAME", String(256)),
    Column("ACTION_TYPE", String(16), nullable=False),
    Column("SPLIT_RATIO", Numeric(20, 10)),
    Column("BASE_DATE", Date),
    Column("EFFECT_DATE", Date, nullable=False),
    Column("CONFIDENCE", String(8), nullable=False),
    Column("PARSE_NOTE", String(256)),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)

# ---------- 份额级主档(业务主档而非 EID 镜像表;表名已对齐 eid_ 前缀规范) ----------

t_shareclass_fee = Table("eid_fund_shareclass_fee", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("FUND_CODE", String(20), nullable=False, default=""),
    Column("FEE_TYPE", SmallInteger, nullable=False),
    Column("INVESTOR_TYPE", SmallInteger, nullable=False, default=0),
    Column("TIER_UNIT", SmallInteger),
    Column("TIER_MIN", Numeric(18, 2)),
    Column("TIER_MAX", Numeric(18, 2)),
    Column("AMT_MIN", Numeric(18, 2)),
    Column("AMT_MAX", Numeric(18, 2)),
    Column("RATE", Numeric(12, 6)),
    Column("FIXED_AMT", Numeric(18, 2)),
    Column("CURRENCY", String(3)),
    Column("PERF_HURDLE_RATE", Numeric(12, 6)),
    Column("SOURCE_ANN_ID", BIGINT),
    Column("TIME_ADD", TIMESTAMP),
    Column("TIME_UPDATE", TIMESTAMP),
)

t_shareclass = Table("eid_fund_shareclass_info", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("CODE", String(16), nullable=False),
    Column("EID_FUND_ID", String(16), nullable=False),
    Column("CLASS_CODE", String(16), nullable=False),
    Column("NAME", String(256)),
    Column("SHARE_SEQ", String(8)),
    Column("EXCHANGE", String(16)),
    Column("INCEPTION_DATE", Date),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
    # 富化列(0006 ALTER 追加, 物理列序在 TIMESTAMP 审计列之后; shareclass-enrich 刷新):
    # 费率来自 FC140010 最新事件 NEW_RATE(HIGH/MEDIUM); 申赎状态/限额来自 FC190 系
    # 公告正文规则+标题关键词; MIN_PURCHASE 为招募书二期解析占位(恒 NULL)。
    Column("MGMT_FEE_RATE", Numeric(12, 6)),
    Column("CUSTODY_FEE_RATE", Numeric(12, 6)),
    Column("SALES_FEE_RATE", Numeric(12, 6)),
    Column("SUBS_STATUS", String(20)),
    Column("SUBS_STATUS_DATE", Date),
    Column("MAX_PURCHASE", Numeric(18, 2)),
    Column("MIN_PURCHASE", Numeric(18, 2)),
    Column("ENRICH_DATE", Date),
)

# ---------- 经理人员落地表(事件派生;GENDER/BIRTH_YEAR/EDUCATION/BIO 为 EID 无源占位列) ----------

t_manager_info = Table("eid_fund_manager_info", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("NAME", String(100), nullable=False),
    Column("FIRST_SEEN_SOURCE", String(32), nullable=False),
    Column("FIRST_SEEN_DATE", Date),
    Column("GENDER", String(1)),
    Column("BIRTH_YEAR", SmallInteger),
    Column("EDUCATION", String(30)),
    Column("BIO", String(4000)),
    Column("CAREER_START_DATE", Date),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)

# ---------- 管理公司落地表(公告端点原样名单;INCEPT_DATE/REG_CAPITAL/LEGAL_REP/
# WEBSITE/ADDRESS 为 EID 无源占位列) ----------

t_mgmt_company = Table("eid_fund_mgmt_company", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("COMPANY_CODE", String(20), nullable=False),
    Column("FULLNAME", String(256)),
    Column("FIRST_SEEN_DATE", Date),
    Column("INCEPT_DATE", Date),
    Column("REG_CAPITAL", Numeric(18, 2)),
    Column("LEGAL_REP", String(100)),
    Column("WEBSITE", String(200)),
    Column("ADDRESS", String(200)),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)

# ---------- 经理变更公告解析表(ManagerChangePipeline 落地;一公告一基金一行,
# 离任/新任多值顿号分隔;HIGH 行派生 fund_info.MANAGER_NAME 快照,
# 行本身是 fund_manager_tenure 任职分段的输入) ----------

t_manager_change = Table("eid_fund_manager_change_ann", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("ANNOUNCE_DETAIL_ID", BIGINT, nullable=False),
    Column("FUND_CODE", String(16), nullable=False),
    Column("FUND_SHORT_NAME", String(256)),
    Column("ANNOUNCE_DATE", Date),
    Column("CHANGE_DATE", Date),
    Column("OUT_MANAGERS", String(500)),
    Column("IN_MANAGERS", String(500)),
    Column("CONFIDENCE", String(8), nullable=False),
    Column("PARSE_NOTE", String(500)),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
    # XBRL 双源扩列(0011 ALTER 追加, 物理列序在 TIMESTAMP 审计列之后):
    # OTHER=三列模型第三列(共同管理/留任共同经理); SOURCE_KIND=XBRL/PDF 解析来源
    # (存量行默认 PDF); XBRL_URL=实例视图 URL(PDF 源行 NULL)。
    Column("OTHER_MANAGERS", String(500)),
    Column("SOURCE_KIND", String(16), nullable=False),
    Column("XBRL_URL", String(500)),
)

# ---------- 申赎状态公告落地表(SubsPipeline 落地;开放/暂停/恢复事件时序,
# 一公告一基金一行;语义不明公告不产行;份额表当前状态快照由 ETL 统一处理层
# 从本表派生, pipeline 不直写快照) ----------

t_subs_ann = Table("eid_fund_subs_ann", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("ANNOUNCE_DETAIL_ID", BIGINT, nullable=False),
    Column("FUND_CODE", String(16), nullable=False),
    Column("FUND_SHORT_NAME", String(256)),
    Column("REPORT_CODE", String(16), nullable=False),
    Column("ACTION_TYPE", String(16), nullable=False),
    Column("ANNOUNCE_DATE", Date),
    Column("EFFECT_DATE", Date),
    Column("MAX_PURCHASE", Numeric(18, 2)),
    Column("CONFIDENCE", String(8), nullable=False),
    Column("PARSE_NOTE", String(500)),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)

# ---------- 通用处理台账(防重复处理记录;扫描侧 LEFT JOIN 只排除 DONE, FAILED 下轮重试) ----------

t_process_log = Table("eid_process_log", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("PROCESS_TYPE", String(32), nullable=False),
    Column("TARGET_ID", String(64), nullable=False),
    Column("STATUS", String(16), nullable=False),
    Column("DETAIL", String(1000)),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)

# ---------- 天天基金网源镜像表(em_ 前缀, 与 eid_* 平级; 0013 DDL 一一对应,
# 列按天天基金网源结构定义, 设计文档 docs/superpowers/specs/2026-12-20-em-fund-source-design.md) ----------

t_em_fund_nav = Table("em_fund_nav", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("FUND_CODE", String(16), nullable=False),
    Column("VAL_DATE", Date, nullable=False),
    Column("FUND_NAME", String(256)),
    Column("UNIT_NAV", Numeric(20, 8)),
    Column("ACC_NAV", Numeric(20, 8)),
    Column("PRE_UNIT_NAV", Numeric(20, 8)),
    Column("PRE_ACC_NAV", Numeric(20, 8)),
    Column("SUBS_STATUS", String(20)),
    Column("REDEEM_STATUS", String(20)),
    Column("PULL_DATE", Date, nullable=False),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)

t_em_fund_div = Table("em_fund_div", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("FUND_CODE", String(16), nullable=False),
    Column("EX_DATE", Date, nullable=False),
    Column("FUND_NAME", String(256)),
    Column("RECORD_DATE", Date),
    Column("PAY_DATE", Date),
    Column("PER_UNIT_DIV", Numeric(20, 8)),
    Column("SOURCE_YEAR", SmallInteger),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)

# ---------- 天天基金网拆分/份额折算表(dt=9 接口, 0015 DDL 一一对应; 分红 dt=8
# 在 em_fund_div, 拆分独立成表) ----------

t_em_fund_split = Table("em_fund_split", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("FUND_CODE", String(16), nullable=False),
    Column("FUND_NAME", String(256)),
    Column("SPLIT_DATE", Date, nullable=False),
    Column("SPLIT_TYPE", String(16), nullable=False),
    Column("SPLIT_RATIO", Numeric(20, 8)),
    Column("EXTRA_TEXT", String(64)),
    Column("SOURCE_YEAR", SmallInteger),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)

# ---------- 任务运行状态表(API 启停任务台账, 0014 DDL 一一对应; task_runner 以
# 本表为单飞行互斥依据: 同名任务同时仅允许一个 running) ----------

t_task_run = Table("t_task_run", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("TASK_NAME", String(64), nullable=False),
    Column("PID", Integer),
    Column("STATUS", String(16), nullable=False),
    Column("EXIT_CODE", Integer),
    Column("STARTED_AT", TIMESTAMP, nullable=False),
    Column("FINISHED_AT", TIMESTAMP),
    Column("LOG_PATH", String(256)),
    Column("PARAMS_JSON", Text),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)
