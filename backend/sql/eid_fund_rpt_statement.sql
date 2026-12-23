-- ============================================================================
-- eid_fund_rpt_statement EID 基金定期报告主表（季报/半年报/年报）【EID数据源表】
-- ============================================================================
-- 设计说明：
-- 1. 参考 fund_rpt_statement 结构；数据源为 EID（中国证监会基金电子披露网站）
--    披露的基金定期报告，经 PDF 结构化解析落地——表说明标记【EID数据源表】。
-- 2. 一行 = 一份定期报告实体；持仓/分类统计/指标/业绩表现四张子表统一经
--    STATEMENT_ID 挂接本表，期次/公告日只在此维护一份。
-- 3. EID 挂接：BULLETIN_ID = eid_bulletin.UPLOAD_INFO_DETAIL_ID（源公告唯一键，
--    PDF 经 instance_show_pdf_id.do 下载，SRC_PDF_RAW_PATH 存 raw 归档路径），
--    重发/更正公告为不同 BULLETIN_ID → 各自成行，历史版本保留不删除。
-- 4. RPT_TYPE 显式存储；主基金层面以 EID_FUND_ID 挂接 eid_fund_info，
--    多份额类别不重复登记（份额级数据在 metric/perf 子表按 CLASS_CODE 承载）。
-- 5. UK (EID_FUND_ID, RPT_TYPE, PERIOD_END)：一份报告一行的强幂等口径
--    (2026-12-23 改造: 原 BULLETIN_ID 锚在双链路下同报告双 id 致重复,
--    统一后重发/更正公告按同 UK ODKU 覆盖, BULLETIN_ID 保留为溯源列)。
-- ============================================================================

DROP TABLE IF EXISTS `eid_fund_rpt_statement`;
CREATE TABLE `eid_fund_rpt_statement` (
  `ID`                    bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '报告ID（主键，子表挂接键）',
  `EID_FUND_ID`           int unsigned    NOT NULL COMMENT 'EID基金ID（逻辑外键→eid_fund_info.EID_FUND_ID；定期报告以主基金为单位披露）',
  `BULLETIN_ID`           bigint unsigned NOT NULL COMMENT '源公告ID（逻辑外键→eid_bulletin.UPLOAD_INFO_DETAIL_ID；EID数据源锚点，重发/更正公告各自成行）',
  `RPT_TYPE`              char(2)         NOT NULL DEFAULT '' COMMENT '报告类型，枚举：Q1=第一季度报告/Q2=第二季度报告/Q3=第三季度报告/Q4=第四季度报告/HY=半年度报告/FY=年度报告',
  `PERIOD_START`          date            NOT NULL COMMENT '报告期起始日',
  `PERIOD_END`            date            NOT NULL COMMENT '报告期末日',
  `ANNOUNCE_DATE`         date            DEFAULT NULL COMMENT '公告日（EID披露日期，期次判定倒退不覆盖）',
  `TITLE`                 varchar(200)    DEFAULT NULL COMMENT '报告标题原文（诚实记录）',
  `SRC_PDF_RAW_PATH`      varchar(256)    DEFAULT NULL COMMENT '源PDF归档路径（eid_raw_fetch_catalog.RAW_PATH，可回溯原文）',
  `TIME_ADD`              timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`ID`),
  UNIQUE KEY `uk_fund_type_period` (`EID_FUND_ID`, `RPT_TYPE`, `PERIOD_END`),
  KEY `idx_fund_period` (`EID_FUND_ID`, `PERIOD_END`)
)
  COMMENT='EID基金定期报告主表【EID数据源表：数据源为EID披露的基金季报/半年报/年报，PDF结构化解析落地】（一份报告一行，子表经STATEMENT_ID挂接）';
