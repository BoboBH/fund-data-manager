from __future__ import annotations

import warnings
from dataclasses import dataclass, fields
from pathlib import Path

import yaml

@dataclass
class Settings:
    db_url: str = "mysql+pymysql://root:@127.0.0.1:3306/funddm?charset=utf8mb4"  # dev default; override via settings.yaml or FUND_DM_* env in Plan 2
    data_root: str = "./data/raw"
    base_url: str = "https://eid.csrc.gov.cn"
    min_interval: float = 4.5
    max_interval: float = 7.5
    page_size_nav: int = 300
    page_size_bulletin: int = 200
    request_timeout: int = 30
    backoff_base: float = 30.0
    log_dir: str = "./logs"

def get_settings(yaml_path: str | None = None, **overrides) -> Settings:
    data: dict = {}
    if yaml_path:
        p = Path(yaml_path)
        if p.exists():
            loaded = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            if not isinstance(loaded, dict):
                raise ValueError(
                    f"配置文件必须是键值映射(dict),实际类型 {type(loaded).__name__}: {yaml_path}")
            data = loaded
        else:
            warnings.warn(f"配置文件不存在,使用默认配置: {yaml_path}", stacklevel=2)
    data.update({k: v for k, v in overrides.items() if v is not None})
    valid = {f.name for f in fields(Settings)}
    unknown = set(data) - valid
    if unknown:
        raise ValueError(f"未知配置项: {sorted(unknown)},有效字段: {sorted(valid)}")
    return Settings(**data)
