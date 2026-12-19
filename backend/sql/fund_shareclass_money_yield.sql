-- ============================================================================
-- fund_shareclass_money_yield 货币基金收益表（share class 层）
-- ============================================================================
-- 设计说明：
-- 1. 覆盖货币市场基金（含场内货币ETF、场外货币基金）每日收益指标，
--    一行 = 一个 SEC_ID（份额类别）在一个估值日的收益数据，
--    唯一键为 PRIMARY KEY (SEC_ID, VAL_DATE)。
-- 2. 货币基金单位净值恒为 1.0000，收益通过本表两个指标表达：
--    INCOME_PER_10K = 每万份收益（当日每万份基金份额实际收益，元）；
--    YIELD_7D = 7日年化收益率（近7个估值日收益的年化值，%）。
-- 3. 境外货币基金无「万份收益」概念，仅公布7日年化类指标
--    （如美国7日SEC收益），此时 INCOME_PER_10K 为 NULL，
--    口径差异由业务层处理。
-- 4. SEC_ID 为份额类别ID（逻辑外键→fund_shareclass_info.sec_id，bond_ref 发号），
--    不建物理外键，由业务层校验存在性。
-- ============================================================================

DROP TABLE IF EXISTS `fund_shareclass_money_yield`;
CREATE TABLE `fund_shareclass_money_yield` (
  `SEC_ID`                int             NOT NULL COMMENT '份额类别ID（逻辑外键→fund_shareclass_info.sec_id，由bond_ref统一发号）',
  `VAL_DATE`              date            NOT NULL COMMENT '净值日期（估值日，以收益归属日为准）',
  `CURRENCY`              char(3)         NOT NULL DEFAULT 'CNY' COMMENT '币种，ISO 4217 三位货币码（与净值币种一致）',
  `INCOME_PER_10K`        decimal(20,8)   DEFAULT NULL COMMENT '每万份收益（当日每万份基金份额实际收益，元；境外份额可能无此指标为NULL）',
  `YIELD_7D`              decimal(12,6)   DEFAULT NULL COMMENT '7日年化收益率（%，近7个估值日收益年化；未公布为NULL）',
  `TIME_ADD`              timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`SEC_ID`, `VAL_DATE`),
  KEY `idx_val_date` (`VAL_DATE`)
)
  COMMENT='货币基金收益表（share class层：每万份收益/7日年化收益率，SEC_ID+VAL_DATE唯一）';
