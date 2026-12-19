-- ============================================================================
-- fund_shareclass_div_split 基金分红拆分合并表（share class 层）
-- ============================================================================
-- 设计说明：
-- 1. 承接份额级公司行为：现金分红 / 份额拆分 / 份额合并（折算），
--    一行 = 一个 SEC_ID（份额类别）在一个除权除息日的一个事件；
--    分红条款（政策）在 fund_shareclass_info.dividend_policy，本表承接事件。
-- 2. DIV_TYPE 字典：1=现金分红 / 8=拆分或合并（拆分与合并的方向
--    由 SPLIT_RATIO 表达）；两类事件字段互斥——
--    DIV_TYPE=1 时 DIV_PER_SHARE 必填、SPLIT_RATIO 为 NULL；
--    DIV_TYPE=8 时 SPLIT_RATIO 必填、DIV_PER_SHARE 为 NULL。
-- 3. SPLIT_RATIO 方向约定：每份份额折算为 SPLIT_RATIO 份，
--    SPLIT_RATIO > 1 为拆分（1份→多份，净值同步缩小），
--    SPLIT_RATIO < 1 为合并（多份→1份，净值同步放大）。
-- 4. 唯一键为 PRIMARY KEY (SEC_ID, EX_DATE, DIV_TYPE)：同一份额
--    同一除权日同类型事件仅一条；分红与拆分合并同日发生时各占一条。
-- 5. SEC_ID 为份额类别ID（逻辑外键→fund_shareclass_info.sec_id，bond_ref 发号），
--    不建物理外键，由业务层校验存在性。
-- ============================================================================

DROP TABLE IF EXISTS `fund_shareclass_div_split`;
CREATE TABLE `fund_shareclass_div_split` (
  `SEC_ID`                int             NOT NULL COMMENT '份额类别ID（逻辑外键→fund_shareclass_info.sec_id，由bond_ref统一发号）',
  `EX_DATE`               date            NOT NULL COMMENT '除权除息日（分红除息日/拆分合并折算日）',
  `DIV_TYPE`              tinyint         NOT NULL DEFAULT 1 COMMENT '事件类型，枚举：1=现金分红/8=拆分或合并',
  `ANNOUNCE_DATE`         date            DEFAULT NULL COMMENT '分红/拆分公告日（权益分派公告披露日）',
  `RECORD_DATE`           date            DEFAULT NULL COMMENT '权益登记日（登记在册持有人享有本次分红/拆分权益）',
  `PAY_DATE`              date            DEFAULT NULL COMMENT '红利发放日（分红到账日；拆分/合并为NULL）',
  `DIV_PER_SHARE`         decimal(20,8)   DEFAULT NULL COMMENT '每份分红金额（元/CURRENCY计；仅DIV_TYPE=1时有值）',
  `SPLIT_RATIO`           decimal(20,8)   DEFAULT NULL COMMENT '拆分/合并比例（每份份额折算为SPLIT_RATIO份；>1拆分，<1合并；仅DIV_TYPE=8时有值）',
  `CURRENCY`              char(3)         NOT NULL DEFAULT 'CNY' COMMENT '分红币种，ISO 4217 三位货币码（QDII/境外份额可为USD/HKD等）',
  `TIME_ADD`              timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`SEC_ID`, `EX_DATE`, `DIV_TYPE`)
)
  COMMENT='基金分红拆分合并表（share class层：现金分红/份额拆分/份额合并，SPLIT_RATIO>1拆分、<1合并）';
