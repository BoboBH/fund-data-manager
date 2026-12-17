# EID 基金信息披露平台原始数据采集系统 — 设计文档

- 日期：2026-12-17
- 状态：待用户评审
- 项目：fund-data-manager（本仓库即本系统）
- 定位：**本项目只做原始数据采集（raw layer）**。master 数据库整理与 ETL 转换由用户另行建设，下游直接读取本项目的 Raw Zone。

---

## 1. 背景与目标

金工团队需要公募基金的基础信息（发行、基金经理、费率等）、净值与规模、季报/年报/半年报数据，用于策略回测研究。数据源选定证监会"资本市场统一信息披露平台"（EID，<http://eid.csrc.gov.cn/fund/disclose/index.html>）——公开、官方、免费。

**目标**：以受控节奏（网站有限流风险）从 EID 平台**按增量方式**尽量完整地采集披露数据，**字节级原样保存**至 Raw Zone，并解析落地为本项目库的 `eid_` 业务表（**采集+落地**；跨源 master 合并归用户 ETL）。维护采集簿记（登记/断点/审计）。提供**任务维护界面（Vue）与管理 API（FastAPI）**，API 封装为 Claude skill（funddm）。**历史数据已存在于用户 master 库，本项目不做任何历史回补**（用户确认，2026-12-17）。

**非目标（明确排除）**：
- 不做跨源 master 合并（本项目业务表只含 EID 单源数据；多源合并、复权因子计算归用户 ETL/master）
- 不做历史回补（净值历史、公告历史、历史 PDF/XBRL 均已在用户 master 库覆盖）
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

## 3. 系统架构与技术栈

```
Vue 前端（任务维护界面）
   │ HTTP
   ▼
FastAPI api 进程 ──命令──> Redis（协调层）──消费──> APScheduler scheduler 进程
   │ 读状态                    │                        ├─ 采集器 fetcher（全站唯一 HTTP 出口，6s 限速）
   ▼                          │                        ├─ 解析器 parser ──> 业务表
MySQL（eid_* 11 张表）<───────┘                        └─ raw_store ──> Raw Zone（文件，字节原样）
                                                        │
EID 平台 <──────────────────────────────────────────────┘
master 库 + 用户 ETL（本项目之外）──读取──> 业务表（TIME_UPDATE 增量）＋ Raw Zone（原文溯源）
Claude skill（funddm）──REST(X-API-Token)──> FastAPI
```

**进程不变式（最高优先级约束）**：对 EID 的全部 HTTP 请求只存在于 scheduler 进程；api 进程只写 Redis 命令、读状态，永不直连 EID——保证全站 6 秒限速在任何触发方式下都成立。

原则：
1. **Raw-first**：一切响应字节级落盘，目录即索引、文件即真相；业务表全部可由 Raw Zone 重建（解析是幂等函数）
2. **单源落地**：业务表只含 EID 来源数据（全部 `eid_` 前缀），多源合并与派生计算归用户 ETL
3. **抓取单进程**（上述不变式）
4. **幂等可续采**：SHA256 去重 + 断点游标，任何批次可中断重跑

### 3.1 技术栈

| 层 | 选型 | 说明 |
|---|---|---|
| 后端 | Python 3.12 + FastAPI + uvicorn | API 与前端 BFF；自带 /docs |
| 调度 | APScheduler（独立 scheduler 进程常驻） | 定时任务 + 消费 Redis 命令循环 |
| 协调 | Redis 7（compose 内置） | 见 3.2；不引 Celery/RQ（用户确认） |
| 存储 | MySQL 8.4 | 11 张 eid_* 表（§5） |
| 前端 | Vue 3 + Vite + Element Plus | 任务维护界面（见 3.4，用户确认范围） |
| 抓取 | requests + PyMuPDF | PyMuPDF 用于 PDF 校验与事件公告文本提取 |
| 迁移 | Alembic | 表结构演进管理 |
| 测试 | pytest + httpx | 离线 fixture，严禁自动化测试打真站 |
| 部署 | docker-compose：api/scheduler/frontend/mysql/redis（用户确认） | 一键起全套；开发期后端可 D:\Python312 venv 裸跑 |
| Skill | funddm：SKILL.md + 脚本（用户确认形态） | REST 封装，占位符 {{FUND_DM_BASE_URL}}/{{FUND_DM_TOKEN}} |

### 3.2 Redis 键设计（协调层，无队列框架）

| 键 | 类型 | 用途 |
|---|---|---|
| `funddm:ratelimit:next_ok_ts` | STRING | 全局限速器状态（下次允许请求的时间戳），跨进程一致 |
| `funddm:cmd` | LIST | api→scheduler 命令通道（JSON：run_task/pause_batch/resume_batch/retry_batch） |
| `funddm:heartbeat:scheduler` | STRING(TTL 60s) | scheduler 心跳，api 判活依据 |
| `funddm:progress:{batch_id}` | HASH | 批次实时进度（requests_done/rows_done/updated_at），批次结束清理 |
| `funddm:scheduler:paused` | STRING | 全局暂停开关（暂停=停抓取，定时器空转） |

### 3.3 API 清单（草案；X-API-Token 鉴权；FastAPI 自动 /docs）

| 方法/路径 | 用途 |
|---|---|
| GET /api/health | 服务与依赖健康（MySQL/Redis/scheduler 心跳） |
| POST /api/tasks/{task_name}/run | 手动触发任务（nav_snapshot/bulletin_daily/bootstrap_funds/fund_info_backfill/weekly_dict…），body 传参数 |
| GET /api/batches?domain=&status=&page= | 批次列表 |
| GET /api/batches/{batch_id} | 批次详情（进度/游标/统计） |
| POST /api/batches/{batch_id}/pause ・ /resume ・ /retry | 批次控制（写 Redis 命令） |
| GET /api/catalog?domain=&data_date=&etl_status=&page= | 抓取目录浏览 |
| POST /api/catalog/{id}/etl-status | 下游 ETL 回写处理状态（PROCESSED） |
| GET /api/endpoints | 端点健康列表 |
| GET /api/dashboard | 仪表盘聚合（今日请求/失败、运行中批次、磁盘占用、LOW 置信事件待复核数） |
| GET /api/scheduler ・ POST /api/scheduler/{job_id}/pause・/resume | 调度作业状态与控制 |

### 3.4 前端页面（任务维护为主，用户确认）

| 页面 | 内容 |
|---|---|
| 仪表盘 | 今日抓取量/失败数、运行中批次、磁盘占用、端点健康摘要、LOW 置信事件待复核数 |
| 批次管理 | 批次列表（域/状态/进度筛选）、详情、暂停/恢复/重试、手动触发任务表单 |
| 抓取目录 | eid_raw_fetch_catalog 筛选浏览（域/日期/ETL 状态）、meta 详情、文件路径 |
| 端点健康 | 列表 + 连续失败/退避状态展示 |

## 4. Raw Zone 规范

```
data/raw/
├── bulletin_index/{REPORT_CODE}/{年份}/page_{000001}.json     # 公告索引分页响应原样
├── document_pdf/{instanceid}.pdf                              # PDF 字节原样
├── xbrl_instance/{instanceid}.html                            # XBRL 结构化视图原样
├── nav_snapshot/{YYYY-MM-DD}/page_{000001}.json               # 每日净值快照（含补漏窗口）
├── fund_detail/{fundId}.html                                  # 基金详情页
├── fund_company/...、mutual_fund/...、dictionary/...、misc/... # 端点普查后定
```

- 每个数据文件伴随同名 `.meta.json` sidecar：`url`、`params`（原文）、`request_headers`、`http_status`、`content_type`、`content_bytes`、`content_sha256`、`fetched_at`、`batch_id`、`domain`
- 文本响应存原始字节（可按域配置 gzip 开关，meta 恒记录原始字节 SHA256）；PDF 恒存原始字节
- 写入策略：临时文件 + 原子 rename，避免半文件；重跑时按 catalog 中 `CONTENT_SHA256` 命中即跳过
- 保留策略：Raw Zone 永久保留（PDF/XBRL 不可变）；磁盘告警阈值在配置中声明

## 5. 数据表设计（MySQL，共 11 张，全部 `eid_` 前缀：4 张采集簿记 + 7 张业务表，无物理外键、逻辑外键见注释）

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
| DATA_DATE | DATE NULL | 数据所属日期（净值=valuationDate；公告=uploadDate；详情页/字典=抓取日），供下游按数据日期发现增量 |
| ETL_STATUS | VARCHAR(16) NOT NULL DEFAULT 'PENDING' | 下游消费状态：PENDING/PROCESSED（由用户 ETL 回写，本项目只置初始值） |
| ETL_PROCESSED_AT | TIMESTAMP NULL | 下游标记处理完成的时间（用户 ETL 回写） |

UK：`(DOMAIN, PARAM_SHA256, BATCH_ID)`；普通键：BATCH_ID、CONTENT_SHA256、`(DOMAIN, DATA_DATE)` 联合（ETL 主查询路径，实施时以此替代原单列 DATA_DATE 索引）、`(ETL_STATUS)`。
> 说明：同一批次内重试更新同行；跨批次刷新（如字典每周刷）自然产生新行，历史留痕即审计。
> 下游对接契约（用户确认）：ETL 通过 `DATA_DATE` 或 `TIME_UPDATE` 发现增量，处理完成后回写 `ETL_STATUS='PROCESSED'`；本项目不生成额外 manifest 文件。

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

### 5.5 业务表（7 张，解析器随每日增量维护，均可由 Raw Zone 重建）

#### `eid_fund_info` — 基金主档表

```sql
CREATE TABLE `eid_fund_info` (
  `ID`                  BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `EID_FUND_ID`         VARCHAR(16)      NOT NULL COMMENT 'EID平台内部基金ID(fund.idStr),逻辑外键→eid_fund_registry.EID_FUND_ID',
  `FUND_CODE`           VARCHAR(16)      NOT NULL COMMENT '基金代码(6位)',
  `SHORT_NAME`          VARCHAR(256)     NULL COMMENT '基金简称',
  `FULL_NAME`           VARCHAR(512)     NULL COMMENT '基金全称',
  `FUND_TYPE_CODE`      VARCHAR(16)      NULL COMMENT '基金类型代码(fundType.code:6020-6010股票型/6020-6040混合型等9类)',
  `FUND_TYPE_NAME`      VARCHAR(64)      NULL COMMENT '基金类型名称',
  `OPERATION_TYPE_CODE` VARCHAR(16)      NULL COMMENT '运作方式代码(operationType.code)',
  `OPERATION_TYPE_NAME` VARCHAR(64)      NULL COMMENT '运作方式名称(开放式/封闭式等)',
  `FOUND_DATE`          DATE             NULL COMMENT '基金成立日(合同生效日,fund.foundDate)',
  `ORGAN_NAME`          VARCHAR(256)     NULL COMMENT '管理人简称(organName)',
  `CUSTODIAN_NAME`      VARCHAR(256)     NULL COMMENT '托管人名称(来自详情页)',
  `MGMT_FEE_RATE`       DECIMAL(10,6)    NULL COMMENT '管理费年费率(%),来自详情页解析',
  `CUSTODY_FEE_RATE`    DECIMAL(10,6)    NULL COMMENT '托管费年费率(%),来自详情页解析',
  `SALES_FEE_RATE`      DECIMAL(10,6)    NULL COMMENT '销售服务费年费率(%),货基/债基适用,来自详情页解析',
  `MANAGER_NAME`        VARCHAR(256)     NULL COMMENT '现任基金经理(详情页文本,多人逗号分隔)',
  `INFO_STATUS`         VARCHAR(16)      NOT NULL DEFAULT 'SKELETON' COMMENT '信息完整度:SKELETON骨架(仅代码/简称,来自净值快照引导)/FULL已补齐(详情页解析后置为FULL)',
  `TIME_ADD`            TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`         TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_EID_FUND_ID` (`EID_FUND_ID`),
  KEY `IDX_FUND_CODE` (`FUND_CODE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金主档表(净值快照+详情页合并刷新,供下游ETL合入master)';
```

#### `eid_fund_nav` — 基金净值表（日频，含规模）

```sql
CREATE TABLE `eid_fund_nav` (
  `ID`             BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `EID_FUND_ID`    VARCHAR(16)      NOT NULL COMMENT 'EID平台内部基金ID(fund.idStr),逻辑外键→eid_fund_info.EID_FUND_ID',
  `FUND_CODE`      VARCHAR(16)      NOT NULL COMMENT '基金代码',
  `CLASS_CODE`     VARCHAR(16)      NOT NULL DEFAULT '-' COMMENT '份额等级代码(classification.code如2030-1030;无份额分级置-)',
  `VALUATION_DATE` DATE             NOT NULL COMMENT '净值估值日',
  `SHARE_NAV`      DECIMAL(20,8)    NULL COMMENT '单位净值(shareNetValue)',
  `TOTAL_NAV`      DECIMAL(20,8)    NULL COMMENT '累计净值(totalNetValue)',
  `ASSET_NAV`      DECIMAL(20,4)    NULL COMMENT '资产净值(日频规模;计量单位以平台原始值为准,冒烟时核实,部分基金为空)',
  `GAIN_PER`       DECIMAL(12,6)    NULL COMMENT '日增长率%(gainPer)',
  `GAIN_PER_WAN`   DECIMAL(20,8)    NULL COMMENT '万份收益(货币基金,gainPerWan)',
  `SEVEN_DAY_YIELD` DECIMAL(12,6)   NULL COMMENT '7日年化收益率%(货币基金,yearSevenDayYieldRate)',
  `UPLOAD_DATE`    DATE             NULL COMMENT '披露日期(uploadDate)',
  `FETCH_ID`       BIGINT UNSIGNED  NOT NULL COMMENT '来源抓取记录,逻辑外键→eid_raw_fetch_catalog.ID(审计溯源)',
  `TIME_ADD`       TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`    TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_FUND_CLASS_DATE` (`EID_FUND_ID`, `CLASS_CODE`, `VALUATION_DATE`),
  KEY `IDX_VALUATION_DATE` (`VALUATION_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金净值表(每日增量,含资产净值规模与货币基金收益指标)';
```

#### `eid_bulletin` — 公告明细表（全类型公告 + 文件路径，事件表与 ETL 的枢纽）

```sql
CREATE TABLE `eid_bulletin` (
  `ID`                   BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `UPLOAD_INFO_DETAIL_ID` BIGINT UNSIGNED NOT NULL COMMENT '平台披露明细ID(平台侧唯一,本表业务主键)',
  `UPLOAD_INFO_ID`       BIGINT UNSIGNED  NULL COMMENT '平台披露批次ID(PDF行的instanceid,PDF下载入参)',
  `XBRL_INSTANCE_ID`     BIGINT UNSIGNED  NULL COMMENT 'XBRL实例ID(tableName≠PDF行的idStr,XBRL视图入参)',
  `FUND_ID`              VARCHAR(16)      NULL COMMENT 'EID基金ID,逻辑外键→eid_fund_info(公司级公告可为空)',
  `FUND_CODE`            VARCHAR(16)      NULL COMMENT '基金代码(公司级公告为空)',
  `FUND_SHORT_NAME`      VARCHAR(256)     NULL COMMENT '基金简称',
  `ORGAN_NAME`           VARCHAR(256)     NULL COMMENT '管理人简称',
  `REPORT_CODE`          VARCHAR(16)      NOT NULL COMMENT '公告类型代码(FB030030/FC100050等127类,字典见dictionary域)',
  `REPORT_NAME`          VARCHAR(512)     NOT NULL COMMENT '公告标题',
  `REPORT_DESC`          VARCHAR(128)     NULL COMMENT '公告类型描述(如第三季度报告)',
  `REPORT_YEAR`          VARCHAR(8)       NULL COMMENT '报告年度',
  `UPLOAD_DATE`          DATE             NULL COMMENT '平台上传日期(本表数据日期,ETL增量依据)',
  `REPORT_SEND_DATE`     DATE             NULL COMMENT '公告发布日期',
  `TABLE_NAME`           VARCHAR(8)       NULL COMMENT '载体类型:PDF/XBRL',
  `CORRECTIONS_NUM`      INT              NOT NULL DEFAULT 0 COMMENT '更正次数(>0表示存在更正公告,择新逻辑归ETL)',
  `PDF_PATH`             VARCHAR(512)     NULL COMMENT 'Raw Zone PDF文件相对路径(下载成功后回填)',
  `XBRL_PATH`            VARCHAR(512)     NULL COMMENT 'Raw Zone XBRL视图文件相对路径(XBRL行,抓取成功后回填)',
  `FETCH_ID`             BIGINT UNSIGNED  NULL COMMENT '索引来源抓取记录,逻辑外键→eid_raw_fetch_catalog.ID',
  `TIME_ADD`             TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`          TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_UPLOAD_INFO_DETAIL_ID` (`UPLOAD_INFO_DETAIL_ID`),
  KEY `IDX_REPORT_CODE_DATE` (`REPORT_CODE`, `UPLOAD_DATE`),
  KEY `IDX_FUND_CODE` (`FUND_CODE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID公告明细表(全类型公告+PDF/XBRL文件索引,事件表与ETL的来源)';
```

#### `eid_event_manager` — 基金经理变更事件表（解析 FC100050）

```sql
CREATE TABLE `eid_event_manager` (
  `ID`                 BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `ANNOUNCE_DETAIL_ID` BIGINT UNSIGNED  NOT NULL COMMENT '来源公告明细ID,逻辑外键→eid_bulletin.UPLOAD_INFO_DETAIL_ID',
  `EID_FUND_ID`        VARCHAR(16)      NULL COMMENT 'EID基金ID,逻辑外键→eid_fund_info.EID_FUND_ID',
  `FUND_CODE`          VARCHAR(16)      NULL COMMENT '基金代码',
  `FUND_SHORT_NAME`    VARCHAR(256)     NULL COMMENT '基金简称(公告标题中提取)',
  `CHANGE_TYPE`        VARCHAR(16)      NOT NULL COMMENT '变动类型:新任/离任/增聘/解聘/其他',
  `MANAGER_NAME`       VARCHAR(128)     NOT NULL COMMENT '基金经理姓名',
  `CHANGE_DATE`        DATE             NULL COMMENT '变动日期(公告披露的变动/生效日期)',
  `CONFIDENCE`         VARCHAR(8)       NOT NULL DEFAULT 'LOW' COMMENT '解析置信度:HIGH标题规则命中/MEDIUM正文正则/LOW待人工复核',
  `PARSE_NOTE`         VARCHAR(256)     NULL COMMENT '解析备注(命中规则名/上下文片段)',
  `TIME_ADD`           TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`        TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_ANNOUNCE_MANAGER_TYPE` (`ANNOUNCE_DETAIL_ID`, `MANAGER_NAME`, `CHANGE_TYPE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金经理变更事件表(FC100050公告解析,低置信度留人工复核)';
```

#### `eid_event_fee` — 费率变更事件表（解析 FC140010）

```sql
CREATE TABLE `eid_event_fee` (
  `ID`                 BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `ANNOUNCE_DETAIL_ID` BIGINT UNSIGNED  NOT NULL COMMENT '来源公告明细ID,逻辑外键→eid_bulletin.UPLOAD_INFO_DETAIL_ID',
  `EID_FUND_ID`        VARCHAR(16)      NULL COMMENT 'EID基金ID,逻辑外键→eid_fund_info.EID_FUND_ID',
  `FUND_CODE`          VARCHAR(16)      NULL COMMENT '基金代码',
  `FUND_SHORT_NAME`    VARCHAR(256)     NULL COMMENT '基金简称(公告标题中提取)',
  `FEE_TYPE`           VARCHAR(16)      NOT NULL COMMENT '费用类型:管理费/托管费/销售服务费/申购费/赎回费/认购费/其他',
  `OLD_RATE`           DECIMAL(12,6)    NULL COMMENT '变更前费率(%),正文无法提取时为空',
  `NEW_RATE`           DECIMAL(12,6)    NULL COMMENT '变更后费率(%)',
  `EFFECT_DATE`        DATE             NULL COMMENT '生效日期',
  `CONFIDENCE`         VARCHAR(8)       NOT NULL DEFAULT 'LOW' COMMENT '解析置信度:HIGH标题规则命中/MEDIUM正文正则/LOW待人工复核',
  `PARSE_NOTE`         VARCHAR(256)     NULL COMMENT '解析备注(命中规则名/上下文片段)',
  `TIME_ADD`           TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`        TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_ANNOUNCE_FEE_TYPE` (`ANNOUNCE_DETAIL_ID`, `FEE_TYPE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID费率变更事件表(FC140010公告解析,低置信度留人工复核)';
```

#### `eid_event_dividend` — 基金分红事件表（FC130050/FC130060 公告解析 + getDividendInfo 接口）

```sql
CREATE TABLE `eid_event_dividend` (
  `ID`                 BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `ANNOUNCE_DETAIL_ID` BIGINT UNSIGNED  NOT NULL DEFAULT 0 COMMENT '来源公告明细ID,逻辑外键→eid_bulletin.UPLOAD_INFO_DETAIL_ID;0表示非公告来源(如getDividendInfo接口)',
  `SOURCE_TYPE`        VARCHAR(16)      NOT NULL DEFAULT 'ANNOUNCE' COMMENT '记录来源:ANNOUNCE公告解析/DIVAPI getDividendInfo结构化接口',
  `EID_FUND_ID`        VARCHAR(16)      NOT NULL COMMENT 'EID基金ID,逻辑外键→eid_fund_info.EID_FUND_ID',
  `FUND_CODE`          VARCHAR(16)      NOT NULL COMMENT '基金代码',
  `FUND_SHORT_NAME`    VARCHAR(256)     NULL COMMENT '基金简称',
  `DIVIDEND_TYPE`      VARCHAR(16)      NOT NULL DEFAULT 'CASH' COMMENT '分红类型:CASH现金分红/REINVEST红利再投资/货币收益支付(FC130060)',
  `RECORD_DATE`        DATE             NULL COMMENT '权益登记日',
  `EX_DATE`            DATE             NOT NULL DEFAULT '1000-01-01' COMMENT '除息日(未解析到时置1000-01-01占位以保唯一键有效)',
  `PAY_DATE`           DATE             NULL COMMENT '派息日/收益发放日',
  `PER_UNIT_AMOUNT`    DECIMAL(20,10)   NULL COMMENT '每份派息金额(元/份)',
  `CONFIDENCE`         VARCHAR(8)       NOT NULL DEFAULT 'LOW' COMMENT '解析置信度:HIGH接口直取/MEDIUM公告正文解析/LOW待人工复核',
  `PARSE_NOTE`         VARCHAR(256)     NULL COMMENT '解析备注(命中规则/上下文片段)',
  `TIME_ADD`           TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`        TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_SRC_ANNOUNCE_FUND_DATE` (`SOURCE_TYPE`, `ANNOUNCE_DETAIL_ID`, `EID_FUND_ID`, `EX_DATE`),
  KEY `IDX_FUND_CODE` (`FUND_CODE`),
  KEY `IDX_EX_DATE` (`EX_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金分红事件表(FC130050/FC130060公告解析+getDividendInfo接口,回测复权依据)';
```

#### `eid_event_split` — 基金份额拆分/折算事件表（解析 FC200040 等）

```sql
CREATE TABLE `eid_event_split` (
  `ID`                 BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `ANNOUNCE_DETAIL_ID` BIGINT UNSIGNED  NOT NULL COMMENT '来源公告明细ID,逻辑外键→eid_bulletin.UPLOAD_INFO_DETAIL_ID',
  `EID_FUND_ID`        VARCHAR(16)      NOT NULL COMMENT 'EID基金ID,逻辑外键→eid_fund_info.EID_FUND_ID',
  `FUND_CODE`          VARCHAR(16)      NOT NULL COMMENT '基金代码',
  `FUND_SHORT_NAME`    VARCHAR(256)     NULL COMMENT '基金简称',
  `ACTION_TYPE`        VARCHAR(16)      NOT NULL COMMENT '动作类型:SPLIT份额拆分/CONVERT份额折算/OTHER份额变更',
  `SPLIT_RATIO`        DECIMAL(20,10)   NULL COMMENT '拆分/折算比例(1份拆2.5份记2.5;方向语义在PARSE_NOTE说明)',
  `BASE_DATE`          DATE             NULL COMMENT '基准日(权益登记/折算基准日)',
  `EFFECT_DATE`        DATE             NOT NULL DEFAULT '1000-01-01' COMMENT '生效日(未解析到时置1000-01-01占位以保唯一键有效)',
  `CONFIDENCE`         VARCHAR(8)       NOT NULL DEFAULT 'LOW' COMMENT '解析置信度:HIGH/MEDIUM/LOW待人工复核',
  `PARSE_NOTE`         VARCHAR(256)     NULL COMMENT '解析备注(比例方向/上下文片段)',
  `TIME_ADD`           TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`        TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_ANNOUNCE_FUND_ACTION` (`ANNOUNCE_DETAIL_ID`, `EID_FUND_ID`, `ACTION_TYPE`, `EFFECT_DATE`),
  KEY `IDX_FUND_CODE` (`FUND_CODE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID基金份额拆分折算事件表(FC200040等公告解析,份额口径调整依据)';
```

DDL 以实施期 migration 脚本为准（本节 DDL 即 migration 的蓝本）。共 11 张表：4 簿记 + 7 业务，全部 `eid_` 前缀、无物理外键（逻辑外键见注释）。

## 6. 采集域清单与优先级

| 优先级 | 域 | 端点 | 增量策略 |
|---|---|---|---|
| P0 | 每日净值快照 | publicDailyReportData.json（D 日）+ getPublicFundJZInfoMore.do（补漏） | 每交易日抓 D 日快照（~122 页）；另设 D-1~D-2 补漏窗口覆盖 QDII 等延迟披露；解析 upsert `eid_fund_nav` |
| P0 | 公告索引 | advanced_search_report.do | 每自然日按 uploadDate 滚动窗口（默认近 2 个自然日，自动覆盖节假日后集中披露）；入库 `eid_bulletin` 并触发事件解析（FC100050/FC140010/FC130050/FC130060/FC200040） |
| P0 | 披露文档 PDF | instance_show_pdf_id.do | 新索引行中全类型（FA/FB/FC）PDF 即时下载——含经理变更/费率变更等事件公告，保证 master 有据可依；下载后回填 `eid_bulletin.PDF_PATH` |
| P1 | XBRL 实例 | instance_html_view.do | 新索引行中 tableName≠PDF 的行即时抓取；抓取后回填 `eid_bulletin.XBRL_PATH` |
| P1 | 基金详情页 | fund_detail.do | 引导期全量补齐 `eid_fund_info`（约 3 万只、~2 天后台跑完，断点续采）；此后新基金发现时抓一次；季度全刷默认关闭（可选） |
| P2（暂缓） | 互认基金 / 基金公司公告 / 分红 / 托管人 | 端点普查后定 | 用户确认暂不需要（2026-12-17），仅保留框架占位 |

端点普查仍然必要但范围收窄：仅对 P0/P1 端点做参数与分页行为验证；P2 域挂起，待用户需要时再普查接入。

## 7. 限流与礼貌性策略

- 全局单线程令牌桶：基础间隔 6 秒 ± 随机抖动（约 4.5~7.5s），跨域跨任务共享；与第三方已验证节奏一致，且本次约 20 次探针零封禁
- 退避：429/5xx/超时 → 指数退避 30s→5m→30m，连续 3 次失败则该窗口跳过、记 `eid_endpoint_health.BACKOFF_UNTIL`，下轮补采
- 固定请求头（Referer/UA/X-Requested-With），UA 使用真实主流浏览器串
- 所有定时任务错峰（净值 20:05、公告增量 21:35、字典周六），避免任何并发窗口
- 可选试探加速（默认关闭，需人工开启观察）：2~3 秒间隔试跑一周无封禁再固化——本期不默认启用
- **负载评估（增量模式）**：每日约 300~600 个请求，6 秒节奏下约 30~60 分钟/日，限速压力极小，无加速必要

## 8. 增量调度（无历史回补）

### 8.1 交易日历

- 采用**上交所（A股）交易日历**（用户确认）：使用 `exchange_calendars`（XSHG）离线计算，不引入额外日历表；节假日净值任务自动跳过并记日志
- 公告增量任务按**自然日**运行（节假日及前后仍可能发布公告），滚动窗口自然覆盖假期后的集中披露

### 8.2 每日任务（APScheduler 常驻，Linux 服务器）

| 任务 | 时刻 | 动作 |
|---|---|---|
| nav_snapshot | 交易日 20:05 | D 日快照全量分页（~122 页）→ nav_snapshot/ → 解析 upsert `eid_fund_nav` |
| nav_catchup | 交易日 20:25 | D-1~D-2 补漏窗口（getPublicFundJZInfoMore.do，按日期过滤），覆盖 QDII 等延迟披露 → 同上入库 |
| bulletin_daily | 每自然日 21:35 | uploadDate∈[D-1, D] 窗口按公告类型分片 → bulletin_index/ → 解析 upsert `eid_bulletin`；新行的 PDF（FA/FB/FC 全类型）与 XBRL 实例即时抓取并回填路径；对事件类公告（FC100050/FC140010/FC130050/FC130060/FC200040）做解析入库 |
| fund_registry_sync | 随 bulletin_daily 末尾 | 从当日快照/索引行登记新基金；新基金详情页抓取后解析刷新 `eid_fund_info` |
| fund_info_backfill | 引导期手动启动，后台连续跑 | 遍历 `eid_fund_info` 中 INFO_STATUS=SKELETON 的基金 → fund_detail.do → 解析补齐为 FULL（~3 万只 ≈ 2 天，断点续采）；跑完后退役，之后仅新基金触发 |
| weekly_dict | 周六 09:00 | 字典域刷新 |
| quarterly_detail | 每季（默认关闭） | fund_detail 全量刷新（用户需要现行费率/经理快照时开启） |

CLI 保留手动触发与重跑入口（同任务名），以及 `--window` 参数用于补指定日期。

### 8.3 初始基线（部署时一次性，非历史回补）

- **基金索引引导（bootstrap-funds，用户提议并确认）**：以部署日 D 的净值快照建立基金全集——一天快照即覆盖全市场在运作基金（~36,000 行 ≈ 122 页 ≈ 13 分钟），再并集 D-1 快照补 QDII 等延迟披露的漏（合计 ~244 请求 ≈ 25 分钟）；播种 `eid_fund_registry` + `eid_fund_info` 骨架行（EID_FUND_ID/FUND_CODE/SHORT_NAME/INFO_STATUS=SKELETON），D/D-1 净值同步入 `eid_fund_nav`。注：快照视图 fund.* 子对象多为空串，骨架仅代码+简称，其余字段靠详情页补齐
- **基础信息补齐（fund_info_backfill）**：引导后手动启动，逐只详情页补齐（成立日/类型/管理人/托管人/费率/经理），~2 天后台完成
- 净值：以部署日为 D，向前补 2 个交易日
- 公告索引：以部署日前 1 个自然日为窗口起点，之后按日滚动
- 更早的历史数据由用户 master 库覆盖（已确认），本项目不负责；新发基金（尚无净值）经公告索引自然进入全集，已清盘基金不进增量全集（master 已覆盖）

### 8.4 预算（增量模式，按 6s/请求估算）

| 项 | 日请求量 | 时间 | 磁盘增长 |
|---|---|---|---|
| 净值（D + 补漏） | ~250~370 页 | ~25~37 分钟 | ~5 MB/日 |
| 公告索引 | ~15~40 页 | ~2~4 分钟 | ~0.5 MB/日 |
| PDF + XBRL（随新公告，全类型） | ~数十~数百个文件 | ~10~60 分钟（集中披露日可达 1~2 小时） | ~30~200 MB/日（定期报告集中披露季更高） |
| **合计** | **~300~800 请求** | **~40~90 分钟/日** | **~10~70 GB/年** |

服务器磁盘建议 ≥ 200GB（含余量后非常宽松）。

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

## 11. 项目结构与依赖（monorepo）

```
fund-data-manager/
├── backend/
│   ├── pyproject.toml / requirements.txt
│   ├── alembic/                  # 迁移脚本（11 张 eid_* 表基线 + 演进）
│   ├── funddm/
│   │   ├── eid/                  # client(限速HTTP+退避+健康簿记)/endpoints/parsers/extractors
│   │   ├── collectors/           # 每采集域一个模块，统一基类（游标→抓→存→登记→断点）
│   │   ├── raw_store.py          # 路径规则/meta/SHA256/原子写
│   │   ├── db/                   # models + DAO
│   │   ├── coord/                # Redis 协调：限速状态/命令通道/心跳/进度/暂停开关
│   │   ├── api/                  # FastAPI app + routers（main_api.py 启动 api 进程）
│   │   ├── scheduler/            # APScheduler 作业 + 命令消费主循环（main_scheduler.py 启动）
│   │   ├── cli.py                # 手动触发/补指定日期/真站冒烟入口
│   │   ├── config.py             # pydantic-settings：config/settings.yaml + 环境变量
│   │   └── utils/logger.py       # 用户全局规范：天+50MB 双触发滚动，留 7 天，单 handler
│   └── tests/                    # pytest + httpx + 离线 fixtures（探针样本）
├── frontend/                     # Vue3 + Vite + Element Plus 任务维护界面
├── skill/funddm/                 # SKILL.md + scripts（REST 封装，{{FUND_DM_BASE_URL}}/{{FUND_DM_TOKEN}} 占位符）
├── deploy/
│   ├── docker-compose.yml        # api/scheduler/frontend/mysql/redis + data volume
│   ├── Dockerfile.backend / Dockerfile.frontend
│   └── nginx.conf                # 前端静态托管 + /api 反代
├── config/settings.yaml          # 端点、限速、域开关、路径、退避参数、API token
├── data/raw/                     # Raw Zone（.gitignore，compose volume）
└── docs/superpowers/specs/       # 本文档
```

- 开发环境：后端 venv 用 `D:/Python312/python.exe -m venv backend/.venv`（用户全局规范）；前端需 Node 18+（本机若无则用 Docker 构建）
- 后端依赖：fastapi、uvicorn、APScheduler、redis-py、PyMySQL、PyYAML、PyMuPDF、alembic、pydantic-settings、httpx（测试）
- 部署：docker-compose 全套（api/scheduler/frontend/mysql/redis 五服务）；目标服务器待定（vm01 失联待查，见记忆 ref-infra-mysql-redis）

## 12. 风险与开放问题

| 风险/开放问题 | 处理 |
|---|---|
| 网站收紧限流 | 单线程 6s 已低于第三方验证节奏；退避+窗口跳过保底；绝不并发；增量模式负载极小（~300 请求/日） |
| 磁盘 | 增量模式年增 ~10~50GB，建议 ≥200GB，无分层下载需求 |
| 端点行为变化（js ver 参数、字段增减） | 端点普查记录 + `eid_endpoint_health.NOTES`；异常响应原样留存便于发现 |
| 集合计划等纯 PDF 基金（无 XBRL） | 属正常差异，索引域照收，不特殊处理 |
| 用户浏览器打不开 XBRL 报告 | 用户复核确认：为站点脚本跳转链路问题，直接访问最终 URL（`instance_html_view.do?instanceid=…`）可正常打开；探针直连亦为 200 直返无重定向。本方案直接命中最终 URL，不经页面脚本，无影响 |
| QDII 等净值延迟披露（T+1/T+2） | nav_catchup 每交易日补 D-1~D-2 窗口，天然覆盖 |
| 事件解析准确性（标题/正文规则） | CONFIDENCE 三级标记 + PARSE_NOTE 留上下文；LOW 置信度行仅入库不外推，人工复核后修正规则 |
| ASSET_NAV 计量单位与空值 | 冒烟时抽样核实平台原始计量；空值属平台侧常态，ETL 侧按需回补 |
| 下游 ETL 与采集器并发写 catalog | 不同字段（ETL_STATUS 由 ETL 写，其余由采集器写）；ON DUPLICATE KEY UPDATE 按字段更新；冲突概率极低且幂等 |

## 13. 二期展望（本文档仅占位）

- XBRL 实例的深度解析（季报持仓/财务指标表）如后续需要，在本项目 `xbrl_instance` raw 基础上加解析器即可
- 暂缓域接入（互认基金、公司公告、托管人）：用户确认暂不需要，需要时按本设计模式普查接入
- 分红结构化接口 `getDividendInfo.do`：端点普查验证参数后接入 `eid_event_dividend`（SOURCE_TYPE=DIVAPI，高置信）
