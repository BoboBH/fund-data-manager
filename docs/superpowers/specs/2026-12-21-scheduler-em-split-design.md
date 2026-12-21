# 定时调度器 + EM 拆分采集设计

日期: 2026-12-21
状态: 已批准（容器内调度器 + 拆股新开发，会话内确认）

## 背景

funddm-api 是纯 FastAPI 控制面（start/stop/logs），无定时器，任务只能手动触发；
全局单飞行（同刻仅一个任务）意味着同时点多任务必须串行编排。用户需要 4 组定时
拉取，且需求含 EM 拆股——而 em_fund_div 明确不含拆分（dt=9 独立接口）。

## 一、调度器（funddm/scheduler.py，随 API 常驻）

- APScheduler BackgroundScheduler（AsyncIO 无关，用后台线程版），时区
  Asia/Shanghai，随 app startup 启动；环境开关 `FUND_DM_SCHEDULER=1` 才启动
  （宿主机 CLI/测试不启动）；misfire 过期不补跑（`misfire_grace_time=None`）。
- 交易日历: `chinese_calendar`（工作日−法定假日≈交易日），库数据未覆盖的年份
  回退"工作日即交易日"并告警；节假日误判后果=多拉一次空快照，无害。
- 三条调度链（串行，前一任务 DONE 才 start 下一个）：
  - **22:00** `em_div_daily(lookback=10)` → `em_split_daily(lookback=10)`
    （除息/拆分日降序、未来记录排最前，lookback=10 覆盖 T±7 窗口）
  - **23:00** `nav_daily(dates=T,T-1)` → `em_nav_daily(date=T)` →
    `em_nav_daily(date=T-1)`（EM 全量惯例 T+1 晚才齐，双日拉保证收敛）
  - **05:00** `nav_daily(dates=T-1,T-2)` → `em_nav_daily(date=T-1)` →
    `em_nav_daily(date=T-2)`
  - T=运行时刻的最近交易日（chinese_calendar 口径）
- 链内失败隔离: 单任务 FAILED/STOPPED 记日志跳到下一任务，不中断链条；
  触发时若有其他任务在跑（全局单飞行被占）→ 等待重试（间隔 60s，上限 30 分钟）。
- 成败判定: 任务进程退出后读日志末行 stats JSON `status` 字段（EXIT_CODE 恒
  null，沿用项目口径）。
- 观测: `GET /schedules` 返回三条链的定义与下次触发时间。

## 二、EM 拆分采集（镜像 em_div 模式）

- 接口: 同 aspx 端点 `dt=9`（拆分信息表 fhxx），页宽 100、rank=FSRQ 降序。
- 新表 `em_fund_split`（0015 迁移 + models 镜像 + mirror 测试 21 表），UK
  `FUND_CODE+拆分日`，字段以 dt=9 实测响应为准（开发首步先探真实响应）。
- `funddm/em/split.py` EmSplitPipeline 镜像 EmDivPipeline（页级独立事务、
  年内水位线停止、毒页记账、ODKU 幂等、限流走 EmClient）。
- 任务注册: `em_split_daily(lookback)`，CLI `em-split-daily`。
- raw 页归档复用 eastmoney 域 register_page。

## 三、部署与验证

- requirements.txt 增加 `apscheduler>=3.10`、`chinese-calendar>=1.10`；重建镜像。
- compose 环境变量 `FUND_DM_SCHEDULER=1`。
- 验证: 单测（日历边界/链编排/拆分解析）+ 手动触发三条链各一次（真实拉取）+
  /schedules 观测。

## 验收标准

- 容器重启后调度器自动恢复，/schedules 可见三条链
- 22:00/23:00/05:00 链按序串行执行，失败不中断
- em_fund_split 落地拆分数据，ODKU 幂等
- 全量测试套件通过
