"""天天基金网数据源落地表 em_fund_nav / em_fund_div

EmNavPipeline(全市场净值快照, UK FUND_CODE+VAL_DATE; VAL_DATE=源批次级
showday, QDII 类迟披露基金实际估值日可能滞后 1-2 天, 用户确认接受批次日归属)
与 EmDivPipeline(dt=8 基金分红事件, UK FUND_CODE+EX_DATE, 元/份口径)的落地表。
列按天天基金网源结构定义, 设计文档 docs/superpowers/specs/
2026-12-20-em-fund-source-design.md §2(实证)/§3(DDL)。

恢复注记: 行内容可由 raw 归档(eastmoney/)重跑 pipeline 全量重建(ODKU 幂等),
DROP 不损失原始数据; 建表非破坏性(不触碰既有表)。
"""
from alembic import op

revision = "0013"
down_revision = "0012"

DDL = [
    """CREATE TABLE `em_fund_nav` (
  `ID`             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `FUND_CODE`      VARCHAR(16)  NOT NULL COMMENT '基金代码(天天基金6位码)',
  `VAL_DATE`       DATE         NOT NULL COMMENT '净值日期(源批次级showday[0];QDII等迟披露基金实际估值日可能滞后1-2天,行值为其最新已披露值)',
  `FUND_NAME`      VARCHAR(256) NULL COMMENT '基金简称',
  `UNIT_NAV`       DECIMAL(20,8) NULL COMMENT '单位净值(源data[3];货币基金等特殊口径原样入库)',
  `ACC_NAV`        DECIMAL(20,8) NULL COMMENT '累计净值(源data[4])',
  `PRE_UNIT_NAV`   DECIMAL(20,8) NULL COMMENT '前一交易日单位净值(源data[5])',
  `PRE_ACC_NAV`    DECIMAL(20,8) NULL COMMENT '前一交易日累计净值(源data[6])',
  `SUBS_STATUS`    VARCHAR(20)  NULL COMMENT '申购状态,净值日当日状态(与净值同批返回,源data[9]:开放申购/暂停申购/限制大额申购等)',
  `REDEEM_STATUS`  VARCHAR(20)  NULL COMMENT '赎回状态,净值日当日状态(与净值同批返回,源data[10]:开放赎回/暂停赎回等)',
  `PULL_DATE`      DATE         NOT NULL COMMENT '采集批次日(本次快照拉取日期,与VAL_DATE区分;同日多拉互为镜像)',
  `TIME_ADD`       TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`    TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_FUND_DATE` (`FUND_CODE`, `VAL_DATE`),
  KEY `IDX_VAL_DATE` (`VAL_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='天天基金网场外基金净值日表(全市场快照镜像,UK基金+批次净值日)'""",
    """CREATE TABLE `em_fund_div` (
  `ID`             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `FUND_CODE`      VARCHAR(16)  NOT NULL COMMENT '基金代码(天天基金6位码)',
  `EX_DATE`        DATE         NOT NULL COMMENT '除息日(源data[3];同基金同除息日罕见多事件以最新拉取覆盖)',
  `FUND_NAME`      VARCHAR(256) NULL COMMENT '基金简称',
  `RECORD_DATE`    DATE         NULL COMMENT '权益登记日(源data[2])',
  `PAY_DATE`       DATE         NULL COMMENT '分红发放日(源data[5])',
  `PER_UNIT_DIV`   DECIMAL(20,8) NULL COMMENT '每份分红金额(元/份,源data[4])',
  `SOURCE_YEAR`    SMALLINT     NULL COMMENT '源年份过滤标签(拉取时year参数值;全量拉取为NULL)',
  `TIME_ADD`       TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`    TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_FUND_EXDATE` (`FUND_CODE`, `EX_DATE`),
  KEY `IDX_EX_DATE` (`EX_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='天天基金网基金分红事件表(dt=8基金分红,每份分红口径,UK基金+除息日)'""",
]


def upgrade() -> None:
    # 注: 不走 op.execute —— 其内部 text() 会把 COMMENT 里的 ":开放申购" 之类
    # (冒号紧跟 ] 等非 \w 字符)解析为绑定参数报错; exec_driver_sql 原样下发。
    # 注: 此法不支持 alembic --sql 离线模式(op.get_bind() 为 None); 本项目全部走实库升级, 无离线 SQL 生成需求。
    for sql in DDL:
        op.get_bind().exec_driver_sql(sql)


def downgrade() -> None:
    bind = op.get_bind()
    bind.exec_driver_sql("DROP TABLE `em_fund_div`")
    bind.exec_driver_sql("DROP TABLE `em_fund_nav`")
