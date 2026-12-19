"""份额表富化列(eid_fund_shareclass_info 增 8 列; ALTER ADD 非破坏性, 不动既有数据)

为 shareclass-enrich 富化流程(funddm.collectors.shareclass_enrich)扩列:

费率列(DECIMAL(12,6), %): 来自 eid_event_fee(FC140010 费率变更事件)最新事件的
NEW_RATE, 仅采 CONFIDENCE HIGH/MEDIUM; 变更前初始费率待招募书解析二期。

申赎列: 来自 FC190090(开放申购)/FC190100(暂停大额申购)/FC190110(恢复)公告的
PDF 正文规则提取与标题关键词推导(UPLOAD_DATE >= 2026-01-01 全窗口重放, 后到
公告覆盖先前状态):

- SUBS_STATUS: OPEN 开放 / STOP_LARGE 暂停大额申购 / STOP 暂停申购; NULL=未捕获;
- SUBS_STATUS_DATE: 产生当前状态的公告上传日;
- MAX_PURCHASE: 单日单账户申购限额(元, 仅来自公告正文, 万元表述×10000 折算);
- MIN_PURCHASE: 最低申购金额(元) —— 招募说明书二期解析, 当前恒 NULL;
- ENRICH_DATE: 本行申赎/费率字段最近一次刷新日期(CLI shareclass-enrich 重跑刷新)。

列序注记: ALTER TABLE ADD COLUMN 物理追加在表尾(TIME_UPDATE 之后), models.py
同序追加 —— 镜像锁(tests/test_models_mirror)按物理列序比对。

恢复注记: MySQL DDL 自动提交。upgrade 幂等性差(列已存在时报 1060 重跑失败),
中途失败需手工核对已加列数后补齐; downgrade 删除本迁移 8 列 —— 富化列为可再生
派生数据(重跑 shareclass-enrich 即恢复), 丢弃不损失原始数据。
"""
from alembic import op

revision = "0006"
down_revision = "0005"

DDL = [
    """ALTER TABLE `eid_fund_shareclass_info`
  ADD COLUMN `MGMT_FEE_RATE`      DECIMAL(12,6) NULL COMMENT '管理费率(%,来自最新FC140010费率变更事件NEW_RATE;变更前初始费率待招募书解析二期)',
  ADD COLUMN `CUSTODY_FEE_RATE`   DECIMAL(12,6) NULL COMMENT '托管费率(%,来源同管理费率)',
  ADD COLUMN `SALES_FEE_RATE`     DECIMAL(12,6) NULL COMMENT '销售服务费率(%,来源同管理费率;无销售服务费份额为NULL)',
  ADD COLUMN `SUBS_STATUS`        VARCHAR(20)   NULL COMMENT '申购状态:OPEN开放/STOP_LARGE暂停大额申购/STOP暂停申购(最新FC190系公告推导;NULL=未捕获)',
  ADD COLUMN `SUBS_STATUS_DATE`   DATE          NULL COMMENT '申购状态公告日期',
  ADD COLUMN `MAX_PURCHASE`       DECIMAL(18,2) NULL COMMENT '单日单账户申购限额(元,来自暂停大额申购公告正文提取)',
  ADD COLUMN `MIN_PURCHASE`       DECIMAL(18,2) NULL COMMENT '最低申购金额(元,招募说明书二期解析,当前恒NULL)',
  ADD COLUMN `ENRICH_DATE`        DATE          NULL COMMENT '富化日期(本行申赎/费率字段最近一次刷新日期)'""",
]


def upgrade() -> None:
    for sql in DDL:
        op.execute(sql)


def downgrade() -> None:
    op.execute(
        "ALTER TABLE `eid_fund_shareclass_info` "
        "DROP COLUMN `MGMT_FEE_RATE`, DROP COLUMN `CUSTODY_FEE_RATE`, "
        "DROP COLUMN `SALES_FEE_RATE`, DROP COLUMN `SUBS_STATUS`, "
        "DROP COLUMN `SUBS_STATUS_DATE`, DROP COLUMN `MAX_PURCHASE`, "
        "DROP COLUMN `MIN_PURCHASE`, DROP COLUMN `ENRICH_DATE`")
