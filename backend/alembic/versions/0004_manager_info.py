"""基金经理人员落地表 eid_fund_manager_info(事件表派生, 人员属性为占位列)

一行 = 一位基金经理(人员维度, NAME 唯一键)。行由 eid_event_manager 的
DISTINCT MANAGER_NAME 派生(funddm.collectors.manager_info.manager_info_refresh,
ODKU 幂等, 无 HTTP)。EID 平台无性别/出生年份/学历/简介数据源, GENDER/
BIRTH_YEAR/EDUCATION/BIO 四列为占位 NULL, 待用户 ETL 从其他数据源补齐;
CAREER_START_DATE 可由任职表(fund_manager_tenure)派生, 同为 ETL 侧计算。
首次发现来源固定 FC100050(基金经理变更公告, 当前 EID 唯一可用来源)。

恢复注记: MySQL DDL 自动提交, upgrade 中途失败需手工
DROP TABLE eid_fund_manager_info 后重跑(见 downgrade)。
"""
from alembic import op

revision = "0004"
down_revision = "0003"

DDL = [
    """CREATE TABLE `eid_fund_manager_info` (
  `ID`                 BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `NAME`               VARCHAR(100)     NOT NULL COMMENT '经理姓名(来自FC100050变更公告解析,EID唯一可用来源)',
  `FIRST_SEEN_SOURCE`  VARCHAR(32)      NOT NULL DEFAULT 'FC100050' COMMENT '首次发现来源公告类型码',
  `FIRST_SEEN_DATE`    DATE             NULL COMMENT '首次发现日期',
  `GENDER`             CHAR(1)          NULL COMMENT '性别:M男/F女——EID无源,恒NULL,用户ETL从其他数据源补齐',
  `BIRTH_YEAR`         SMALLINT         NULL COMMENT '出生年份——EID无源,恒NULL,用户ETL补齐',
  `EDUCATION`          VARCHAR(30)      NULL COMMENT '学历——EID无源,恒NULL,用户ETL补齐',
  `BIO`                VARCHAR(4000)    NULL COMMENT '个人简介——EID无源,恒NULL,用户ETL补齐',
  `CAREER_START_DATE`  DATE             NULL COMMENT '首次担任基金经理日期——可由任职表派生,ETL侧计算',
  `TIME_ADD`           TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`        TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_NAME` (`NAME`),
  KEY `IDX_FIRST_SEEN_DATE` (`FIRST_SEEN_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金经理人员落地表(原样,人员属性EID无源为占位NULL)'""",
]


def upgrade() -> None:
    for sql in DDL:
        op.execute(sql)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS `eid_fund_manager_info`")
