"""models.py 与 alembic DDL 镜像一致性锁定测试。

契约:新增/修改表必须同时更新 alembic/versions/0001_init.py 的 DDL 与
funddm/db/models.py 的 Table 定义,两边表名、列名与列顺序完全一致。
本测试直接解析迁移文件中的 SQL 字符串,不依赖活动数据库。
"""
import importlib.util
import re
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
MIGRATION = BASE / "alembic" / "versions" / "0001_init.py"


def _parse_tables() -> dict[str, list[str]]:
    """从 0001_init.py 的 DDL 列表解析 {表名: [列名,...]}(按 DDL 出现顺序)。"""
    spec = importlib.util.spec_from_file_location("migration_0001", MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    tables: dict[str, list[str]] = {}
    for sql in mod.DDL:
        name = re.match(r"CREATE TABLE `(\w+)`", sql).group(1)
        # 列定义行均以反引号列名开头;PRIMARY KEY/UNIQUE KEY/KEY 行以关键字开头,天然排除
        cols = re.findall(r"^\s*`(\w+)`", sql, re.M)
        tables[name] = cols
    return tables


def test_models_mirror_ddl():
    parsed = _parse_tables()
    assert len(parsed) == 11, f"迁移 DDL 应含 11 张表,实际 {len(parsed)}"

    from funddm.db import models

    assert set(models.metadata.tables) == set(parsed), (
        f"表集合不一致: models-DDL={set(models.metadata.tables) - set(parsed)}, "
        f"DDL-models={set(parsed) - set(models.metadata.tables)}")
    for name, cols in parsed.items():
        assert [c.name for c in models.metadata.tables[name].columns] == cols, (
            f"{name} 列名/顺序与 DDL 不一致")
