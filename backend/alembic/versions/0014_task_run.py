"""任务运行状态表 t_task_run(2026-12-20, 部署 v1)

API 启停任务(funddm/task_runner.py)的运行状态台账:
- 每次启动一行(running), 结束翻新 exited/stopped/failed + EXIT_CODE/FINISHED_AT;
- 同名任务同时仅允许一个 running(应用层 start 前检查, 跨宿主机/容器统一
  以本表为准);
- EID 单飞行互斥另用 MySQL GET_LOCK('eid_single_flight')(连接级, 与本表独立)。
"""
from alembic import op

revision = "0014"
down_revision = "0013"

DDL = [
    """CREATE TABLE IF NOT EXISTS `t_task_run` (
  `ID` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `TASK_NAME` VARCHAR(64) COLLATE utf8mb4_general_ci NOT NULL COMMENT '任务名(task_runner 注册表键)',
  `PID` INT NULL COMMENT '操作系统进程号(运行中有效)',
  `STATUS` VARCHAR(16) COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'running' COMMENT '状态:running/exited/stopped/failed',
  `EXIT_CODE` INT NULL COMMENT '进程退出码(0成功;NULL=仍在运行或被强杀)',
  `STARTED_AT` DATETIME NOT NULL COMMENT '启动时间(本地)',
  `FINISHED_AT` DATETIME NULL COMMENT '结束时间(本地)',
  `LOG_PATH` VARCHAR(256) COLLATE utf8mb4_general_ci NULL COMMENT '标准输出日志相对路径(backend/logs 下)',
  `PARAMS_JSON` TEXT COLLATE utf8mb4_general_ci NULL COMMENT '启动参数(JSON)',
  `TIME_ADD` TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE` TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_TASK_START` (`TASK_NAME`, `STARTED_AT`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='任务运行状态表(API 启停任务的运行台账)'"""
]


def upgrade() -> None:
    for sql in DDL:
        op.execute(sql)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS `t_task_run`")
