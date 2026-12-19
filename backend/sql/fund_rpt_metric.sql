-- ============================================================================
-- fund_rpt_metric 基金报告期指标表（宽表，季报/半年报/年报）
-- ============================================================================
-- 设计说明：
-- 1. 一行 = 一份报告一组的期间指标（宽表），经 STATEMENT_ID 挂接报告主表
--   （fund_rpt_statement.id，逻辑外键），报告期起止/公告日由主表承载；
--    本表为主基金层面（定期报告以主基金为单位披露，多份额类别不重复登记）。
-- 2. 中外/品种差异由列消化：境外特有列（EXPENSE_RATIO/TURNOVER_RATE 等）
--    在境内报告为 NULL，品种特有列（货基剩余期限/偏离度等）在非货基为 NULL；
--    单位统一进字段注释（元/%/份/户/天）。
-- 3. 年报「过去五年各年度业绩」不在本表（本表一行一报告），
--    年度间业绩比较由下游按多期 NAV_RET/BENCH_RET 加工。
-- 4. 无唯一键：装数入口按 STATEMENT_ID 全删全加，一行一报告由业务端保证。
-- ============================================================================

DROP TABLE IF EXISTS `fund_rpt_metric`;
CREATE TABLE `fund_rpt_metric` (
  `ID`                    bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `STATEMENT_ID`          bigint unsigned NOT NULL COMMENT '报告ID（逻辑外键→fund_rpt_statement.id）',

  -- ---- 业绩（%，期间） ------------------------------------------------------
  `NAV_RET`               decimal(12,6)   DEFAULT NULL COMMENT '本期基金份额净值增长率（%）',
  `BENCH_RET`             decimal(12,6)   DEFAULT NULL COMMENT '同期业绩比较基准收益率（%）',

  -- ---- 财务（元，期间） ------------------------------------------------------
  `PROFIT_PERIOD`         decimal(22,2)   DEFAULT NULL COMMENT '本期利润（元）',
  `PROFIT_REALIZED`       decimal(22,2)   DEFAULT NULL COMMENT '本期已实现收益（元）',
  `FAIR_VALUE_CHG`        decimal(22,2)   DEFAULT NULL COMMENT '本期公允价值变动损益（元）',
  `EQUITY_INCOME`         decimal(22,2)   DEFAULT NULL COMMENT '本期股票投资收益（元）',
  `BOND_INTEREST_INCOME`  decimal(22,2)   DEFAULT NULL COMMENT '本期债券利息收入（元）',
  `DIVIDEND_INCOME`       decimal(22,2)   DEFAULT NULL COMMENT '本期股利收益（元）',
  `OTHER_INCOME`          decimal(22,2)   DEFAULT NULL COMMENT '本期其他收入（元）',

  -- ---- 费用实提与其他（元/%，期间） ------------------------------------------
  `MGMT_FEE_PAID`         decimal(22,2)   DEFAULT NULL COMMENT '本期管理费实际计提（元）',
  `CUSTODY_FEE_PAID`      decimal(22,2)   DEFAULT NULL COMMENT '本期托管费实际计提（元）',
  `SALES_FEE_PAID`        decimal(22,2)   DEFAULT NULL COMMENT '本期销售服务费实际计提（元）',
  `TXN_FEE`               decimal(22,2)   DEFAULT NULL COMMENT '本期交易费用（元）',
  `OTHER_FEE`             decimal(22,2)   DEFAULT NULL COMMENT '本期其他费用（元）',
  `AVG_NET_ASSETS`        decimal(22,2)   DEFAULT NULL COMMENT '本期加权平均基金资产净值（元）',
  `EXPENSE_RATIO`         decimal(12,6)   DEFAULT NULL COMMENT '实际综合费率（%，年化=总费用/加权平均净资产；境外报告口径）',
  `TURNOVER_RATE`         decimal(12,6)   DEFAULT NULL COMMENT '本期股票换手率（%）',

  -- ---- 期末规模（元，期末） --------------------------------------------------
  `TA`                    decimal(22,2)   DEFAULT NULL COMMENT '期末基金资产总值（元；资产分布合计/资产负债表资产总计口径）',
  `TNA`                   decimal(22,2)   DEFAULT NULL COMMENT '期末基金资产净值（元，主基金级=各份额类别合计；季频数据源→fund_tna）',

  -- ---- 份额变动（份，期间） --------------------------------------------------
  `SHARES_BEGIN`          decimal(24,4)   DEFAULT NULL COMMENT '期初基金份额总额（份）',
  `SHARES_END`            decimal(24,4)   DEFAULT NULL COMMENT '期末基金份额总额（份）',
  `PURCH_SHARES`          decimal(24,4)   DEFAULT NULL COMMENT '本期申购份额（份）',
  `REDEM_SHARES`          decimal(24,4)   DEFAULT NULL COMMENT '本期赎回份额（份）',

  -- ---- 持有人（期末，年报） --------------------------------------------------
  `HOLDER_COUNT`          bigint          DEFAULT NULL COMMENT '期末基金份额持有人户数（户）',
  `INST_PCT`              decimal(9,4)    DEFAULT NULL COMMENT '机构投资者持有比例（%）',
  `RETAIL_PCT`            decimal(9,4)    DEFAULT NULL COMMENT '个人投资者持有比例（%）',

  -- ---- 货币基金特色（天/%，货基专属，其他品种为NULL） ------------------------
  `MAT_MAX`               decimal(12,2)   DEFAULT NULL COMMENT '报告期内投资组合平均剩余期限最高值（天，货基专属）',
  `MAT_MIN`               decimal(12,2)   DEFAULT NULL COMMENT '报告期内投资组合平均剩余期限最低值（天，货基专属）',
  `MAT_END`               decimal(12,2)   DEFAULT NULL COMMENT '期末投资组合平均剩余期限（天，货基专属；60/90/120天监管线）',
  `SMD_MAX`               decimal(12,2)   DEFAULT NULL COMMENT '报告期内投资组合平均剩余存续期限最高值（天，货基专属）',
  `SMD_MIN`               decimal(12,2)   DEFAULT NULL COMMENT '报告期内投资组合平均剩余存续期限最低值（天，货基专属）',
  `SMD_END`               decimal(12,2)   DEFAULT NULL COMMENT '期末投资组合平均剩余存续期限（天，货基专属）',
  `DEV_HIGH`              decimal(12,6)   DEFAULT NULL COMMENT '报告期内偏离度最高值（%，货基专属，影子定价）',
  `DEV_LOW`               decimal(12,6)   DEFAULT NULL COMMENT '报告期内偏离度最低值（%，货基专属，影子定价）',
  `DEV_AVG`               decimal(12,6)   DEFAULT NULL COMMENT '报告期内偏离度绝对值简单平均值（%，货基专属）',
  `DEV_GT05_COUNT`        int             DEFAULT NULL COMMENT '报告期内偏离度绝对值在0.5%（含）以上的次数（货基专属）',

  `TIME_ADD`              timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`ID`),
  KEY `idx_statement` (`STATEMENT_ID`)
)
  COMMENT='基金报告期指标表（业绩/财务/费用实提/期末规模/份额变动/持有人结构/货币基金特色宽表，一行一报告）';
