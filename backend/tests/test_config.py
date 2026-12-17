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
