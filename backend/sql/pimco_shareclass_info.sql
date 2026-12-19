-- ============================================================================
-- pimco_shareclass_info 基金份额类别表（PIMCO 试验表，结构 = 目标生产表
-- fund_shareclass_info，v2 多市场）
--
-- 试验来源: fundexp-ui.pimco.com/fund-explorer-api（PIMCO Product Finder 底层 API）
-- 设计文档: docs/superpowers/specs/2026-12-19-pimco-trial-design.md
-- v2 变更(2026-12-19 扩美国市场):
-- 1. +SOURCE_MARKET 列；幂等键由 uk_isin(ISIN) 改为 uk_market_cusip(SOURCE_MARKET,
--    CUSIP) —— 美国端无 ISIN(数据实证 0/417)，CUSIP 两市场全覆盖且唯一(314/314、
--    417/417 实证)。
-- 2. ISIN 放开可空（HK 端全有值，US 端无源），保留 KEY idx_isin 供查询。
-- 3. SEC_ID 试发号段 90000001 起，按 (SOURCE_MARKET, FULLNAME, ISIN/CUSIP) 排序
--    顺序分配；市场范围变化会整体重排，身份以 (SOURCE_MARKET, CUSIP) 为准。
-- 4. CLASS_TYPE: HK 端=Share Type；US 端无源 NULL(0/417 实证)。
-- 5. DIST_POLICY: HK 端按 Share Type(Accumulation→2/Income*→1)；US 端无源默认'1'。
-- 6. 交易状态/费率列保留结构，本接口无源 → 状态默认值 1、费率 NULL。
-- ============================================================================

DROP TABLE IF EXISTS `pimco_shareclass_info`;
CREATE TABLE `pimco_shareclass_info` (
  -- ---- 标识 ----------------------------------------------------------------
  `SEC_ID`                int          NOT NULL COMMENT '份额类别ID（主键；试验用 90000001 起试发号段顺序分配，与 bond_ref 发号体系隔离）',
  `FUND_ID`               int unsigned    NOT NULL COMMENT '所属基金ID（逻辑外键→pimco_fund_info.FUND_ID）',
  `SOURCE_MARKET`         varchar(2)   NOT NULL DEFAULT '' COMMENT '来源市场码（PIMCO API CountryCode：HK/US；幂等键组成部分）',

  -- ---- 名称与类型 ----------------------------------------------------------
  `CLASS_NAME`            varchar(200) NOT NULL DEFAULT '' COMMENT '份额类别名称（PIMCO Share Class 原文，如 M Retail Class）',
  `CLASS_TYPE`            varchar(20)  DEFAULT NULL COMMENT '份额类型（HK 端=Share Type：Accumulation/Income/Income II；US 端无源 NULL）',

  -- ---- 代码 ----------------------------------------------------------------
  `SYMBOL`                varchar(20)  NOT NULL DEFAULT '' COMMENT '类别代码（试验落 PIMCO Ticker，两市场全覆盖）',
  `SYMBOL_TYPE`           varchar(10)  NOT NULL DEFAULT '' COMMENT '代码类型（试验落 Ticker）',
  `ISIN`                  varchar(20)  DEFAULT NULL COMMENT 'ISIN国际证券识别码（HK 端 314/314 有值；US 端无源 NULL）',
  `CUSIP`                 varchar(12)  NOT NULL COMMENT 'CUSIP码（两市场全覆盖且唯一，幂等键组成部分）',
  `SEDOL`                 varchar(12)  DEFAULT NULL COMMENT 'SEDOL码（HK 端有值；US 端无源 NULL）',

  -- ---- 场内上市 ------------------------------------------------------------
  `EXCHANGE`              varchar(20)  DEFAULT NULL COMMENT '上市交易所代码（接口无源 NULL；US ETF 为场内但接口未给交易所）',
  `LIST_DATE`             date         DEFAULT NULL COMMENT '上市日期（场外/无源为NULL）',
  `ISSUE_DATE`            date         DEFAULT NULL COMMENT '份额类别设立日（PIMCO Share Class Inception Date，两市场全覆盖）',

  -- ---- 交易状态（申购/赎回，当前快照） --------------------------------------
  `PURCHASE_STATUS`       tinyint      NOT NULL DEFAULT 1 COMMENT '申购状态，枚举：1=开放申购/2=暂停申购/3=限大额申购（接口无源，默认1）',
  `REDEEM_STATUS`         tinyint      NOT NULL DEFAULT 1 COMMENT '赎回状态，枚举：1=开放赎回/2=暂停赎回（接口无源，默认1）',
  `MAX_PURCHASE_AMT`      decimal(16,2) DEFAULT NULL COMMENT '单日最大申购限额（接口无源，NULL）',
  `STATUS_DATE`           date         DEFAULT NULL COMMENT '交易状态日期（接口无源，NULL）',

  -- ---- 费率（单位：%/年；NULL=未披露，0=真实零费率） ------------------------
  `MGMT_FEE_RATE`         decimal(8,4) DEFAULT NULL COMMENT '管理费率（接口无源，NULL）',
  `CUSTODY_FEE_RATE`      decimal(8,4) DEFAULT NULL COMMENT '托管费率（接口无源，NULL）',
  `SALES_SERVICE_FEE_RATE` decimal(8,4) DEFAULT NULL COMMENT '销售服务费率（接口无源，NULL）',
  `EXPENSE_RATIO`         decimal(8,4) DEFAULT NULL COMMENT '总费率（接口无源，NULL）',
  `MIN_PURCHASE_AMT`      decimal(16,2) DEFAULT NULL COMMENT '最低首次申购金额（接口无源，NULL）',

  -- ---- 分红条款 ------------------------------------------------------------
  `DIST_POLICY`           char(1)         NOT NULL DEFAULT '1' COMMENT '分红方式，枚举：1=分配/2=累积再投资；HK 端按 Share Type 映射，US 端无源默认1',
  `DIVIDEND_POLICY`       varchar(1000)   DEFAULT NULL COMMENT '收益分配条款精要（接口无源，NULL）',
  `IS_VALID`              tinyint      NOT NULL DEFAULT 1 COMMENT '是否有效（逻辑删除标志），枚举：1=有效/0=已删除；默认1',

  -- ---- 数据治理 ------------------------------------------------------------
  `TIME_ADD`              timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`SEC_ID`),
  UNIQUE KEY `uk_market_cusip` (`SOURCE_MARKET`, `CUSIP`),
  KEY `idx_isin` (`ISIN`),
  KEY `idx_fund` (`FUND_ID`),
  KEY `idx_symbol` (`SYMBOL`)
)
  COMMENT='PIMCO试验:基金份额类别表（结构=目标生产表fund_shareclass_info+SOURCE_MARKET列，幂等键(市场,CUSIP)，差异见文件头）';
