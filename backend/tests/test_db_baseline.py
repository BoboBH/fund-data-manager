from pathlib import Path

from alembic import command
from alembic.config import Config

from funddm.db.engine import get_engine, table_names

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"

EXPECTED = {"eid_raw_fetch_catalog", "eid_crawl_batch", "eid_fund_registry", "eid_endpoint_health",
            "eid_fund_info", "eid_fund_nav", "eid_bulletin", "eid_event_manager",
            "eid_event_fee", "eid_event_dividend", "eid_event_split",
            "eid_fund_manager_info", "eid_fund_mgmt_company"}


def test_all_tables_exist():
    cfg = Config(str(ALEMBIC_INI))
    command.upgrade(cfg, "head")
    engine = get_engine()
    assert EXPECTED <= table_names(engine)
