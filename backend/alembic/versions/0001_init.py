"""11 张 eid_* 表基线

来源:
- 4 张簿记表 (eid_raw_fetch_catalog / eid_crawl_batch / eid_fund_registry / eid_endpoint_health): 计划内提供 DDL
- 7 张业务表 (spec §5.5, docs/superpowers/specs/2026-12-17-eid-fund-data-collection-design.md) 逐字复制

恢复注记: 如果 upgrade 中途失败, MySQL DDL 自动提交, 需手工 drop 已建表后重跑
(drop 顺序见本文件 downgrade)。
"""
from alembic import op

revision = "0001"
down_revision = None

DDL = [
    # ---------- 簿记表 1: 抓取登记 ----------
    """CREATE TABLE `eid_raw_fetch_catalog` (
  `ID`               BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `BATCH_ID`         VARCHAR(32)      NOT NULL COMMENT '采集批次号,逻辑外键→eid_crawl_batch.BATCH_ID',
  `DOMAIN`           VARCHAR(32)      NOT NULL COMMENT '采集域:bulletin_index/document_pdf/xbrl_instance/nav_snapshot/fund_detail/dictionary/misc',
  `ENDPOINT`         VARCHAR(128)     NOT NULL COMMENT '请求端点路径',
  `PARAM_JSON`       TEXT             NULL COMMENT '请求参数原文(JSON)',
  `PARAM_SHA256`     CHAR(64)         NOT NULL COMMENT '请求参数规范化后SHA256',
  `URL`              VARCHAR(512)     NOT NULL COMMENT '完整请求URL',
  `HTTP_STATUS`      SMALLINT         NOT NULL COMMENT 'HTTP状态码',
  `CONTENT_TYPE`     VARCHAR(128)     NULL COMMENT '响应Content-Type',
  `CONTENT_BYTES`    BIGINT           NOT NULL COMMENT '响应体字节数',
  `CONTENT_SHA256`   CHAR(64)         NULL COMMENT '响应体SHA256',
  `RAW_PATH`         VARCHAR(512)     NULL COMMENT 'Raw Zone数据文件相对路径',
  `META_PATH`        VARCHAR(512)     NULL COMMENT 'meta sidecar相对路径',
  `DATA_DATE`        DATE             NULL COMMENT '数据所属日期,下游ETL增量依据',
  `ETL_STATUS`       VARCHAR(16)      NOT NULL DEFAULT 'PENDING' COMMENT '下游消费状态:PENDING/PROCESSED,ETL回写',
  `ETL_PROCESSED_AT` TIMESTAMP        NULL COMMENT 'ETL处理完成时间',
  `FETCHED_AT`       TIMESTAMP        NULL COMMENT '抓取完成时间',
  `ERROR_MSG`        VARCHAR(1024)    NULL COMMENT '失败原因摘要',
  `TIME_ADD`         TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`      TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_DOMAIN_PARAM_BATCH` (`DOMAIN`, `PARAM_SHA256`, `BATCH_ID`),
  KEY `IDX_BATCH_ID` (`BATCH_ID`), KEY `IDX_CONTENT_SHA256` (`CONTENT_SHA256`),
  KEY `IDX_DOMAIN_DATA_DATE` (`DOMAIN`, `DATA_DATE`), KEY `IDX_ETL_STATUS` (`ETL_STATUS`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID原始抓取登记表(Raw Zone文件索引)'""",

    # ---------- 簿记表 2: 批次与断点 ----------
    """CREATE TABLE `eid_crawl_batch` (
  `ID`            BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `BATCH_ID`      VARCHAR(32)      NOT NULL COMMENT '批次号(规则:日期_域_序号,如20261217_nav_snapshot_001)',
  `DOMAIN`        VARCHAR(32)      NOT NULL COMMENT '采集域(枚举同eid_raw_fetch_catalog.DOMAIN)',
  `SCOPE_JSON`    TEXT             NOT NULL COMMENT '范围定义JSON(公告类型x年份切片/日期窗口/instanceid列表等)',
  `SCOPE_SHA256`  CHAR(64)         NOT NULL COMMENT '范围定义SHA256(断点键,同范围重跑复用本行)',
  `PRIORITY`      TINYINT          NOT NULL DEFAULT 100 COMMENT '执行优先级,数值小者先执行',
  `STATUS`        VARCHAR(16)      NOT NULL DEFAULT 'PENDING' COMMENT '批次状态:PENDING待执行/RUNNING执行中/PAUSED已暂停/DONE已完成/FAILED失败',
  `CURSOR_JSON`   TEXT             NULL COMMENT '断点游标JSON(最后页号/最后instanceid等,续采依据)',
  `ROWS_TOTAL`    BIGINT           NULL COMMENT '服务端报告总条数(iTotalDisplayRecords)',
  `ROWS_DONE`     BIGINT           NULL COMMENT '已完成抓取条数',
  `REQUESTS_DONE` INT              NULL COMMENT '已完成HTTP请求数',
  `STARTED_AT`    TIMESTAMP        NULL COMMENT '批次开始时间',
  `FINISHED_AT`   TIMESTAMP        NULL COMMENT '批次结束时间',
  `ERROR_MSG`     VARCHAR(1024)    NULL COMMENT '失败原因摘要',
  `TIME_ADD`      TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`   TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_BATCH_ID` (`BATCH_ID`),
  UNIQUE KEY `UK_DOMAIN_SCOPE` (`DOMAIN`, `SCOPE_SHA256`),
  KEY `IDX_STATUS` (`STATUS`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID采集批次表(任务范围定义+断点游标,支持暂停续采)'""",

    # ---------- 簿记表 3: 基金发现登记 ----------
    """CREATE TABLE `eid_fund_registry` (
  `ID`                BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `EID_FUND_ID`       VARCHAR(16)      NOT NULL COMMENT 'EID平台内部基金ID(fundId/fundidStr),逻辑外键→EID平台基金主键',
  `FUND_CODE`         VARCHAR(16)      NOT NULL COMMENT '基金代码(6位)',
  `FUND_NAME`         VARCHAR(256)     NULL COMMENT '基金简称(发现时快照)',
  `SOURCE_DOMAIN`     VARCHAR(32)      NOT NULL COMMENT '发现来源域(nav_snapshot/bulletin_index/fund_detail)',
  `SOURCE_BATCH_ID`   VARCHAR(32)      NOT NULL COMMENT '发现所在批次号,逻辑外键→eid_crawl_batch.BATCH_ID',
  `DETAIL_LAST_FETCH` DATE             NULL COMMENT '详情页最近抓取日期',
  `TRACK_FLAG`        TINYINT          NOT NULL DEFAULT 1 COMMENT '是否参与周期刷新:1参与/0不参与(如已清盘基金)',
  `TIME_ADD`          TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`       TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_EID_FUND_ID` (`EID_FUND_ID`),
  KEY `IDX_FUND_CODE` (`FUND_CODE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金发现登记表(采集簿记,仅驱动基金遍历与详情页刷新排程)'""",

    # ---------- 簿记表 4: 端点健康 ----------
    """CREATE TABLE `eid_endpoint_health` (
  `ID`                   BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `DOMAIN`               VARCHAR(32)      NOT NULL COMMENT '采集域(枚举同eid_raw_fetch_catalog.DOMAIN)',
  `ENDPOINT`             VARCHAR(128)     NOT NULL COMMENT '端点路径',
  `LAST_SUCCESS_AT`      TIMESTAMP        NULL COMMENT '最近一次成功时间',
  `LAST_FAILURE_AT`      TIMESTAMP        NULL COMMENT '最近一次失败时间',
  `CONSECUTIVE_FAILURES` INT              NOT NULL DEFAULT 0 COMMENT '连续失败次数(成功后清零)',
  `BACKOFF_UNTIL`        TIMESTAMP        NULL COMMENT '退避截止时间(该时间前不再请求此端点)',
  `NOTES`                VARCHAR(512)     NULL COMMENT '备注(异常响应特征/Content-Type说明等)',
  `TIME_ADD`             TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`          TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_DOMAIN_ENDPOINT` (`DOMAIN`, `ENDPOINT`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID端点健康表(限速退避与故障簿记)'""",

    # ---------- 业务表 1: 基金主档 (spec §5.5 逐字) ----------
    """CREATE TABLE `eid_fund_info` (
  `ID`                  BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `EID_FUND_ID`         VARCHAR(16)      NOT NULL COMMENT 'EID平台内部基金ID(fund.idStr),逻辑外键→eid_fund_registry.EID_FUND_ID',
  `FUND_CODE`           VARCHAR(16)      NOT NULL COMMENT '基金代码(6位)',
  `SHORT_NAME`          VARCHAR(256)     NULL COMMENT '基金简称',
  `FULL_NAME`           VARCHAR(512)     NULL COMMENT '基金全称',
  `FUND_TYPE_CODE`      VARCHAR(16)      NULL COMMENT '基金类型代码(fundType.code:6020-6010股票型/6020-6040混合型等9类)',
  `FUND_TYPE_NAME`      VARCHAR(64)      NULL COMMENT '基金类型名称',
  `OPERATION_TYPE_CODE` VARCHAR(16)      NULL COMMENT '运作方式代码(operationType.code)',
  `OPERATION_TYPE_NAME` VARCHAR(64)      NULL COMMENT '运作方式名称(开放式/封闭式等)',
  `FOUND_DATE`          DATE             NULL COMMENT '基金成立日(合同生效日,fund.foundDate)',
  `ORGAN_NAME`          VARCHAR(256)     NULL COMMENT '管理人简称(organName)',
  `CUSTODIAN_NAME`      VARCHAR(256)     NULL COMMENT '托管人名称(来自详情页)',
  `MGMT_FEE_RATE`       DECIMAL(10,6)    NULL COMMENT '管理费年费率(%),来自详情页解析',
  `CUSTODY_FEE_RATE`    DECIMAL(10,6)    NULL COMMENT '托管费年费率(%),来自详情页解析',
  `SALES_FEE_RATE`      DECIMAL(10,6)    NULL COMMENT '销售服务费年费率(%),货基/债基适用,来自详情页解析',
  `MANAGER_NAME`        VARCHAR(256)     NULL COMMENT '现任基金经理(详情页文本,多人逗号分隔)',
  `INFO_STATUS`         VARCHAR(16)      NOT NULL DEFAULT 'SKELETON' COMMENT '信息完整度:SKELETON骨架(仅代码/简称,来自净值快照引导)/FULL已补齐(详情页解析后置为FULL)',
  `TIME_ADD`            TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`         TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_EID_FUND_ID` (`EID_FUND_ID`),
  KEY `IDX_FUND_CODE` (`FUND_CODE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金主档表(净值快照+详情页合并刷新,供下游ETL合入master)'""",

    # ---------- 业务表 2: 基金净值 (spec §5.5 逐字) ----------
    """CREATE TABLE `eid_fund_nav` (
  `ID`             BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `EID_FUND_ID`    VARCHAR(16)      NOT NULL COMMENT 'EID平台内部基金ID(fund.idStr),逻辑外键→eid_fund_info.EID_FUND_ID',
  `FUND_CODE`      VARCHAR(16)      NOT NULL COMMENT '基金代码',
  `CLASS_CODE`     VARCHAR(16)      NOT NULL DEFAULT '-' COMMENT '份额等级代码(classification.code如2030-1030;无份额分级置-)',
  `VALUATION_DATE` DATE             NOT NULL COMMENT '净值估值日',
  `SHARE_NAV`      DECIMAL(20,8)    NULL COMMENT '单位净值(shareNetValue)',
  `TOTAL_NAV`      DECIMAL(20,8)    NULL COMMENT '累计净值(totalNetValue)',
  `ASSET_NAV`      DECIMAL(20,4)    NULL COMMENT '资产净值(日频规模;计量单位以平台原始值为准,冒烟时核实,部分基金为空)',
  `GAIN_PER`       DECIMAL(12,6)    NULL COMMENT '日增长率%(gainPer)',
  `GAIN_PER_WAN`   DECIMAL(20,8)    NULL COMMENT '万份收益(货币基金,gainPerWan)',
  `SEVEN_DAY_YIELD` DECIMAL(12,6)   NULL COMMENT '7日年化收益率%(货币基金,yearSevenDayYieldRate)',
  `UPLOAD_DATE`    DATE             NULL COMMENT '披露日期(uploadDate)',
  `FETCH_ID`       BIGINT UNSIGNED  NOT NULL COMMENT '来源抓取记录,逻辑外键→eid_raw_fetch_catalog.ID(审计溯源)',
  `TIME_ADD`       TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`    TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_FUND_CLASS_DATE` (`EID_FUND_ID`, `CLASS_CODE`, `VALUATION_DATE`),
  KEY `IDX_VALUATION_DATE` (`VALUATION_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金净值表(每日增量,含资产净值规模与货币基金收益指标)'""",

    # ---------- 业务表 3: 公告明细 (spec §5.5 逐字) ----------
    """CREATE TABLE `eid_bulletin` (
  `ID`                   BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `UPLOAD_INFO_DETAIL_ID` BIGINT UNSIGNED NOT NULL COMMENT '平台披露明细ID(平台侧唯一,本表业务主键)',
  `UPLOAD_INFO_ID`       BIGINT UNSIGNED  NULL COMMENT '平台披露批次ID(PDF行的instanceid,PDF下载入参)',
  `XBRL_INSTANCE_ID`     BIGINT UNSIGNED  NULL COMMENT 'XBRL实例ID(tableName≠PDF行的idStr,XBRL视图入参)',
  `FUND_ID`              VARCHAR(16)      NULL COMMENT 'EID基金ID,逻辑外键→eid_fund_info(公司级公告可为空)',
  `FUND_CODE`            VARCHAR(16)      NULL COMMENT '基金代码(公司级公告为空)',
  `FUND_SHORT_NAME`      VARCHAR(256)     NULL COMMENT '基金简称',
  `ORGAN_NAME`           VARCHAR(256)     NULL COMMENT '管理人简称',
  `REPORT_CODE`          VARCHAR(16)      NOT NULL COMMENT '公告类型代码(FB030030/FC100050等127类,字典见dictionary域)',
  `REPORT_NAME`          VARCHAR(512)     NOT NULL COMMENT '公告标题',
  `REPORT_DESC`          VARCHAR(128)     NULL COMMENT '公告类型描述(如第三季度报告)',
  `REPORT_YEAR`          VARCHAR(8)       NULL COMMENT '报告年度',
  `UPLOAD_DATE`          DATE             NULL COMMENT '平台上传日期(本表数据日期,ETL增量依据)',
  `REPORT_SEND_DATE`     DATE             NULL COMMENT '公告发布日期',
  `TABLE_NAME`           VARCHAR(8)       NULL COMMENT '载体类型:PDF/XBRL',
  `CORRECTIONS_NUM`      INT              NOT NULL DEFAULT 0 COMMENT '更正次数(>0表示存在更正公告,择新逻辑归ETL)',
  `PDF_PATH`             VARCHAR(512)     NULL COMMENT 'Raw Zone PDF文件相对路径(下载成功后回填)',
  `XBRL_PATH`            VARCHAR(512)     NULL COMMENT 'Raw Zone XBRL视图文件相对路径(XBRL行,抓取成功后回填)',
  `FETCH_ID`             BIGINT UNSIGNED  NULL COMMENT '索引来源抓取记录,逻辑外键→eid_raw_fetch_catalog.ID',
  `TIME_ADD`             TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`          TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_UPLOAD_INFO_DETAIL_ID` (`UPLOAD_INFO_DETAIL_ID`),
  KEY `IDX_REPORT_CODE_DATE` (`REPORT_CODE`, `UPLOAD_DATE`),
  KEY `IDX_FUND_CODE` (`FUND_CODE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID公告明细表(全类型公告+PDF/XBRL文件索引,事件表与ETL的来源)'""",

    # ---------- 业务表 4: 经理变更事件 (spec §5.5 逐字) ----------
    """CREATE TABLE `eid_event_manager` (
  `ID`                 BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `ANNOUNCE_DETAIL_ID` BIGINT UNSIGNED  NOT NULL COMMENT '来源公告明细ID,逻辑外键→eid_bulletin.UPLOAD_INFO_DETAIL_ID',
  `EID_FUND_ID`        VARCHAR(16)      NULL COMMENT 'EID基金ID,逻辑外键→eid_fund_info.EID_FUND_ID',
  `FUND_CODE`          VARCHAR(16)      NULL COMMENT '基金代码',
  `FUND_SHORT_NAME`    VARCHAR(256)     NULL COMMENT '基金简称(公告标题中提取)',
  `CHANGE_TYPE`        VARCHAR(16)      NOT NULL COMMENT '变动类型:新任/离任/增聘/解聘/其他',
  `MANAGER_NAME`       VARCHAR(128)     NOT NULL COMMENT '基金经理姓名',
  `CHANGE_DATE`        DATE             NULL COMMENT '变动日期(公告披露的变动/生效日期)',
  `CONFIDENCE`         VARCHAR(8)       NOT NULL DEFAULT 'LOW' COMMENT '解析置信度:HIGH标题规则命中/MEDIUM正文正则/LOW待人工复核',
  `PARSE_NOTE`         VARCHAR(256)     NULL COMMENT '解析备注(命中规则名/上下文片段)',
  `TIME_ADD`           TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`        TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_ANNOUNCE_MANAGER_TYPE` (`ANNOUNCE_DETAIL_ID`, `MANAGER_NAME`, `CHANGE_TYPE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金经理变更事件表(FC100050公告解析,低置信度留人工复核)'""",

    # ---------- 业务表 5: 费率变更事件 (spec §5.5 逐字) ----------
    """CREATE TABLE `eid_event_fee` (
  `ID`                 BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `ANNOUNCE_DETAIL_ID` BIGINT UNSIGNED  NOT NULL COMMENT '来源公告明细ID,逻辑外键→eid_bulletin.UPLOAD_INFO_DETAIL_ID',
  `EID_FUND_ID`        VARCHAR(16)      NULL COMMENT 'EID基金ID,逻辑外键→eid_fund_info.EID_FUND_ID',
  `FUND_CODE`          VARCHAR(16)      NULL COMMENT '基金代码',
  `FUND_SHORT_NAME`    VARCHAR(256)     NULL COMMENT '基金简称(公告标题中提取)',
  `FEE_TYPE`           VARCHAR(16)      NOT NULL COMMENT '费用类型:管理费/托管费/销售服务费/申购费/赎回费/认购费/其他',
  `OLD_RATE`           DECIMAL(12,6)    NULL COMMENT '变更前费率(%),正文无法提取时为空',
  `NEW_RATE`           DECIMAL(12,6)    NULL COMMENT '变更后费率(%)',
  `EFFECT_DATE`        DATE             NULL COMMENT '生效日期',
  `CONFIDENCE`         VARCHAR(8)       NOT NULL DEFAULT 'LOW' COMMENT '解析置信度:HIGH标题规则命中/MEDIUM正文正则/LOW待人工复核',
  `PARSE_NOTE`         VARCHAR(256)     NULL COMMENT '解析备注(命中规则名/上下文片段)',
  `TIME_ADD`           TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`        TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_ANNOUNCE_FEE_TYPE` (`ANNOUNCE_DETAIL_ID`, `FEE_TYPE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID费率变更事件表(FC140010公告解析,低置信度留人工复核)'""",

    # ---------- 业务表 6: 分红事件 (spec §5.5 逐字) ----------
    """CREATE TABLE `eid_event_dividend` (
  `ID`                 BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `ANNOUNCE_DETAIL_ID` BIGINT UNSIGNED  NOT NULL DEFAULT 0 COMMENT '来源公告明细ID,逻辑外键→eid_bulletin.UPLOAD_INFO_DETAIL_ID;0表示非公告来源(如getDividendInfo接口)',
  `SOURCE_TYPE`        VARCHAR(16)      NOT NULL DEFAULT 'ANNOUNCE' COMMENT '记录来源:ANNOUNCE公告解析/DIVAPI getDividendInfo结构化接口',
  `EID_FUND_ID`        VARCHAR(16)      NOT NULL COMMENT 'EID基金ID,逻辑外键→eid_fund_info.EID_FUND_ID',
  `FUND_CODE`          VARCHAR(16)      NOT NULL COMMENT '基金代码',
  `FUND_SHORT_NAME`    VARCHAR(256)     NULL COMMENT '基金简称',
  `DIVIDEND_TYPE`      VARCHAR(16)      NOT NULL DEFAULT 'CASH' COMMENT '分红类型:CASH现金分红/REINVEST红利再投资/货币收益支付(FC130060)',
  `RECORD_DATE`        DATE             NULL COMMENT '权益登记日',
  `EX_DATE`            DATE             NOT NULL DEFAULT '1000-01-01' COMMENT '除息日(未解析到时置1000-01-01占位以保唯一键有效)',
  `PAY_DATE`           DATE             NULL COMMENT '派息日/收益发放日',
  `PER_UNIT_AMOUNT`    DECIMAL(20,10)   NULL COMMENT '每份派息金额(元/份)',
  `CONFIDENCE`         VARCHAR(8)       NOT NULL DEFAULT 'LOW' COMMENT '解析置信度:HIGH接口直取/MEDIUM公告正文解析/LOW待人工复核',
  `PARSE_NOTE`         VARCHAR(256)     NULL COMMENT '解析备注(命中规则/上下文片段)',
  `TIME_ADD`           TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`        TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_SRC_ANNOUNCE_FUND_DATE` (`SOURCE_TYPE`, `ANNOUNCE_DETAIL_ID`, `EID_FUND_ID`, `EX_DATE`),
  KEY `IDX_FUND_CODE` (`FUND_CODE`),
  KEY `IDX_EX_DATE` (`EX_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金分红事件表(FC130050/FC130060公告解析+getDividendInfo接口,回测复权依据)'""",

    # ---------- 业务表 7: 份额拆分/折算事件 (spec §5.5 逐字) ----------
    """CREATE TABLE `eid_event_split` (
  `ID`                 BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `ANNOUNCE_DETAIL_ID` BIGINT UNSIGNED  NOT NULL COMMENT '来源公告明细ID,逻辑外键→eid_bulletin.UPLOAD_INFO_DETAIL_ID',
  `EID_FUND_ID`        VARCHAR(16)      NOT NULL COMMENT 'EID基金ID,逻辑外键→eid_fund_info.EID_FUND_ID',
  `FUND_CODE`          VARCHAR(16)      NOT NULL COMMENT '基金代码',
  `FUND_SHORT_NAME`    VARCHAR(256)     NULL COMMENT '基金简称',
  `ACTION_TYPE`        VARCHAR(16)      NOT NULL COMMENT '动作类型:SPLIT份额拆分/CONVERT份额折算/OTHER份额变更',
  `SPLIT_RATIO`        DECIMAL(20,10)   NULL COMMENT '拆分/折算比例(1份拆2.5份记2.5;方向语义在PARSE_NOTE说明)',
  `BASE_DATE`          DATE             NULL COMMENT '基准日(权益登记/折算基准日)',
  `EFFECT_DATE`        DATE             NOT NULL DEFAULT '1000-01-01' COMMENT '生效日(未解析到时置1000-01-01占位以保唯一键有效)',
  `CONFIDENCE`         VARCHAR(8)       NOT NULL DEFAULT 'LOW' COMMENT '解析置信度:HIGH/MEDIUM/LOW待人工复核',
  `PARSE_NOTE`         VARCHAR(256)     NULL COMMENT '解析备注(比例方向/上下文片段)',
  `TIME_ADD`           TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`        TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_ANNOUNCE_FUND_ACTION` (`ANNOUNCE_DETAIL_ID`, `EID_FUND_ID`, `ACTION_TYPE`, `EFFECT_DATE`),
  KEY `IDX_FUND_CODE` (`FUND_CODE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金份额拆分折算事件表(FC200040等公告解析,份额口径调整依据)'""",
]


def upgrade() -> None:
    for sql in DDL:
        op.execute(sql)


def downgrade() -> None:
    for name in ["eid_event_split", "eid_event_dividend", "eid_event_fee", "eid_event_manager",
                 "eid_bulletin", "eid_fund_nav", "eid_fund_info", "eid_endpoint_health",
                 "eid_fund_registry", "eid_crawl_batch", "eid_raw_fetch_catalog"]:
        op.execute(f"DROP TABLE IF EXISTS `{name}`")
