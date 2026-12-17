from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
import yaml

@dataclass
class Settings:
    db_url: str = "mysql+pymysql://root:@127.0.0.1:3306/funddm?charset=utf8mb4"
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
    if yaml_path and Path(yaml_path).exists():
        data = yaml.safe_load(Path(yaml_path).read_text(encoding="utf-8")) or {}
    data.update({k: v for k, v in overrides.items() if v is not None})
    return Settings(**data)
