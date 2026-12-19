"""经理变更表 XBRL 三列模型扩列(eid_fund_manager_change_ann 增 3 列; ALTER ADD 非破坏性, 不动既有数据)

ManagerChangePipeline 双源化(2026-12-19): 解析来源从 PDF 文本单一源升级为
XBRL 结构化 HTML 优先 + PDF 文本回退, 新增三列承载 XBRL 路由信息:

- OTHER_MANAGERS: 三列模型第三列(共同管理本基金的其他基金经理=留任共同经理,
  顿号分隔); PDF 源行同义映射旧 CO_MANAGERS 附注键, 口径统一;
- SOURCE_KIND: 行解析来源, 'XBRL'=结构化 HTML / 'PDF'=PDF 文本(存量 56 行
  升级默认 'PDF', 不回溯改写);
- XBRL_URL: XBRL 实例视图 URL(instance_html_view.do?instanceid=...), 审计
  回溯用; PDF 源行为 NULL。

列序注记: ALTER TABLE ADD COLUMN 物理追加在表尾(TIME_UPDATE 之后), models.py
同序追加 —— 镜像锁(tests/test_models_mirror)按物理列序比对。

恢复注记: OTHER_MANAGERS 可由归档 XBRL HTML/PDF 重跑 pipeline 重建; SOURCE_
KIND/XBRL_URL 为簿记列; downgrade 删 3 列不损失原始数据。
"""
from alembic import op

revision = "0011"
down_revision = "0010"

DDL = [
    """ALTER TABLE `eid_fund_manager_change_ann`
  ADD COLUMN `OTHER_MANAGERS` VARCHAR(500) NULL COMMENT '其他基金经理(留任共同经理,顿号分隔;概要/XBRL三列模型的第三列)',
  ADD COLUMN `SOURCE_KIND`    VARCHAR(16)  NOT NULL DEFAULT 'PDF' COMMENT '解析来源:XBRL结构化HTML/PDF文本(过渡期双源)',
  ADD COLUMN `XBRL_URL`       VARCHAR(500) NULL COMMENT 'XBRL HTML的URL或instance_html_view入参'""",
]


def upgrade() -> None:
    for sql in DDL:
        op.execute(sql)


def downgrade() -> None:
    op.execute(
        "ALTER TABLE `eid_fund_manager_change_ann` "
        "DROP COLUMN `OTHER_MANAGERS`, DROP COLUMN `SOURCE_KIND`, "
        "DROP COLUMN `XBRL_URL`")
