-- ============================================================================
-- eid_fund_shareclass_fee EID 基金份额费率表【EID数据源表】
-- ============================================================================
-- 设计说明：
-- 1. 参考 master 库 fund_shareclass_fee 结构（SEC_ID → FUND_CODE 份额代码）；
--    数据源为基金产品资料概要（FA010070/080）「（一）基金销售相关费用」阶梯块。
-- 2. 一行 = 份额 × 费用类型 × 投资者类型 × 持有期限(或金额)阶梯档：
--    FEE_TYPE 1=申购费(含认购) 2=赎回费 3=超额收益费/浮动计提 4=销售服务费(预留)；
--    INVESTOR_TYPE 0=不区分 1=个人投资者 2=机构投资者；
--    TIER_UNIT 1=天（持有期限阶梯 N 天），AMT_MIN/AMT_MAX 为申购金额阶梯(元)。
-- 3. 管理费/托管费/销售服务费年费率不在本表——落 eid_fund_shareclass_info
--    （概要「基金运作相关费用」块，既有逻辑）。
-- 4. RATE 单位 %（1.50 = 1.50%）；源表无数量语义；无物理外键。
-- ============================================================================

DROP TABLE IF EXISTS `eid_fund_shareclass_fee`;
CREATE TABLE `eid_fund_shareclass_fee` (
  `ID`            bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `FUND_CODE`     varchar(20)     NOT NULL DEFAULT '' COMMENT '份额基金代码（概要下属基金代码/主代码，替代 master 表 SEC_ID）',
  `FEE_TYPE`      tinyint         NOT NULL COMMENT '费用类型：1=申购费(含认购) 2=赎回费 3=超额收益费/浮动计提 4=销售服务费(预留)',
  `INVESTOR_TYPE` tinyint         NOT NULL DEFAULT 0 COMMENT '投资者类型：0=不区分 1=个人投资者 2=机构投资者',
  `TIER_UNIT`     tinyint         NOT NULL DEFAULT 0 COMMENT '阶梯期限单位：0=不按期限(金额阶梯/不分档) 1=天',
  `TIER_MIN`      decimal(18,2)   NOT NULL DEFAULT 0 COMMENT '持有期限下限(天，含)，0=无下限或不按期限',
  `TIER_MAX`      decimal(18,2)   DEFAULT NULL COMMENT '持有期限上限(天，含)，NULL=无上限',
  `AMT_MIN`       decimal(18,2)   NOT NULL DEFAULT 0 COMMENT '申购金额下限(元)，0=不按金额阶梯',
  `AMT_MAX`       decimal(18,2)   DEFAULT NULL COMMENT '申购金额上限(元)，按金额阶梯时用',
  `RATE`          decimal(12,6)   DEFAULT NULL COMMENT '费率(%)，如 1.50 表示 1.50%',
  `FIXED_AMT`     decimal(18,2)   DEFAULT NULL COMMENT '固定费用金额(元/笔)，按金额固定费用时用',
  `CURRENCY`      char(3)         DEFAULT 'CNY' COMMENT '币种',
  `PERF_HURDLE_RATE` decimal(12,6) DEFAULT NULL COMMENT '超额收益费计提门槛(%)，浮动费率基金',
  `SOURCE_ANN_ID` bigint unsigned DEFAULT NULL COMMENT '来源公告明细ID(eid_bulletin.UPLOAD_INFO_DETAIL_ID，溯源)',
  `TIME_ADD`      timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`   timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `uk_code_fee_tier` (`FUND_CODE`, `FEE_TYPE`, `INVESTOR_TYPE`, `TIER_UNIT`, `TIER_MIN`, `AMT_MIN`),
  KEY `idx_fee_type` (`FEE_TYPE`)
)
COMMENT='EID基金份额费率表【EID数据源表：数据源为基金产品资料概要(FA010070/080 销售相关费用阶梯)——申购费/赎回费/超额收益费按投资者类型×持有期限阶梯一行一条；管理费/托管费/销售服务费年费率落 eid_fund_shareclass_info 不入本表】';