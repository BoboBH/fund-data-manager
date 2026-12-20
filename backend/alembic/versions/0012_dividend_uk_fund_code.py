"""分红事件表 UK 纳入 FUND_CODE(支持分级多行; UK 重定义, 幂等语义收紧)

DividendPipeline 双源化(2026-12-20): XBRL 分红实例 HTML 按"下属分级基金"
给出每类份额的分红方案(元/10份), 同一公告产生多行(每份额类别一行,
FUND_CODE=各类交易代码)。现 UK(SOURCE_TYPE, ANNOUNCE_DETAIL_ID, EID_FUND_ID,
EX_DATE) 不含 FUND_CODE → 同公告 A/C 两类行互相冲突。

改为 UK(SOURCE_TYPE, ANNOUNCE_DETAIL_ID, EID_FUND_ID, EX_DATE, FUND_CODE):
- 幂等键收紧到 (来源,公告,基金,除息日,份额类别) —— 每类一行互不冲突;
- 既有数据每公告单行(master 份额), 重定义后仍满足新 UK, 无数据损失;
- downgrade 恢复原 UK(若存量已写入分级多行会因旧 UK 冲突失败——回滚前需
  先清理 C 类行, 注记于此)。
"""
from alembic import op

revision = "0012"
down_revision = "0011"

DDL = [
    """ALTER TABLE `eid_event_dividend`
  DROP INDEX `UK_SRC_ANNOUNCE_FUND_DATE`,
  ADD UNIQUE KEY `UK_SRC_ANNOUNCE_FUND_DATE` (`SOURCE_TYPE`, `ANNOUNCE_DETAIL_ID`, `EID_FUND_ID`, `EX_DATE`, `FUND_CODE`)""",
]


def upgrade() -> None:
    for sql in DDL:
        op.execute(sql)


def downgrade() -> None:
    op.execute(
        "ALTER TABLE `eid_event_dividend` "
        "DROP INDEX `UK_SRC_ANNOUNCE_FUND_DATE`, "
        "ADD UNIQUE KEY `UK_SRC_ANNOUNCE_FUND_DATE` (`SOURCE_TYPE`, `ANNOUNCE_DETAIL_ID`, `EID_FUND_ID`, `EX_DATE`)")
