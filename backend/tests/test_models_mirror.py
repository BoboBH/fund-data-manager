"""models.py 与 alembic DDL 镜像一致性锁定测试。

契约:新增/修改表必须同时更新 alembic/versions/ 下的迁移 DDL(0001_init.py 起
按序号全部纳入)与 funddm/db/models.py 的 Table 定义,两边表名、列名与列顺序
完全一致。本测试直接解析迁移文件中的 SQL 字符串,不依赖活动数据库。
"""
import importlib.util
import re
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
MIGRATIONS = sorted((BASE / "alembic" / "versions").glob("0*.py"))
EXPECTED_TABLES = 11 + 6 + 2 + 1 + 1  # 0001 的 11 张 eid_* 表 + 0002 份额主档(0003 更名)/0004 经理人员/0005 管理公司/0008 处理台账/0009 经理变更/0010 申赎共 6 张 + 0013 em_fund_nav/em_fund_div 2 张 + 0014 t_task_run + 0015 em_fund_split


def _parse_tables() -> dict[str, list[str]]:
    """解析全部迁移文件的 DDL 列表为 {表名: [列名,...]}(按文件序×DDL 出现顺序)。

    支持 CREATE TABLE [IF NOT EXISTS] 与 ALTER TABLE ADD COLUMN 两类语句
    (0006 起富化扩列用 ALTER, 物理列序即 ADD 顺序追加在既有列尾; 0014 起
    建表用 IF NOT EXISTS); 迁移可另声明
    RENAMES = {旧名: 新名}(RENAME TABLE 类变更),解析完该文件的 DDL 后按序
    改写登记表名,使镜像锁始终对齐表的最终形态。
    """
    tables: dict[str, list[str]] = {}
    for m in MIGRATIONS:
        spec = importlib.util.spec_from_file_location(f"migration_{m.stem}", m)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for sql in mod.DDL:
            m_create = re.match(r"CREATE TABLE (?:IF NOT EXISTS )?`(\w+)`", sql)
            if m_create:
                name = m_create.group(1)
                # 列定义行均以反引号列名开头;PRIMARY KEY/UNIQUE KEY/KEY 行以关键字开头,天然排除
                tables[name] = re.findall(r"^\s*`(\w+)`", sql, re.M)
                continue
            m_alter = re.match(r"ALTER TABLE `(\w+)`", sql)
            if m_alter:
                name = m_alter.group(1)
                assert name in tables, f"{m.stem} ALTER 目标表 {name} 未在前序迁移登记"
                # ADD COLUMN 物理追加在表尾; 多子句逗号分隔语句由 findall 一次取全
                tables[name] = tables[name] + re.findall(r"ADD COLUMN `(\w+)`", sql)
                continue
            raise AssertionError(f"{m.stem} DDL 既非 CREATE TABLE 也非 ALTER TABLE: {sql[:60]}...")
        for old, new in getattr(mod, "RENAMES", {}).items():
            assert old in tables, f"{m.stem} RENAMES 源表 {old} 未在前序迁移登记"
            tables[new] = tables.pop(old)
    return tables


def test_models_mirror_ddl():
    parsed = _parse_tables()
    assert len(parsed) == EXPECTED_TABLES, f"迁移 DDL 应含 {EXPECTED_TABLES} 张表,实际 {len(parsed)}"

    from funddm.db import models

    assert set(models.metadata.tables) == set(parsed), (
        f"表集合不一致: models-DDL={set(models.metadata.tables) - set(parsed)}, "
        f"DDL-models={set(parsed) - set(models.metadata.tables)}")
    for name, cols in parsed.items():
        assert [c.name for c in models.metadata.tables[name].columns] == cols, (
            f"{name} 列名/顺序与 DDL 不一致")
