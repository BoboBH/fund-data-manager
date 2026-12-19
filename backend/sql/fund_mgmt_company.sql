-- ============================================================================
-- fund_mgmt_company 基金管理公司信息表
-- ============================================================================
-- 设计说明：
-- 1. 一行 = 一家基金管理公司的机构主档；
--    本表 CODE 即 fund_info.MGMT_CO_CODE 所指向的机构代码（逻辑外键）。
-- 2. 托管人（托管银行等）暂不入本表，后续如需可扩展机构类型字段
--    或另建统一机构主档表。
-- 3. 管理规模 / 管理基金数量等时变与派生指标不入本表。
-- 4. 境外维度预留 LEI / EMPLOYEES，支持国际机构主档接入。
-- ============================================================================

DROP TABLE IF EXISTS `fund_mgmt_company`;
CREATE TABLE `fund_mgmt_company` (
  `COMPANY_ID`            int             NOT NULL AUTO_INCREMENT COMMENT '公司ID（主键，自增）',
  `CODE`                  varchar(20)     NOT NULL DEFAULT '' COMMENT '公司代码（外部机构代码，本表业务键；fund_info.MGMT_CO_CODE指向此列）',
  `FULLNAME`              varchar(200)    NOT NULL DEFAULT '' COMMENT '公司全称（原始注册名，中文/外文均存原文）',
  `SHORTNAME`             varchar(100)    NOT NULL DEFAULT '' COMMENT '公司简称（如：华夏基金）',
  `INCEPT_DATE`           date            DEFAULT NULL COMMENT '公司成立日期',
  `DOMICILE`              char(3)         NOT NULL DEFAULT 'CHN' COMMENT '注册地，ISO 3166-1 alpha-3 三位国家码（CHN/HKG/USA等）',
  `LEI`                   char(20)        DEFAULT NULL COMMENT '法人识别编码，ISO 17442 全球统一20位编码（境外机构主档标准键）',
  `REG_CAPITAL`           decimal(18,2)   DEFAULT NULL COMMENT '注册资本（万元）',
  `LEGAL_REP`             varchar(100)    DEFAULT NULL COMMENT '法定代表人',
  `EMPLOYEES`             int             DEFAULT NULL COMMENT '员工人数',
  `WEBSITE`               varchar(200)    DEFAULT NULL COMMENT '公司官网',
  `ADDRESS`               varchar(200)    DEFAULT NULL COMMENT '办公地址',
  `STATUS`                char(1)         NOT NULL DEFAULT 'A' COMMENT '存续状态，枚举：A=Active存续/D=Dead注销终止；默认A',
  `IS_VALID`              tinyint         NOT NULL DEFAULT 1 COMMENT '是否有效（逻辑删除标志），枚举：1=有效/0=已删除；默认1',
  `TIME_ADD`              timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`COMPANY_ID`),
  UNIQUE KEY `uk_code` (`CODE`)
)
  COMMENT='基金管理公司信息表（管理人机构主档，fund_info.MGMT_CO_CODE指向本表CODE）';
