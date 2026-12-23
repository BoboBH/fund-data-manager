-- ============================================================================
-- eid_fund_rpt_perf EID 基金报告业绩表现长表【EID数据源表】
-- ============================================================================
-- 设计说明：
-- 1. 数据源为 EID 披露的基金季报/年报"份额净值增长率及其与同期业绩比较基准
--    收益率的比较"章节（PDF 结构化解析落地）——按份额类别 × 业绩阶段的长表，
--    一行 = 一份报告 × 一个份额类别 × 一个业绩阶段。
-- 2. 参考表 fund_rpt_metric 为主基金/类别级宽表且刻意不含多阶段（设计说明3：
--    年度间比较由下游加工）；EID 季报/年报原文按阶段并列披露（过去三个月/
--    六个月/一年/三年/五年/自基金合同生效起至今），诚实记录原则下独立成
--    长表，多期比较仍可由下游按 STAGE 加工。
-- 3. STAGE 枚举：3M=过去三个月/6M=过去六个月/1Y=过去一年/3Y=过去三年/
--    5Y=过去五年/INCE=自基金合同生效起至今；新基金不足阶段为缺行（不造数据）。
-- 4. 经 STATEMENT_ID 挂接主表；CLASS_CODE 与 metric 表同口径。
-- 5. UK (STATEMENT_ID, CLASS_CODE, STAGE)：满足表规范唯一键要求。
-- ============================================================================

DROP TABLE IF EXISTS `eid_fund_rpt_perf`;
CREATE TABLE `eid_fund_rpt_perf` (
  `ID`                    bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `STATEMENT_ID`          bigint unsigned NOT NULL COMMENT '报告ID（逻辑外键→eid_fund_rpt_statement.id）',
  `CLASS_CODE`            varchar(20)     NOT NULL DEFAULT '' COMMENT '份额类别代码（EID季报净值表现按类别分节披露：如中银稳进睿利债券发起A/C各一节；空串=主基金级）',
  `STAGE`                 varchar(6)      NOT NULL COMMENT '业绩阶段，枚举：3M=过去三个月/6M=过去六个月/1Y=过去一年/3Y=过去三年/5Y=过去五年/INCE=自基金合同生效起至今',
  `NAV_RET`               decimal(12,6)   DEFAULT NULL COMMENT '阶段份额净值增长率①（%）',
  `NAV_STD`               decimal(12,6)   DEFAULT NULL COMMENT '阶段净值增长率标准差②（%）',
  `BENCH_RET`             decimal(12,6)   DEFAULT NULL COMMENT '阶段业绩比较基准收益率③（%）',
  `BENCH_STD`             decimal(12,6)   DEFAULT NULL COMMENT '阶段业绩比较基准收益率标准差④（%）',
  `TIME_ADD`              timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`ID`),
  UNIQUE KEY `uk_statement_class_stage` (`STATEMENT_ID`, `CLASS_CODE`, `STAGE`),
  KEY `idx_class_stage` (`CLASS_CODE`, `STAGE`)
)
  COMMENT='EID基金报告业绩表现长表【EID数据源表：数据源为EID披露的基金季报/年报净值表现章节，PDF结构化解析落地】（份额类别×业绩阶段，一行=一类别一阶段）';
  