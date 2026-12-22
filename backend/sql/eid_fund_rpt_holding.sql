-- ============================================================================
-- eid_fund_rpt_holding EID 基金报告持仓明细表（季报/半年报/年报）【EID数据源表】
-- 数据源为 EID 披露的基金季报/年报（PDF 结构化解析落地）：
-- 前十名股票/债券明细（SCOPE=2, RANK 1..10）、其他资产构成（ASSET_TYPE=应收,
-- RANK 顺序号, SYMBOL=''）；对照参考表 fund_rpt_holding 差异：唯一键按表规范补齐
-- (STATEMENT_ID, ASSET_TYPE, RANK, SYMBOL)，重复行由装数入口合并。
-- ============================================================================
-- 设计说明：
-- 1. 诚实记录原则：报告披露什么就存什么——股票/债券/存单/ABS/基金/衍生品/
--    回购/现金存款/应收等科目均入本表，名称/代码保留披露原文，不做装数层加工；
--    资产负债结构汇总由下游分析层从本表+fund_rpt_alloc 加工。
-- 2. 经 STATEMENT_ID 挂接报告主表（fund_rpt_statement.id，逻辑外键），
--    期次/公告日由主表承载，本表不冗余；
--    本表为主基金层面（定期报告以主基金为单位披露，多份额类别不重复登记）。
-- 3. 挂接渐进：SEC_ID 能挂接本库证券就填（0=未挂接或非证券科目），
--    挂接工程独立推进、只回填不改原始行。
-- 4. 面值与名义市值：NOTIONAL 存面值（债券票面面值/衍生品合约面值，
--    中国年报债券持仓按面值披露）；MKT_VALUE_ALIAS 存名义市值
--    （衍生品名义本金口径，境外 N-PORT notional）；非对应科目为NULL。
-- 5. SCOPE 标记本次披露清单的覆盖深度（中国季报=前十大，
--    半年报/年报/ETF=全量，美国 N-PORT=全量）。
-- 6. 无唯一键：装数入口按 STATEMENT_ID 全删全加，
--    同一报告同一清单的行唯一性由业务端保证。
-- ============================================================================

DROP TABLE IF EXISTS `eid_fund_rpt_holding`;
CREATE TABLE `eid_fund_rpt_holding` (
  `ID`                    bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `STATEMENT_ID`          bigint unsigned NOT NULL COMMENT '报告ID（逻辑外键→fund_rpt_statement.id）',
  `ASSET_TYPE`            varchar(20)     NOT NULL DEFAULT '' COMMENT '持仓资产类型，枚举：股票/债券/存单/ABS/基金/衍生品/回购/现金存款/应收/其他（披露原样标注，后续可映射至NM bond_ref.type证券类型体系）',
  `SEC_ID`                int             NOT NULL DEFAULT 0 COMMENT '持仓证券挂接SEC_ID（逻辑外键→bond_ref.sec_id；0=未挂接或非证券科目）',
  `SYMBOL`                varchar(50)     NOT NULL DEFAULT '' COMMENT '持仓代码原文（无代码行如其他资产构成为空串）',
  `NAME`                  varchar(200)    DEFAULT NULL COMMENT '持仓名称原文（披露什么存什么）',
  `POSITION_DIR`          tinyint         DEFAULT NULL COMMENT '持仓方向，枚举：1=多头/2=空头（NULL=披露未标注，视同多头）',
  `QUANTITY`              decimal(24,4)   DEFAULT NULL COMMENT '持仓数量（股/份/张/手；未披露为NULL）',
  `MKT_VALUE`             decimal(22,2)   DEFAULT NULL COMMENT '期末市值（元，CURRENCY计价）',
  `NOTIONAL`              decimal(22,2)   DEFAULT NULL COMMENT '面值（债券票面面值/衍生品合约面值；非对应科目为NULL）',
  `MKT_VALUE_ALIAS`       decimal(22,2)   DEFAULT NULL COMMENT '名义市值（衍生品名义本金口径；非衍生品为NULL）',
  `CURRENCY`              char(3)         NOT NULL DEFAULT 'CNY' COMMENT '市值/名义本金计价货币，ISO 4217 三位货币码',
  `PCT_TNA`               decimal(12,6)   DEFAULT NULL COMMENT '占基金资产净值总额比例（%）',
  `RANK`                  int             NOT NULL DEFAULT 0 COMMENT '披露排名（前十大重仓股第N名；无排名行如其他资产构成为顺序号1..N；纯汇总行为0）',
  `SCOPE`                 tinyint         DEFAULT NULL COMMENT '披露深度，枚举：1=全部持仓/2=前十大/3=前五（本次披露清单覆盖范围）',
  `TIME_ADD`              timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`ID`),
  UNIQUE KEY `uk_statement_type_rank_symbol` (`STATEMENT_ID`, `ASSET_TYPE`, `RANK`, `SYMBOL`),
  KEY `idx_statement` (`STATEMENT_ID`),
  KEY `idx_sec` (`SEC_ID`),
  KEY `idx_symbol_type` (`SYMBOL`, `ASSET_TYPE`)
)
  COMMENT='EID基金报告持仓明细表【EID数据源表：数据源为EID披露的基金季报/年报持仓清单，PDF结构化解析落地】（前十名股票/债券明细与其他资产构成，经STATEMENT_ID挂接）';
