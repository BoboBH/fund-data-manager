-- ============================================================================
-- fund_shareclass_tna 基金份额类别规模表（share class 层）
-- ============================================================================
-- 设计说明：
-- 1. 一行 = 一个份额类别在一个披露期末日的规模快照：
--    NET_ASSETS 期末净资产（元）、SHARES_OUT 期末份额（份），均按份额类别。
-- 2. 与 fund_tna 分工：fund_tna 为 fund 层主基金合计口径（中国季报披露级）；
--    本表为 share class 层明细口径（境外按类别披露规模/份额时承接），
--    Σ类别 ≈ 主基金合计；暂无按类别披露的数据时本表为空。
-- 3. SEC_ID 为份额类别ID（逻辑外键→fund_shareclass_info.sec_id，bond_ref 发号），
--    经 FUND_ID 查 fund 层：类别表无冗余 fund 关联时走 join。
-- 4. 主键 (SEC_ID, VAL_DATE) 防重；ETF 份额日频公告可日频写入，同一张表兼容。
-- ============================================================================

DROP TABLE IF EXISTS `fund_shareclass_tna`;
CREATE TABLE `fund_shareclass_tna` (
  `SEC_ID`                int             NOT NULL COMMENT '份额类别ID（逻辑外键→fund_shareclass_info.sec_id，由bond_ref统一发号）',
  `VAL_DATE`              date            NOT NULL COMMENT '披露期末日（季报/半年报/年报期末日；ETF为公告对应交易日）',
  `NET_ASSETS`            decimal(22,2)   DEFAULT NULL COMMENT '期末资产净值（元，本份额类别口径；未披露为NULL）',
  `SHARES_OUT`            decimal(22,2)   DEFAULT NULL COMMENT '期末份额（份，本SEC_ID口径：LOF场外份额SEC_ID记场外申赎存量、场内份额SEC_ID记交易所流通份额；未披露为NULL）',
  `CURRENCY`              char(3)         NOT NULL DEFAULT 'CNY' COMMENT '计价货币，ISO 4217 三位货币码（CNY/USD/HKD等）',
  `TIME_ADD`              timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`SEC_ID`, `VAL_DATE`),
  KEY `idx_val_date` (`VAL_DATE`)
)
  COMMENT='基金份额类别规模表（share class层期末净资产与份额，无按类别披露时为空）';
