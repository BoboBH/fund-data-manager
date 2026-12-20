# 天天基金网数据源接入设计：em_fund_nav / em_fund_div 双 pipeline

日期：2026-12-20 ｜ 状态：已确认（用户批准：2026 年回补、批次日归属、去 NAV_CHANGE 两列）

## 1. 背景与目标

新增第三方基金数据源**天天基金网**（fund.eastmoney.com），建 2 条 pipeline：

1. **净值 pipeline**：基金净值页 `https://fund.eastmoney.com/fund.html#os_0;isall_0;ft_;pt_1` 全市场快照 → `em_fund_nav`；
2. **分红 pipeline**：基金分红页 `https://fund.eastmoney.com/data/fundfenhong.html#DJR,desc,1,,,` 分红事件 → `em_fund_div`。

表列按天天基金网源结构定义（用户指定），em_ 前缀标识源（与 eid_* 平级）。集成方式选**方案 A：正式接入 funddm 包**（alembic 迁移 + models.py 镜像 + CLI 子命令 + raw-first 台账全套），不采用独立脚本（pimco_trial 式）或并入 EID collector。

## 2. 源端点实证（2026-12-20 实测）

### 2.1 净值列表接口

```
GET https://fund.eastmoney.com/Data/Fund_JJJZ_Data.aspx
    ?t=1&lx=0&dt=<毫秒时间戳>&atfc=&page=<页号,页宽>&onlySale=0&isLatest=false
Headers: Referer: https://fund.eastmoney.com/fund.html
```

- 响应为 JS 变量体：`var db={chars:[...],datas:[...],count:[...],record:"26294",pages:"53",curpage:"1",indexsy:[...],showday:["2026-12-18","2026-12-17"]}`；
- **注意**：`indexsy` 数组带尾逗号，整段 `json.loads` 会失败——必须按字段分段提取（括号平衡）后各自解析；
- 页宽 500 实测生效（`page=2,500` 返回 500 行，pages 变 53）；全市场 26294 行 = **53 页/日**；
- `isLatest=true` 实测不改变结果集（record 仍 26294），无逐基金日期判别能力；
- 行字段布局（对照页面渲染 JS `kfsnew20250212_min.js` getTrByData 实证）：

| 下标 | 含义 | 入库列 |
|---|---|---|
| 0 | 基金代码 | FUND_CODE |
| 1 | 基金简称 | FUND_NAME |
| 2 | 拼音缩写 | 不入库 |
| 3 | 单位净值 | UNIT_NAV |
| 4 | 累计净值 | ACC_NAV |
| 5 | 前一交易日单位净值 | PRE_UNIT_NAV |
| 6 | 前一交易日累计净值 | PRE_ACC_NAV |
| 7 | 日增长值 | **不入库（用户指定）** |
| 8 | 日增长率% | **不入库（用户指定）** |
| 9 / 10 | 申购状态 / 赎回状态 | SUBS_STATUS / REDEEM_STATUS |
| 11–20 | 站内 UI 状态（费率/关注标记/序号等） | 不入库，注释留档 |

- **净值日期只有批次级 `showday`**（[最新净值日, 前一日]），无逐基金日期。QDII 实测滞后：270042 列表值实为 2026-12-17（f10/lsjz 佐证），批次日 12-18。**用户确认接受批次日归属**：VAL_DATE=showday[0]，表注释写明 QDII 类实际估值日可能滞后 1–2 天，行值是最新已披露值。

### 2.2 分红列表接口

```
GET https://fund.eastmoney.com/Data/funddataIndex_Interface.aspx
    ?dt=8&page=<页号>&rank=FSRQ&sort=desc&gs=&ftype=&year=<YYYY|空>
Headers: Referer: https://fund.eastmoney.com/data/fundfenhong.html
```

- 响应为 JS 变量体：`var pageinfo = [总页数,100,当前页]; var jjfh_data=[[...],...];`（此体 JSON 干净）；
- **页宽固定 100 行/页**：实测 `page=1,500` 返回空 `var r = [];`，页宽参数不可用；
- `rank=FSRQ&sort=desc`（除息日降序）实测生效；`year=2026` 过滤生效（67 页 ≈ 6700 事件；全部年份 589 页）；
- 行字段布局（对照页面渲染 JS `dividends_min_20230720.js` setDataStr + 页面表头实证）：

| 下标 | 含义 | 入库列 |
|---|---|---|
| 0 | 基金代码 | FUND_CODE |
| 1 | 基金简称 | FUND_NAME |
| 2 | 权益登记日 | RECORD_DATE（可空） |
| 3 | 除息日期 | EX_DATE |
| 4 | 分红（元/**份**，页面表头实证非每10份） | PER_UNIT_DIV（可空） |
| 5 | 分红发放日 | PAY_DATE（可空） |
| 6 | 申购可用标记（站内 UI 状态） | 不入库 |

### 2.3 限流（项目规则）

**用户追加规则：所有 HTML 爬虫必须限流，避免触发源站限流**（已存项目记忆）。EmClient 每次请求前 `LocalRateLimiter.acquire()`（4.5~7.5s 随机间隔，与 EID 侧同参数）。满速预估：净值日跑 53 页 ≈ 4–7 分钟；分红 2026 回补 67 页 ≈ 7 分钟；分红日增量通常 1–3 页。

## 3. 表设计（alembic 0013 + models.py 镜像）

遵守全局 MySQL 规范：表名小写/列名大写、表级+逐列 COMMENT、UK 字段 NOT NULL、TIME_ADD/TIME_UPDATE 双时间戳。

```sql
CREATE TABLE `em_fund_nav` (
  `ID`             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `FUND_CODE`      VARCHAR(16)  NOT NULL COMMENT '基金代码(天天基金6位码)',
  `VAL_DATE`       DATE         NOT NULL COMMENT '净值日期(源批次级showday[0];QDII等迟披露基金实际估值日可能滞后1-2天,行值为其最新已披露值)',
  `FUND_NAME`      VARCHAR(256) NULL COMMENT '基金简称',
  `UNIT_NAV`       DECIMAL(20,8) NULL COMMENT '单位净值(源data[3];货币基金等特殊口径原样入库)',
  `ACC_NAV`        DECIMAL(20,8) NULL COMMENT '累计净值(源data[4])',
  `PRE_UNIT_NAV`   DECIMAL(20,8) NULL COMMENT '前一交易日单位净值(源data[5])',
  `PRE_ACC_NAV`    DECIMAL(20,8) NULL COMMENT '前一交易日累计净值(源data[6])',
  `SUBS_STATUS`    VARCHAR(20)  NULL COMMENT '申购状态,净值日当日状态(与净值同批返回,源data[9]:开放申购/暂停申购/限制大额申购等)',
  `REDEEM_STATUS`  VARCHAR(20)  NULL COMMENT '赎回状态,净值日当日状态(与净值同批返回,源data[10]:开放赎回/暂停赎回等)',
  `PULL_DATE`      DATE         NOT NULL COMMENT '采集批次日(本次快照拉取日期,与VAL_DATE区分;同日多拉互为镜像)',
  `TIME_ADD`       TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_FUND_DATE` (`FUND_CODE`, `VAL_DATE`),
  KEY `IDX_VAL_DATE` (`VAL_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci
  COMMENT='天天基金网场外基金净值日表(全市场快照镜像,UK基金+批次净值日)';

CREATE TABLE `em_fund_div` (
  `ID`             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `FUND_CODE`      VARCHAR(16)  NOT NULL COMMENT '基金代码(天天基金6位码)',
  `EX_DATE`        DATE         NOT NULL COMMENT '除息日(源data[3];同基金同除息日罕见多事件以最新拉取覆盖)',
  `FUND_NAME`      VARCHAR(256) NULL COMMENT '基金简称',
  `RECORD_DATE`    DATE         NULL COMMENT '权益登记日(源data[2])',
  `PAY_DATE`       DATE         NULL COMMENT '分红发放日(源data[5])',
  `PER_UNIT_DIV`   DECIMAL(20,8) NULL COMMENT '每份分红金额(元/份,源data[4])',
  `SOURCE_YEAR`    SMALLINT     NULL COMMENT '源年份过滤标签(拉取时year参数值;全量拉取为NULL)',
  `TIME_ADD`       TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_FUND_EXDATE` (`FUND_CODE`, `EX_DATE`),
  KEY `IDX_EX_DATE` (`EX_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci
  COMMENT='天天基金网基金分红事件表(dt=8基金分红,每份分红口径,UK基金+除息日)';
```

幂等语义：ODKU（`insert_rows` 现成通道），同键重跑更新业务列不重复产行。

**前日列转行（2026-12-20 用户批准的补充）**：每次拉取物化 showday 两个净值日——主行（含当日状态列）+ 前日行（仅 UNIT/ACC 数值，状态列 NULL，受限 ODKU 列集防覆盖既有行）；接口无更早历史，更早需 lsjz 定向回填或 EID nav-catchup（另体系）。

## 4. 模块设计

```
funddm/em/__init__.py
funddm/em/client.py    EmClient：Session + LocalRateLimiter(4.5~7.5s) + 重试2次
                       (网络错/429/5xx, 指数退避) + on_health 回调(DOMAIN='eastmoney'
                       → eid_endpoint_health, 复用 record_health)
funddm/em/parsers.py   纯函数（单测主对象）：
                       extract_obj(body, key) — 括号平衡提取字段分段
                       parse_nav_body(bytes) -> {rows, record, pages, showday[2]}
                       parse_div_body(bytes) -> {rows, pageinfo[3]}
                       map_nav_row(row, showday, pull_date) -> em_fund_nav 行 dict
                       map_div_row(row, year) -> em_fund_div 行 dict
funddm/em/nav.py       EmNavPipeline：run(pull_date=None) → 页宽500翻页(首页拿
                       record/pages 驱动后续页) → 每页独立事务: raw 落盘
                       eastmoney/nav/<pull_date>/p<N>.txt + eid_raw_fetch_catalog
                       登记 → ODKU 入 em_fund_nav → 批次 eid_crawl_batch
                       (DOMAIN='em_nav_pipeline') 终态收尾
funddm/em/div.py       EmDivPipeline：run(years, lookback_days=10) → 逐年
                       rank=FSRQ desc 翻页, EX_DATE < (today-lookback) 即停页 →
                       raw 落盘 eastmoney/div/<year>/p<N>.txt → ODKU 入
                       em_fund_div → 批次 DOMAIN='em_div_pipeline'
funddm/em/nav_history.py EmNavHistoryPipeline（§4.1）：run(codes, start, end) →
                       f10/lsjz 逐基金翻页 → ODKU 入 em_fund_nav → 批次
                       DOMAIN='em_nav_history'
funddm/em/div_history.py EmDivHistoryPipeline（§4.2）：run(codes, start, end) →
                       fhsp_<码>.html 静态页单请求全史 → ODKU 入 em_fund_div →
                       批次 DOMAIN='em_div_history'
```

CLI 子命令（cli.py 追加，退出码约定沿用 `status==DONE→0`）：

- `em-nav-daily [--date YYYY-MM-DD]`：全市场净值快照（缺省今日；惯例 T+1 晚间跑）；
- `em-div-daily [--lookback N]`：分红增量（缺省回看 10 天水位线）；
- `em-div-backfill --year N [--year N ...]`：指定年份全量回补（2026 ≈ 7 分钟）；
- `em-nav-history --fund-code <码>... --start YYYY-MM-DD [--end YYYY-MM-DD]`：按基金历史净值窗口拉取（§4.1）；
- `em-div-history --fund-code <码>... --start YYYY-MM-DD [--end YYYY-MM-DD]`：按基金历史分红窗口拉取（§4.2）。

### 4.1 em-nav-history（2026-12-20 追加，用户批准）

按基金代码列表+起止日期拉历史净值（§7 原列"不做"的历史回补，经 f10/lsjz 端点实证落地）：

- 端点：`GET https://api.fund.eastmoney.com/f10/lsjz?fundCode=<码>&pageIndex=N&pageSize=20`（2026-12-20 实证）：服务端钳 **20 行/页**（更大 pageSize 回显仍 20）、FSRQ 降序、TotalCount=全史行数驱动总页数；**Referer 必带** `http://fundf10.eastmoney.com/jjjz_<码>.html`，缺失即 `ErrCode=-999`（由 EmClient 新增 headers override 参数承担，逐请求覆盖默认头）；
- 窗口语义：`[start, end]`（end 缺省今日），FSRQ 降序翻页，页内全部早于 start 即停页（后页必更旧）；晚于 end 的窗外行不入库但继续翻页；响应纯 JSON，逐行含真实日期+当日申赎状态；
- ODKU 更新列 `[UNIT_NAV, ACC_NAV, SUBS_STATUS, REDEEM_STATUS, PULL_DATE]`，**不含 FUND_NAME/PRE_***（源无此数据）——lsjz 行落库名称/前日列为 NULL，同时不覆盖既有富行；可将"前日转行"产生的无状态行升级为真实历史状态；
- 隔离：单基金失败记账 codes_failed 后继续下一只（页失败即止该基金剩余页）；批次 DOMAIN='em_nav_history'（BATCH_ID=日期_域_序号 列宽 VARCHAR(32)，域名须短）；
- raw 归档 `eastmoney/nav_history/<码>/p<N>.json` + 目录登记 PARAM_SHA256 幂等；
- CLI `em-nav-history --fund-code ... --start ... [--end ...]`；成本 ≈80s/基金/年（限流 4.5~7.5s/页），大列表分批。

### 4.2 em-div-history（2026-12-20 追加，用户批准）

按基金代码列表+起止日期拉历史分红（与 §4.1 同骨架；fhsp 静态页端点实证落地）：

- 端点：`GET https://fundf10.eastmoney.com/fhsp_<6位码>.html`——**静态服务端渲染 HTML，单请求含该基金全部分红历史，无分页**（2026-12-20 实证 000032：27 数据行 2019-03-05~2026-10-22，与 dt=8 全市场口径对照一致）；无需 Referer（纯 UA 请求实测可用），编码 UTF-8（decode_body utf-8→gbk 回退）；
- 金额换算：页内"每10份派现金X元" → `PER_UNIT_DIV = X/10`（与 dt=8 每份口径对照核验：fhsp 0.0800/10份 ≡ dt=8 每份 0.008）；表头列序 年份|权益登记日|除息日|每10份分红|分红发放日 → SOURCE_YEAR/RECORD_DATE/EX_DATE/PER_UNIT_DIV/PAY_DATE（按单元格内容解析，不依赖 align 属性）；
- 无分红基金：页渲染 `<td colspan='5'>暂无分红信息!</td>`（110022/110011/005827 实证确无分红）→ 0 行 DONE；
- 已排除死路（不再探索）：F10DataApi.aspx 弃用/空返回；lsjz FHFCZ 分红标记不全（000032 四笔仅标一笔，1-of-4）；api.fund.eastmoney.com/f10/FHSPList 路由 404；
- ODKU 更新列 `[FUND_NAME, RECORD_DATE, PAY_DATE, PER_UNIT_DIV, SOURCE_YEAR]`——FUND_NAME 取自页 `<title>`（`<名>(<码>)基金分红送配`），可回填既有行名称；UK（FUND_CODE, EX_DATE）不变；
- 拆分信息表（页内 class fhxq，dt=9 语义）明确不入本表（§7 口径不变）；
- raw 归档 `eastmoney/div_history/<码>.html` + 目录登记（params={} 空参稳定 SHA，单请求/基金目录不增殖）；批次 DOMAIN='em_div_history'；
- CLI `em-div-history --fund-code ... --start ... [--end ...]`；客户端须以 `base_url=API_BASE`（fundf10.eastmoney.com）构建——与默认 em 客户端（fund.eastmoney.com）不同源，同 §4.1 按主机另建；成本 1 请求/基金，极廉价。

## 5. 数据流与错误处理

- **页级独立事务**：单页 raw 登记 + 行入库一个事务；失败页重试（客户端内 2 次）后仍败 → 该页跳过计数，批次继续；全部页处理完后批次 FAILED 收尾 + 退出码 1（毒页清单进 ERROR_MSG，≤1024 截断）。已入库页不受影响，重跑 ODKU 幂等续采。
- **结构校验**（解析层，防源改版静默污染）：NAV 必须含 `datas`/`showday`/`record`/`pages` 且行宽 ≥11；DIV 必须含 `pageinfo`/`jjfh_data` 且行宽 ≥7；不满足 → 解析异常，页计 FAILED。
- **空数据语义**：分红某 year 无数据 → `jjfh_data` 缺省/空 → 该 year 记 0 行 DONE；净值 `record=0` → DONE 0 行。
- **日期解析**：源日期串 `YYYY-MM-DD`（分红空串 → NULL）；净值值空串 → NULL。
- **原始档案**：每页响应字节原样 RawStore 归档（含 .meta.json），`eid_raw_fetch_catalog` 以 PARAM_SHA256 幂等登记（DOMAIN='eastmoney'；ETL_STATUS 落库默认 'PENDING'，与 EID 采集侧惯例一致，留待下游 ETL 层）——raw-first，可重放。
- **翻页护栏**（实现期审查加固，2026-12-20）：净值批次解析页1后校验 pages 标量守恒（=ceil(record/页宽)±1，防源端标量损坏空翻），页2起连续 3 页失败熔断剩余页；分红批次首页失败记账转下一年、年内毒页即止当年（除息日降序下后续页无增量价值）、空页止年、页1亦做水位线检查。目录登记经 `exec_driver_sql` 原生执行（DDL 注释含 `]:` 会被 text() 误解析为绑定参数）。

## 6. 测试（不打真站）

- fixtures：实测样本存 `tests/fixtures/em_nav_sample.txt`（lx=0 页宽3 样本）+ `tests/fixtures/em_div_sample.txt`（dt=8 FSRQ 样本）；
- 纯函数单测：分段提取（含 indexsy 尾逗号干扰）、行映射（含空值/异常日期）、URL 构造；
- pipeline 逻辑单测：翻页驱动（fake client 序列页）、分红水位线停止、毒页隔离、批次终态；
- DB 幂等：ODKU 重跑不重复产行（dev 库哨兵隔离，遵循 dev-db-test-isolation 规则）；
- 迁移镜像：0013 DDL ↔ models.py 一致性纳入 test_models_mirror 同口径。

## 7. 明确不做（YAGNI）

- 逐基金 f10/lsjz 日期校准（2.6 万基金/日限流下不可行；后续如需可对指定 code 单独补）；
- 历史净值回补（列表接口只给当前快照，历史靠每日跑自然累积）；
- 基金拆分事件（dt=9）与分红排行（dt=10）——如需另立表另议；
- 拼音缩写/费率/关注标记等站内 UI 列。

## 8. 运行节奏（限流约束下的预估）

| 任务 | 请求量 | 耗时 |
|---|---|---|
| em-nav-daily | 53 页 | 4–7 分钟 |
| em-div-daily（增量） | 1–3 页 | <1 分钟 |
| em-div-backfill 2026 | 67 页 | ~7 分钟 |
