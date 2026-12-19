-- ============================================================================
-- fund_manager_tenure 基金经理任职历史表
-- ============================================================================
-- 设计说明：
-- 1. 一行 = 一位经理在一只基金上的一段任职区间，任职起止以基金公司公告为准。
-- 2. 分段规则：基金任职人名单发生变动（增聘/解聘）时，在公告日切断重开——
--    既有经理的当前段在公告日填写 END_DATE 并新开一段，
--    新任经理自公告日新开一段。
--    例：张三2020-01-01独任，2022-06-01增聘李四，则拆成两段任职期：
--    张三 2020-01-01~2022-06-01（独任）；张三 2022-06-01~NULL（与李四共同）；
--    李四 2022-06-01~NULL。
-- 3. 任职关系只登记在主基金（fund 层）层面，同一基金多份额类别
--    不重复登记，份额类别信息由 fund_shareclass_info 承接。
-- 4. 主键 (MANAGER_ID, FUND_ID, START_DATE)：同一经理同一基金同一日
--    只能开始一段任职，天然防重。
-- 5. 逻辑外键：MANAGER_ID→fund_manager_info.MANAGER_ID，
--    FUND_ID→fund_info.fund_id（主基金），业务层校验。
-- ============================================================================

DROP TABLE IF EXISTS `fund_manager_tenure`;
CREATE TABLE `fund_manager_tenure` (
  `MANAGER_ID`            int             NOT NULL COMMENT '经理ID（逻辑外键→fund_manager_info.MANAGER_ID）',
  `FUND_ID`               int unsigned    NOT NULL COMMENT '基金ID（逻辑外键→fund_info.fund_id，主基金层面）',
  `START_DATE`            date            NOT NULL COMMENT '任职开始日（以基金公司公告为准）',
  `END_DATE`              date            DEFAULT NULL COMMENT '任职结束日（离任公告日；NULL=现任）',
  `TIME_ADD`              timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`MANAGER_ID`, `FUND_ID`, `START_DATE`),
  KEY `idx_fund_start` (`FUND_ID`, `START_DATE`)
)
  COMMENT='基金经理任职历史表（经理×主基金×任职区间，名单变动时按公告日分段，仅登记fund层）';
