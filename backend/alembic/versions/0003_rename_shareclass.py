"""fund_shareclass_info 更名 eid_fund_shareclass_info(对齐 eid_ 前缀规范)

RENAME TABLE 原地更名,数据/索引/权限全保留(非破坏性)。更名后表仍为份额级
业务主档而非 EID 平台镜像表,但命名与 eid_* 表族对齐(用户 2026-12-19 指定),
同步 ALTER TABLE COMMENT 去除"表名无 eid_ 前缀为用户指定"的历史注记。

恢复注记: MySQL DDL 自动提交; downgrade 反向 RENAME 并还原 0002 原表 COMMENT。
"""
from alembic import op

revision = "0003"
down_revision = "0002"

# 镜像锁契约(test_models_mirror 解析 0*.py 的 DDL 列表, 仅认 CREATE TABLE 语句;
# 本迁移只 RENAME 不建表, 故 DDL 留空, 更名映射经 RENAMES 供其改写表名登记)。
DDL: list[str] = []
RENAMES = {"fund_shareclass_info": "eid_fund_shareclass_info"}

COMMENT_NEW = ("基金份额级信息表(份额宇宙主档,净值快照自动扩充;"
               "已对齐eid_前缀规范,系份额级业务主档而非EID平台镜像表)")
COMMENT_OLD = ("基金份额级信息表(份额宇宙主档,净值快照自动扩充;"
               "表名无eid_前缀为用户指定,系业务主档而非EID镜像表)")


def upgrade() -> None:
    op.execute("RENAME TABLE `fund_shareclass_info` TO `eid_fund_shareclass_info`")
    op.execute(f"ALTER TABLE `eid_fund_shareclass_info` COMMENT='{COMMENT_NEW}'")


def downgrade() -> None:
    op.execute("RENAME TABLE `eid_fund_shareclass_info` TO `fund_shareclass_info`")
    op.execute(f"ALTER TABLE `fund_shareclass_info` COMMENT='{COMMENT_OLD}'")
