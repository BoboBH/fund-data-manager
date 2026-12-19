"""公募管理公司落地表 eid_fund_mgmt_company(公告公司端点原样名单 + 属性占位列)

一行 = 一家公募管理公司(公司维度, COMPANY_CODE 唯一键)。行来自 EID 公告侧
公司名单端点 fund_compay_affiche.do(2026-12-18 实证: 无参数单次 GET 即返回
全部 150 家, aaData 每行 {code, name}), 由 funddm.collectors.mgmt_company.
company_refresh ODKU 幂等落地。FULLNAME 取端点 row.name 原样。

EID 公司端无属性数据源(fund_compay_detail.html 实测不含成立日期/注册资本/
法定代表人/官网/地址字段), INCEPT_DATE/REG_CAPITAL/LEGAL_REP/WEBSITE/ADDRESS
五列为占位 NULL, 待用户 ETL 从其他数据源补齐, 本流程绝不触碰。

恢复注记: MySQL DDL 自动提交, upgrade 中途失败需手工
DROP TABLE eid_fund_mgmt_company 后重跑(见 downgrade)。
"""
from alembic import op

revision = "0005"
down_revision = "0004"

DDL = [
    """CREATE TABLE `eid_fund_mgmt_company` (
  `ID`              BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `COMPANY_CODE`    VARCHAR(20)      NOT NULL COMMENT 'EID公司代码(公告端点row.code,如71510000)',
  `FULLNAME`        VARCHAR(256)     NULL COMMENT '公司全称(公告端点row.name,原样)',
  `FIRST_SEEN_DATE` DATE             NULL COMMENT '首次发现日期',
  `INCEPT_DATE`     DATE             NULL COMMENT '公司成立日期——EID公司页无此字段,恒NULL,用户ETL从其他源补齐',
  `REG_CAPITAL`     DECIMAL(18,2)    NULL COMMENT '注册资本(万元)——EID无源,恒NULL,用户ETL补齐',
  `LEGAL_REP`       VARCHAR(100)     NULL COMMENT '法定代表人——EID无源,恒NULL,用户ETL补齐',
  `WEBSITE`         VARCHAR(200)     NULL COMMENT '公司官网——EID无源,恒NULL,用户ETL补齐',
  `ADDRESS`         VARCHAR(200)     NULL COMMENT '办公地址——EID无源,恒NULL,用户ETL补齐',
  `TIME_ADD`        TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`     TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_COMPANY_CODE` (`COMPANY_CODE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金管理公司落地表(原样名单+属性占位NULL)'""",
]


def upgrade() -> None:
    for sql in DDL:
        op.execute(sql)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS `eid_fund_mgmt_company`")
