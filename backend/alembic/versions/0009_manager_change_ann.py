"""EID基金经理变更公告解析表 eid_fund_manager_change_ann

ManagerChangePipeline 的落地表(一公告一基金一行): 扫描 eid_bulletin FC100050
经理变更公告 → PDF 文本/标题解析 → 变更生效日期/离任经理/新任经理(多值顿号
分隔, 对齐 master 的 PORTFOLIO_MANAGER 多值约定) → 本表按
UK(ANNOUNCE_DETAIL_ID, FUND_CODE) 幂等落地。HIGH 行(标题+正文双命中)同时派生
eid_fund_info.MANAGER_NAME 现任经理快照; 表本身是 fund_manager_tenure 任职
分段推导的输入(用户 master 设计: MANAGER_ID×FUND_ID×START_DATE 段,
END_DATE=离任公告日)。

恢复注记: 行内容可由归档 PDF 重跑 pipeline 全量重建(先删后插幂等), DROP 不
损失原始数据; 建表非破坏性(不触碰既有表)。
"""
from alembic import op

revision = "0009"
down_revision = "0008"

DDL = [
    """CREATE TABLE `eid_fund_manager_change_ann` (
  `ID`              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `ANNOUNCE_DETAIL_ID` BIGINT UNSIGNED NOT NULL COMMENT '公告明细ID(逻辑外键→eid_bulletin.UPLOAD_INFO_DETAIL_ID)',
  `FUND_CODE`       VARCHAR(16)     NOT NULL COMMENT '基金代码(份额级)',
  `FUND_SHORT_NAME` VARCHAR(256)    NULL COMMENT '基金简称(公告标题提取)',
  `ANNOUNCE_DATE`   DATE            NULL COMMENT '公告上传日期',
  `CHANGE_DATE`     DATE            NULL COMMENT '变更生效日期(公告正文解析:自X日起/生效日期;未解析到为NULL)',
  `OUT_MANAGERS`    VARCHAR(500)    NULL COMMENT '离任基金经理(顿号分隔多人;纯增聘公告为NULL)',
  `IN_MANAGERS`     VARCHAR(500)    NULL COMMENT '新任基金经理(顿号分隔多人;纯离任公告为NULL)',
  `CONFIDENCE`      VARCHAR(8)      NOT NULL DEFAULT 'LOW' COMMENT '解析置信度:HIGH标题+正文双命中/MEDIUM正文单命中/LOW仅标题',
  `PARSE_NOTE`      VARCHAR(500)    NULL COMMENT '解析备注(命中的规则名/上下文)',
  `TIME_ADD`        TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`     TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_ANN_FUND` (`ANNOUNCE_DETAIL_ID`, `FUND_CODE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金经理变更公告解析表(一公告一基金一行,离任/新任多值顿号分隔)'""",
]


def upgrade() -> None:
    for sql in DDL:
        op.execute(sql)


def downgrade() -> None:
    op.execute("DROP TABLE `eid_fund_manager_change_ann`")
