"""基金份额级信息表 fund_shareclass_info(份额宇宙主档,净值快照自动扩充)

注意: 表名无 eid_ 前缀是用户明确指定 —— 本表是份额级业务主档(28k+ 代码的
份额宇宙),不是 EID 平台镜像表;与 eid_* 采集表以命名区分,故在表 COMMENT
与文件 docstring 中注明。逻辑外键 EID_FUND_ID→eid_fund_info.EID_FUND_ID,
无物理外键(项目约定)。

后续变更: 0003 已将该表 RENAME 为 `eid_fund_shareclass_info`(对齐 eid_ 前缀
规范),上注命名 rationale 作废;本迁移 DDL 保留历史原貌。

恢复注记: MySQL DDL 自动提交, upgrade 中途失败需手工
DROP TABLE fund_shareclass_info 后重跑(见 downgrade)。
"""
from alembic import op

revision = "0002"
down_revision = "0001"

DDL = [
    """CREATE TABLE `fund_shareclass_info` (
  `ID`             BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `CODE`           VARCHAR(16)      NOT NULL COMMENT '份额代码(6位交易代码,本表业务主键)',
  `EID_FUND_ID`    VARCHAR(16)      NOT NULL COMMENT 'EID母基金族ID,逻辑外键→eid_fund_info.EID_FUND_ID',
  `CLASS_CODE`     VARCHAR(16)      NOT NULL COMMENT 'EID份额等级代码(如2030-1030)',
  `NAME`           VARCHAR(256)     NULL COMMENT '份额级简称(来自净值披露行,如"博时精选混合C")',
  `SHARE_SEQ`      VARCHAR(8)       NULL COMMENT '份额序列(A/B/C/D/E/H/I/Y/T等,取自简称尾部字母;主份额为空)',
  `EXCHANGE`       VARCHAR(16)      NULL COMMENT '交易场所:SSE/SZSE/OTC(ETF与LOF按简称+代码前缀推断,暂缺NULL)',
  `INCEPTION_DATE` DATE             NULL COMMENT '份额成立日(当前用族成立日播种,后续按新增份额公告精化)',
  `TIME_ADD`       TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`    TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_CODE` (`CODE`),
  KEY `IDX_EID_FUND_ID` (`EID_FUND_ID`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='基金份额级信息表(份额宇宙主档,净值快照自动扩充;表名无eid_前缀为用户指定,系业务主档而非EID镜像表)'""",
]


def upgrade() -> None:
    for sql in DDL:
        op.execute(sql)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS `fund_shareclass_info`")
