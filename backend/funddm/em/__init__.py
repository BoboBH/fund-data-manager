"""天天基金网(fund.eastmoney.com)数据源包: em_fund_nav / em_fund_div 双 pipeline。

限流为项目规则: 所有 HTML 爬虫请求必须过 LocalRateLimiter(EmClient 统一执行)。
"""
