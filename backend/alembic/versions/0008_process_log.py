"""通用处理台账表 eid_process_log(防重复处理记录)

处理型 pipeline 的通用防重复机制: (PROCESS_TYPE, TARGET_ID) 唯一键, 单目标处理
成功后写 DONE / 失败写 FAILED, DETAIL 记错误摘要或提取摘要。首个使用方为市场
全量概要解析 pipeline(pipelines/gaiyao_market, PROCESS_TYPE='gaiyao_parse',
TARGET_ID=CAST(eid_bulletin.UPLOAD_INFO_DETAIL_ID AS CHAR)): 扫描侧 LEFT JOIN
只排除 DONE —— FAILED 行下轮自动重试(重试友好), 后续 nav_history/fee_tune 等
处理域按同表扩 PROCESS_TYPE 复用。

恢复注记: 表内容是可再生派生台账(清空后重跑 pipeline 即重建), DROP 不损失
原始数据; 建表非破坏性(不触碰既有表)。
"""
from alembic import op

revision = "0008"
down_revision = "0007"

DDL = [
    """CREATE TABLE `eid_process_log` (
  `ID`           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `PROCESS_TYPE` VARCHAR(32)     NOT NULL COMMENT '处理类型(如gaiyao_parse/nav_history/fee_tune)',
  `TARGET_ID`    VARCHAR(64)     NOT NULL COMMENT '目标对象ID(公告UPLOAD_INFO_DETAIL_ID/日期窗口等)',
  `STATUS`       VARCHAR(16)     NOT NULL DEFAULT 'DONE' COMMENT '处理状态:DONE成功/FAILED失败',
  `DETAIL`       VARCHAR(1000)   NULL COMMENT '处理详情(错误摘要/提取摘要)',
  `TIME_ADD`     TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`  TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_TYPE_TARGET` (`PROCESS_TYPE`, `TARGET_ID`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID处理台账(通用防重复处理记录)'""",
]


def upgrade() -> None:
    for sql in DDL:
        op.execute(sql)


def downgrade() -> None:
    op.execute("DROP TABLE `eid_process_log`")
