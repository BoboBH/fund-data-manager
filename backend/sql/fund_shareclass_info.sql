-- ============================================================================
-- fund_shareclass_info 基金份额类别表（share class 层）
-- ============================================================================
-- 设计说明：
-- 1. 两层架构的类别层：fund_info 为 fund 层（法律实体+投资组合），
--    本表为份额类别层（可交易单元，一行一个份额类别）——
--    每只基金至少一条类别行，单份额基金同样构建两层，保留扩展能力。
-- 1a. LOF 场内场外各自建档两个 SEC_ID：场外申赎标的（无EXCHANGE，
--     净值估值）与场内挂牌标的（有EXCHANGE/LIST_DATE，市价估值），
--     经 fund_shareclass_relation 的 L 关系互链。
-- 2. SEC_ID 即份额类别 ID，沿用 bond_ref 发号体系统一发号（非自增），
--    未来与 bond_ref 打通生成 NM SEC_ID；
--    净值/场内行情/分红拆分/申赎费率等 SEC_ID 级数据表均挂本表。
-- 3. FUND_ID 必填（逻辑外键→fund_info.fund_id）：share class 层每行
--    必须关联 fund 层主基金，由业务层校验存在性。
-- 4. 主份额判定：FUND_CODE（主基金代码）对应主份额为大陆市场约定
--    （通常=A类）；境外（美国共同基金）是否存在类似主份额标识待研究，
--    暂不设主份额标记字段。
-- 5. 费率为持续年费率（管理/托管/销售服务/总费率），NULL=未披露、
--    0=真实零费率；阶梯式申赎费率由 fund_shareclass_fee 承接。
-- 6. 交易状态（申购/赎回/限额）为当前快照，随状态公告就地 UPDATE；
--    中国按份额类别限购（如A类限大额、C类不限）。
-- ============================================================================

DROP TABLE IF EXISTS `fund_shareclass_info`;
CREATE TABLE `fund_shareclass_info` (
  -- ---- 标识 ----------------------------------------------------------------
  `SEC_ID`                int          NOT NULL COMMENT '份额类别ID（主键；由bond_ref发号体系统一发号，非自增，未来打通NM SEC_ID）',
  `FUND_ID`               int unsigned    NOT NULL COMMENT '所属基金ID（逻辑外键→fund_info.fund_id；share class层必带fund层关联）',

  -- ---- 名称与类型 ----------------------------------------------------------
  `CLASS_NAME`            varchar(200) NOT NULL DEFAULT '' COMMENT '份额类别名称（份额级全称/简称）',
  `CLASS_TYPE`            varchar(20)  DEFAULT NULL COMMENT '份额类型，枚举：A/C/E/I/H/Y/D等单字母，境外可存Institutional/Admiral等长名；单份额基金为NULL或主类型',

  -- ---- 代码 ----------------------------------------------------------------
  `SYMBOL`                varchar(20)  NOT NULL DEFAULT '' COMMENT '类别代码（场外=基金代码申购用/场内=交易代码）',
  `SYMBOL_TYPE`           varchar(10)  NOT NULL DEFAULT '' COMMENT '代码类型，枚举：基金代码（场外注册/申购）/交易代码（场内挂牌）/其他',
  `ISIN`                  varchar(20)  DEFAULT NULL COMMENT 'ISIN国际证券识别码（境外基金/ETF预留；可交易单元级标识）',
  `CUSIP`                 varchar(12)  DEFAULT NULL COMMENT 'CUSIP码（美国共同基金预留）',

  -- ---- 场内上市 ------------------------------------------------------------
  `EXCHANGE`              varchar(20)  DEFAULT NULL COMMENT '上市交易所代码（场内份额），枚举：SSE上交所/SZSE深交所/HKEX港交所；场外为NULL',
  `LIST_DATE`             date         DEFAULT NULL COMMENT '上市日期（场内份额；场外为NULL）',
  `ISSUE_DATE`            date         DEFAULT NULL COMMENT '份额类别设立日（首类与基金成立日同步，后设类别为增设公告日）',

  -- ---- 交易状态（申购/赎回，当前快照） --------------------------------------
  `PURCHASE_STATUS`       tinyint      NOT NULL DEFAULT 1 COMMENT '申购状态，枚举：1=开放申购/2=暂停申购/3=限大额申购（开放但单日超限拒单）',
  `REDEEM_STATUS`         tinyint      NOT NULL DEFAULT 1 COMMENT '赎回状态，枚举：1=开放赎回/2=暂停赎回',
  `MAX_PURCHASE_AMT`      decimal(16,2) DEFAULT NULL COMMENT '单日最大申购限额（元，本份额类别单日累计；仅限大额时填写）',
  `STATUS_DATE`           date         DEFAULT NULL COMMENT '交易状态日期（公告日/状态快照日）',

  -- ---- 费率（单位：%/年；NULL=未披露，0=真实零费率） ------------------------
  `MGMT_FEE_RATE`         decimal(8,4) DEFAULT NULL COMMENT '管理费率（%/年）',
  `CUSTODY_FEE_RATE`      decimal(8,4) DEFAULT NULL COMMENT '托管费率（%/年）',
  `SALES_SERVICE_FEE_RATE` decimal(8,4) DEFAULT NULL COMMENT '销售服务费率（%/年；美国市场对应12b-1费用）',
  `EXPENSE_RATIO`         decimal(8,4) DEFAULT NULL COMMENT '总费率（%/年，=管理+托管+销售服务费率之和）',
  `MIN_PURCHASE_AMT`      decimal(16,2) DEFAULT NULL COMMENT '最低首次申购金额（元/美元；美国共同基金Minimum Investment预留）',

  -- ---- 分红条款 ------------------------------------------------------------
  `DIST_POLICY`           char(1)         NOT NULL DEFAULT '1' COMMENT '分红方式，枚举：1=分配（定期派现）/2=累积再投资（收益滚入净值不分红；境外UCITS累积份额），默认1',
  `DIVIDEND_POLICY`       varchar(1000)   DEFAULT NULL COMMENT '收益分配条款精要（分红频率/比例下限/默认分红方式等；份额类别级条款；分红事件见fund_shareclass_div_split）',
  `IS_VALID`              tinyint      NOT NULL DEFAULT 1 COMMENT '是否有效（逻辑删除标志），枚举：1=有效/0=已删除；默认1',

  -- ---- 数据治理 ------------------------------------------------------------
  `TIME_ADD`              timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`SEC_ID`),
  KEY `idx_fund` (`FUND_ID`),
  KEY `idx_symbol` (`SYMBOL`)
)
  COMMENT='基金份额类别表（share class层：可交易单元，一行一类别；SEC_ID由bond_ref发号，必带FUND_ID关联fund层）';
