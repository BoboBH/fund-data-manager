"""天天基金网拆分/份额折算落地表 em_fund_split

EmSplitPipeline(接口 funddataIndex_Interface.aspx?dt=9 拆分信息, 源 jjcf_data;
分红 dt=8 在 em_fund_div, 拆分独立成表——源语义两接口互斥)。UK FUND_CODE+
SPLIT_DATE+SPLIT_TYPE(同基金同日理论上可既有份额分拆又有份额折算, 类型入 UK
防互覆)。SPLIT_RATIO 数值(1份拆N份)或'暂未披露'→NULL(未来事件源端未披露),
EXTRA_TEXT 存源第 6 字段原样(语义未定, 审计留痕)。

恢复注记: 行内容可由 raw 归档(eastmoney/)重跑 pipeline 全量重建(ODKU 幂等),
DROP 不损失原始数据; 建表非破坏性(不触碰既有表)。
"""
from alembic import op

revision = "0015"
down_revision = "0014"

DDL = [
    """CREATE TABLE IF NOT EXISTS `em_fund_split` (
  `ID`             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `FUND_CODE`      VARCHAR(16)  NOT NULL COMMENT '基金代码(天天基金6位码)',
  `FUND_NAME`      VARCHAR(256) NULL COMMENT '基金简称',
  `SPLIT_DATE`     DATE         NOT NULL COMMENT '拆分/折算日(源data[2];UK支柱,空值炸页不入)',
  `SPLIT_TYPE`     VARCHAR(16)  NOT NULL COMMENT '类型(源data[3];份额分拆/份额折算)',
  `SPLIT_RATIO`    DECIMAL(20,8) NULL COMMENT '拆分比例,1份拆N份(源data[4]数值;暂未披露→NULL)',
  `EXTRA_TEXT`     VARCHAR(64)  NULL COMMENT '源第6字段原样(语义未定,审计留痕)',
  `SOURCE_YEAR`    SMALLINT     NULL COMMENT '源 year 过滤参数(采集轮次留痕)',
  `TIME_ADD`       TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`    TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_EM_SPLIT` (`FUND_CODE`, `SPLIT_DATE`, `SPLIT_TYPE`),
  KEY `IDX_SPLIT_DATE` (`SPLIT_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='天天基金网基金拆分/份额折算表(dt=9接口,UK基金+拆分日+类型)'""",
]


def upgrade() -> None:
    for sql in DDL:
        op.execute(sql)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS `em_fund_split`")
