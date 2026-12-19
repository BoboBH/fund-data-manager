-- ============================================================================
-- fund_tna 基金规模表（净资产/份额）
-- ============================================================================
-- 设计说明：
-- 1. 一行 = 一只主基金在一个披露期末日的规模快照：
--    NET_ASSETS 期末净资产（元）、SHARES_OUT 期末份额总额（份）。
-- 2. 披露频率：境内公募法定按季度披露（季报，季度结束后15个工作日内），
--    半年报/年报亦披露且更细；ETF 份额每日公告，可日频写入，同一张表兼容。
-- 3. FUND_ID 为主基金层面（fund 层标识，同 fund_manager_tenure 口径），
--    资产净值与份额总额按主基金披露，多份额类别不重复登记；
--    份额类别级规模由 fund_shareclass_tna 承接。
-- 4. CURRENCY 为计价货币（境内季报均以人民币计价；境外份额预留）。
-- 5. 主键 (FUND_ID, VAL_DATE) 防重；FUND_ID 逻辑外键→fund_info.fund_id。
-- ============================================================================

DROP TABLE IF EXISTS `fund_tna`;
CREATE TABLE `fund_tna` (
  `FUND_ID`               int unsigned    NOT NULL COMMENT '基金ID（逻辑外键→fund_info.fund_id）',
  `VAL_DATE`              date            NOT NULL COMMENT '披露期末日（季报/半年报/年报期末日；ETF为公告对应交易日）',
  `NET_ASSETS`            decimal(22,2)   DEFAULT NULL COMMENT '期末基金资产净值（元；未披露为NULL）',
  `SHARES_OUT`            decimal(22,2)   DEFAULT NULL COMMENT '期末基金份额总额（份；未披露为NULL）',
  `CURRENCY`              char(3)         NOT NULL DEFAULT 'CNY' COMMENT '计价货币，ISO 4217 三位货币码（CNY/USD/HKD等）',
  `TIME_ADD`              timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`FUND_ID`, `VAL_DATE`),
  KEY `idx_val_date` (`VAL_DATE`)
)
  COMMENT='基金规模表（fund层主基金期末净资产与份额总额，境内季频/ETF日频共用；类别级见fund_shareclass_tna）';
