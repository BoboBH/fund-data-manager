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
        """字节原样落盘 + meta sidecar。

        注意：Windows 下若旧文件仍被读取器占用，os.replace 会抛 PermissionError
        （良性：调用方该批次失败后重爬即可）。
        """
        # 路径逃逸防护：relkey 可能内嵌远程派生字符串（公告编码等），
        # pathlib 不拒绝 ".." 组件，必须在 mkdir/写盘前校验。
        # 冒号一并拒绝：Windows 盘符相对路径(C:evil)/ADS(名:流) 均借此逃逸。
        if not domain or domain in (".", "..") or "/" in domain or "\\" in domain or ":" in domain:
            raise ValueError(f"illegal domain: {domain!r}")
        parts = relkey.replace("\\", "/").split("/")
        if not parts or any(p in ("", ".", "..") or ":" in p for p in parts):
            raise ValueError(f"illegal relkey: {relkey!r}")
        data_path = self.root / domain / relkey
        data_path.parent.mkdir(parents=True, exist_ok=True)
        sha = hashlib.sha256(content).hexdigest()
        full_meta = dict(meta)
        full_meta.update({"domain": domain, "content_sha256": sha, "content_bytes": len(content),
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
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, str(path))
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
