"""EID基金申赎状态公告落地表 eid_fund_subs_ann

SubsPipeline 的落地表(开放/暂停/恢复事件时序, 一公告一基金一行): 扫描
eid_bulletin FC190090(开放日常申购)/FC190100(暂停大额申购, 兼含暂停申购全停
与 EID 混入的恢复/调整类)/FC190110(恢复大额申购)公告 → PDF 文本/标题状态规则
(funddm/eid/subs_rules.derive_action, 与 shareclass-enrich 共享同一套规则)→
按 UK(ANNOUNCE_DETAIL_ID, FUND_CODE) ODKU 幂等落地。语义不明公告(如"调整大额"
方向不明)不产事件行, 仅台账留痕不静默。

份额表当前状态快照(SUBS_STATUS/SUBS_STATUS_DATE/MAX_PURCHASE)不在本 pipeline
写入 —— 快照归 ETL 统一处理层/shareclass-enrich 维护, 本表只承载事件时序原样
解析结果, 是快照派生的上游输入。

恢复注记: 行内容可由 eid_bulletin + 归档 PDF 重跑 pipeline 全量重建(ODKU 幂等),
DROP 不损失原始数据; 建表非破坏性(不触碰既有表)。
"""
from alembic import op

revision = "0010"
down_revision = "0009"

DDL = [
    """CREATE TABLE `eid_fund_subs_ann` (
  `ID`                 BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `ANNOUNCE_DETAIL_ID` BIGINT UNSIGNED NOT NULL COMMENT '公告明细ID(逻辑外键→eid_bulletin.UPLOAD_INFO_DETAIL_ID)',
  `FUND_CODE`          VARCHAR(16)     NOT NULL COMMENT '基金代码(份额级)',
  `FUND_SHORT_NAME`    VARCHAR(256)    NULL COMMENT '基金简称',
  `REPORT_CODE`        VARCHAR(16)     NOT NULL COMMENT '公告类型码:FC190090开放/FC190100暂停大额/FC190110恢复',
  `ACTION_TYPE`        VARCHAR(16)     NOT NULL COMMENT '动作类型:OPEN开放/STOP暂停申购/STOP_LARGE暂停大额/RESUME恢复大额',
  `ANNOUNCE_DATE`      DATE            NULL COMMENT '公告上传日期',
  `EFFECT_DATE`        DATE            NULL COMMENT '限制生效起始日(公告正文解析;未解析NULL)',
  `MAX_PURCHASE`       DECIMAL(18,2)   NULL COMMENT '单日单账户累计申购限额(元,FC190100正文提取;未下载/未解析NULL)',
  `CONFIDENCE`         VARCHAR(8)      NOT NULL DEFAULT 'LOW' COMMENT '解析置信度:HIGH标题+正文双命中/MEDIUM正文或标题单命中/LOW待复核',
  `PARSE_NOTE`         VARCHAR(500)    NULL COMMENT '解析备注(命中规则/上下文)',
  `TIME_ADD`           TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`        TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_ANN_FUND` (`ANNOUNCE_DETAIL_ID`, `FUND_CODE`),
  KEY `IDX_FUND_DATE` (`FUND_CODE`, `ANNOUNCE_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金申赎状态公告落地表(开放/暂停/恢复事件时序,一公告一基金一行)'""",
]


def upgrade() -> None:
    for sql in DDL:
        op.execute(sql)


def downgrade() -> None:
    op.execute("DROP TABLE `eid_fund_subs_ann`")
