-- ============================================================================
-- fund_shareclass_nav 场外基金净值表（share class 层）
-- ============================================================================
-- 设计说明：
-- 1. 覆盖场外基金（含 QDII、香港互认等非场内挂牌份额）每日净值，
--    一行 = 一个 SEC_ID（份额类别）在一个估值日的净值，无历史覆盖问题。
-- 2. 唯一键为 PRIMARY KEY (SEC_ID, VAL_DATE)，同一份额同一估值日仅一条。
-- 3. 三种净值口径：NAV=单位净值；ACC_NAV=累计净值（含历史分红折算）；
--    ADJ_NAV=复权净值（分红再投资调整，收益/业绩计算的标准口径）；
--    ADJ_FACTOR=后复权因子（基准日1.0起随分红/拆分累积），
--    恒等式 ADJ_NAV=NAV×ADJ_FACTOR 可作装数自校验。
-- 4. PRE_NAV 为前一估值日单位净值；NAV_CHANGE / NAV_CHANGE_PCT 由
--    NAV 与 PRE_NAV 计算得出，首期为 NULL。
-- 5. 货币基金 NAV 恒为 1.0000，其万份收益 / 7日年化等收益指标不入本表，
--    由 fund_shareclass_money_yield 承接。
-- 6. SEC_ID 为份额类别ID（逻辑外键→fund_shareclass_info.sec_id，bond_ref 发号），
--    不建物理外键，由业务层校验存在性。
-- ============================================================================

DROP TABLE IF EXISTS `fund_shareclass_nav`;
CREATE TABLE `fund_shareclass_nav` (
  `SEC_ID`                int             NOT NULL COMMENT '份额类别ID（逻辑外键→fund_shareclass_info.sec_id，由bond_ref统一发号）',
  `VAL_DATE`              date            NOT NULL COMMENT '净值日期（估值日，以净值归属日为准，非公布日）',
  `CURRENCY`              char(3)         NOT NULL DEFAULT 'CNY' COMMENT '净值币种，ISO 4217 三位货币码（QDII/境外份额可为USD/HKD等）',
  `NAV`                   decimal(20,8)   DEFAULT NULL COMMENT '单位净值（每份基金份额净值；货币基金固定1.0000）',
  `PRE_NAV`               decimal(20,8)   DEFAULT NULL COMMENT '前一估值日单位净值（首期为NULL）',
  `NAV_CHANGE`            decimal(20,8)   DEFAULT NULL COMMENT '单位净值日变动额（较前一估值日，正为涨；首期为NULL）',
  `NAV_CHANGE_PCT`        decimal(12,6)   DEFAULT NULL COMMENT '单位净值日变动率（%，较前一估值日；首期为NULL）',
  `ACC_NAV`               decimal(20,8)   DEFAULT NULL COMMENT '累计净值（单位净值+历史累计分红折算，未公布为NULL）',
  `ADJ_NAV`               decimal(20,8)   DEFAULT NULL COMMENT '复权净值（分红再投资调整后净值，区间收益计算口径，未公布为NULL）',
  `ADJ_FACTOR`            decimal(20,8)   DEFAULT NULL COMMENT '后复权因子（以成立日为基准1.0起累积，分红/拆分事件递增；ADJ_NAV=NAV×ADJ_FACTOR，未披露为NULL）',
  `TIME_ADD`              timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`SEC_ID`, `VAL_DATE`),
  KEY `idx_val_date` (`VAL_DATE`)
)
  COMMENT='场外基金净值表（share class层：单位/累计/复权净值，SEC_ID+VAL_DATE唯一）';
