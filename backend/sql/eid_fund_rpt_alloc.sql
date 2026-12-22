-- ============================================================================
-- eid_fund_rpt_alloc EID 基金报告分类统计表（季报/半年报/年报）【EID数据源表】
-- 数据源为 EID 披露的基金季报/年报（PDF 结构化解析落地）。
-- 对照参考表 fund_rpt_alloc 差异：ASSET_CLASS 扩展 4=债券品种（EID 季报
-- "报告期末按债券品种分类的债券投资组合"，ITEM_NAME=国家债券/金融债券/
-- 同业存单/企业债券等品种原文）。
-- ============================================================================
-- 设计说明：
-- 1. 一行 = 一个统计维度下的一个分类值（ASSET_CLASS=维度，ITEM_NAME=分类值）：
--      ASSET_CLASS=大类资产 → ITEM_NAME=股票(权益)/债券(固收)/现金/其他
--      ASSET_CLASS=行业     → ITEM_NAME=消费/金融/制造/医药等（披露原文）
--      ASSET_CLASS=地区     → ITEM_NAME=美国/香港/英国等（QDII各国家地区投资分布）
--    维度封闭枚举，仅此三类；资产总值/资产净值合计行不入本表。
-- 2. 诚实记录：ITEM_NAME 保留披露原文，资产大类与行业两个章节独立入库、
--    互不推导，占比勾稽校验由下游分析层处理。
-- 3. 双口径：PCT_ASSET 占资产总值比例 / PCT_TNA 占资产净值总额比例，
--    按实际披露口径填写，未披露的口径为 NULL。
-- 4. 经 STATEMENT_ID 挂接报告主表（fund_rpt_statement.id，逻辑外键），
--    期次/公告日由主表承载；
--    本表为主基金层面（定期报告以主基金为单位披露，多份额类别不重复登记）。
-- 5. 唯一键 (STATEMENT_ID, ASSET_CLASS, ITEM_NAME)：同一报告同一维度下
--    同一分类值仅一行；装数入口仍按 STATEMENT_ID 全删全加，
--    唯一键作重复数据最后防线。
-- ============================================================================

DROP TABLE IF EXISTS `eid_fund_rpt_alloc`;
CREATE TABLE `eid_fund_rpt_alloc` (
  `ID`                    bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `STATEMENT_ID`          bigint unsigned NOT NULL COMMENT '报告ID（逻辑外键→fund_rpt_statement.id）',
  `ASSET_CLASS`           char(2)         NOT NULL COMMENT '统计维度，枚举：1=大类资产/2=行业/3=地区（QDII各国家地区证券市场投资分布）/4=债券品种（EID季报按品种分类章节）',
  `ITEM_NAME`             varchar(100)    NOT NULL DEFAULT '' COMMENT '分类值名称（披露原文）：大类资产维度为股票(权益)/债券(固收)/现金/其他；行业维度为消费/金融等行业名称；地区维度为美国/香港等国家地区名称',
  `AMOUNT`                decimal(22,2)   DEFAULT NULL COMMENT '期末金额（元，CURRENCY计价；仅占比披露时为NULL）',
  `PCT_ASSET`             decimal(12,6)   DEFAULT NULL COMMENT '占基金资产总值比例（%，按实际披露口径填写）',
  `PCT_TNA`               decimal(12,6)   DEFAULT NULL COMMENT '占基金资产净值总额比例（%，按实际披露口径填写）',
  `CURRENCY`              char(3)         NOT NULL DEFAULT 'CNY' COMMENT '金额计价货币，ISO 4217 三位货币码',
  `TIME_ADD`              timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`ID`),
  UNIQUE KEY `uk_statement_class_item` (`STATEMENT_ID`, `ASSET_CLASS`, `ITEM_NAME`)
)
  COMMENT='EID基金报告分类统计表【EID数据源表：数据源为EID披露的基金季报/年报，PDF结构化解析落地】（大类资产/行业/地区/债券品种分布，ASSET_CLASS维度+ITEM_NAME分类值）';
