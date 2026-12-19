-- ============================================================================
-- fund_shareclass_relation 基金份额类别关联关系表（share class 层）
-- ============================================================================
-- 设计说明：
-- 1. 承接基金间/份额间关系，枚举：ETF联接(F)、LOF场内场外(L)、
--    南北向互认(R)、伞形基金(U)、基金合并(M)、双柜台(C)；
--    F/L 为境内现阶段已装数类型，R/U/M/C 为预留扩展，
--    fund_info 与 fund_shareclass_info 均不承载 PARENT / TARGET_ETF 字段。
-- 1a. LOF 场内场外各自建档两个 SEC_ID（场外申赎标的按 NAV 估值、
--     场内挂牌标的按市价估值，组合估值表两条记录），经 L 关系互链。
-- 2. 本表只登记 share 与 share 的关系，不携带 FUND_ID：
--    两端均为份额类别粒度，SEC_ID = 本方份额类别，REL_SEC_ID = 关联方
--    份额类别（ETF联接的目标ETF份额、主子基金的子份额等）；
--    所属主基金经 fund_shareclass_info 由 SEC_ID 一跳可得。
--    单份额基金同样两层建档（主基金1行+主份额1行），关系仍登记类别间。
-- 3. 方向约定：REL_TYPE 定义方向语义（见字段注释），同一关系只存一条、
--    不双向冗余，反向查询走 idx_rel_sec 索引；
--    F/U/R 天然多对一（master-feeder 语义）：多个 feeder 份额指向同一
--    目标份额（多个联接基金喂同一ETF、多个子基金挂同一伞形母基金）。
-- 4. SEC_ID / REL_SEC_ID 均与 bond_ref.sec_id 同源，不建物理外键，
--    由业务层校验存在性。
-- 5. 唯一键 (SEC_ID, REL_TYPE, REL_SEC_ID)：同一对类别同一类型仅一条记录；
--    历史关系不物理删除——解除时置 STATUS=D，再次建立时恢复原行
--    （STATUS=A 并更新备注），不累积历史行。
-- ============================================================================

DROP TABLE IF EXISTS `fund_shareclass_relation`;
CREATE TABLE `fund_shareclass_relation` (
  `ID`                    bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '关系ID（主键，自增）',
  `SEC_ID`                int             NOT NULL COMMENT '本方份额类别ID（逻辑外键→fund_shareclass_info.sec_id，由bond_ref统一发号）',
  `REL_SEC_ID`            int             NOT NULL COMMENT '关联方份额类别ID（逻辑外键→fund_shareclass_info.sec_id，由bond_ref统一发号）',
  `REL_TYPE`              char(1)         NOT NULL DEFAULT 'F' COMMENT '关系类型，枚举：F=ETF联接（SEC_ID=联接基金份额，REL_SEC_ID=目标ETF场内份额）/L=LOF场内场外（SEC_ID=场外申赎份额，REL_SEC_ID=场内挂牌份额）/R=南北向互认（SEC_ID=内地销售份额，REL_SEC_ID=香港母基金份额）/U=伞形基金（SEC_ID=子基金份额，REL_SEC_ID=伞形母基金份额）/M=基金合并（SEC_ID=存续基金份额，REL_SEC_ID=被并入基金份额）/C=双柜台（SEC_ID=港币柜台份额，REL_SEC_ID=人民币柜台份额）；F/L已启用，R/U/M/C预留',
  `STATUS`                char(1)         NOT NULL DEFAULT 'A' COMMENT '关系状态，枚举：A=Active有效/D=Dead已解除',
  `REMARK`                varchar(200)    DEFAULT NULL COMMENT '备注（如联接基金转型说明等）',
  `TIME_ADD`              timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '数据新增时间',
  `TIME_UPDATE`           timestamp       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '数据更新时间',

  PRIMARY KEY (`ID`),
  UNIQUE KEY `uk_rel` (`SEC_ID`, `REL_TYPE`, `REL_SEC_ID`),
  KEY `idx_rel_sec` (`REL_SEC_ID`)
)
  COMMENT='基金份额类别关联关系表（仅登记份额间关系，唯一键SEC_ID+REL_TYPE+REL_SEC_ID：F=ETF联接/L=LOF场内场外已启用，R=互认/U=伞形/M=合并/C=双柜台预留）';
