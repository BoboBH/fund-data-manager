-- ============================================================================
-- fund_rpt_statement 基金定期报告主表（季报/半年报/年报）
-- ============================================================================
-- 设计说明：
-- 1. 一行 = 一份定期报告实体（诚实记录），持仓/资产分布/指标三张子表
--    统一经 STATEMENT_ID 挂接本表，期次/公告日只在此维护一份。
-- 2. RPT_TYPE 显式存储、不从期末月推导：
--    a) 中国 6-30、12-31 为双报告期末（二季报 vs 半年报、四季报 vs 年报并存）；
--    b) 境外基金财年期末不固定（美式财年 6/9 月截止常见），半年/年报按期间
--       性质归入 HY/FY，期末日任意。
-- 3. 主基金层面：定期报告以主基金为单位披露（份额类别不单独出报告），
--    FUND_ID 为主基金ID（逻辑外键→fund_info.fund_id），多份额类别不重复登记；
--    期末份额/资产净值等头线数据由 metric / fund_tna 承载，不在主表冗余。
-- 4. 更正公告/重发可新增 statement 行（子表按 STATEMENT_ID 全删全加），
--    历史版本保留不删除。
-- 5. 无唯一键：同一 (FUND_ID, PERIOD_END, RPT_TYPE) 只应有一份现行报告，
--    唯一性由业务端（装数入口）保证。
-- ============================================================================

DROP TABLE IF EXISTS `fund_rpt_statement`;
CREATE TABLE `fund_rpt_statement` (
  `ID`                    bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '报告ID（主键，子表挂接键）',
  `FUND_ID`               int unsigned    NOT NULL COMMENT '主基金ID（逻辑外键→fund_info.fund_id；定期报告以主基金为单位披露，多份额类别不重复登记）',
  `RPT_TYPE`              char(2)         NOT NULL DEFAULT '' COMMENT '报告类型，枚举：Q1=第一季度报告/Q2=第二季度报告/Q3=第三季度报告/Q4=第四季度报告/HY=半年度报告/FY=年度报告（境外财年报告按期间性质归入HY/FY）',
  `PERIOD_START`          date            NOT NULL COMMENT '报告期起始日',
  `PERIOD_END`            date            NOT NULL COMMENT '报告期末日',
  `ANNOUNCE_DATE`         date            DEFAULT NULL COMMENT '公告日（期次判定，倒退不覆盖）',
  `TITLE`                 varchar(200)    DEFAULT NULL COMMENT '报告标题原文（诚实记录）',
  `TIME_ADD`              timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`ID`),
  KEY `idx_fund_period` (`FUND_ID`, `PERIOD_END`)
)
  COMMENT='基金定期报告主表（主基金级，一份报告一行，RPT_TYPE显式存类型，子表经STATEMENT_ID挂接）';
