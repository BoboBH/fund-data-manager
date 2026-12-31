-- eid_process_log 数字键生成列(2026-12-24)
-- 目的: 台账 TARGET_ID 为 varchar(通用多态键), 与 eid_bulletin.UPLOAD_INFO_DETAIL_ID
-- (bigint)连表需 CAST + COLLATE(1267 隐患)。本列提供同值数字镜像, 连表退化为
-- bigint=bigint 纯 eq_ref 点查, 无需 CAST/COLLATE。
-- 安全性: 台账是通用多态键(未来域可能存非数字), 裸 CAST(T AS UNSIGNED) 在严格模式
-- 下遇非数字会使 INSERT 报 1292(临时表实证)。故用正则守卫: 仅纯数字 ≤19 位才转换
-- (19 位恒不溢出 BIGINT UNSIGNED), 其余置 NULL —— NULL 不参与等值连接, 语义正确。
-- 既有行为零影响: TARGET_ID/UK_TYPE_TARGET 原样保留, 各 pipeline 无感知;
-- 反连接如需走数字键, 把 CAST(...) COLLATE ... 换成 p.TARGET_NUM 即可。
ALTER TABLE eid_process_log
  ADD COLUMN TARGET_NUM BIGINT UNSIGNED
    GENERATED ALWAYS AS
      (CASE WHEN TARGET_ID REGEXP '^[0-9]{1,19}$' THEN CAST(TARGET_ID AS UNSIGNED)
            ELSE NULL END) STORED
    COMMENT 'TARGET_ID 数字镜像(纯数字≤19位), bigint 连表用(2026-12-24)',
  ADD INDEX IDX_TYPE_TARGETNUM (PROCESS_TYPE, TARGET_NUM);
