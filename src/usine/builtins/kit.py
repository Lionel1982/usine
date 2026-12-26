"""page.assemble: one HTML page from the texts, images and video made by the earlier steps of a ticket.

No model is involved: the same inputs give the same page. The page sits next to the media files (result/), with
relative links, so the delivered folder opens as it is.
"""

from __future__ import annotations

import html
from pathlib import PurePosixPath
from typing import Any

from ..adapters.base import AdapterError, Result, RunContext
from ..contracts import Artifact

STYLE = (
    "body{margin:0;background:#14110f;color:#eee6da;font:17px/1.6 system-ui,sans-serif}"
    "main{max-width:860px;margin:0 auto;padding:32px 20px}h1{font-size:2.2rem;margin:0}"
    ".tagline{color:#d79a5b;margin:4px 0 24px}img,video{width:100%;border-radius:12px;margin:16px 0}"
)


def _files(ctx: RunContext, value: Any) -> list[str]:
    """File names (relative to result/) behind artifact ids, a list of them or a step's outputs."""
    if isinstance(value, dict):
        value = value.get("images") or value.get("video")
    ids = value if isinstance(value, list) else [value]
    out = []
    for i in ids:
        a = ctx.artifacts.store.get(Artifact, i) if isinstance(i, str) else None
        if a is not None:
            out.append(PurePosixPath(a.name).name)
    return out


def page(ctx: RunContext) -> Result:
    texts = ctx.inputs.get("texts")
    if not isinstance(texts, dict) or not texts.get("title"):
        raise AdapterError("inputs.texts with a title is required")
    images, videos = _files(ctx, ctx.inputs.get("images")), _files(ctx, ctx.inputs.get("video"))

    def e(x: Any) -> str:
        return html.escape(str(x or ""), quote=True)

    paragraphs = texts.get("paragraphs") or []
    body = [f"<h1>{e(texts['title'])}</h1>", f'<p class="tagline">{e(texts.get("tagline"))}</p>']
    body += [f'<img src="{e(n)}" alt="{e(texts["title"])}">' for n in images]
    body += [f"<p>{e(p)}</p>" for p in (paragraphs if isinstance(paragraphs, list) else [paragraphs])]
    body += [f'<video src="{e(n)}" controls loop muted autoplay playsinline></video>' for n in videos]
    doc = (
        '<!doctype html>\n<html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{e(texts['title'])}</title><style>{STYLE}</style></head>\n<body><main>\n" + "\n".join(body) + "\n</main></body></html>\n"
    )
    a = ctx.save_text("result/index.html", doc)
    return Result(outputs={"page": a.id, "images": len(images), "videos": len(videos)})
