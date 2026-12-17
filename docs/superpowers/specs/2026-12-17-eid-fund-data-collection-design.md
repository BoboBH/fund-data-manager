# EID 基金信息披露平台原始数据采集系统 — 设计文档

- 日期：2026-12-17
- 状态：待用户评审
- 项目：fund-data-manager（本仓库即本系统）
- 定位：**本项目只做原始数据采集（raw layer）**。master 数据库整理与 ETL 转换由用户另行建设，下游直接读取本项目的 Raw Zone。

---

## 1. 背景与目标

金工团队需要公募基金的基础信息（发行、基金经理、费率等）、净值与规模、季报/年报/半年报数据，用于策略回测研究。数据源选定证监会"资本市场统一信息披露平台"（EID，<http://eid.csrc.gov.cn/fund/disclose/index.html>）——公开、官方、免费。

**目标**：以受控节奏（网站有限流风险）从 EID 平台尽量完整地采集数据，**字节级原样保存**，并维护采集簿记（登记/断点/审计），供下游 master/ETL 消费。

**非目标（明确排除）**：
- 不做任何业务字段解析入库（净值表、事件表、持仓表等属于下游 master/ETL）
- 不做 master 数据建模
- 不使用模拟浏览器（探针已验证所有目标接口可直连；浏览器方案仅作为接口失效时的预案，不在本期实现）
- 不对外提供查询服务

## 2. 已验证接口清单（探针研究，2026-12-17，共约 20 次请求、间隔 6 秒、零封禁）

### 2.1 通用约定

- 请求必须携带头：`Referer: https://eid.csrc.gov.cn/fund/disclose/index.html`、浏览器 `User-Agent`、`X-Requested-With: XMLHttpRequest`
- 分页协议（DataTables）：查询参数为单个 `aoData` = JSON 数组字符串，元素形如 `{"name":"sEcho","value":"1"}`；核心键：`sEcho`、`iDisplayStart`、`iDisplayLength`（实测可到 300）+ 各业务过滤键
- 返回：`{sEcho, iTotalRecords, iTotalDisplayRecords, aaData:[...]}`；注意部分端点响应 Content-Type 为 `text/html` 但 body 是 JSON，需按内容解析
- 无登录态、无验证码、无 cookie 依赖

### 2.2 端点

| 域 | 端点 | 方法/参数 | 已验证内容 |
|---|---|---|---|
| 字典 | `/fund/disclose/publicAfficheSearchData.json` | POST 空 body | 127 个公告类型码（FA 募集 / FB 运作 / FC 临时，如 FB030010~040=一~四季报、FB010010=年报、FB020010=半年报、FA040010=发售公告、FA050010=合同生效公告、FC100050=经理变更、FC140010=费率变更、FC190100=暂停大额申购）；fundType 9 类；yearList 1997~2026 |
| 公告索引 | `/fund/disclose/advanced_search_report.do` | GET `aoData`：fundType, reportType, reportYear, fundCompanyShortName, fundCode, fundShortName, startUploadDate, endUploadDate + 分页 | 实测 reportType=FB030030&reportYear=2025 → 12,999 条；行字段：reportName/reportCode/reportYear/uploadDate/reportSendDate/fundId/fundCode/fundShortName/organName/uploadInfoId/uploadInfoDetailId/tableName(PDF|XBRL)/correctionsNum |
| 每日净值 | `/fund/disclose/publicDailyReportData.json` | GET `aoData`（无过滤=当日快照） | 实测 36,481 条/日；字段：code/shortName/shareNetValue/totalNetValue/assetNetValue/gainPer/gainPerWan/yearSevenDayYieldRate/valuationDate/uploadDate/fund.idStr 等 |
| 历史净值 | `/fund/disclose/getPublicFundJZInfoMore.do` | GET `aoData`：fundType, fundCode, fundName, fundCompanyShortName, startDate, endDate + 分页（第三方爬虫单页 300 验证） | 字段同每日净值；需 startDate≤endDate |
| PDF 原文 | `/fund/disclose/instance_show_pdf_id.do` | GET instanceid=`uploadInfoId` | 搜索结果 uploadInfoId 即 instanceid（已在详情页 HTML 中比对一致）；响应头校验留实施冒烟确认 |
| XBRL 实例视图 | `/fund/disclose/instance_html_view.do` | GET instanceid=`idStr`(非 PDF 行) | 实测返回 246KB 结构化 XHTML（331 张表，含资产净值/业绩基准/持仓等）；**浏览器端 XBRL 查看器打不开不影响本方案**（API 路径直通） |
| 基金详情页 | `/fund/disclose/fund_detail.do` | GET fundId | 服务端渲染完整 HTML（~157KB），内嵌概况/费率/托管人/逐份额净值历史链接/分红接口 `getDividendInfo.do`/该基金全部报告 instance 链接 |
| XBRL 专区 | `/fund/disclose/indexXbrlData.json` | GET | 募集/半年报/公告/季报四类最新 XBRL 行（idStr → XBRL 实例视图） |

### 2.3 已知未知（实施期端点普查补齐）

- 基金公司域（`fund_compay_affiche.do` 等）、互认基金域（`mutual_*`）、分红（`getDividendInfo.do` 参数）、托管人页面的确切参数与分页行为
- `advanced_search_report.do` 单页 iDisplayLength 上限（净值接口实测 300 可用，公告接口保守按 200）
- FA010010（招募说明书）按 fundCode 检索参数行为（探针一次返回 0 条，可能要求 reportYear 配合）
- 全站 `.do/.json` 端点清单：以 `index.js`、各子页 JS、详情页内嵌链接为准做**端点普查**（限速逐个验证）

## 3. 系统架构

```
EID 平台 ──> [采集器 fetcher] ──> Raw Zone（文件系统，字节原样保存）
                  │
                  └────> Catalog（MySQL eid_* 表，仅采集簿记：登记/断点/审计）

master 库 + ETL（本项目之外） ──读取──> Raw Zone
```

原则：
1. **Raw-first**：一切响应字节级落盘，本项目零字段解析入库；目录即索引、文件即真相
2. **簿记与业务分离**：MySQL 里只有采集簿记表（全部 `eid_` 前缀）
3. **单线程全局限速**：整个进程共享一个限速器，任何时刻只有一个在途请求
4. **幂等可续采**：SHA256 去重 + 断点游标，任何批次可中断重跑

## 4. Raw Zone 规范

```
data/raw/
├── bulletin_index/{REPORT_CODE}/{年份}/page_{000001}.json     # 公告索引分页响应原样
├── document_pdf/{instanceid}.pdf                              # PDF 字节原样
├── xbrl_instance/{instanceid}.html                            # XBRL 结构化视图原样
├── nav_snapshot/{YYYY-MM-DD}/page_{000001}.json               # 每日净值快照
├── nav_history/{FUND_CODE}/{年份}/page_{000001}.json          # 历史净值
├── fund_detail/{fundId}.html                                  # 基金详情页
├── fund_company/...、mutual_fund/...、dictionary/...、misc/... # 端点普查后定
```

- 每个数据文件伴随同名 `.meta.json` sidecar：`url`、`params`（原文）、`request_headers`、`http_status`、`content_type`、`content_bytes`、`content_sha256`、`fetched_at`、`batch_id`、`domain`
- 文本响应存原始字节（可按域配置 gzip 开关，meta 恒记录原始字节 SHA256）；PDF 恒存原始字节
- 写入策略：临时文件 + 原子 rename，避免半文件；重跑时按 catalog 中 `CONTENT_SHA256` 命中即跳过
- 保留策略：Raw Zone 永久保留（PDF/XBRL 不可变）；磁盘告警阈值在配置中声明

## 5. Catalog 表设计（MySQL，全部 `eid_` 前缀）

通用规范（用户全局标准）：表名小写、字段名大写且带 COMMENT、至少一个唯一键且其字段 NOT NULL、每表含 `TIME_ADD TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP` 与 `TIME_UPDATE TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP`。

### 5.1 `eid_raw_fetch_catalog` — 抓取登记

| 字段 | 类型 | 说明 |
|---|---|---|
| ID | BIGINT UNSIGNED AUTO_INCREMENT | 主键 |
| BATCH_ID | VARCHAR(32) NOT NULL | 批次号（关联 eid_crawl_batch） |
| DOMAIN | VARCHAR(32) NOT NULL | 采集域（bulletin_index/document_pdf/xbrl_instance/nav_snapshot/nav_history/fund_detail/fund_company/mutual_fund/dictionary/misc） |
| ENDPOINT | VARCHAR(128) NOT NULL | 端点路径 |
| PARAM_JSON | TEXT | 请求参数原文（JSON） |
| PARAM_SHA256 | CHAR(64) NOT NULL | 参数规范化 SHA256 |
| URL | VARCHAR(512) NOT NULL | 完整请求 URL |
| HTTP_STATUS | SMALLINT NOT NULL | 状态码 |
| CONTENT_TYPE | VARCHAR(128) | 响应类型 |
| CONTENT_BYTES | BIGINT NOT NULL | 字节数 |
| CONTENT_SHA256 | CHAR(64) | 内容 SHA256（去重/校验） |
| RAW_PATH | VARCHAR(512) | Raw Zone 相对路径（成功时） |
| META_PATH | VARCHAR(512) | meta sidecar 相对路径 |
| FETCHED_AT | TIMESTAMP | 抓取完成时间 |
| ERROR_MSG | VARCHAR(1024) | 失败原因摘要 |

UK：`(DOMAIN, PARAM_SHA256, BATCH_ID)`；普通键：BATCH_ID、CONTENT_SHA256、RAW_PATH 前缀。
> 说明：同一批次内重试更新同行；跨批次刷新（如字典每周刷）自然产生新行，历史留痕即审计。

### 5.2 `eid_crawl_batch` — 批次与断点

| 字段 | 类型 | 说明 |
|---|---|---|
| ID | BIGINT UNSIGNED AUTO_INCREMENT | 主键 |
| BATCH_ID | VARCHAR(32) NOT NULL | 批次号（日期+域+序号） |
| DOMAIN | VARCHAR(32) NOT NULL | 采集域 |
| SCOPE_JSON | TEXT NOT NULL | 范围定义（类型×年份切片/日期窗口/instanceid 列表等） |
| SCOPE_SHA256 | CHAR(64) NOT NULL | 范围 SHA256（断点键） |
| PRIORITY | TINYINT NOT NULL DEFAULT 100 | 优先级（小者先） |
| STATUS | VARCHAR(16) NOT NULL | PENDING/RUNNING/PAUSED/DONE/FAILED |
| CURSOR_JSON | TEXT | 断点游标（最后页号/最后 instanceid 等） |
| ROWS_TOTAL | BIGINT | 服务端报告总条数（iTotalDisplayRecords） |
| ROWS_DONE | BIGINT | 已抓条数 |
| REQUESTS_DONE | INT | 已发请求数 |
| STARTED_AT / FINISHED_AT | TIMESTAMP NULL | 起/止 |
| ERROR_MSG | VARCHAR(1024) | 失败摘要 |

UK：`(DOMAIN, SCOPE_SHA256)` 与 `BATCH_ID`。

### 5.3 `eid_fund_registry` — 基金发现登记（采集簿记，非业务主档）

| 字段 | 类型 | 说明 |
|---|---|---|
| ID | BIGINT UNSIGNED AUTO_INCREMENT | 主键 |
| EID_FUND_ID | VARCHAR(16) NOT NULL | EID 内部基金 ID（fundId/fundidStr） |
| FUND_CODE | VARCHAR(16) NOT NULL | 基金代码 |
| FUND_NAME | VARCHAR(256) | 发现时简称 |
| SOURCE_DOMAIN | VARCHAR(32) NOT NULL | 发现来源域 |
| DETAIL_LAST_FETCH | DATE NULL | 详情页最近抓取日期 |
| TRACK_FLAG | TINYINT NOT NULL DEFAULT 1 | 是否参与详情页周期刷新 |

UK：`EID_FUND_ID`；普通键：FUND_CODE。
> 用途仅为遍历与刷新排程，字段以"抓得到就登记"为准，不做业务加工。

### 5.4 `eid_endpoint_health` — 端点健康簿记

| 字段 | 类型 | 说明 |
|---|---|---|
| ID | BIGINT UNSIGNED AUTO_INCREMENT | 主键 |
| DOMAIN | VARCHAR(32) NOT NULL | 采集域 |
| ENDPOINT | VARCHAR(128) NOT NULL | 端点 |
| LAST_SUCCESS_AT | TIMESTAMP NULL | 最近成功 |
| LAST_FAILURE_AT | TIMESTAMP NULL | 最近失败 |
| CONSECUTIVE_FAILURES | INT NOT NULL DEFAULT 0 | 连续失败计数 |
| BACKOFF_UNTIL | TIMESTAMP NULL | 退避截止时间 |
| NOTES | VARCHAR(512) | 备注（如 Content-Type 异常等） |

UK：`(DOMAIN, ENDPOINT)`。

DDL 以实施期 migration 脚本为准（本节为字段级规范）。

## 6. 采集域清单与优先级

| 优先级 | 域 | 端点 | 覆盖策略 |
|---|---|---|---|
| P0 | 每日净值快照 | publicDailyReportData.json | 每交易日 1 基次（约 122 页/日） |
| P0 | 公告索引 | advanced_search_report.do | 每日增量（uploadDate 当日窗口）+ 2016 起回补（类型×年份全切片） |
| P0 | 定期报告 PDF（T1 层） | instance_show_pdf_id.do | T1=FA/FB 类（含募集文件与定期报告）先下；T2=FC 全类型，磁盘到位后扩 |
| P1 | XBRL 实例 | instance_html_view.do | 索引中所有 tableName≠PDF 行 |
| P1 | 历史净值 | getPublicFundJZInfoMore.do | 按基金×年度窗口回补 2016 起 |
| P1 | 基金详情页 | fund_detail.do | fund_registry 全量，季度全刷 |
| P2 | 基金公司域 / 互认基金域 / 分红 / 托管人 / 字典 / 其他 | 端点普查后定 | 普查通过即纳入统一框架 |

"尽量完整"的执行方式：实施第一步做**端点普查**（以 index.js、各子页 JS、详情页内嵌链接为线索，限速逐个验证参数），清单随普查滚动更新，每纳入一个端点按本设计统一模式接入。

## 7. 限流与礼貌性策略

- 全局单线程令牌桶：基础间隔 6 秒 ± 随机抖动（约 4.5~7.5s），跨域跨任务共享；与第三方已验证节奏一致，且本次约 20 次探针零封禁
- 退避：429/5xx/超时 → 指数退避 30s→5m→30m，连续 3 次失败则该窗口跳过、记 `eid_endpoint_health.BACKOFF_UNTIL`，下轮补采
- 固定请求头（Referer/UA/X-Requested-With），UA 使用真实主流浏览器串
- 所有定时任务错峰（净值 20:05、公告增量 21:35、字典周六），避免任何并发窗口
- 可选试探加速（默认关闭，需人工开启观察）：2~3 秒间隔试跑一周无封禁再固化——本期不默认启用

## 8. 回补与调度

### 8.1 每日增量（APScheduler 常驻，Linux 服务器）

| 任务 | 时刻 | 动作 |
|---|---|---|
| nav_snapshot | 交易日 20:05 | 当日快照全量分页 → nav_snapshot/ |
| bulletin_daily | 21:35 | uploadDate∈[昨日,今日] 窗口按 127 类分片 → bulletin_index/；命中 P0 类型则 PDF 下载入队（T1） |
| fund_registry_sync | 22:05 | 从当日快照/索引行补登记新基金 |
| weekly_dict | 周六 09:00 | 字典域刷新 |
| quarterly_detail | 每季 | fund_detail 全量刷（断点续采） |

### 8.2 首次回补（手动 CLI，可暂停/续采）

```
python -m funddm.collect bulletin-backfill --start 2016-01-01   # 索引，~5,000 页 ≈ 9 小时
python -m funddm.collect pdf-backfill --tier T1                 # 定期报告+募集文件 PDF
python -m funddm.collect nav-history --start 2016-01-01         # 历史净值，2~4 周后台
python -m funddm.collect fund-detail-full                       # 详情页全量
```

### 8.3 预算（按 6s/请求诚实估算，供磁盘与排期决策）

| 项 | 量级 | 磁盘 | 时间 |
|---|---|---|---|
| 公告索引 raw | ~5,000 页 | < 1 GB | ~9 小时 |
| 净值 raw | 快照 ~122 页/日 + 历史 ~20 万页 | ~10 GB | 增量分钟级；回补 2~4 周 |
| 基金详情页 | ~3 万只 | ~5 GB | ~2 天 |
| XBRL 实例 | 视 XBRL 行数（估 30 万级） | ~75 GB | 数周（后台） |
| PDF（T1→T2） | 十年数十万份 | 数百 GB | 1~2 个月（后台，先近后远） |

服务器磁盘建议 ≥ 500GB；可先只开 T1 验证全流程。

## 9. 错误处理

- PDF 三重校验：魔数 `%PDF` + 大小 > 10KB + 可解析页数 > 0；失败重下 1 次，仍失败记 catalog ERROR_MSG 并继续
- JSON 响应校验：body 可解析 + 含 aaData/sEcho 键；Content-Type 为 text/html 属已知正常
- 幂等：SHA256 命中跳过；唯一键 `ON DUPLICATE KEY UPDATE`
- 断点：`eid_crawl_batch.CURSOR_JSON` + `eid_raw_fetch_catalog` 双重依据
- 告警：连续失败、批次 FAILED、磁盘阈值 → 日志 ERROR + （可选）邮件/webhook 预留

## 10. 测试策略

- 单元测试：parsers/限速器/raw_store 用**探针保存的真实样本**（含一份 PDF、一份 XBRL 视图、多份 JSON）做 fixture；离线运行，不打真实站点
- 集成：mock HTTP 层验证"抓取→落盘→登记→断点"闭环
- 真站冒烟：仅手动 CLI 小批量（如单基金单年），**严禁进入自动化测试/CI**
- 日志：按用户全局规范实现滚动（按天 + 50MB 双触发，保留 7 天，全局单 handler）

## 11. 项目结构与依赖

```
fund-data-manager/
├── config/settings.yaml          # 端点、限速、域开关、路径、退避参数
├── src/funddm/
│   ├── eid/client.py             # 限速 HTTP 客户端（全局单线程+抖动+退避+健康簿记）
│   ├── eid/endpoints.py          # aoData 协议封装（已验证端点）
│   ├── eid/parsers.py            # 仅游标/行元数据提取（供采集遍历，非业务解析）
│   ├── raw_store.py              # 路径规则/meta/SHA256/原子写
│   ├── db/                       # eid_* 表 DDL + DAO
│   ├── collectors/               # 每采集域一个模块，统一基类（游标→抓→存→登记→断点）
│   ├── scheduler.py              # APScheduler 常驻入口
│   └── cli.py                    # 手动回补/冒烟入口
├── tests/                        # 离线测试 + fixtures
├── data/raw/                     # Raw Zone（.gitignore）
└── docs/superpowers/specs/       # 本文档
```

- Python venv：`D:/Python312/python.exe -m venv .venv`（用户全局规范）
- 依赖：requests、PyMySQL、APScheduler、PyYAML、PyMuPDF（仅 PDF 完整性校验）
- 部署目标：内网/云 Linux 服务器（systemd 或 cron 拉起常驻调度）

## 12. 风险与开放问题

| 风险/开放问题 | 处理 |
|---|---|
| 网站收紧限流 | 单线程 6s 已低于第三方验证节奏；退避+窗口跳过保底；绝不并发 |
| 磁盘预算（PDF 数百 GB） | T1/T2 分层，T2 启动前用户确认磁盘 |
| 端点行为变化（js ver 参数、字段增减） | 端点普查记录 + `eid_endpoint_health.NOTES`；异常响应原样留存便于发现 |
| 集合计划等纯 PDF 基金（无 XBRL） | 属正常差异，索引域照收，不特殊处理 |
| 用户浏览器打不开 XBRL 报告 | 已确认 API 路径直通（246KB XHTML 正常返回），本方案不经浏览器，无影响 |
| 历史净值回补窗口策略（按日 vs 按基金） | 实施冒烟时实测单页跨年能力后定型，两方案预算相近（20~45 万请求） |

## 13. 二期展望（本文档仅占位）

- XBRL 实例的下游解析属 ETL 侧；若后续需要，可另立项目做 XBRL→结构化表
- T2 全类型公告 PDF 扩量
- 端点普查新增域（公司公告、互认基金、分红明细）按本设计模式接入
