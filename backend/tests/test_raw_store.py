import hashlib, json
import pytest
from funddm.raw_store import RawStore

def test_save_bytes_and_meta(tmp_path):
    store = RawStore(str(tmp_path))
    content = b"\x25PDF-1.4 fake"
    stored = store.save("document_pdf", "1383878.pdf", content,
                        meta={"url": "http://x", "params": {}, "batch_id": "B1",
                              "http_status": 200, "content_type": "application/pdf"})
    p = tmp_path / "document_pdf" / "1383878.pdf"
    assert p.read_bytes() == content
    assert stored.sha256 == hashlib.sha256(content).hexdigest()
    meta = json.loads((tmp_path / "document_pdf" / "1383878.pdf.meta.json").read_text(encoding="utf-8"))
    assert meta["content_sha256"] == stored.sha256
    assert meta["content_bytes"] == len(content)
    assert meta["batch_id"] == "B1" and "stored_at" in meta

def test_atomic_no_partial_file(tmp_path):
    store = RawStore(str(tmp_path))
    store.save("nav_snapshot", "2026-12-16/page_000001.json", b"{}", meta={})
    names = [f.name for f in (tmp_path / "nav_snapshot" / "2026-12-16").iterdir()]
    assert sorted(names) == ["page_000001.json", "page_000001.json.meta.json"]

def test_reject_relkey_traversal(tmp_path):
    store = RawStore(str(tmp_path))
    with pytest.raises(ValueError):
        store.save("document_pdf", "../evil.txt", b"x", {})
    with pytest.raises(ValueError):
        store.save("document_pdf", "C:\\evil.txt", b"x", {})  # 盘符/ADS 冒号同样拒绝
    assert list(tmp_path.iterdir()) == []

def test_reject_domain_traversal(tmp_path):
    store = RawStore(str(tmp_path))
    with pytest.raises(ValueError):
        store.save("../evil", "ok.txt", b"x", {})
    assert list(tmp_path.iterdir()) == []

def test_overwrite_same_relkey(tmp_path):
    store = RawStore(str(tmp_path))
    store.save("nav_snapshot", "d1.json", b"first", meta={})
    stored = store.save("nav_snapshot", "d1.json", b"second-content", meta={})
    d = tmp_path / "nav_snapshot"
    assert sorted(f.name for f in d.iterdir()) == ["d1.json", "d1.json.meta.json"]
    assert (d / "d1.json").read_bytes() == b"second-content"
    meta = json.loads((d / "d1.json.meta.json").read_text(encoding="utf-8"))
    assert meta["content_sha256"] == stored.sha256 == hashlib.sha256(b"second-content").hexdigest()
