-- ============================================================================
-- fund_shareclass_price 场内基金行情表（share class 层）
-- ============================================================================
-- 设计说明：
-- 1. 覆盖场内挂牌份额的日频行情（ETF / LOF场内份额 / 场内货币基金 /
--    场内REITs 等），一行 = 一个 SEC_ID（份额类别）在一个交易日的行情快照，
--    唯一键为 PRIMARY KEY (SEC_ID, TRADE_DATE)。
-- 2. 价格四要素 OPEN / HIGH / LOW / CLOSE 均为未复权价格；
--    PRE_CLOSE 为交易所公布的前收盘价（除权除息后已修正），
--    CHG_PCT = (CLOSE / PRE_CLOSE - 1) * 100。
--    前后复权因子随分红/拆分事件累积：FWD_ADJ_FACTOR 以最新交易日为 1.0
--    向历史递减（看图连续口径），BWD_ADJ_FACTOR 以上市日为 1.0 递增
--    （区间收益口径），换算恒等式见列注释。
-- 3. VOL = 成交量（份）；AMOUNT = 成交额（元）。
-- 4. IOPV 为 ETF 实时参考净值在收盘时点的快照，仅ETF有值，
--    非ETF份额为 NULL；与 fund_shareclass_nav 的正式净值相互独立。
-- 5. SEC_ID 为份额类别ID（逻辑外键→fund_shareclass_info.sec_id，bond_ref 发号），
--    不建物理外键，由业务层校验存在性。
-- ============================================================================

DROP TABLE IF EXISTS `fund_shareclass_price`;
CREATE TABLE `fund_shareclass_price` (
  `SEC_ID`                int             NOT NULL COMMENT '份额类别ID（逻辑外键→fund_shareclass_info.sec_id，由bond_ref统一发号）',
  `TRADE_DATE`            date            NOT NULL COMMENT '交易日',
  `CURRENCY`              char(3)         NOT NULL DEFAULT 'CNY' COMMENT '成交币种，ISO 4217 三位货币码（港交所上市份额为HKD等）',
  `OPEN`                  decimal(20,8)   DEFAULT NULL COMMENT '开盘价（未复权；当日无成交为NULL）',
  `HIGH`                  decimal(20,8)   DEFAULT NULL COMMENT '最高价（未复权）',
  `LOW`                   decimal(20,8)   DEFAULT NULL COMMENT '最低价（未复权）',
  `CLOSE`                 decimal(20,8)   DEFAULT NULL COMMENT '收盘价（未复权）',
  `PRE_CLOSE`             decimal(20,8)   DEFAULT NULL COMMENT '前收盘价（交易所口径，除权除息后已修正）',
  `CHG_PCT`               decimal(12,6)   DEFAULT NULL COMMENT '涨跌幅（%，=(CLOSE/PRE_CLOSE-1)*100；缺前收盘为NULL）',
  `VOL`                   bigint          DEFAULT NULL COMMENT '成交量（份）',
  `AMOUNT`                decimal(20,4)   DEFAULT NULL COMMENT '成交额（元/成交币种计）',
  `IOPV`                  decimal(20,8)   DEFAULT NULL COMMENT 'ETF参考净值IOPV（收盘时点快照，仅ETF有值，非ETF为NULL）',
  `FWD_ADJ_FACTOR`        decimal(20,8)   DEFAULT NULL COMMENT '前复权因子（最新交易日为1.0向历史回溯递减；前复权价=CLOSE×FWD_ADJ_FACTOR）',
  `BWD_ADJ_FACTOR`        decimal(20,8)   DEFAULT NULL COMMENT '后复权因子（上市日为1.0起随分红/拆分累积递增；后复权价=CLOSE×BWD_ADJ_FACTOR）',
  `TIME_ADD`              timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`SEC_ID`, `TRADE_DATE`),
  KEY `idx_trade_date` (`TRADE_DATE`)
)
  COMMENT='场内基金行情表（share class层：日线OHLC/成交量额/IOPV，SEC_ID+TRADE_DATE唯一）';
