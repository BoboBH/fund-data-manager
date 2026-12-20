---
name: funddm-task-dispatch
description: Use when 需要启动/停止/查看 funddm 数据采集任务的执行(EM 天天基金净值分红、EID 净值/公告/详情等), 经任务控制 API 用 AI 调度长任务, 或需要判断任务能否并发、如何处理 409 单飞行拒绝、如何确认任务成败时
---

# funddm-task-dispatch

## Overview

经任务控制 API 调度 funddm 数据采集任务。服务运行在 docker 容器 `funddm-api`（`http://127.0.0.1:8100`）。核心原则：**调度是异步的**——start 只拉起子进程并立即返回 `{run_id, pid, log}`，成败须经 /tasks 轮询 + /logs 的 stats JSON 行确认。

## 端点速查

| 端点 | 用途 | 关键返回 |
|---|---|---|
| `GET /health` | 服务+DB 连通 | `{"status":"ok","db":true}` |
| `GET /tasks` | 注册表清单 + running + 最近运行 | `"running":null`=空闲 |
| `POST /tasks/{name}/start` body `{"params":{...}}` | 启动 | 200 `{run_id,pid,log}`；**409=单飞行**；404=未知任务；422=缺模板参数 |
| `POST /tasks/{name}/stop` | 终止进程树→stopped | **仅用户明确要求停止时调用** |
| `GET /tasks/{name}/logs?tail=N` | 日志尾部 | 末行 stats JSON `{'status': 'DONE', ...}` 即任务结论 |

curl 形态：`curl -s http://127.0.0.1:8100/tasks`；`curl -s -X POST http://127.0.0.1:8100/tasks/em_div_history/start -H "Content-Type: application/json" -d '{"params":{"codes":"000032,110022","start":"2019-01-01","end":"2026-12-20"}}'`

## 任务速查

| 任务 | params(必填) | 时长 | 外呼 |
|---|---|---|---|
| `manager_info_refresh` / `shareclass_refresh` | 无 | 秒级 | 无(纯DB, 可作调度链路自检) |
| `nav_daily` | dates(逗号分隔多日) | 数分钟起 | EID |
| `bulletin_daily` | start,end | 分钟级 | EID |
| `fund_info_backfill` | limit | 分钟级 | EID |
| `em_nav_daily` | date | ≈5分钟 | EM 限流 |
| `em_div_daily` | lookback(天数) | <1分钟 | EM 限流 |
| `em_nav_history` | codes(逗号分隔),start,end | ≈80s/基金/年 | EM 限流 |
| `em_div_history` | codes(逗号分隔),start,end | 秒级/基金 | EM 限流 |
| `manager_change_upgrade` / `dividend_upgrade` | 见仓库 | **>30分钟** | EID |

`codes` 传单值逗号串（如 `"000032,110022"`），日期格式 `YYYY-MM-DD`。

## 标准调度流程

1. `GET /health` 确认可达 → `GET /tasks` 看 `running` 是否被占、目标任务是否在 registry 清单里；
2. `POST .../start` 带齐 params；**遇 409 停止尝试**：如实报告"已有任务 X(run N) 在跑"，等用户决定——禁止 stop 绕过、禁止杀进程、禁止重启容器；
3. 轮询 `GET /tasks`（间隔 ≥15s，分钟级任务勿高频）直至 `STATUS` ∈ exited/stopped/failed；
4. `GET /logs?tail=30` 读末行 stats JSON 确认结论；非 DONE 时把 stats + 日志尾部一并报告；
5. **预计时长 >30 分钟的任务（如两个 upgrade），start 前必须获用户批准**（项目规则）。

## 硬规则（违反即事故）

- **不主动调 stop、不 kill 进程、不重启容器**——stop 仅在用户明确说"停掉某任务"时使用；
- **409 不是故障**：单飞行保护语义，禁止任何形式的绕过（清场/杀任务/重启服务）；
- **EM 限流任务彼此不可并发**（全局单飞行已兜底，不要寻找并发方式）；
- **容器内注册表可能落后于仓库**（镜像重建才更新任务清单）：404 或清单缺任务时，先 `GET /tasks` 看 registry 实际清单——缺任务=镜像未更新，报告用户等待重建，不要绕过；
- `EXIT_CODE` 恒 null（框架不回收退出码），任务成败**以 /logs 末行 stats JSON 的 status 字段为准**（DONE=成功）。

## Common Mistakes

- start 后立即反复重试 start 看结果 → 任务异步，重复 start 只会 409；应轮询 /tasks；
- 对 EM history 任务漏传 codes/start/end → 422 缺模板参数；
- 把 409 当故障去"修复" → 它是保护语义，报告并等待即可；
- 用 EXIT_CODE 判断成败 → 恒 null，看 /logs 的 stats.status。

## 已验证实例（2026-12-20）

`manager_info_refresh`：health→tasks(空闲)→start(无 params)→logs tail 读到 `{'status': 'DONE', 'managers': 1}`→tasks 复核 exited，全程 6 秒。
