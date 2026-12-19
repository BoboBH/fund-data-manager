-- ============================================================================
-- fund_info 基金主档信息表（fund 层） —— CREATE TABLE 全量版（交 DBA 执行）
--
-- 设计说明
-- 1. 两层架构：本表为 fund 层（法律实体 + 投资组合，一行一只基金）；
--    份额类别层由 fund_shareclass_info 承接——SEC_ID 发号、净值/行情/分红/
--    申赎费率/交易状态等可交易单元属性全部在类别层，本表不再承载。
-- 2. FUND_ID 自增主键；FUND_CODE 为主基金代码（大陆市场约定主基金代码
--    通常即主份额/A 类代码；境外共同基金主份额标识待研究，暂不建唯一键）。
-- 3. 覆盖境内公募基金（股票 / 混合 / 债券 / 货币 / 指数 / ETF / LOF / QDII / REITs），
--    并通过 DOMICILE / REGION / BASE_CURRENCY 预留香港、美国等境外共同基金扩展。
-- 4. 分类 / 当事人（管理人/托管人/经理）/ 投资文本 / 业绩基准均为基金级属性；
--    经理任职区间见 fund_manager_tenure（主基金层面）。
-- 5. 不建物理外键；MGMT_CO_CODE / CUSTODIAN_CODE / BENCHMARK_ID 均为逻辑外键，
--    由业务层校验；基金间关系由 fund_shareclass_relation 承接。
-- 6. NULL 语义：数值 / 日期字段 NULL = 暂未披露；0 = 真实业务值。
-- 7. 一行为「当前状态」，同一基金多期资料仅保留最新一份；
--    净资产规模 / 份额规模 / 分红等时点类数据由 fund_tna / fund_shareclass_tna /
--    fund_shareclass_div_split 承接，不入本表。
-- ============================================================================

DROP TABLE IF EXISTS `fund_info`;
CREATE TABLE `fund_info` (
  -- ---- 标识 ----------------------------------------------------------------
  `FUND_ID`               int unsigned    NOT NULL AUTO_INCREMENT COMMENT '基金ID（主键，自增；fund 层唯一标识）',
  `FUND_CODE`             varchar(20)  NOT NULL DEFAULT '' COMMENT '主基金代码（大陆市场约定通常为主份额/A类代码；境外主份额标识待研究）',

  -- ---- 名称 ----------------------------------------------------------------
  `FULLNAME`              varchar(200) NOT NULL DEFAULT '' COMMENT '基金全称（法定名称）',
  `SHORTNAME`             varchar(100) NOT NULL DEFAULT '' COMMENT '基金简称',

  -- ---- 分类与形态 ----------------------------------------------------------
  `FUND_TYPE`             varchar(50)  NOT NULL DEFAULT '' COMMENT '基金类型，枚举如：股票型/混合型-偏股/债券型-纯债/指数型-股票/指数型-其他/QDII-普通股票/货币型-普通货币/REITs/FOF等',
  `FUND_CATEGORY_L1`      varchar(31)  NOT NULL DEFAULT '' COMMENT '九鞅一级基金分类，枚举：股票型/偏股混合型/偏债混合型/平衡混合型/其他混合型/债券型(纯债)/债券型(非纯债)/货币型/指数型/QDII/FOF/REITs',
  `FUND_CATEGORY_L2`      varchar(31)  NOT NULL DEFAULT '' COMMENT '九鞅二级基金分类（一级不可细分时与FUND_CATEGORY_L1同值）',
  `LEGAL_STRUCTURE`       varchar(20)  NOT NULL DEFAULT '契约型' COMMENT '法律形态，枚举：契约型/公司型/有限合伙型（境内公募目前均为契约型）',
  `OPERATION_MODE`        varchar(30)  NOT NULL DEFAULT '' COMMENT '运作方式，枚举：开放式/封闭式/定期开放式',
  `FUND_STATUS`           char(1)      NOT NULL DEFAULT 'A' COMMENT '运行状态，枚举：A=Active存续（正常运作）/R=Raising发行募集期/L=Liquidating清盘程序中/D=Dead(Obsolete)已终止（清盘完成或到期废止）；默认A',

  -- ---- 注册地与币种（境外共同基金扩展） ------------------------------------
  `DOMICILE`              char(3)      NOT NULL DEFAULT 'CHN' COMMENT '注册地/设立地，ISO 3166-1 alpha-3三位国家码，枚举：CHN中国/HKG中国香港/USA美国/LUX卢森堡/IRL爱尔兰等',
  `REGION`                varchar(10)  NOT NULL DEFAULT 'CN' COMMENT '市场区域，枚举：CN/HK/US/EU（预留）',
  `BASE_CURRENCY`         char(3)      NOT NULL DEFAULT 'CNY' COMMENT '计价货币，ISO 4217 三位货币码，枚举：CNY/USD/HKD/EUR',

  -- ---- 生命周期 ------------------------------------------------------------
  `ISSUE_DATE`            date         DEFAULT NULL COMMENT '发行日期（认购期起始）',
  `INCEPT_DATE`           date         DEFAULT NULL COMMENT '基金成立日（基金合同生效日；后设份额类别的设立日在 fund_shareclass_info）',
  `OBSOLETE_DATE`         date         DEFAULT NULL COMMENT '基金废止日（清盘/到期终止/合并废止日，对应FUND_STATUS=D；存续中为NULL）',

  -- ---- 管理人与托管人 ------------------------------------------------------
  `MGMT_COMPANY_ID`       int unsigned    DEFAULT NULL COMMENT '管理人公司ID（逻辑外键→fund_mgmt_company.COMPANY_ID；可空，落库后补挂）',
  `MGMT_CO_CODE`          varchar(20)  NOT NULL DEFAULT '' COMMENT '基金管理人机构代码（逻辑外键→机构主档）',
  `MGMT_CO_NAME`          varchar(200) NOT NULL DEFAULT '' COMMENT '基金管理人全称',
  `MGMT_CO_SHORT`         varchar(50)  NOT NULL DEFAULT '' COMMENT '基金管理人简称（如：华夏基金）',
  `CUSTODIAN_CODE`        varchar(20)  NOT NULL DEFAULT '' COMMENT '基金托管人机构代码（逻辑外键→机构主档）',
  `CUSTODIAN_NAME`        varchar(200) NOT NULL DEFAULT '' COMMENT '基金托管人名称',
  `PORTFOLIO_MANAGER`     varchar(500) DEFAULT NULL COMMENT '现任基金经理，多人顿号分隔',

  -- ---- 投资文本 ------------------------------------------------------------
  `INVESTMENT_OBJECTIVE`  varchar(2000) DEFAULT NULL COMMENT '投资目标',
  `INVESTMENT_PHILOSOPHY` varchar(2000) DEFAULT NULL COMMENT '投资理念（货币/指数基金常为空）',
  `INVESTMENT_SCOPE`      varchar(2000) DEFAULT NULL COMMENT '投资范围',
  `INVESTMENT_STRATEGY`   varchar(2000) DEFAULT NULL COMMENT '投资策略',
  `BENCHMARK_ID`          int          NOT NULL DEFAULT 0 COMMENT '业绩比较基准对应指数的SEC_ID（逻辑外键→指数表，指数SEC_ID后续从bond_ref定义发号；0=未挂接）',
  `BENCHMARK`             varchar(500) DEFAULT NULL COMMENT '业绩比较基准原文',
  `RISK_PROFILE`          varchar(200) DEFAULT NULL COMMENT '风险收益特征（后续有更长文本需求再扩）',

  -- ---- 数据治理 ------------------------------------------------------------
  `IS_VALID`              tinyint      NOT NULL DEFAULT 1 COMMENT '是否有效（逻辑删除标志），枚举：1=有效/0=已删除；默认1',

  -- ---- 时间戳 --------------------------------------------------------------
  `TIME_ADD`              timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`FUND_ID`),
  KEY `idx_fund_code` (`FUND_CODE`),
  KEY `idx_mgmt_co` (`MGMT_CO_CODE`),
  KEY `idx_mgmt_company` (`MGMT_COMPANY_ID`),
  KEY `idx_fund_type` (`FUND_TYPE`),
  KEY `idx_incept_date` (`INCEPT_DATE`)
)
  COMMENT='基金主档信息表（fund层：法律实体+投资组合，一行一基金；份额类别层见fund_shareclass_info）';
