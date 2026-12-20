-- ============================================================================
-- funddm 全库表结构 DDL(由 dev 库实况 SHOW CREATE TABLE 导出)
-- 生成时间: 2026-12-20  |  数据库: funddm  |  表数: 23
-- 说明: 纯建表脚本(不含 DROP/不含数据/不含 AUTO_INCREMENT 计数器);
--       权威来源为 alembic 迁移(0001-0013)+sql/ 手工表+pimco_trial exec_ddl+部署流; 本文件仅供全量查阅/环境比对。
-- ============================================================================


-- ----------------------------------------------------------------------------
-- eid_bulletin
-- ----------------------------------------------------------------------------
CREATE TABLE `eid_bulletin` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `UPLOAD_INFO_DETAIL_ID` bigint unsigned NOT NULL COMMENT '平台披露明细ID(平台侧唯一,本表业务主键)',
  `UPLOAD_INFO_ID` bigint unsigned DEFAULT NULL COMMENT '平台披露批次ID(PDF行的instanceid,PDF下载入参)',
  `XBRL_INSTANCE_ID` bigint unsigned DEFAULT NULL COMMENT 'XBRL实例ID(tableName≠PDF行的idStr,XBRL视图入参)',
  `FUND_ID` varchar(16) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT 'EID基金ID,逻辑外键→eid_fund_info(公司级公告可为空)',
  `FUND_CODE` varchar(16) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '基金代码(公司级公告为空)',
  `FUND_SHORT_NAME` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '基金简称',
  `ORGAN_NAME` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '管理人简称',
  `REPORT_CODE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT '公告类型代码(FB030030/FC100050等127类,字典见dictionary域)',
  `REPORT_NAME` varchar(512) COLLATE utf8mb4_general_ci NOT NULL COMMENT '公告标题',
  `REPORT_DESC` varchar(128) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '公告类型描述(如第三季度报告)',
  `REPORT_YEAR` varchar(8) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '报告年度',
  `UPLOAD_DATE` date DEFAULT NULL COMMENT '平台上传日期(本表数据日期,ETL增量依据)',
  `REPORT_SEND_DATE` date DEFAULT NULL COMMENT '公告发布日期',
  `TABLE_NAME` varchar(8) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '载体类型:PDF/XBRL',
  `CORRECTIONS_NUM` int NOT NULL DEFAULT '0' COMMENT '更正次数(>0表示存在更正公告,择新逻辑归ETL)',
  `PDF_PATH` varchar(512) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT 'Raw Zone PDF文件相对路径(下载成功后回填)',
  `XBRL_PATH` varchar(512) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT 'Raw Zone XBRL视图文件相对路径(XBRL行,抓取成功后回填)',
  `FETCH_ID` bigint unsigned DEFAULT NULL COMMENT '索引来源抓取记录,逻辑外键→eid_raw_fetch_catalog.ID',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_UPLOAD_INFO_DETAIL_ID` (`UPLOAD_INFO_DETAIL_ID`),
  KEY `IDX_REPORT_CODE_DATE` (`REPORT_CODE`,`UPLOAD_DATE`),
  KEY `IDX_FUND_CODE` (`FUND_CODE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID公告明细表(全类型公告+PDF/XBRL文件索引,事件表与ETL的来源)';

-- ----------------------------------------------------------------------------
-- eid_crawl_batch
-- ----------------------------------------------------------------------------
CREATE TABLE `eid_crawl_batch` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `BATCH_ID` varchar(32) COLLATE utf8mb4_general_ci NOT NULL COMMENT '批次号(规则:日期_域_序号,如20261217_nav_snapshot_001)',
  `DOMAIN` varchar(32) COLLATE utf8mb4_general_ci NOT NULL COMMENT '采集域(枚举同eid_raw_fetch_catalog.DOMAIN)',
  `SCOPE_JSON` text COLLATE utf8mb4_general_ci NOT NULL COMMENT '范围定义JSON(公告类型x年份切片/日期窗口/instanceid列表等)',
  `SCOPE_SHA256` char(64) COLLATE utf8mb4_general_ci NOT NULL COMMENT '范围定义SHA256(断点键,同范围重跑复用本行)',
  `PRIORITY` tinyint NOT NULL DEFAULT '100' COMMENT '执行优先级,数值小者先执行',
  `STATUS` varchar(16) COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'PENDING' COMMENT '批次状态:PENDING待执行/RUNNING执行中/PAUSED已暂停/DONE已完成/FAILED失败',
  `CURSOR_JSON` text COLLATE utf8mb4_general_ci COMMENT '断点游标JSON(最后页号/最后instanceid等,续采依据)',
  `ROWS_TOTAL` bigint DEFAULT NULL COMMENT '服务端报告总条数(iTotalDisplayRecords)',
  `ROWS_DONE` bigint DEFAULT NULL COMMENT '已完成抓取条数',
  `REQUESTS_DONE` int DEFAULT NULL COMMENT '已完成HTTP请求数',
  `STARTED_AT` timestamp NULL DEFAULT NULL COMMENT '批次开始时间',
  `FINISHED_AT` timestamp NULL DEFAULT NULL COMMENT '批次结束时间',
  `ERROR_MSG` varchar(1024) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '失败原因摘要',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_BATCH_ID` (`BATCH_ID`),
  UNIQUE KEY `UK_DOMAIN_SCOPE` (`DOMAIN`,`SCOPE_SHA256`),
  KEY `IDX_STATUS` (`STATUS`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID采集批次表(任务范围定义+断点游标,支持暂停续采)';

-- ----------------------------------------------------------------------------
-- eid_endpoint_health
-- ----------------------------------------------------------------------------
CREATE TABLE `eid_endpoint_health` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `DOMAIN` varchar(32) COLLATE utf8mb4_general_ci NOT NULL COMMENT '采集域(枚举同eid_raw_fetch_catalog.DOMAIN)',
  `ENDPOINT` varchar(128) COLLATE utf8mb4_general_ci NOT NULL COMMENT '端点路径',
  `LAST_SUCCESS_AT` timestamp NULL DEFAULT NULL COMMENT '最近一次成功时间',
  `LAST_FAILURE_AT` timestamp NULL DEFAULT NULL COMMENT '最近一次失败时间',
  `CONSECUTIVE_FAILURES` int NOT NULL DEFAULT '0' COMMENT '连续失败次数(成功后清零)',
  `BACKOFF_UNTIL` timestamp NULL DEFAULT NULL COMMENT '退避截止时间(该时间前不再请求此端点)',
  `NOTES` varchar(512) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '备注(异常响应特征/Content-Type说明等)',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_DOMAIN_ENDPOINT` (`DOMAIN`,`ENDPOINT`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID端点健康表(限速退避与故障簿记)';

-- ----------------------------------------------------------------------------
-- eid_event_dividend
-- ----------------------------------------------------------------------------
CREATE TABLE `eid_event_dividend` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `ANNOUNCE_DETAIL_ID` bigint unsigned NOT NULL DEFAULT '0' COMMENT '来源公告明细ID,逻辑外键→eid_bulletin.UPLOAD_INFO_DETAIL_ID;0表示非公告来源(如getDividendInfo接口)',
  `SOURCE_TYPE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'ANNOUNCE' COMMENT '记录来源:ANNOUNCE公告解析/DIVAPI getDividendInfo结构化接口',
  `EID_FUND_ID` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT 'EID基金ID,逻辑外键→eid_fund_info.EID_FUND_ID',
  `FUND_CODE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT '基金代码',
  `FUND_SHORT_NAME` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '基金简称',
  `DIVIDEND_TYPE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'CASH' COMMENT '分红类型:CASH现金分红/REINVEST红利再投资/货币收益支付(FC130060)',
  `RECORD_DATE` date DEFAULT NULL COMMENT '权益登记日',
  `EX_DATE` date NOT NULL DEFAULT '1000-01-01' COMMENT '除息日(未解析到时置1000-01-01占位以保唯一键有效)',
  `PAY_DATE` date DEFAULT NULL COMMENT '派息日/收益发放日',
  `PER_UNIT_AMOUNT` decimal(20,10) DEFAULT NULL COMMENT '每份派息金额(元/份)',
  `CONFIDENCE` varchar(8) COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'LOW' COMMENT '解析置信度:HIGH接口直取/MEDIUM公告正文解析/LOW待人工复核',
  `PARSE_NOTE` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '解析备注(命中规则/上下文片段)',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_SRC_ANNOUNCE_FUND_DATE` (`SOURCE_TYPE`,`ANNOUNCE_DETAIL_ID`,`EID_FUND_ID`,`EX_DATE`,`FUND_CODE`),
  KEY `IDX_FUND_CODE` (`FUND_CODE`),
  KEY `IDX_EX_DATE` (`EX_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金分红事件表(FC130050/FC130060公告解析+getDividendInfo接口,回测复权依据)';

-- ----------------------------------------------------------------------------
-- eid_event_fee
-- ----------------------------------------------------------------------------
CREATE TABLE `eid_event_fee` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `ANNOUNCE_DETAIL_ID` bigint unsigned NOT NULL COMMENT '来源公告明细ID,逻辑外键→eid_bulletin.UPLOAD_INFO_DETAIL_ID',
  `EID_FUND_ID` varchar(16) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT 'EID基金ID,逻辑外键→eid_fund_info.EID_FUND_ID',
  `FUND_CODE` varchar(16) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '基金代码',
  `FUND_SHORT_NAME` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '基金简称(公告标题中提取)',
  `FEE_TYPE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT '费用类型:管理费/托管费/销售服务费/申购费/赎回费/认购费/其他',
  `OLD_RATE` decimal(12,6) DEFAULT NULL COMMENT '变更前费率(%),正文无法提取时为空',
  `NEW_RATE` decimal(12,6) DEFAULT NULL COMMENT '变更后费率(%)',
  `EFFECT_DATE` date DEFAULT NULL COMMENT '生效日期',
  `CONFIDENCE` varchar(8) COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'LOW' COMMENT '解析置信度:HIGH标题规则命中/MEDIUM正文正则/LOW待人工复核',
  `PARSE_NOTE` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '解析备注(命中规则名/上下文片段)',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_ANNOUNCE_FEE_TYPE` (`ANNOUNCE_DETAIL_ID`,`FEE_TYPE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID费率变更事件表(FC140010公告解析,低置信度留人工复核)';

-- ----------------------------------------------------------------------------
-- eid_event_manager
-- ----------------------------------------------------------------------------
CREATE TABLE `eid_event_manager` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `ANNOUNCE_DETAIL_ID` bigint unsigned NOT NULL COMMENT '来源公告明细ID,逻辑外键→eid_bulletin.UPLOAD_INFO_DETAIL_ID',
  `EID_FUND_ID` varchar(16) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT 'EID基金ID,逻辑外键→eid_fund_info.EID_FUND_ID',
  `FUND_CODE` varchar(16) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '基金代码',
  `FUND_SHORT_NAME` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '基金简称(公告标题中提取)',
  `CHANGE_TYPE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT '变动类型:新任/离任/增聘/解聘/其他',
  `MANAGER_NAME` varchar(128) COLLATE utf8mb4_general_ci NOT NULL COMMENT '基金经理姓名',
  `CHANGE_DATE` date DEFAULT NULL COMMENT '变动日期(公告披露的变动/生效日期)',
  `CONFIDENCE` varchar(8) COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'LOW' COMMENT '解析置信度:HIGH标题规则命中/MEDIUM正文正则/LOW待人工复核',
  `PARSE_NOTE` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '解析备注(命中规则名/上下文片段)',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_ANNOUNCE_MANAGER_TYPE` (`ANNOUNCE_DETAIL_ID`,`MANAGER_NAME`,`CHANGE_TYPE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金经理变更事件表(FC100050公告解析,低置信度留人工复核)';

-- ----------------------------------------------------------------------------
-- eid_event_split
-- ----------------------------------------------------------------------------
CREATE TABLE `eid_event_split` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `ANNOUNCE_DETAIL_ID` bigint unsigned NOT NULL COMMENT '来源公告明细ID,逻辑外键→eid_bulletin.UPLOAD_INFO_DETAIL_ID',
  `EID_FUND_ID` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT 'EID基金ID,逻辑外键→eid_fund_info.EID_FUND_ID',
  `FUND_CODE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT '基金代码',
  `FUND_SHORT_NAME` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '基金简称',
  `ACTION_TYPE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT '动作类型:SPLIT份额拆分/CONVERT份额折算/OTHER份额变更',
  `SPLIT_RATIO` decimal(20,10) DEFAULT NULL COMMENT '拆分/折算比例(1份拆2.5份记2.5;方向语义在PARSE_NOTE说明)',
  `BASE_DATE` date DEFAULT NULL COMMENT '基准日(权益登记/折算基准日)',
  `EFFECT_DATE` date NOT NULL DEFAULT '1000-01-01' COMMENT '生效日(未解析到时置1000-01-01占位以保唯一键有效)',
  `CONFIDENCE` varchar(8) COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'LOW' COMMENT '解析置信度:HIGH/MEDIUM/LOW待人工复核',
  `PARSE_NOTE` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '解析备注(比例方向/上下文片段)',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_ANNOUNCE_FUND_ACTION` (`ANNOUNCE_DETAIL_ID`,`EID_FUND_ID`,`ACTION_TYPE`,`EFFECT_DATE`),
  KEY `IDX_FUND_CODE` (`FUND_CODE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金份额拆分折算事件表(FC200040等公告解析,份额口径调整依据)';

-- ----------------------------------------------------------------------------
-- eid_fund_info
-- ----------------------------------------------------------------------------
CREATE TABLE `eid_fund_info` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `EID_FUND_ID` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT 'EID平台内部基金ID(fund.idStr),逻辑外键→eid_fund_registry.EID_FUND_ID',
  `FUND_CODE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT '基金代码(6位)',
  `SHORT_NAME` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '基金简称',
  `FULL_NAME` varchar(512) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '基金全称',
  `FUND_TYPE_CODE` varchar(16) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '基金类型代码(fundType.code:6020-6010股票型/6020-6040混合型等9类)',
  `FUND_TYPE_NAME` varchar(64) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '基金类型名称',
  `OPERATION_TYPE_CODE` varchar(16) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '运作方式代码(operationType.code)',
  `OPERATION_TYPE_NAME` varchar(64) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '运作方式名称(开放式/封闭式等)',
  `FOUND_DATE` date DEFAULT NULL COMMENT '基金成立日(合同生效日,fund.foundDate)',
  `ORGAN_NAME` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '管理人简称(organName)',
  `CUSTODIAN_NAME` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '托管人名称(来自详情页)',
  `MGMT_FEE_RATE` decimal(10,6) DEFAULT NULL COMMENT '管理费年费率(%),来自详情页解析',
  `CUSTODY_FEE_RATE` decimal(10,6) DEFAULT NULL COMMENT '托管费年费率(%),来自详情页解析',
  `SALES_FEE_RATE` decimal(10,6) DEFAULT NULL COMMENT '销售服务费年费率(%),货基/债基适用,来自详情页解析',
  `MANAGER_NAME` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '现任基金经理(详情页文本,多人逗号分隔)',
  `INFO_STATUS` varchar(16) COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'SKELETON' COMMENT '信息完整度:SKELETON骨架(仅代码/简称,来自净值快照引导)/FULL已补齐(详情页解析后置为FULL)',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  `OPERATION_MODE` varchar(30) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '运作方式(概要:普通开放式等)',
  `OPEN_FREQ` varchar(30) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '开放频率(概要:每个开放日等)',
  `CURRENCY` char(3) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '交易币种(概要:人民币等)',
  `BENCHMARK` varchar(500) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '业绩比较基准原文(概要解析)',
  `INVESTMENT_OBJECTIVE` varchar(2000) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '投资目标原文(概要解析)',
  `INVESTMENT_SCOPE` varchar(2000) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '投资范围原文(概要解析)',
  `INVESTMENT_STRATEGY` varchar(2000) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '主要投资策略原文(概要解析)',
  `RISK_PROFILE` varchar(500) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '风险收益特征原文(概要解析)',
  `GAIYAO_DATE` date DEFAULT NULL COMMENT '概要编制/更新日期(字段新鲜度)',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_EID_FUND_ID` (`EID_FUND_ID`),
  KEY `IDX_FUND_CODE` (`FUND_CODE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金主档表(净值快照+详情页合并刷新,供下游ETL合入master)';

-- ----------------------------------------------------------------------------
-- eid_fund_manager_change_ann
-- ----------------------------------------------------------------------------
CREATE TABLE `eid_fund_manager_change_ann` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `ANNOUNCE_DETAIL_ID` bigint unsigned NOT NULL COMMENT '公告明细ID(逻辑外键→eid_bulletin.UPLOAD_INFO_DETAIL_ID)',
  `FUND_CODE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT '基金代码(份额级)',
  `FUND_SHORT_NAME` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '基金简称(公告标题提取)',
  `ANNOUNCE_DATE` date DEFAULT NULL COMMENT '公告上传日期',
  `CHANGE_DATE` date DEFAULT NULL COMMENT '变更生效日期(公告正文解析:自X日起/生效日期;未解析到为NULL)',
  `OUT_MANAGERS` varchar(500) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '离任基金经理(顿号分隔多人;纯增聘公告为NULL)',
  `IN_MANAGERS` varchar(500) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '新任基金经理(顿号分隔多人;纯离任公告为NULL)',
  `CONFIDENCE` varchar(8) COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'LOW' COMMENT '解析置信度:HIGH标题+正文双命中/MEDIUM正文单命中/LOW仅标题',
  `PARSE_NOTE` varchar(500) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '解析备注(命中的规则名/上下文)',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  `OTHER_MANAGERS` varchar(500) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '其他基金经理(留任共同经理,顿号分隔;概要/XBRL三列模型的第三列)',
  `SOURCE_KIND` varchar(16) COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'PDF' COMMENT '解析来源:XBRL结构化HTML/PDF文本(过渡期双源)',
  `XBRL_URL` varchar(500) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT 'XBRL HTML的URL或instance_html_view入参',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_ANN_FUND` (`ANNOUNCE_DETAIL_ID`,`FUND_CODE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金经理变更公告解析表(一公告一基金一行,离任/新任多值顿号分隔)';

-- ----------------------------------------------------------------------------
-- eid_fund_manager_info
-- ----------------------------------------------------------------------------
CREATE TABLE `eid_fund_manager_info` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `NAME` varchar(100) COLLATE utf8mb4_general_ci NOT NULL COMMENT '经理姓名(来自FC100050变更公告解析,EID唯一可用来源)',
  `FIRST_SEEN_SOURCE` varchar(32) COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'FC100050' COMMENT '首次发现来源公告类型码',
  `FIRST_SEEN_DATE` date DEFAULT NULL COMMENT '首次发现日期',
  `GENDER` char(1) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '性别:M男/F女——EID无源,恒NULL,用户ETL从其他数据源补齐',
  `BIRTH_YEAR` smallint DEFAULT NULL COMMENT '出生年份——EID无源,恒NULL,用户ETL补齐',
  `EDUCATION` varchar(30) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '学历——EID无源,恒NULL,用户ETL补齐',
  `BIO` varchar(4000) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '个人简介——EID无源,恒NULL,用户ETL补齐',
  `CAREER_START_DATE` date DEFAULT NULL COMMENT '首次担任基金经理日期——可由任职表派生,ETL侧计算',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_NAME` (`NAME`),
  KEY `IDX_FIRST_SEEN_DATE` (`FIRST_SEEN_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金经理人员落地表(原样,人员属性EID无源为占位NULL)';

-- ----------------------------------------------------------------------------
-- eid_fund_mgmt_company
-- ----------------------------------------------------------------------------
CREATE TABLE `eid_fund_mgmt_company` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `COMPANY_CODE` varchar(20) COLLATE utf8mb4_general_ci NOT NULL COMMENT 'EID公司代码(公告端点row.code,如71510000)',
  `FULLNAME` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '公司全称(公告端点row.name,原样)',
  `FIRST_SEEN_DATE` date DEFAULT NULL COMMENT '首次发现日期',
  `INCEPT_DATE` date DEFAULT NULL COMMENT '公司成立日期——EID公司页无此字段,恒NULL,用户ETL从其他源补齐',
  `REG_CAPITAL` decimal(18,2) DEFAULT NULL COMMENT '注册资本(万元)——EID无源,恒NULL,用户ETL补齐',
  `LEGAL_REP` varchar(100) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '法定代表人——EID无源,恒NULL,用户ETL补齐',
  `WEBSITE` varchar(200) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '公司官网——EID无源,恒NULL,用户ETL补齐',
  `ADDRESS` varchar(200) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '办公地址——EID无源,恒NULL,用户ETL补齐',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_COMPANY_CODE` (`COMPANY_CODE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金管理公司落地表(原样名单+属性占位NULL)';

-- ----------------------------------------------------------------------------
-- eid_fund_nav
-- ----------------------------------------------------------------------------
CREATE TABLE `eid_fund_nav` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `EID_FUND_ID` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT 'EID平台内部基金ID(fund.idStr),逻辑外键→eid_fund_info.EID_FUND_ID',
  `FUND_CODE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT '基金代码',
  `CLASS_CODE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '-' COMMENT '份额等级代码(classification.code如2030-1030;无份额分级置-)',
  `VALUATION_DATE` date NOT NULL COMMENT '净值估值日',
  `SHARE_NAV` decimal(20,8) DEFAULT NULL COMMENT '单位净值(shareNetValue)',
  `TOTAL_NAV` decimal(20,8) DEFAULT NULL COMMENT '累计净值(totalNetValue)',
  `ASSET_NAV` decimal(20,4) DEFAULT NULL COMMENT '资产净值(日频规模;计量单位以平台原始值为准,冒烟时核实,部分基金为空)',
  `GAIN_PER` decimal(12,6) DEFAULT NULL COMMENT '日增长率%(gainPer)',
  `GAIN_PER_WAN` decimal(20,8) DEFAULT NULL COMMENT '万份收益(货币基金,gainPerWan)',
  `SEVEN_DAY_YIELD` decimal(12,6) DEFAULT NULL COMMENT '7日年化收益率%(货币基金,yearSevenDayYieldRate)',
  `UPLOAD_DATE` date DEFAULT NULL COMMENT '披露日期(uploadDate)',
  `FETCH_ID` bigint unsigned NOT NULL COMMENT '来源抓取记录,逻辑外键→eid_raw_fetch_catalog.ID(审计溯源)',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_FUND_CLASS_DATE` (`EID_FUND_ID`,`CLASS_CODE`,`VALUATION_DATE`),
  KEY `IDX_VALUATION_DATE` (`VALUATION_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金净值表(每日增量,含资产净值规模与货币基金收益指标)';

-- ----------------------------------------------------------------------------
-- eid_fund_registry
-- ----------------------------------------------------------------------------
CREATE TABLE `eid_fund_registry` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `EID_FUND_ID` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT 'EID平台内部基金ID(fundId/fundidStr),逻辑外键→EID平台基金主键',
  `FUND_CODE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT '基金代码(6位)',
  `FUND_NAME` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '基金简称(发现时快照)',
  `SOURCE_DOMAIN` varchar(32) COLLATE utf8mb4_general_ci NOT NULL COMMENT '发现来源域(nav_snapshot/bulletin_index/fund_detail)',
  `SOURCE_BATCH_ID` varchar(32) COLLATE utf8mb4_general_ci NOT NULL COMMENT '发现所在批次号,逻辑外键→eid_crawl_batch.BATCH_ID',
  `DETAIL_LAST_FETCH` date DEFAULT NULL COMMENT '详情页最近抓取日期',
  `TRACK_FLAG` tinyint NOT NULL DEFAULT '1' COMMENT '是否参与周期刷新:1参与/0不参与(如已清盘基金)',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_EID_FUND_ID` (`EID_FUND_ID`),
  KEY `IDX_FUND_CODE` (`FUND_CODE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金发现登记表(采集簿记,仅驱动基金遍历与详情页刷新排程)';

-- ----------------------------------------------------------------------------
-- eid_fund_shareclass_info
-- ----------------------------------------------------------------------------
CREATE TABLE `eid_fund_shareclass_info` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `CODE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT '份额代码(6位交易代码,本表业务主键)',
  `EID_FUND_ID` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT 'EID母基金族ID,逻辑外键→eid_fund_info.EID_FUND_ID',
  `CLASS_CODE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT 'EID份额等级代码(如2030-1030)',
  `NAME` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '份额级简称(来自净值披露行,如"博时精选混合C")',
  `SHARE_SEQ` varchar(8) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '份额序列(A/B/C/D/E/H/I/Y/T等,取自简称尾部字母;主份额为空)',
  `EXCHANGE` varchar(16) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '交易场所:SSE/SZSE/OTC(ETF与LOF按简称+代码前缀推断,暂缺NULL)',
  `INCEPTION_DATE` date DEFAULT NULL COMMENT '份额成立日(当前用族成立日播种,后续按新增份额公告精化)',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  `MGMT_FEE_RATE` decimal(12,6) DEFAULT NULL COMMENT '管理费率(%,来自最新FC140010费率变更事件NEW_RATE;变更前初始费率待招募书解析二期)',
  `CUSTODY_FEE_RATE` decimal(12,6) DEFAULT NULL COMMENT '托管费率(%,来源同管理费率)',
  `SALES_FEE_RATE` decimal(12,6) DEFAULT NULL COMMENT '销售服务费率(%,来源同管理费率;无销售服务费份额为NULL)',
  `SUBS_STATUS` varchar(20) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '申购状态:OPEN开放/STOP_LARGE暂停大额申购/STOP暂停申购(最新FC190系公告推导;NULL=未捕获)',
  `SUBS_STATUS_DATE` date DEFAULT NULL COMMENT '申购状态公告日期',
  `MAX_PURCHASE` decimal(18,2) DEFAULT NULL COMMENT '单日单账户申购限额(元,来自暂停大额申购公告正文提取)',
  `MIN_PURCHASE` decimal(18,2) DEFAULT NULL COMMENT '最低申购金额(元,招募说明书二期解析,当前恒NULL)',
  `ENRICH_DATE` date DEFAULT NULL COMMENT '富化日期(本行申赎/费率字段最近一次刷新日期)',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_CODE` (`CODE`),
  KEY `IDX_EID_FUND_ID` (`EID_FUND_ID`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='基金份额级信息表(份额宇宙主档,净值快照自动扩充;已对齐eid_前缀规范,系份额级业务主档而非EID平台镜像表)';

-- ----------------------------------------------------------------------------
-- eid_fund_subs_ann
-- ----------------------------------------------------------------------------
CREATE TABLE `eid_fund_subs_ann` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `ANNOUNCE_DETAIL_ID` bigint unsigned NOT NULL COMMENT '公告明细ID(逻辑外键→eid_bulletin.UPLOAD_INFO_DETAIL_ID)',
  `FUND_CODE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT '基金代码(份额级)',
  `FUND_SHORT_NAME` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '基金简称',
  `REPORT_CODE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT '公告类型码:FC190090开放/FC190100暂停大额/FC190110恢复',
  `ACTION_TYPE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT '动作类型:OPEN开放/STOP暂停申购/STOP_LARGE暂停大额/RESUME恢复大额',
  `ANNOUNCE_DATE` date DEFAULT NULL COMMENT '公告上传日期',
  `EFFECT_DATE` date DEFAULT NULL COMMENT '限制生效起始日(公告正文解析;未解析NULL)',
  `MAX_PURCHASE` decimal(18,2) DEFAULT NULL COMMENT '单日单账户累计申购限额(元,FC190100正文提取;未下载/未解析NULL)',
  `CONFIDENCE` varchar(8) COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'LOW' COMMENT '解析置信度:HIGH标题+正文双命中/MEDIUM正文或标题单命中/LOW待复核',
  `PARSE_NOTE` varchar(500) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '解析备注(命中规则/上下文)',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_ANN_FUND` (`ANNOUNCE_DETAIL_ID`,`FUND_CODE`),
  KEY `IDX_FUND_DATE` (`FUND_CODE`,`ANNOUNCE_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金申赎状态公告落地表(开放/暂停/恢复事件时序,一公告一基金一行)';

-- ----------------------------------------------------------------------------
-- eid_process_log
-- ----------------------------------------------------------------------------
CREATE TABLE `eid_process_log` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `PROCESS_TYPE` varchar(32) COLLATE utf8mb4_general_ci NOT NULL COMMENT '处理类型(如gaiyao_parse/nav_history/fee_tune)',
  `TARGET_ID` varchar(64) COLLATE utf8mb4_general_ci NOT NULL COMMENT '目标对象ID(公告UPLOAD_INFO_DETAIL_ID/日期窗口等)',
  `STATUS` varchar(16) COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'DONE' COMMENT '处理状态:DONE成功/FAILED失败',
  `DETAIL` varchar(1000) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '处理详情(错误摘要/提取摘要)',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_TYPE_TARGET` (`PROCESS_TYPE`,`TARGET_ID`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID处理台账(通用防重复处理记录)';

-- ----------------------------------------------------------------------------
-- eid_raw_fetch_catalog
-- ----------------------------------------------------------------------------
CREATE TABLE `eid_raw_fetch_catalog` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `BATCH_ID` varchar(32) COLLATE utf8mb4_general_ci NOT NULL COMMENT '采集批次号,逻辑外键→eid_crawl_batch.BATCH_ID',
  `DOMAIN` varchar(32) COLLATE utf8mb4_general_ci NOT NULL COMMENT '采集域:bulletin_index/document_pdf/xbrl_instance/nav_snapshot/fund_detail/dictionary/misc',
  `ENDPOINT` varchar(128) COLLATE utf8mb4_general_ci NOT NULL COMMENT '请求端点路径',
  `PARAM_JSON` text COLLATE utf8mb4_general_ci COMMENT '请求参数原文(JSON)',
  `PARAM_SHA256` char(64) COLLATE utf8mb4_general_ci NOT NULL COMMENT '请求参数规范化后SHA256',
  `URL` varchar(512) COLLATE utf8mb4_general_ci NOT NULL COMMENT '完整请求URL',
  `HTTP_STATUS` smallint NOT NULL COMMENT 'HTTP状态码',
  `CONTENT_TYPE` varchar(128) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '响应Content-Type',
  `CONTENT_BYTES` bigint NOT NULL COMMENT '响应体字节数',
  `CONTENT_SHA256` char(64) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '响应体SHA256',
  `RAW_PATH` varchar(512) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT 'Raw Zone数据文件相对路径',
  `META_PATH` varchar(512) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT 'meta sidecar相对路径',
  `DATA_DATE` date DEFAULT NULL COMMENT '数据所属日期,下游ETL增量依据',
  `ETL_STATUS` varchar(16) COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'PENDING' COMMENT '下游消费状态:PENDING/PROCESSED,ETL回写',
  `ETL_PROCESSED_AT` timestamp NULL DEFAULT NULL COMMENT 'ETL处理完成时间',
  `FETCHED_AT` timestamp NULL DEFAULT NULL COMMENT '抓取完成时间',
  `ERROR_MSG` varchar(1024) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '失败原因摘要',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_DOMAIN_PARAM_BATCH` (`DOMAIN`,`PARAM_SHA256`,`BATCH_ID`),
  KEY `IDX_BATCH_ID` (`BATCH_ID`),
  KEY `IDX_CONTENT_SHA256` (`CONTENT_SHA256`),
  KEY `IDX_DOMAIN_DATA_DATE` (`DOMAIN`,`DATA_DATE`),
  KEY `IDX_ETL_STATUS` (`ETL_STATUS`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID原始抓取登记表(Raw Zone文件索引)';

-- ----------------------------------------------------------------------------
-- em_fund_div
-- ----------------------------------------------------------------------------
CREATE TABLE `em_fund_div` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `FUND_CODE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT '基金代码(天天基金6位码)',
  `EX_DATE` date NOT NULL COMMENT '除息日(源data[3];同基金同除息日罕见多事件以最新拉取覆盖)',
  `FUND_NAME` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '基金简称',
  `RECORD_DATE` date DEFAULT NULL COMMENT '权益登记日(源data[2])',
  `PAY_DATE` date DEFAULT NULL COMMENT '分红发放日(源data[5])',
  `PER_UNIT_DIV` decimal(20,8) DEFAULT NULL COMMENT '每份分红金额(元/份,源data[4])',
  `SOURCE_YEAR` smallint DEFAULT NULL COMMENT '源年份过滤标签(拉取时year参数值;全量拉取为NULL)',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_FUND_EXDATE` (`FUND_CODE`,`EX_DATE`),
  KEY `IDX_EX_DATE` (`EX_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='天天基金网基金分红事件表(dt=8基金分红,每份分红口径,UK基金+除息日)';

-- ----------------------------------------------------------------------------
-- em_fund_nav
-- ----------------------------------------------------------------------------
CREATE TABLE `em_fund_nav` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `FUND_CODE` varchar(16) COLLATE utf8mb4_general_ci NOT NULL COMMENT '基金代码(天天基金6位码)',
  `VAL_DATE` date NOT NULL COMMENT '净值日期(源批次级showday[0];QDII等迟披露基金实际估值日可能滞后1-2天,行值为其最新已披露值)',
  `FUND_NAME` varchar(256) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '基金简称',
  `UNIT_NAV` decimal(20,8) DEFAULT NULL COMMENT '单位净值(源data[3];货币基金等特殊口径原样入库)',
  `ACC_NAV` decimal(20,8) DEFAULT NULL COMMENT '累计净值(源data[4])',
  `PRE_UNIT_NAV` decimal(20,8) DEFAULT NULL COMMENT '前一交易日单位净值(源data[5])',
  `PRE_ACC_NAV` decimal(20,8) DEFAULT NULL COMMENT '前一交易日累计净值(源data[6])',
  `SUBS_STATUS` varchar(20) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '申购状态,净值日当日状态(与净值同批返回,源data[9]:开放申购/暂停申购/限制大额申购等)',
  `REDEEM_STATUS` varchar(20) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '赎回状态,净值日当日状态(与净值同批返回,源data[10]:开放赎回/暂停赎回等)',
  `PULL_DATE` date NOT NULL COMMENT '采集批次日(本次快照拉取日期,与VAL_DATE区分;同日多拉互为镜像)',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_FUND_DATE` (`FUND_CODE`,`VAL_DATE`),
  KEY `IDX_VAL_DATE` (`VAL_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='天天基金网场外基金净值日表(全市场快照镜像,UK基金+批次净值日)';

-- ----------------------------------------------------------------------------
-- pimco_fund_info
-- ----------------------------------------------------------------------------
CREATE TABLE `pimco_fund_info` (
  `FUND_ID` int unsigned NOT NULL AUTO_INCREMENT COMMENT '基金ID（主键，自增；fund 层唯一标识）',
  `FUND_CODE` varchar(20) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '' COMMENT '主基金代码（试验合成码 PI001..PI0NN，按市场+名称排序；源接口无基金代码）',
  `FULLNAME` varchar(200) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '' COMMENT '基金全称（PIMCO API 的 fund Name 原文，试验中兼作分组身份）',
  `SHORTNAME` varchar(100) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '' COMMENT '基金简称（同 FULLNAME，源无独立简称字段）',
  `FUND_TYPE` varchar(50) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '' COMMENT '基金类型（PIMCO Categories.Asset Class 原值：Fixed Income/Multi Asset/Commodities/Equities/Alternatives/Real Asset）',
  `FUND_CATEGORY_L1` varchar(31) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '' COMMENT '九鞅一级基金分类（PIMCO 境外源无对应，留空）',
  `FUND_CATEGORY_L2` varchar(31) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '' COMMENT '九鞅二级基金分类（PIMCO 境外源无对应，留空）',
  `LEGAL_STRUCTURE` varchar(20) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '契约型' COMMENT '法律形态（英文枚举：UCITS=爱尔兰UCITS plc(GIS)/CORP=美国1940法案注册公司；按 Vehicle 派生）',
  `OPERATION_MODE` varchar(30) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '' COMMENT '运作方式（英文枚举：OEF=Open End Fund/CEF=Closed End Fund/INTERVAL=Interval Fund；按 Vehicle 派生）',
  `FUND_STATUS` char(1) COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'A' COMMENT '运行状态，枚举：A=Active存续/R=发行募集期/L=清盘程序中/D=已终止；默认A',
  `DOMICILE` char(3) COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'CHN' COMMENT '注册地（GIS 为爱尔兰 UCITS 落 IRL——ISIN 前缀 IE 314/314 实证；美国注册基金落 USA）',
  `REGION` varchar(10) COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'CN' COMMENT '市场区域（注册地区域：GIS 落 EU，美国落 US；与 SOURCE_MARKET 分销市场语义分离）',
  `SOURCE_MARKET` varchar(2) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '' COMMENT '来源市场码（PIMCO API CountryCode：HK/US，决定产品名单宇宙；幂等键组成部分）',
  `BASE_CURRENCY` char(3) COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'CNY' COMMENT '计价货币（HK 端 NAV 币种 USD 优先；US 端无 NAV Currency 字段固定 USD）',
  `ISSUE_DATE` date DEFAULT NULL COMMENT '发行日期（API 无源，NULL）',
  `INCEPT_DATE` date DEFAULT NULL COMMENT '基金成立日（API 无基金级成立日，以组内最早份额类设立日近似）',
  `OBSOLETE_DATE` date DEFAULT NULL COMMENT '基金废止日（存续中为NULL）',
  `MGMT_COMPANY_ID` int unsigned DEFAULT NULL COMMENT '管理人公司ID（试验不落机构主档，NULL）',
  `MGMT_CO_CODE` varchar(20) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '' COMMENT '基金管理人机构代码（API 无源，留空）',
  `MGMT_CO_NAME` varchar(200) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '' COMMENT '基金管理人全称（Pacific Investment Management Company LLC）',
  `MGMT_CO_SHORT` varchar(50) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '' COMMENT '基金管理人简称（PIMCO）',
  `CUSTODIAN_CODE` varchar(20) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '' COMMENT '基金托管人机构代码（API 无源，留空）',
  `CUSTODIAN_NAME` varchar(200) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '' COMMENT '基金托管人名称（API 无源，留空）',
  `PORTFOLIO_MANAGER` varchar(500) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '现任基金经理（Manager 字段并集，顿号分隔；US 端 API 无经理字段，NULL）',
  `INVESTMENT_OBJECTIVE` varchar(2000) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '投资目标（fundDetails 接口无源，NULL，待产品页二期补）',
  `INVESTMENT_PHILOSOPHY` varchar(2000) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '投资理念（API 无源，NULL）',
  `INVESTMENT_SCOPE` varchar(2000) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '投资范围（API 无源，NULL）',
  `INVESTMENT_STRATEGY` varchar(2000) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '投资策略（API 无源，NULL）',
  `BENCHMARK_ID` int NOT NULL DEFAULT '0' COMMENT '业绩比较基准指数SEC_ID（逻辑外键，试验恒 0=未挂接）',
  `BENCHMARK` varchar(500) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '业绩比较基准原文（API 无源，NULL，待产品页二期补）',
  `RISK_PROFILE` varchar(200) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '风险收益特征（API 无源，NULL）',
  `IS_VALID` tinyint NOT NULL DEFAULT '1' COMMENT '是否有效（逻辑删除标志），枚举：1=有效/0=已删除；默认1',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
  PRIMARY KEY (`FUND_ID`),
  UNIQUE KEY `uk_market_name` (`SOURCE_MARKET`,`FULLNAME`),
  KEY `idx_fund_code` (`FUND_CODE`),
  KEY `idx_mgmt_co` (`MGMT_CO_CODE`),
  KEY `idx_fund_type` (`FUND_TYPE`),
  KEY `idx_incept_date` (`INCEPT_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='PIMCO试验:基金主档（结构=目标生产表fund_info+SOURCE_MARKET列，差异见文件头；数据源PIMCO Product Finder API）';

-- ----------------------------------------------------------------------------
-- pimco_shareclass_info
-- ----------------------------------------------------------------------------
CREATE TABLE `pimco_shareclass_info` (
  `SEC_ID` int NOT NULL COMMENT '份额类别ID（主键；试验用 90000001 起试发号段顺序分配，与 bond_ref 发号体系隔离）',
  `FUND_ID` int unsigned NOT NULL COMMENT '所属基金ID（逻辑外键→pimco_fund_info.FUND_ID）',
  `SOURCE_MARKET` varchar(2) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '' COMMENT '来源市场码（PIMCO API CountryCode：HK/US；幂等键组成部分）',
  `CLASS_NAME` varchar(200) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '' COMMENT '份额类别名称（PIMCO Share Class 原文，如 M Retail Class）',
  `CLASS_TYPE` varchar(20) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '份额类型（HK 端=Share Type：Accumulation/Income/Income II；US 端无源 NULL）',
  `SYMBOL` varchar(20) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '' COMMENT '类别代码（试验落 PIMCO Ticker，两市场全覆盖）',
  `SYMBOL_TYPE` varchar(10) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '' COMMENT '代码类型（试验落 Ticker）',
  `ISIN` varchar(20) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT 'ISIN国际证券识别码（HK 端 314/314 有值；US 端无源 NULL）',
  `CUSIP` varchar(12) COLLATE utf8mb4_general_ci NOT NULL COMMENT 'CUSIP码（两市场全覆盖且唯一，幂等键组成部分）',
  `SEDOL` varchar(12) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT 'SEDOL码（HK 端有值；US 端无源 NULL）',
  `EXCHANGE` varchar(20) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '上市交易所代码（接口无源 NULL；US ETF 为场内但接口未给交易所）',
  `LIST_DATE` date DEFAULT NULL COMMENT '上市日期（场外/无源为NULL）',
  `ISSUE_DATE` date DEFAULT NULL COMMENT '份额类别设立日（PIMCO Share Class Inception Date，两市场全覆盖）',
  `PURCHASE_STATUS` tinyint NOT NULL DEFAULT '1' COMMENT '申购状态，枚举：1=开放申购/2=暂停申购/3=限大额申购（接口无源，默认1）',
  `REDEEM_STATUS` tinyint NOT NULL DEFAULT '1' COMMENT '赎回状态，枚举：1=开放赎回/2=暂停赎回（接口无源，默认1）',
  `MAX_PURCHASE_AMT` decimal(16,2) DEFAULT NULL COMMENT '单日最大申购限额（接口无源，NULL）',
  `STATUS_DATE` date DEFAULT NULL COMMENT '交易状态日期（接口无源，NULL）',
  `MGMT_FEE_RATE` decimal(8,4) DEFAULT NULL COMMENT '管理费率（接口无源，NULL）',
  `CUSTODY_FEE_RATE` decimal(8,4) DEFAULT NULL COMMENT '托管费率（接口无源，NULL）',
  `SALES_SERVICE_FEE_RATE` decimal(8,4) DEFAULT NULL COMMENT '销售服务费率（接口无源，NULL）',
  `EXPENSE_RATIO` decimal(8,4) DEFAULT NULL COMMENT '总费率（接口无源，NULL）',
  `MIN_PURCHASE_AMT` decimal(16,2) DEFAULT NULL COMMENT '最低首次申购金额（接口无源，NULL）',
  `DIST_POLICY` char(1) COLLATE utf8mb4_general_ci NOT NULL DEFAULT '1' COMMENT '分红方式，枚举：1=分配/2=累积再投资；HK 端按 Share Type 映射，US 端无源默认1',
  `DIVIDEND_POLICY` varchar(1000) COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '收益分配条款精要（接口无源，NULL）',
  `IS_VALID` tinyint NOT NULL DEFAULT '1' COMMENT '是否有效（逻辑删除标志），枚举：1=有效/0=已删除；默认1',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
  PRIMARY KEY (`SEC_ID`),
  UNIQUE KEY `uk_market_cusip` (`SOURCE_MARKET`,`CUSIP`),
  KEY `idx_isin` (`ISIN`),
  KEY `idx_fund` (`FUND_ID`),
  KEY `idx_symbol` (`SYMBOL`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='PIMCO试验:基金份额类别表（结构=目标生产表fund_shareclass_info+SOURCE_MARKET列，幂等键(市场,CUSIP)，差异见文件头）';

-- ----------------------------------------------------------------------------
-- alembic_version
-- ----------------------------------------------------------------------------
CREATE TABLE `alembic_version` (
  `version_num` varchar(32) COLLATE utf8mb4_general_ci NOT NULL,
  PRIMARY KEY (`version_num`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- ----------------------------------------------------------------------------
-- t_task_run
-- ----------------------------------------------------------------------------
CREATE TABLE `t_task_run` (
  `ID` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `TASK_NAME` varchar(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci NOT NULL COMMENT '任务名(task_runner 注册表键)',
  `PID` int DEFAULT NULL COMMENT '操作系统进程号(运行中有效)',
  `STATUS` varchar(16) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'running' COMMENT '状态:running/exited/stopped/failed',
  `EXIT_CODE` int DEFAULT NULL COMMENT '进程退出码(0成功;NULL=仍在运行或被强杀)',
  `STARTED_AT` datetime NOT NULL COMMENT '启动时间(本地)',
  `FINISHED_AT` datetime DEFAULT NULL COMMENT '结束时间(本地)',
  `LOG_PATH` varchar(256) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci DEFAULT NULL COMMENT '标准输出日志相对路径(backend/logs 下)',
  `PARAMS_JSON` text CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci COMMENT '启动参数(JSON)',
  `TIME_ADD` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_TASK_START` (`TASK_NAME`,`STARTED_AT`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='任务运行状态表(API 启停任务的运行台账)';