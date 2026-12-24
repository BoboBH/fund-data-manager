-- ============================================================================
-- eid_fund_rpt_metric EID 基金报告期指标表（宽表）【EID数据源表】
-- ============================================================================
-- 设计说明：
-- 1. 参考 fund_rpt_metric 结构；EID 适配核心差异：
--    a) EID 季报的主要财务指标/净值表现/份额变动均【按份额类别并列披露】
--       （A/C 类各自一列），故本表增加 CLASS_CODE 维度——一行 =
--       一份报告 × 一个份额类别（CLASS_CODE='' 为主基金级合计/年报主基金字段）；
--    b) 季报专属指标补充：期末基金份额净值 NAV_END / 加权平均基金份额本期利润
--       AVG_PROFIT_PER_SHARE（季报主要财务指标五项中的 EID 特有项）。
-- 2. 一行 = 一份报告 × 一个份额类别的期间指标集合；年报持有人结构/货基特色
--    为主基金级（CLASS_CODE=''）承载。
-- 3. 经 STATEMENT_ID 挂接主表（逻辑外键）；数值 NULL = 暂未披露，0 = 真实值。
-- ============================================================================

DROP TABLE IF EXISTS `eid_fund_rpt_metric`;
CREATE TABLE `eid_fund_rpt_metric` (
  `ID`                    bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `STATEMENT_ID`          bigint unsigned NOT NULL COMMENT '报告ID（逻辑外键→eid_fund_rpt_statement.id）',
  `CLASS_CODE`            varchar(20)     NOT NULL DEFAULT '' COMMENT '份额类别代码（EID季报按类别并列披露：如中银稳进睿利债券发起A/C各自一行；空串=主基金级合计/年报主基金字段）',
  `FUND_CODE`             varchar(20)     NOT NULL DEFAULT '' COMMENT '份额类别基金交易代码（解析自报告基金产品概况"下属N级基金的交易代码"成对行，按简称列位对齐；空串=基金级/未披露类别码，此时即本基金代码）',

  -- ---- 季报主要财务指标（元，期间，类别级） ----------------------------------
  `PROFIT_REALIZED`       decimal(22,2)   DEFAULT NULL COMMENT '本期已实现收益（元；EID季报主要财务指标第1项）',
  `PROFIT_PERIOD`         decimal(22,2)   DEFAULT NULL COMMENT '本期利润（元；EID季报主要财务指标第2项）',
  `AVG_PROFIT_PER_SHARE`  decimal(22,8)   DEFAULT NULL COMMENT '加权平均基金份额本期利润（元/份；EID季报主要财务指标第3项）',
  `TNA_CLASS`             decimal(22,2)   DEFAULT NULL COMMENT '期末基金资产净值（元；EID季报主要财务指标第4项，类别级）',
  `NAV_END`               decimal(20,8)   DEFAULT NULL COMMENT '期末基金份额净值（元/份；EID季报主要财务指标第5项，类别级）',

  -- ---- 期末规模与份额变动（主基金级合计，元/份，期间） ----------------------
  `TA`                    decimal(22,2)   DEFAULT NULL COMMENT '期末基金资产总值（元；报告期末基金资产组合情况合计行）',
  `TNA`                   decimal(22,2)   DEFAULT NULL COMMENT '期末基金资产净值合计（元，主基金级=各份额类别合计）',
  `SHARES_BEGIN`          decimal(24,4)   DEFAULT NULL COMMENT '期初基金份额总额（份；EID季报开放式基金份额变动，类别级）',
  `SHARES_END`            decimal(24,4)   DEFAULT NULL COMMENT '期末基金份额总额（份；EID季报开放式基金份额变动，类别级）',
  `PURCH_SHARES`          decimal(24,4)   DEFAULT NULL COMMENT '本期申购份额（份；含红利再投，EID季报开放式基金份额变动，类别级）',
  `REDEM_SHARES`          decimal(24,4)   DEFAULT NULL COMMENT '本期赎回份额（份；EID季报开放式基金份额变动，类别级）',

  -- ---- 持有人（期末，年报，主基金级） ---------------------------------------
  `HOLDER_COUNT`          bigint          DEFAULT NULL COMMENT '期末基金份额持有人户数（户；年报披露）',
  `INST_PCT`              decimal(9,4)    DEFAULT NULL COMMENT '机构投资者持有比例（%，年报披露）',
  `RETAIL_PCT`            decimal(9,4)    DEFAULT NULL COMMENT '个人投资者持有比例（%，年报披露）',

  -- ---- 货币基金特色（天/%，货基专属，主基金级） ------------------------------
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
  UNIQUE KEY `uk_statement_class` (`STATEMENT_ID`, `CLASS_CODE`),
  KEY `idx_class` (`CLASS_CODE`)
)
  COMMENT='EID基金报告期指标表【EID数据源表：数据源为EID披露的基金季报/年报，PDF结构化解析落地】（业绩/份额变动/持有人/货基特色宽表，一行=一份报告×一个份额类别）';
