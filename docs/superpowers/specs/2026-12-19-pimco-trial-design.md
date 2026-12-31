# PIMCO 数据源试验设计(5 只典型基金落 pimco_* 表)

日期: 2026-12-19 · 状态: 设计已确认(方案 A + 5 只基金名单,用户拍板)

> 变更记录: 2026-12-19 用户要求全量自动拉取(不依赖 AI 分析)——脚本默认拉取
> 当前市场全量(17 基金/314 份额类),`--only` 参数保留 5 基金试验复现;
> FUND_CODE 改为运行时按名称排序生成 PI001..PI0NN;市场范围变化会重排
> SEC_ID 试发号(身份以 FULLNAME/ISIN 为准)。
>
> v2 多市场(2026-12-19 用户拍板接美国市场):MARKETS=(HK,US) 逐市场拉取,
> 两表加 SOURCE_MARKET 列;幂等键改 fund=(SOURCE_MARKET, FULLNAME)、
> shareclass=(SOURCE_MARKET, CUSIP)(US 端无 ISIN 0/417, CUSIP 两市场全覆盖
> 且唯一);ISIN 放开可空;映射市场分支:US 端 BASE_CURRENCY 固定 USD、
> DIST_POLICY 默认 '1'、CLASS_TYPE/PORTFOLIO_MANAGER/SEDOL NULL;
> DOMICILE/REGION/OPERATION_MODE 按 Vehicle 派生(GIS→IRL/EU/开放式,
> MF/ETF→USA/US/开放式,CEF→封闭式,INT→定期开放式)。
> 全量落库验证: 151 fund + 731 shareclass,两级校验全绿。

## 1. 背景与目标

现管线数据源为 EID 披露平台(DataTables aoData 协议)。本次试验验证第二个数据源:
PIMCO 香港官网 Product Finder(www.pimco.com/hk/en/product-finder)的底层数据 API,
按 `backend/sql/` 目标生产表结构(fund 层统一 schema)落地 5 只典型基金,验证境外
共同基金数据与该 schema 的适配性。

## 2. 数据源(已实测打通)

- 微前端配置注入(base64): `apiUrl = https://fundexp-ui.pimco.com/fund-explorer-api`
- 主接口: `GET {apiUrl}/api/dashboard/fundDetails?selectedViewNav=NAV`
  - 单请求全量 314 行(17 只 GIS 基金),无翻页;含 asOfDate(latestDay/latestMonthEnd/latestQuarterEnd)
- 必备请求头(缺一 400/403):
  - 浏览器全套(UA + Accept* + sec-ch-ua + Sec-Fetch-*)
  - `Origin: https://www.pimco.com` + `Referer: https://www.pimco.com/hk/en/product-finder`
  - 自定义头: `CountryCode: HK`、`LangCode: en`、`UserRole: FI`(匿名回退角色,bundle 实证;缺了报 "must provide user role")
- 防护: Akamai 按"请求画像"拦截,与内容/频率无关;正常浏览器画像即可通过

字段(314/314 全有值): ISIN / CUSIP / Sedol / Ticker / Name / Share Class /
Share Class Code / Share Type / Vehicle(全 GIS) / Manager / NAV Currency /
Hedging Style / Share Class Inception Date / Daily NAV Return / 1Y/3Y/5Y/10Y/
YTD/Since Inception / Overall Morningstar Rating / SFDR / Categories(Asset Class/Solution)

## 3. 落库设计(方案 A: Name 分组建 fund 层)

- fund 层: 按 `Name` 分组(17 组),组内聚合:
  - FULLNAME/SHORTNAME = Name 原文;FUND_TYPE = Asset Class 分类值
  - LEGAL_STRUCTURE = 公司型(UCITS);DOMICILE = IRL(PIMCO GIS 为爱尔兰 UCITS,
    ISIN 前缀 IE 314/314 实证;初判 LUX 有误已修正);REGION = EU
  - BASE_CURRENCY = USD 优先(GIS 基金记账本币恒 USD;E2E 实证:众数规则被
    EUR 对冲份额带偏),无 USD 才用 NAV Currency 众数再字母序
  - PORTFOLIO_MANAGER = Manager 并集,顿号分隔(遵循生产表注释约定)
  - INCEPT_DATE = min(Share Class Inception Date)(API 无基金成立日,以最早份额类设立日近似)
  - MGMT_CO_NAME = Pacific Investment Management Company LLC / MGMT_CO_SHORT = PIMCO
  - FUND_CODE = 试验合成码 PI001..PI005(源无基金代码)
- share class 层: 一行一份额类
  - SEC_ID: 非自增(结构忠实),试验用 90000001 起试发号段(与 bond_ref 发号体系隔离,确定性: 按 FULLNAME+ISIN 排序)
  - ISIN/CUSIP/SEDOL/Ticker→SYMBOL(SYMBOL_TYPE='Ticker') 四标识全落
  - CLASS_NAME = Share Class;CLASS_TYPE = Share Type;ISSUE_DATE = Share Class Inception Date
  - DIST_POLICY: Accumulation→'2'(累积) / Income*→'1'(分配)
  - 交易状态/费率: 接口无源 → 默认值 1 / NULL
- 备用规则(用户指定): fund 层数据找不到(Name 为空)→ 每 share 单独建 fund
  (FULLNAME 取 Share Class,fund:share 1:1);正常数据不会触发,代码兜底保留
- INVESTMENT_* / BENCHMARK / 净值绝对值: 本接口无源,不落(净值只有收益率;
  收益率在当前 fund_* 层无归宿表,试验仅报告不入库)

## 4. 建表(backend/sql/,以 fund_*.sql 为模板的 pimco_ 前缀试验表)

| 表 | 模板 | 差异 |
|---|---|---|
| pimco_fund_info | fund_info.sql | +UNIQUE KEY uk_fullname(FULLNAME)(模板无唯一键,试验表按全局规范补) |
| pimco_shareclass_info | fund_shareclass_info.sql | +SEDOL 列;ISIN 改 NOT NULL;+UNIQUE KEY uk_isin(ISIN);SEC_ID 试发号段注释 |

两表全列 COMMENT + TIME_ADD/TIME_UPDATE 双 TIMESTAMP,符合全局 MySQL 规范。

## 5. 流程

`backend/scripts/pimco_trial.py`(venv 运行,纯 pymysql + requests):
建表(幂等) → 1 次请求 fundDetails → RawStore 落 `data/raw/pimco/` +
eid_raw_fetch_catalog 登记(DOMAIN='pimco',DATA_DATE=asOfDate.latestDay) →
过滤 5 只 → 分组/映射(纯函数) → ODKU 幂等入库(FULLNAME/ISIN 键) → 打印报告。

重跑安全: 表结构幂等、入库 ODKU;全程仅 1 次外网请求。

## 6. 测试

分组/聚合/映射/备用规则/发号确定性 → 纯函数单测 `backend/tests/test_pimco_trial.py`
(fixture 为最小 API 行形态);网络/建表不入测试。
