from funddm.config import get_settings

def test_defaults():
    s = get_settings()
    assert s.base_url == "https://eid.csrc.gov.cn"
    assert 4.0 <= s.min_interval <= 5.0 and 7.0 <= s.max_interval <= 8.0

def test_override(tmp_path):
    p = tmp_path / "settings.yaml"
    p.write_text("min_interval: 6.0\nbase_url: https://example.com\n", encoding="utf-8")
    s = get_settings(str(p))
    assert s.min_interval == 6.0 and s.base_url == "https://example.com"

def test_kwarg_wins():
    s = get_settings(min_interval=5.5)
    assert s.min_interval == 5.5


def test_auto_load_cwd_settings_yaml(tmp_path, monkeypatch):
    """无显式 yaml_path → 自动加载 cwd 的 config/settings.yaml(存在才加载);
    未提及字段走默认, 显式 kwargs 仍覆盖自动加载值。"""
    cfg = tmp_path / "config" / "settings.yaml"
    cfg.parent.mkdir()
    cfg.write_text("data_root: ./auto-loaded\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)  # 测试结束自动还原 cwd
    s = get_settings()
    assert s.data_root == "./auto-loaded"
    assert s.base_url == "https://eid.csrc.gov.cn"  # 未提及字段走默认
    assert get_settings(data_root="./kw-override").data_root == "./kw-override"
