# 定时调度器 + EM 拆分实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans。工作目录 backend/，venv 解释器。

**Goal:** 容器内常驻调度器（22:00/23:00/05:00 三条串行链，交易日历感知）+ EM 拆分(dt=9)采集落地。

**Spec:** docs/superpowers/specs/2026-12-21-scheduler-em-split-design.md
**已实证:** dt=9 响应 6 字段 `[code,name,日期,类型,比例|暂未披露,附加位]`，日期降序，2026 年 1 页/全量 43 页。

### Task 1: em_fund_split 表（迁移+镜像+测试）

- [ ] `backend/alembic/versions/0015_em_fund_split.py`：CREATE TABLE IF NOT EXISTS `em_fund_split`（ID BIGINT UNS AI PK / FUND_CODE VARCHAR(16) NN / FUND_NAME VARCHAR(256) / SPLIT_DATE DATE NN / SPLIT_TYPE VARCHAR(16) NN / SPLIT_RATIO NUMERIC(20,8) NULL / EXTRA_TEXT VARCHAR(64) / SOURCE_YEAR SMALLINT / TIME_ADD/TIME_UPDATE TIMESTAMP 规范 / UK `UK_EM_SPLIT`(FUND_CODE,SPLIT_DATE,SPLIT_TYPE) / COMMENT 表+列全带）
- [ ] `funddm/db/models.py` 加 t_em_fund_split 镜像；docstring 0014→0015
- [ ] `tests/test_models_mirror.py` EXPECTED_TABLES 20→21（+0015）
- [ ] 跑 `pytest tests/test_models_mirror.py` PASS；alembic upgrade head 打本地新库
- [ ] commit `feat(em): em_fund_split 表(0015)——拆分/折算落地`

### Task 2: dt=9 解析器（TDD）

- [ ] `tests/test_em_parsers.py` 先写失败用例：parse_split_body（pageinfo+`jjcf_data`、无数据年 rows=[]、连 pageinfo 都无→ValueError、行宽<6 抛错）；map_split_row（数值比例 float、'暂未披露'→None、EXTRA_TEXT 原样、空日期抛错炸页、SOURCE_YEAR）
- [ ] `funddm/em/parsers.py` 实现 parse_split_body/map_split_row（镜像 div 版，数组名 jjcf_data，行宽 6）
- [ ] `funddm/em/client.py` 加 `build_split_params(page_no, year)`（dt=9 同构）
- [ ] 跑测试 PASS；commit `feat(em): dt=9 拆分解析器`

### Task 3: EmSplitPipeline + 任务注册（TDD）

- [ ] `tests/test_em_split.py`：镜像 test_em_div 既有用例骨架（水位线停页/毒页记账/ODKU 幂等），fake client 喂 dt=9 样本
- [ ] `funddm/em/split.py` EmSplitPipeline（逐年翻页、水位线=今日-lookback、页级事务、raw register_page 复用 eastmoney 域、UK ODKU 更新列 FUND_NAME/SPLIT_TYPE/SPLIT_RATIO/EXTRA_TEXT/SOURCE_YEAR）
- [ ] cli.py `em-split-daily --lookback`；task_runner 注册 `em_split_daily`
- [ ] 跑测试 PASS；commit `feat(em): EmSplitPipeline+em_split_daily 任务`

### Task 4: 调度器（TDD）

- [ ] requirements.txt += `apscheduler>=3.10`、`chinese-calendar>=1.10`，venv pip install
- [ ] `tests/test_scheduler.py`：日历工具（周末/假日/回退）、链 spec 日期计算（T/T-1/T-2）、链编排 fake runner（串行、失败跳下个、忙等让路）
- [ ] `funddm/scheduler.py`：trading_day(n, ref) 工具；CHAINS 定义（22:00 em_div(10)→em_split(10)；23:00 nav_daily(T,T-1)→em_nav(T)→em_nav(T-1)；05:00 nav_daily(T-1,T-2)→em_nav(T-1)→em_nav(T-2)）；run_chain(engine, chain) 串行 start_task→轮询退出→读日志末行 stats.status；APScheduler 注册 + `start_scheduler(engine)`（FUND_DM_SCHEDULER=1 才启动）
- [ ] `funddm/api/app.py` startup 挂调度器 + `GET /schedules`（链定义+下次触发）
- [ ] compose 环境变量 `FUND_DM_SCHEDULER=1`
- [ ] 跑测试 PASS；commit `feat(scheduler): 容器内常驻调度器——三链串行+交易日历`

### Task 5: 重建部署 + 端到端验证

- [ ] `docker compose build api && up -d`；health；`GET /schedules` 三链可见
- [ ] 手动触发一条链验证（run_chain 直接调，真实拉取）
- [ ] 全量测试套件 PASS；commit 收尾；memory 更新
