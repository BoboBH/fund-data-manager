-- ============================================================================
-- fund_manager_info 基金经理信息表
-- ============================================================================
-- 设计说明：
-- 1. 一行 = 一位基金经理的人员主档（人维度，不含任职关系）。
-- 2. MANAGER_ID 为本表自增主键；人员非证券，不从 bond_ref 发 SEC_ID。
-- 3. 与基金的任职关系（哪只基金、任职起止、是否现任）不入本表；
--    fund_info.PORTFOLIO_MANAGER 为文本快照，任职明细由 fund_manager_tenure 承接。
-- 4. 管理基金数量 / 管理规模 / 任职回报等为派生或时变指标，不入本表。
-- ============================================================================

DROP TABLE IF EXISTS `fund_manager_info`;
CREATE TABLE `fund_manager_info` (
  `MANAGER_ID`            int             NOT NULL AUTO_INCREMENT COMMENT '经理ID（主键，自增）',
  `NAME`                  varchar(100)    NOT NULL DEFAULT '' COMMENT '姓名（原始名，中文/外文均存原文）',
  `GENDER`                char(1)         DEFAULT NULL COMMENT '性别，枚举：M=男/F=女；未公开为NULL',
  `BIRTH_YEAR`            smallint        DEFAULT NULL COMMENT '出生年份（4位年份；未公开为NULL）',
  `EDUCATION`             varchar(30)     DEFAULT NULL COMMENT '学历，枚举：博士/硕士/MBA/学士/其他',
  `BIO`                   varchar(4000)   DEFAULT NULL COMMENT '个人简介/从业履历',
  `CAREER_START_DATE`     date            DEFAULT NULL COMMENT '首次担任基金经理日期',
  `IS_VALID`              tinyint         NOT NULL DEFAULT 1 COMMENT '是否有效（逻辑删除标志），枚举：1=有效/0=已删除；默认1',
  `TIME_ADD`              timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`MANAGER_ID`),
  KEY `idx_name` (`NAME`)
)
  COMMENT='基金经理信息表（人员主档，任职明细由fund_manager_tenure承接）';
