"""Pure-python reading and writing of binary glTF (.glb) meshes: no numpy, no Blender, no ComfyUI.

The native workflow operations (inspection, silhouette, texture projection, inflation of a silhouette) need the actual triangles of a
model. The factory's own virtualenv has only Pillow, so the mesh lives in `array.array` buffers. Every primitive of the file is
merged in one mesh; node transforms are applied when they are plain translations/scales (what Hunyuan, Trellis and Blender write).
"""

from __future__ import annotations

import array
import json
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import modeler


@dataclass
class Mesh:
    pos: array.array = field(default_factory=lambda: array.array("f"))  # x y z per vertex
    idx: array.array = field(default_factory=lambda: array.array("I"))  # three indices per triangle
    uv: array.array | None = None  # u v per vertex
    colors: array.array | None = None  # r g b per vertex (0..1)
    texture_png: bytes | None = None

    @property
    def n_vertices(self) -> int:
        return len(self.pos) // 3

    @property
    def n_triangles(self) -> int:
        return len(self.idx) // 3

    def bbox(self) -> tuple[list[float], list[float]]:
        if not self.pos:
            return [0.0] * 3, [0.0] * 3
        xs, ys, zs = self.pos[0::3], self.pos[1::3], self.pos[2::3]
        return [min(xs), min(ys), min(zs)], [max(xs), max(ys), max(zs)]

    def extents(self) -> list[float]:
        lo, hi = self.bbox()
        return [hi[i] - lo[i] for i in range(3)]


def _node_matrix(node: dict[str, Any]) -> tuple[list[float], list[float]]:
    """(scale, translation) of a node, ignoring rotation (a rotated node is returned untouched: rare in generated models)."""
    if "matrix" in node:
        m = node["matrix"]
        return [m[0], m[5], m[10]], [m[12], m[13], m[14]]
    return list(node.get("scale", [1, 1, 1])), list(node.get("translation", [0, 0, 0]))


def read_glb(path: str | Path) -> Mesh:
    j, binary = modeler._glb_chunks(Path(path).read_bytes())
    out = Mesh()
    if not binary:
        return out
    placement: dict[int, tuple[list[float], list[float]]] = {}
    for node in j.get("nodes", []):
        if "mesh" in node:
            placement[node["mesh"]] = _node_matrix(node)
    have_uv, have_col = True, True
    uvs = array.array("f")
    cols = array.array("f")
    for mi, mesh in enumerate(j.get("meshes", [])):
        s, t = placement.get(mi, ([1, 1, 1], [0, 0, 0]))
        for prim in mesh.get("primitives", []):
            at = prim.get("attributes") or {}
            if "POSITION" not in at:
                continue
            pos, count, width = modeler._glb_accessor(j, binary, at["POSITION"])
            if width != 3:
                continue
            base = out.n_vertices
            for k in range(count):
                out.pos.extend((pos[3 * k] * s[0] + t[0], pos[3 * k + 1] * s[1] + t[1], pos[3 * k + 2] * s[2] + t[2]))
            if prim.get("indices") is not None:
                idx, n, _ = modeler._glb_accessor(j, binary, prim["indices"])
            else:
                idx, n = array.array("I", range(count)), count
            out.idx.extend(base + i for i in idx[: n - n % 3])
            if "TEXCOORD_0" in at:
                u, c, w = modeler._glb_accessor(j, binary, at["TEXCOORD_0"])
                if w == 2:
                    uvs.extend(u[: c * 2])
                else:
                    have_uv = False
            else:
                have_uv = False
            if "COLOR_0" in at:
                cc, c, w = modeler._glb_accessor(j, binary, at["COLOR_0"])
                scale = {"B": 255.0, "H": 65535.0}.get(cc.typecode, 1.0)
                for k in range(c):
                    cols.extend(v / scale for v in cc[w * k : w * k + 3])
            else:
                have_col = False
    out.uv = uvs if have_uv and len(uvs) == 2 * out.n_vertices else None
    out.colors = cols if have_col and len(cols) == 3 * out.n_vertices else None
    return out


def _pad4(b: bytes, pad: bytes = b"\x00") -> bytes:
    return b + pad * (-len(b) % 4)


def write_glb(path: str | Path, mesh: Mesh, normals: bool = True, name: str = "usine-mesh") -> Path:
    """Write the mesh with normals, optional UV + embedded PNG base colour texture, or optional vertex colours."""
    pos, idx = mesh.pos, mesh.idx
    nv = mesh.n_vertices
    nrm = array.array("f", [0.0]) * (3 * nv)
    if normals:
        for k in range(0, len(idx), 3):
            a, b, c = idx[k] * 3, idx[k + 1] * 3, idx[k + 2] * 3
            ux, uy, uz = pos[b] - pos[a], pos[b + 1] - pos[a + 1], pos[b + 2] - pos[a + 2]
            vx, vy, vz = pos[c] - pos[a], pos[c + 1] - pos[a + 1], pos[c + 2] - pos[a + 2]
            nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
            for o in (a, b, c):
                nrm[o] += nx
                nrm[o + 1] += ny
                nrm[o + 2] += nz
        for i in range(nv):
            x, y, z = nrm[3 * i], nrm[3 * i + 1], nrm[3 * i + 2]
            ln = (x * x + y * y + z * z) ** 0.5 or 1.0
            nrm[3 * i], nrm[3 * i + 1], nrm[3 * i + 2] = x / ln, y / ln, z / ln
    chunks: list[bytes] = []
    views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []

    def add(data: bytes, target: int | None, comp: int, typ: str, count: int, minmax: tuple[list[float], list[float]] | None = None) -> int:
        off = sum(len(c) for c in chunks)
        chunks.append(_pad4(data))
        bv: dict[str, Any] = {"buffer": 0, "byteOffset": off, "byteLength": len(data)}
        if target:
            bv["target"] = target
        views.append(bv)
        acc: dict[str, Any] = {"bufferView": len(views) - 1, "componentType": comp, "count": count, "type": typ}
        if minmax:
            acc["min"], acc["max"] = minmax
        accessors.append(acc)
        return len(accessors) - 1

    lo, hi = mesh.bbox()
    attrs = {"POSITION": add(pos.tobytes(), 34962, 5126, "VEC3", nv, (lo, hi))}
    if normals:
        attrs["NORMAL"] = add(nrm.tobytes(), 34962, 5126, "VEC3", nv)
    if mesh.uv is not None:
        attrs["TEXCOORD_0"] = add(mesh.uv.tobytes(), 34962, 5126, "VEC2", nv)
    if mesh.colors is not None:
        attrs["COLOR_0"] = add(mesh.colors.tobytes(), 34962, 5126, "VEC3", nv)
    ind = add(idx.tobytes(), 34963, 5125, "SCALAR", len(idx))
    prim: dict[str, Any] = {"attributes": attrs, "indices": ind, "material": 0, "mode": 4}
    j: dict[str, Any] = {"asset": {"version": "2.0", "generator": "usine-wf"}, "scene": 0, "scenes": [{"nodes": [0]}],
                         "nodes": [{"mesh": 0, "name": name}], "meshes": [{"primitives": [prim], "name": name}]}
    mat: dict[str, Any] = {"pbrMetallicRoughness": {"metallicFactor": 0.0, "roughnessFactor": 0.9}, "doubleSided": True}
    if mesh.texture_png and mesh.uv is not None:
        img = len(views)
        off = sum(len(c) for c in chunks)
        chunks.append(_pad4(mesh.texture_png))
        views.append({"buffer": 0, "byteOffset": off, "byteLength": len(mesh.texture_png)})
        j["images"] = [{"bufferView": img, "mimeType": "image/png"}]
        j["samplers"] = [{"magFilter": 9729, "minFilter": 9987, "wrapS": 33071, "wrapT": 33071}]
        j["textures"] = [{"source": 0, "sampler": 0}]
        mat["pbrMetallicRoughness"]["baseColorTexture"] = {"index": 0}
    j["materials"] = [mat]
    j["accessors"], j["bufferViews"] = accessors, views
    binary = b"".join(chunks)
    j["buffers"] = [{"byteLength": len(binary)}]
    jb = _pad4(json.dumps(j, separators=(",", ":")).encode(), b" ")
    total = 12 + 8 + len(jb) + 8 + len(binary)
    data = struct.pack("<4sII", b"glTF", 2, total) + struct.pack("<II", len(jb), 0x4E4F534A) + jb + struct.pack("<II", len(binary), 0x004E4942) + binary
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p
