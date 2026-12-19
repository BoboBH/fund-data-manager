-- ============================================================================
-- fund_shareclass_fee 基金费率表（share class 层：申购费/赎回费/业绩报酬）
-- ============================================================================
-- 设计说明：
-- 1. 一行 = 一个份额类别的一类费用的一档费率；费率是份额类别级属性
--    （A/C 份额费率不同），SEC_ID 为份额类别级 SEC_ID。
-- 2. 费型分工：本表只承接申购费/赎回费/业绩报酬三类需要阶梯或条件
--    表达的费用；管理费/托管费/销售服务费/总费率等持续年费率
--    由 fund_shareclass_info 承接，两边不重复。
-- 3. 只存当前生效版本，不记历史调档与费率优惠活动（历史另行承接）。
-- 4. 阶梯规则：TIER_UNIT=1 按申购金额（元）分档，TIER_UNIT=2 按持有
--    天数分档，TIER_UNIT=3 按持有年限（年）分档，TIER_UNIT=4 单档
--    不分阶梯；TIER_MIN 含下限，TIER_MAX 不含上限（NULL=无上限）。
--    示例：申购费 [0,100万)→1.5%、[100万,500万)→1.0%、[500万,NULL)→每笔1000元。
-- 5. RATE 与 FIXED_AMT 互斥：比例档填 RATE，固定金额档填 FIXED_AMT
--    （如「大于500万元 每笔1000元」），币种由 CURRENCY 表达。
-- 6. 业绩报酬（FEE_TYPE=3）附加三要素：PERF_HURDLE_RATE 门槛收益率 /
--    PERF_HWM 是否高水位法 / PERF_FREQ 业绩计提频率；其他费型为NULL。
-- 7. 主键 (SEC_ID, FEE_TYPE, TIER_UNIT, TIER_MIN) 天然防重；
--    SEC_ID 逻辑外键→fund_shareclass_info.sec_id，由业务层校验。
-- ============================================================================

DROP TABLE IF EXISTS `fund_shareclass_fee`;
CREATE TABLE `fund_shareclass_fee` (
  `SEC_ID`                int             NOT NULL COMMENT '份额类别ID（逻辑外键→fund_shareclass_info.sec_id，由bond_ref统一发号）',
  `FEE_TYPE`              tinyint         NOT NULL DEFAULT 1 COMMENT '费用类型，枚举：1=申购费/2=赎回费/3=业绩报酬',
  `TIER_UNIT`             tinyint         NOT NULL DEFAULT 1 COMMENT '阶梯单位，枚举：1=按申购金额(元)/2=按持有天数/3=按持有年限(年)/4=单档不分阶梯',
  `TIER_MIN`              decimal(18,2)   NOT NULL DEFAULT 0 COMMENT '档下限（含）：TIER_UNIT=1时为申购金额元，TIER_UNIT=2时为持有天数，TIER_UNIT=3时为持有年限，TIER_UNIT=4时为0',
  `TIER_MAX`              decimal(18,2)   DEFAULT NULL COMMENT '档上限（不含；NULL=无上限），单位同TIER_MIN',
  `RATE`                  decimal(12,6)   DEFAULT NULL COMMENT '费率（%，比例档；如1.500000）；固定金额档为NULL',
  `FIXED_AMT`             decimal(18,2)   DEFAULT NULL COMMENT '固定金额（元/笔，如1000.00；比例档为NULL）',
  `CURRENCY`              char(3)         NOT NULL DEFAULT 'CNY' COMMENT 'FIXED_AMT币种，ISO 4217 三位货币码',
  `PERF_HURDLE_RATE`      decimal(12,6)   DEFAULT NULL COMMENT '业绩报酬门槛收益率（%年化，如8.000000；NULL=无门槛；仅FEE_TYPE=3）',
  `PERF_HWM`              tinyint         DEFAULT NULL COMMENT '是否高水位法，枚举：0否/1是（NULL=不适用；仅FEE_TYPE=3）',
  `PERF_FREQ`             tinyint         DEFAULT NULL COMMENT '业绩计提频率，枚举：1=每日/2=每周/3=每月/4=每季/5=每年/6=赎回时（NULL=不适用；仅FEE_TYPE=3）',
  `TIME_ADD`              timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`SEC_ID`, `FEE_TYPE`, `TIER_UNIT`, `TIER_MIN`)
)
  COMMENT='基金费率表（share class层：申购费/赎回费按阶梯档记录，业绩报酬含门槛/高水位/计提频率，仅存当前版本）';
