-- ============================================================================
-- pimco_fund_info 基金主档信息表（PIMCO 试验表，结构 = 目标生产表 fund_info，v2 多市场）
--
-- 试验来源: fundexp-ui.pimco.com/fund-explorer-api（PIMCO Product Finder 底层 API）
-- 设计文档: docs/superpowers/specs/2026-12-19-pimco-trial-design.md
-- v2 变更(2026-12-19 扩美国市场):
-- 1. +SOURCE_MARKET 列 —— 数据来源市场码(API CountryCode: HK/US...)，
--    与 REGION(注册地区域)语义分离；fund 层幂等键改为 (SOURCE_MARKET, FULLNAME)。
-- 2. DOMICILE/REGION/OPERATION_MODE 按 Vehicle 派生: GIS→IRL/EU/开放式;
--    MF/ETF→USA/US/开放式，CEF→USA/US/封闭式，INT→USA/US/定期开放式。
-- 3. PORTFOLIO_MANAGER: US 端 API 无经理字段 → NULL(数据实证 0/417)。
-- 4. BASE_CURRENCY: HK 端按 NAV 币种 USD 优先(众数会被 EUR 对冲份额带偏,E2E 实证);
--    US 端无 NAV Currency 字段 → 固定 USD(美国注册基金记账本币)。
-- 与生产表 fund_info.sql 的差异:
-- a. +UNIQUE KEY uk_market_name(SOURCE_MARKET, FULLNAME) —— 生产表因"境外主份额
--    标识待研究"暂不建唯一键；试验表按全局 MySQL 规范(每表至少一个唯一键)补建，
--    兼作重跑幂等键（Name 即 PIMCO API 的基金分组身份）。
-- b. FUND_CODE 为试验合成码 PI001..PI0NN（按 (SOURCE_MARKET, Name) 排序全局发号；
--    源接口无基金代码），非正式代码体系。
-- c. INCEPT_DATE 以组内最早 Share Class Inception Date 近似（API 无基金成立日）。
-- ============================================================================

DROP TABLE IF EXISTS `pimco_fund_info`;
CREATE TABLE `pimco_fund_info` (
  -- ---- 标识 ----------------------------------------------------------------
  `FUND_ID`               int unsigned    NOT NULL AUTO_INCREMENT COMMENT '基金ID（主键，自增；fund 层唯一标识）',
  `FUND_CODE`             varchar(20)  NOT NULL DEFAULT '' COMMENT '主基金代码（试验合成码 PI001..PI0NN，按市场+名称排序；源接口无基金代码）',

  -- ---- 名称 ----------------------------------------------------------------
  `FULLNAME`              varchar(200) NOT NULL DEFAULT '' COMMENT '基金全称（PIMCO API 的 fund Name 原文，试验中兼作分组身份）',
  `SHORTNAME`             varchar(100) NOT NULL DEFAULT '' COMMENT '基金简称（同 FULLNAME，源无独立简称字段）',

  -- ---- 分类与形态 ----------------------------------------------------------
  `FUND_TYPE`             varchar(50)  NOT NULL DEFAULT '' COMMENT '基金类型（PIMCO Categories.Asset Class 原值：Fixed Income/Multi Asset/Commodities/Equities/Alternatives/Real Asset）',
  `FUND_CATEGORY_L1`      varchar(31)  NOT NULL DEFAULT '' COMMENT '九鞅一级基金分类（PIMCO 境外源无对应，留空）',
  `FUND_CATEGORY_L2`      varchar(31)  NOT NULL DEFAULT '' COMMENT '九鞅二级基金分类（PIMCO 境外源无对应，留空）',
  `LEGAL_STRUCTURE`       varchar(20)  NOT NULL DEFAULT '契约型' COMMENT '法律形态（英文枚举：UCITS=爱尔兰UCITS plc(GIS)/CORP=美国1940法案注册公司；按 Vehicle 派生）',
  `OPERATION_MODE`        varchar(30)  NOT NULL DEFAULT '' COMMENT '运作方式（英文枚举：OEF=Open End Fund/CEF=Closed End Fund/INTERVAL=Interval Fund；按 Vehicle 派生）',
  `FUND_STATUS`           char(1)      NOT NULL DEFAULT 'A' COMMENT '运行状态，枚举：A=Active存续/R=发行募集期/L=清盘程序中/D=已终止；默认A',

  -- ---- 注册地与币种（境外共同基金扩展） ------------------------------------
  `DOMICILE`              char(3)      NOT NULL DEFAULT 'CHN' COMMENT '注册地（GIS 为爱尔兰 UCITS 落 IRL——ISIN 前缀 IE 314/314 实证；美国注册基金落 USA）',
  `REGION`                varchar(10)  NOT NULL DEFAULT 'CN' COMMENT '市场区域（注册地区域：GIS 落 EU，美国落 US；与 SOURCE_MARKET 分销市场语义分离）',
  `SOURCE_MARKET`         varchar(2)   NOT NULL DEFAULT '' COMMENT '来源市场码（PIMCO API CountryCode：HK/US，决定产品名单宇宙；幂等键组成部分）',
  `BASE_CURRENCY`         char(3)      NOT NULL DEFAULT 'CNY' COMMENT '计价货币（HK 端 NAV 币种 USD 优先；US 端无 NAV Currency 字段固定 USD）',

  -- ---- 生命周期 ------------------------------------------------------------
  `ISSUE_DATE`            date         DEFAULT NULL COMMENT '发行日期（API 无源，NULL）',
  `INCEPT_DATE`           date         DEFAULT NULL COMMENT '基金成立日（API 无基金级成立日，以组内最早份额类设立日近似）',
  `OBSOLETE_DATE`         date         DEFAULT NULL COMMENT '基金废止日（存续中为NULL）',

  -- ---- 管理人与托管人 ------------------------------------------------------
  `MGMT_COMPANY_ID`       int unsigned    DEFAULT NULL COMMENT '管理人公司ID（试验不落机构主档，NULL）',
  `MGMT_CO_CODE`          varchar(20)  NOT NULL DEFAULT '' COMMENT '基金管理人机构代码（API 无源，留空）',
  `MGMT_CO_NAME`          varchar(200) NOT NULL DEFAULT '' COMMENT '基金管理人全称（Pacific Investment Management Company LLC）',
  `MGMT_CO_SHORT`         varchar(50)  NOT NULL DEFAULT '' COMMENT '基金管理人简称（PIMCO）',
  `CUSTODIAN_CODE`        varchar(20)  NOT NULL DEFAULT '' COMMENT '基金托管人机构代码（API 无源，留空）',
  `CUSTODIAN_NAME`        varchar(200) NOT NULL DEFAULT '' COMMENT '基金托管人名称（API 无源，留空）',
  `PORTFOLIO_MANAGER`     varchar(500) DEFAULT NULL COMMENT '现任基金经理（Manager 字段并集，顿号分隔；US 端 API 无经理字段，NULL）',

  -- ---- 投资文本 ------------------------------------------------------------
  `INVESTMENT_OBJECTIVE`  varchar(2000) DEFAULT NULL COMMENT '投资目标（fundDetails 接口无源，NULL，待产品页二期补）',
  `INVESTMENT_PHILOSOPHY` varchar(2000) DEFAULT NULL COMMENT '投资理念（API 无源，NULL）',
  `INVESTMENT_SCOPE`      varchar(2000) DEFAULT NULL COMMENT '投资范围（API 无源，NULL）',
  `INVESTMENT_STRATEGY`   varchar(2000) DEFAULT NULL COMMENT '投资策略（API 无源，NULL）',
  `BENCHMARK_ID`          int          NOT NULL DEFAULT 0 COMMENT '业绩比较基准指数SEC_ID（逻辑外键，试验恒 0=未挂接）',
  `BENCHMARK`             varchar(500) DEFAULT NULL COMMENT '业绩比较基准原文（API 无源，NULL，待产品页二期补）',
  `RISK_PROFILE`          varchar(200) DEFAULT NULL COMMENT '风险收益特征（API 无源，NULL）',

  -- ---- 数据治理 ------------------------------------------------------------
  `IS_VALID`              tinyint      NOT NULL DEFAULT 1 COMMENT '是否有效（逻辑删除标志），枚举：1=有效/0=已删除；默认1',

  -- ---- 时间戳 --------------------------------------------------------------
  `TIME_ADD`              timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`FUND_ID`),
  UNIQUE KEY `uk_market_name` (`SOURCE_MARKET`, `FULLNAME`),
  KEY `idx_fund_code` (`FUND_CODE`),
  KEY `idx_mgmt_co` (`MGMT_CO_CODE`),
  KEY `idx_fund_type` (`FUND_TYPE`),
  KEY `idx_incept_date` (`INCEPT_DATE`)
)
  COMMENT='PIMCO试验:基金主档（结构=目标生产表fund_info+SOURCE_MARKET列，差异见文件头；数据源PIMCO Product Finder API）';
