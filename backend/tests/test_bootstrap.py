import json, pathlib
from datetime import datetime, timedelta
import sqlalchemy as sa
from funddm.collectors.bootstrap import bootstrap_funds
from funddm.db.engine import get_engine
from funddm.db.models import t_fund_nav, t_fund_info, t_fund_registry, t_crawl_batch, t_raw_fetch
from funddm.raw_store import RawStore

FIXTURE = json.loads(pathlib.Path(__file__).parent.joinpath("fixtures/daily_nav.json").read_text(encoding="utf-8"))
# 隔离纪律(2026-12-20 事故后收紧): daily_nav.json 为真站响应, fund.idStr 是真实
# EID 基金主键 — 历史 bug: cleanup 按 IDS(真实键)删除 fund_nav/info/registry,
# 每跑一次 pytest 即删掉 9 只真实基金的全部净值与基础信息行再用 fixture 重建。
# 现加载后立即把 idStr 重映射到 9903xx 哨兵段(真实 EID 键 < 10 万, 99 万段无碰撞),
# 测试全程只产生/删除哨兵键行。注意: 一基金多份额行共享同一 idStr, 必须按唯一 id
# 一一映射(按行序号会拆散下游 funds 分组, info 行数 9 → 20)。
_seen: dict[str, str] = {}
for _r in FIXTURE["aaData"]:
    _f = _r.get("fund") or {}
    _k = _f.get("idStr")
    if _k is None:
        continue
    if _k not in _seen:
        _seen[_k] = str(990301 + len(_seen))
    _f["idStr"] = _seen[_k]
IDS = sorted({str(r["fund"]["idStr"]) for r in FIXTURE["aaData"]})

_T0 = datetime.now().replace(microsecond=0) - timedelta(seconds=1)  # 本测试进程起点(秒级地板): nav_snapshot 域是真实夜链也在用的域,
                      # 清理与断言只看本进程启动之后新建的簿记行, 真实历史不动

class S:
    page_size_nav = 300
    base_url = "https://eid.csrc.gov.cn"

class FakeClient:
    """Task-10 分页形状: 奇数次返回 fixture(total=36481), 偶数次返回空页(total=20)。
    每日期 2 页即止, 避免按 36481 逐页扫库(原实现 1825 页/日期, 测试 ~97s)。"""
    def __init__(self, payload):
        self.payload = payload
        self._called = 0
    def get_json(self, path, params=None):
        self._called += 1
        if self._called % 2 == 1:
            return self.payload
        return {"iTotalDisplayRecords": len(self.payload["aaData"]), "aaData": []}

_SCOPES = ['{"date": "2099-01-01", "mode": "snapshot"}',
           '{"date": "2098-12-31", "mode": "snapshot"}']


def test_bootstrap_seeds_universe(tmp_path):
    engine = get_engine()
    with engine.begin() as c:  # scoped cleanup (conditional deletes only)
        c.execute(t_fund_nav.delete().where(t_fund_nav.c.EID_FUND_ID.in_(IDS)))
        c.execute(t_fund_info.delete().where(t_fund_info.c.EID_FUND_ID.in_(IDS)))
        c.execute(t_fund_registry.delete().where(t_fund_registry.c.EID_FUND_ID.in_(IDS)))
        c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.DOMAIN == "nav_snapshot",
                                               t_crawl_batch.c.SCOPE_JSON.in_(_SCOPES)))
        c.execute(t_raw_fetch.delete().where(t_raw_fetch.c.DOMAIN == "nav_snapshot",
                                             t_raw_fetch.c.TIME_ADD >= _T0))
    # 哨兵日期: get_or_create_batch 按 SCOPE 复用既有批次 — 用真实日期会复用并
    # 改写真实夜链批次行(12-20 事故修复); 2098/2099 段永不与真实采集碰撞。
    stats = bootstrap_funds(engine=engine, client=FakeClient(FIXTURE), store=RawStore(str(tmp_path)),
                            settings=S, dates=["2099-01-01", "2098-12-31"])
    assert stats == {"dates_done": 2, "status": "DONE", "error": None}
    ids = list(IDS)
    cond = ", ".join(f":i{n}" for n in range(len(ids)))
    binds = {f"i{n}": v for n, v in enumerate(ids)}
    with engine.begin() as c:
        # 两个日期批次 — 按 scope 精确计数(TIME_ADD 对 ODKU 复用行不刷新, 不可作
        # 断言依据); 哨兵日期批次只可能由本测试创建。同 fixture 幂等 → fund 行仍
        # 为 9(按 fixture ids 作用域计数, 勿全表)
        batches = c.execute(sa.text("SELECT COUNT(*) FROM eid_crawl_batch "
                                    "WHERE DOMAIN='nav_snapshot' AND SCOPE_JSON IN (:s1, :s2)"),
                            {"s1": _SCOPES[0], "s2": _SCOPES[1]}).scalar()
        info_n = c.execute(sa.text(f"SELECT COUNT(*) FROM eid_fund_info WHERE EID_FUND_ID IN ({cond})"),
                           binds).scalar()
    assert batches == 2 and info_n == 9
