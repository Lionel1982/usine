"""Versioned artifact store.

Files live under <artifacts_dir>/<ticket_id>/<name>/v<N>/<filename>. Writing an artifact with a name
that already exists in the ticket creates version N+1 linked to the previous one: nothing is ever
overwritten, so any result can be compared with or rolled back to an earlier version.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import re
import shutil
from pathlib import Path
from typing import Any

from .contracts import Artifact
from .store import Store

_KIND_BY_MIME = {"image/": "image", "audio/": "audio", "video/": "video", "text/": "text"}


class ArtifactStore:
    def __init__(self, store: Store, root: str | Path):
        self.store = store
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def latest(self, ticket_id: str | None, name: str) -> Artifact | None:
        found = self.store.find(Artifact, ticket_id=ticket_id, name=name)
        return max(found, key=lambda a: a.version) if found else None

    def versions(self, ticket_id: str | None, name: str) -> list[Artifact]:
        return sorted(self.store.find(Artifact, ticket_id=ticket_id, name=name), key=lambda a: a.version)

    def put_bytes(
        self,
        name: str,
        data: bytes,
        filename: str | None = None,
        ticket_id: str | None = None,
        task_id: str | None = None,
        run_id: str | None = None,
        kind: str | None = None,
        mime: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Artifact:
        filename = _safe(filename or name)
        mime = mime or mimetypes.guess_type(filename)[0] or "application/octet-stream"
        prev = self.latest(ticket_id, name)
        version = prev.version + 1 if prev else 1
        rel = Path(ticket_id or "_global") / _safe(name) / f"v{version}" / filename
        dest = self.root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        artifact_metadata = dict(metadata or {})
        # Every production starts uninspected. A later technical, functional or
        # visual inspector must explicitly advance this state; file existence is
        # never proof of conformity.
        artifact_metadata.setdefault("control_state", "uninspected")
        art = Artifact(
            name=name,
            kind=kind or _kind(mime, filename),
            path=rel.as_posix(),
            mime=mime,
            sha256=hashlib.sha256(data).hexdigest(),
            size_bytes=len(data),
            version=version,
            previous_id=prev.id if prev else None,
            ticket_id=ticket_id,
            task_id=task_id,
            run_id=run_id,
            metadata=artifact_metadata,
        )
        self.store.put(art)
        return art

    def put_text(self, name: str, text: str, **kw: Any) -> Artifact:
        kw.setdefault("filename", name if "." in name else f"{name}.md")
        kw.setdefault("kind", "text")
        return self.put_bytes(name, text.encode("utf-8"), **kw)

    def put_json(self, name: str, obj: Any, **kw: Any) -> Artifact:
        kw.setdefault("filename", name if name.endswith(".json") else f"{name}.json")
        kw.setdefault("kind", "json")
        kw.setdefault("mime", "application/json")
        return self.put_bytes(name, json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8"), **kw)

    def put_file(self, name: str, src: str | Path, **kw: Any) -> Artifact:
        src = Path(src)
        kw.setdefault("filename", src.name)
        return self.put_bytes(name, src.read_bytes(), **kw)

    def path(self, art: Artifact) -> Path:
        return self.root / art.path

    def read_text(self, art: Artifact) -> str:
        return self.path(art).read_text(encoding="utf-8")

    def export(self, art: Artifact, dest: str | Path) -> Path:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.path(art), dest)
        return dest


def _safe(s: str) -> str:
    return re.sub(r"[^\w.\-]+", "_", s).strip("._") or "artifact"


def _kind(mime: str, filename: str) -> str:
    if mime == "application/json":
        return "json"
    if filename.endswith((".patch", ".diff")):
        return "code_patch"
    for prefix, kind in _KIND_BY_MIME.items():
        if mime.startswith(prefix):
            return kind
    return "file"
