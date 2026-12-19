"""基金概要富化列(eid_fund_info 增 9 列; ALTER ADD 非破坏性, 不动既有数据)

为概要刷新流程(funddm.collectors.gaiyao)扩列。基金产品资料概要是证监会标准化
法定披露文件(FA010070/FA010080, 全部基金同构标签), 解析落地理应原样对齐 EID
字段口径:

- OPERATION_MODE/OPEN_FREQ/CURRENCY: 运作方式(普通开放式等)/开放频率(每个开放日
  等)/交易币种(人民币等), 概况节键值对;
- BENCHMARK/INVESTMENT_OBJECTIVE/INVESTMENT_SCOPE/INVESTMENT_STRATEGY/RISK_PROFILE:
  业绩比较基准/投资目标/投资范围/主要投资策略/风险收益特征五段原文(去空白截断
  至列宽, VARCHAR(2000) 内完整覆盖绝大多数概要; 超长按列宽截断, 原文以 RAW 概要
  PDF 为准);
- GAIYAO_DATE: 概要编制日期(字段新鲜度; 重跑刷新置为所解析最新一份概要的编制日)。

列序注记: ALTER TABLE ADD COLUMN 物理追加在表尾(TIME_UPDATE 之后), models.py
同序追加 —— 镜像锁(tests/test_models_mirror)按物理列序比对。

恢复注记: MySQL DDL 自动提交, upgrade 幂等性差(列已存在时报 1060), 中途失败需
手工核对已加列数后补齐; downgrade 删除本迁移 9 列 —— 概要解析值为可再生派生数据
(重跑 gaiyao-refresh 即恢复), 丢弃不损失原始数据。
"""
from alembic import op

revision = "0007"
down_revision = "0006"

DDL = [
    """ALTER TABLE `eid_fund_info`
  ADD COLUMN `OPERATION_MODE`       VARCHAR(30)   NULL COMMENT '运作方式(概要:普通开放式等)',
  ADD COLUMN `OPEN_FREQ`            VARCHAR(30)   NULL COMMENT '开放频率(概要:每个开放日等)',
  ADD COLUMN `CURRENCY`             CHAR(3)       NULL COMMENT '交易币种(概要:人民币等)',
  ADD COLUMN `BENCHMARK`            VARCHAR(500)  NULL COMMENT '业绩比较基准原文(概要解析)',
  ADD COLUMN `INVESTMENT_OBJECTIVE` VARCHAR(2000) NULL COMMENT '投资目标原文(概要解析)',
  ADD COLUMN `INVESTMENT_SCOPE`     VARCHAR(2000) NULL COMMENT '投资范围原文(概要解析)',
  ADD COLUMN `INVESTMENT_STRATEGY`  VARCHAR(2000) NULL COMMENT '主要投资策略原文(概要解析)',
  ADD COLUMN `RISK_PROFILE`         VARCHAR(500)  NULL COMMENT '风险收益特征原文(概要解析)',
  ADD COLUMN `GAIYAO_DATE`          DATE          NULL COMMENT '概要编制/更新日期(字段新鲜度)'""",
]


def upgrade() -> None:
    for sql in DDL:
        op.execute(sql)


def downgrade() -> None:
    op.execute(
        "ALTER TABLE `eid_fund_info` "
        "DROP COLUMN `OPERATION_MODE`, DROP COLUMN `OPEN_FREQ`, DROP COLUMN `CURRENCY`, "
        "DROP COLUMN `BENCHMARK`, DROP COLUMN `INVESTMENT_OBJECTIVE`, "
        "DROP COLUMN `INVESTMENT_SCOPE`, DROP COLUMN `INVESTMENT_STRATEGY`, "
        "DROP COLUMN `RISK_PROFILE`, DROP COLUMN `GAIYAO_DATE`")
