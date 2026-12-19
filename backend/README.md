# fund-data-manager backend

EID（证监会信息披露站）原始数据采集与落地：raw-first（响应字节原样落盘 +
`eid_raw_fetch_catalog` 台账登记），MySQL 结构化表仅作派生/索引层。真站操作只允许人工执行；
自动化测试一律不打真站（fake client 注入）。

## 快速开始

```bash
# 1) 项目级 venv（统一用 D:\Python312）
D:/Python312/python.exe -m venv .venv

# 2) 依赖（清华镜像）
.venv/Scripts/python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple

# 3) 建表（alembic 基线，dev 库连接串见 funddm/config.py 默认值；
#    如需覆盖：放 config/settings.yaml（cwd 优先，其次 backend/config/）会被 get_settings() 自动加载，
#    显式传 yaml_path / kwargs 优先级更高）
.venv/Scripts/python.exe -m alembic upgrade head

# 4) 测试（dev MySQL 在跑的前提下）
.venv/Scripts/python.exe -m pytest -v
```

CLI 入口：`python -m funddm.cli <子命令>`（共 12 个，见下）。所有子命令返回含 `status`
的 stats dict，`status=DONE` → 退出码 0，否则 1。

| 子命令 | 作用 |
|---|---|
| `bootstrap-funds --dates <日>...` | 基金注册表/信息骨架引导（首日全量） |
| `nav-catchup --start --end` | 净值区间补漏 |
| `bulletin-daily --start --end` | 公告索引逐类型码 × 日期窗口入 `eid_bulletin` |
| `pdf-backlog [--limit N]` | 待下载公告 PDF 归档（三重校验） |
| `xbrl-backlog [--limit N]` | XBRL 实例视图 HTML 归档 |
| `fund-info-backfill [--limit N]` | 基金详情页补齐 SKELETON → FULL |
| `events-parse [--lookback N]` | 近 N 天事件类公告解析入 4 张 eid_event_* 表 |
| `weekly-dict` | 公告搜索字典 JSON 审计留档 |
| `shareclass-refresh` | 扫描 raw nav_snapshot 重建 `eid_fund_shareclass_info` 份额主档（无真站请求） |
| `manager-info-refresh` | 从 `eid_event_manager` 派生 `eid_fund_manager_info` 经理人员行（DISTINCT+ODKU，无真站请求） |
| `company-refresh` | 拉取 EID 公告公司名单端点落地 `eid_fund_mgmt_company`（单次真站请求，~150 家；属性列占位 NULL 待用户 ETL 补齐） |
| `shareclass-enrich` | 富化 `eid_fund_shareclass_info`：申赎状态/单日限额（FC190090/100/110 公告正文规则+标题关键词，无 PDF 时标题口径）+ 费率（`eid_event_fee` 最新 HIGH/MEDIUM 事件 NEW_RATE 派生，无真站请求） |

## 真站冒烟手册（全部人工执行，按顺序）

限速（4.5–7.5s 随机间隔）由 `EidClient` 内部保证；退避让路是批次级的——
PagedCollector 系任务与三类 backlog 任务在批次开始时查询 `eid_endpoint_health`
让路（批次级），`EidClient` 自身不咨询退避表。任一步 FAILED
先查日志与 `eid_endpoint_health`，不要带故障推进下一步。

```bash
cd backend
PY=.venv/Scripts/python.exe

# 1. 字典留档（码表基线，后续 diff 用）
$PY -m funddm.cli weekly-dict

# 2. 基金引导（<最近交易日> <前一交易日>，YYYY-MM-DD）
$PY -m funddm.cli bootstrap-funds --dates 2026-12-16 2026-12-15

# 3. 公告索引（建议先短窗口）
$PY -m funddm.cli bulletin-daily --start 2026-12-16 --end 2026-12-16

# 4. PDF 归档（小批量试跑）
$PY -m funddm.cli pdf-backlog --limit 20

# 定向拉取事件类公告PDF（分红/经理变更/费率/拆分）——回测事件数据优先
$PY -m funddm.cli pdf-backlog --limit 500 --report-code FC130050 FC130060 FC100050 FC140010 FC200040

# 5. XBRL 归档
$PY -m funddm.cli xbrl-backlog --limit 20

# 6. 事件解析（读本地已归档 PDF + 标题规则，不发真站请求）
$PY -m funddm.cli events-parse --lookback 7

# 7. 基金详情补齐
$PY -m funddm.cli fund-info-backfill --limit 20
```

## 核对点清单

- `eid_crawl_batch`：各 domain 批次 `STATUS='DONE'`。
- `eid_raw_fetch_catalog`：抽查 `RAW_PATH` 文件存在且字节数与 `CONTENT_BYTES` 一致。
- `eid_fund_nav`：行数量级与当日全市场基金数相当（万级）。新发基金（尚无净值）由
  bulletin 索引捕获数据行，fund_registry/info 登记待首次净值出现（当前版本）。
- `eid_bulletin`：窗口内行数与官网同条件检索结果一致。
- PDF 抽查：抽 3–5 个 `RAW_PATH` 能打开且页数 > 0。
- XBRL 抽查：抽 3–5 个归档 HTML 含"资产净值"字样。
- 事件表抽查：`eid_event_manager/fee/dividend/split` 各抽几行对照公告原文；
  `CONFIDENCE='LOW'` 的行是占位行（标题信号触发、未解析到有效数据），仅留待人工复核，
  不作为数据使用。分红/拆分未解析到日期的行，`EX_DATE`/`EFFECT_DATE` 为 `1000-01-01` 占位。

## 运维查询

断档补采：events-parse / bulletin 窗口断档后，直接用 `--lookback N`（覆盖已入库窗口）
或同 `--start/--end` 窗口重跑即可 — 事件表按公告先删后插、公告表 ODKU 幂等，
重跑不产生重复行。注意事件表 `TIME_ADD/TIME_UPDATE` 会随每次重跑重置（先删后插），
**下游必须以 `ANNOUNCE_DETAIL_ID` 判新，勿用 `TIME_ADD`**。

异常页/毒行信号（批次 DONE 但有台账告警，提示需人工补查，`ERROR_MSG` 含明细；
events-parse 无批次行，毒公告台账在 CLI 输出 stats 的 `failed` 清单里）：

```sql
SELECT BATCH_ID, DOMAIN, STATUS, ERROR_MSG, ROWS_DONE, REQUESTS_DONE
FROM eid_crawl_batch
WHERE STATUS='DONE' AND ERROR_MSG IS NOT NULL;
```

已归档但未产出事件行的公告（解析遗漏人工排查入口；以 FC100050 为例，
其余四码同型：FC140010→eid_event_fee，FC130050/FC130060→eid_event_dividend，
FC200040→eid_event_split）：

```sql
SELECT b.UPLOAD_INFO_DETAIL_ID, b.REPORT_NAME, b.PDF_PATH
FROM eid_bulletin b
LEFT JOIN eid_event_manager m ON m.ANNOUNCE_DETAIL_ID = b.UPLOAD_INFO_DETAIL_ID
WHERE b.REPORT_CODE='FC100050' AND b.PDF_PATH IS NOT NULL
  AND m.ANNOUNCE_DETAIL_ID IS NULL;
```

（此查询也会列出标题无事件信号的公告 — extractors 规则未命中属正常占位，
结合 `CONFIDENCE='LOW'` 一并人工复核。）

端点退避状态：`SELECT * FROM eid_endpoint_health WHERE BACKOFF_UNTIL > NOW();`
（连续失败按 30s→5m→30m 梯度退避；让路发生在批次开始——PagedCollector 系与
三类 backlog 任务查询此表后整批跳过（`SKIPPED_BACKOFF`），`EidClient` 单请求内不咨询。）

## 平台特性备忘(实证 2026-12-17/18)
- **净值端点夜间重建窗口**: 每晚 21~22 点前后 `iTotalDisplayRecords` 与可查询行数剧烈缩水(实测 192,270→10,800), 夜间禁止拉净值, 白天补全
- **mDataProp 必带**: 净值端点缺 `mDataProp_0..4` 被钳制 ~20 行/页(已修复, `build_ao(mdata_props=...)`)
- **PDF 端点单参数**: `instance_show_pdf_id.do` 只传 `instanceid`; 带任何附加参数会 404
- **公告搜索日期跨度上限**: 超过约 1~3 个月的窗口静默返回空; 全量历史必须按月窗口切片(见 eid_scripts/index_div_year2.py 模式)

## 设计约定: 文档类 pipeline 必须有处理状态机制
凡涉及 PDF/HTML 文档处理(下载/解析/富化)的 pipeline, 必须配套处理状态表或状态标记——处理前查状态跳过已成功项, 处理后立即记录, 防止重复下载/重复解析(限速预算与效率)。
- 通用台账: `eid_process_log`(UK: PROCESS_TYPE+TARGET_ID), 每个文档类 pipeline 用独立 PROCESS_TYPE 值
- 域内状态列也算: 如 eid_bulletin.PDF_PATH 非空 = 已归档
- 扫描 = 状态表反连接(只处理无 DONE 记录的); 失败记 FAILED 可重试; 重跑必须幂等
- 已实现的 PROCESS_TYPE: gaiyao_parse(概要解析)
