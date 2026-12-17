from __future__ import annotations

from sqlalchemy import create_engine, inspect

from funddm.config import get_settings


def get_engine(db_url: str | None = None):
    return create_engine(db_url or get_settings().db_url, pool_pre_ping=True, pool_recycle=3600)


def table_names(engine) -> set[str]:
    return set(inspect(engine).get_table_names())
