from __future__ import annotations
import hashlib, json, os, tempfile, time
from dataclasses import dataclass
from pathlib import Path

@dataclass
class Stored:
    rel_path: str      # 相对 data_root，如 document_pdf/1383878.pdf
    meta_path: str
    sha256: str
    content_bytes: int

class RawStore:
    def __init__(self, root: str):
        self.root = Path(root)

    def save(self, domain: str, relkey: str, content: bytes, meta: dict) -> Stored:
        data_path = self.root / domain / relkey
        data_path.parent.mkdir(parents=True, exist_ok=True)
        sha = hashlib.sha256(content).hexdigest()
        full_meta = dict(meta)
        full_meta.update({"content_sha256": sha, "content_bytes": len(content),
                          "stored_at": time.strftime("%Y-%m-%d %H:%M:%S")})
        meta_path = data_path.with_name(data_path.name + ".meta.json")
        self._atomic(data_path, content)
        self._atomic(meta_path, json.dumps(full_meta, ensure_ascii=False, indent=1).encode("utf-8"))
        rel = str(data_path.relative_to(self.root)).replace("\\", "/")
        return Stored(rel, rel + ".meta.json", sha, len(content))

    @staticmethod
    def _atomic(path: Path, data: bytes):
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, str(path))
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
