"""Resin-figurine preparation: a raw generated mesh -> printable parts + an honest validation report.

Runs in the isolated mesh venv (<ENGINES_DIR>\\venv-mesh: trimesh, manifold3d, numpy, scipy; nothing shared with ComfyUI,
Ollama or the factory venv):  venv-mesh\\Scripts\\python.exe -I resin_prep.py IN.glb OUTDIR [--height-mm 200 ...]

Everything here is an adapter around existing libraries (trimesh for IO / repair / ray casting, manifold3d for the
watertight boolean union). The checks are measured on the real mesh; a 2D render never validates.

Steps: load (scene transforms applied, vertices welded) -> keep the main body, drop floating fragments (reported) ->
orient/scale to a printed height -> measure -> repair only what is reported (normals, holes) -> re-measure ->
build a discreet round base and fuse the figure to it with manifold3d -> export STL/3MF/GLB + report.json.
Measurements are reported before AND after repair so a repair that damages the sculpt is visible.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import numpy as np
import trimesh

MIN_WALL_MM = 0.8  # resin: thinner than this is fragile / may not print
RAY_BATCH = 25  # 24/12: all 4000 rays at once peaked at ~15 Go on a 700k-face mesh; 25 at a time stays bounded
MEMORY_LIMIT_GB = 6.0  # 24/12: hard per-process cap via impression3d/memlimit.py


def load_welded(path: Path) -> trimesh.Trimesh:
    scene = trimesh.load(str(path), force="scene")
    parts = [g.copy() for g in scene.dump()] if hasattr(scene, "dump") else [scene]
    mesh = trimesh.util.concatenate(parts) if len(parts) > 1 else parts[0]
    mesh.merge_vertices(digits_vertex=6)  # glTF splits vertices at seams: weld before counting anything
    mesh.update_faces(mesh.nondegenerate_faces())
    mesh.remove_unreferenced_vertices()
    return mesh


def face_labels(mesh: trimesh.Trimesh) -> np.ndarray:
    """Étiquettes de composantes connexes PAR FACE, sans découper le maillage.

    24/12 : `mesh.split()` fabriquait un sous-maillage (et ses caches de normales) pour CHAQUE composante ; sur un maillage
    réel de ~700 000 faces cela a fait tomber la RAM du poste à 0 Go (MemoryError). Ici on ne fait qu'une analyse de graphe
    sur les faces adjacentes ; le maillage n'est reconstruit qu'une fois, pour les faces retenues."""
    n = len(mesh.faces)
    if n == 0:
        return np.zeros(0, dtype=np.int64)
    edges = mesh.face_adjacency
    comps = trimesh.graph.connected_components(edges, nodes=np.arange(n))
    lab = np.empty(n, dtype=np.int64)
    for i, c in enumerate(comps):
        lab[c] = i
    return lab


def components(mesh: trimesh.Trimesh) -> list[trimesh.Trimesh]:
    """Sous-maillages triés par taille décroissante (garde l'API ; voir face_labels pour le coût mémoire)."""
    lab = face_labels(mesh)
    out = []
    for i in range(int(lab.max()) + 1 if len(lab) else 0):
        idx = np.nonzero(lab == i)[0]
        if len(idx):
            out.append(_submesh_faces(mesh, idx))
    return sorted(out, key=lambda m: -len(m.faces))


def _submesh_faces(mesh: trimesh.Trimesh, face_idx: np.ndarray) -> trimesh.Trimesh:
    """Maillage des seules faces face_idx, sommets remappés, sans copier ni recalculer les caches du maillage entier."""
    faces = mesh.faces[face_idx]
    used, inv = np.unique(faces, return_inverse=True)
    return trimesh.Trimesh(vertices=mesh.vertices[used], faces=inv.reshape(-1, 3), process=False)


def keep_body(mesh: trimesh.Trimesh, min_share: float = 0.02) -> tuple[trimesh.Trimesh, list[dict]]:
    """Keep the main body plus every component that is a real part (>= min_share of triangles AND inside/touching the main
    body's box); drop the rest and report each dropped fragment. Ne découpe plus chaque composante : étiquettes + une seule
    reconstruction des faces retenues (RAM)."""
    lab = face_labels(mesh)
    if len(lab) == 0:
        return mesh, []
    counts = np.bincount(lab)
    total = int(sum(counts.tolist()))
    main = int(counts.argmax())
    if counts[main] / total < 0.5:
        # maillage ÉCLATÉ (sortie Trellis2 : ~1400-2900 composantes, la plus grande ~1,5 %) : aucune composante n'est "le corps",
        # le seuil de part jetterait presque tout. On ne jette rien ; la reconstruction solide (voxel_rebuild) soudra l'ensemble.
        return mesh, []
    main_v = mesh.vertices[mesh.faces[lab == main]].reshape(-1, 3)
    bmin, bmax = main_v.min(axis=0), main_v.max(axis=0)  # la boîte du CORPS principal, pas celle du maillage entier
    keep = [main]
    info: list[dict] = []
    for i in range(len(counts)):
        if i == main or counts[i] == 0:
            continue
        faces = mesh.faces[lab == i]
        vv = mesh.vertices[faces].reshape(-1, 3)
        lo, hi = vv.min(axis=0), vv.max(axis=0)
        near = bool(np.all(lo <= bmax + 1e-6) and np.all(hi >= bmin - 1e-6))
        if counts[i] / total >= min_share and near:
            keep.append(i)
        else:
            info.append({"faces": int(counts[i]), "extent": [round(float(x), 4) for x in (hi - lo)]})
    if len(keep) == len(counts):
        return mesh, []
    idx = np.nonzero(np.isin(lab, keep))[0]
    return _submesh_faces(mesh, idx), info


def orient_scale(mesh: trimesh.Trimesh, height_mm: float, up: str) -> trimesh.Trimesh:
    m = mesh.copy()
    if up == "y":  # glTF is Y-up, printers are Z-up
        m.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0]))
    m.apply_scale(height_mm / m.extents[2])
    m.apply_translation([-(m.bounds[0][0] + m.bounds[1][0]) / 2, -(m.bounds[0][1] + m.bounds[1][1]) / 2, -m.bounds[0][2]])
    return m


def _ray_distances(mesh: trimesh.Trimesh, org: np.ndarray, nrm: np.ndarray) -> np.ndarray:
    """Distance to the first opposite surface for each ray, casting them RAY_BATCH at a time.

    Returns NaN for rays that hit nothing. The batch is the memory bound: trimesh's ray backends build all hit
    locations for a call at once (about 20 Go with 4000 rays on a 700 000-face mesh). 25 keeps the peak small.
    """
    d = np.full(len(org), np.nan)
    for i in range(0, len(org), RAY_BATCH):
        o, r = org[i:i + RAY_BATCH], nrm[i:i + RAY_BATCH]
        locs, ray_ix, _ = mesh.ray.intersects_location(o, r, multiple_hits=False)
        if len(ray_ix):
            d[i + ray_ix] = np.linalg.norm(locs - o[ray_ix], axis=1)
    return d


def thickness_stats(mesh: trimesh.Trimesh, n: int = 4000, seed: int = 7) -> dict:
    """Wall thickness by casting a ray inward from sampled surface points (a proxy: meaningful only on a closed mesh)."""
    if len(mesh.faces) == 0:
        return {}
    pts, fidx = trimesh.sample.sample_surface(mesh, n, seed=seed)
    nrm = -mesh.face_normals[fidx]
    org = pts + nrm * 1e-4
    try:
        d = _ray_distances(mesh, org, nrm)
    except Exception as e:  # no ray backend
        return {"error": str(e)}
    ok = d[~np.isnan(d)]
    if not len(ok):
        return {"samples": 0}
    return {"samples": int(len(ok)), "min_mm": round(float(ok.min()), 3), "p1_mm": round(float(np.percentile(ok, 1)), 3),
            "p5_mm": round(float(np.percentile(ok, 5)), 3), "median_mm": round(float(np.median(ok)), 3),
            "share_below_wall": round(float((ok < MIN_WALL_MM).mean()), 4)}

def measure(mesh: trimesh.Trimesh, label: str) -> dict:
    uniq, counts = np.unique(mesh.edges_sorted, axis=0, return_counts=True)
    bodies = np.bincount(face_labels(mesh)).tolist() if len(mesh.faces) else []
    bodies = sorted([b for b in bodies if b], reverse=True)
    wt = bool(mesh.is_watertight)
    out = {
        "label": label, "vertices": len(mesh.vertices), "faces": len(mesh.faces),
        "extents_mm": [round(float(x), 2) for x in mesh.extents],
        "watertight": wt, "winding_consistent": bool(mesh.is_winding_consistent),
        "boundary_edges": int((counts == 1).sum()), "nonmanifold_edges": int((counts > 2).sum()), "bodies": len(bodies),
        "body_faces": [int(b) for b in bodies[:8]],
        "volume_mm3": round(float(mesh.volume), 1) if wt else None,
        "volume_positive": bool(mesh.volume > 0) if wt else None,
    }
    out["thickness"] = thickness_stats(mesh) if wt else {"skipped": "mesh is not watertight"}
    return out


def _to_mf(m: trimesh.Trimesh):
    import manifold3d as mf

    return mf.Manifold(mf.Mesh(vert_properties=np.asarray(m.vertices, dtype=np.float32), tri_verts=np.asarray(m.faces, dtype=np.uint32)))


def repair(mesh: trimesh.Trimesh) -> tuple[trimesh.Trimesh, list[str]]:
    m, ops = mesh.copy(), []
    trimesh.repair.fix_normals(m, multibody=True)
    ops.append("fix_normals")
    if not m.is_watertight:
        before = len(m.faces)
        trimesh.repair.fill_holes(m)
        ops.append(f"fill_holes(+{len(m.faces) - before} faces)")
    if not m.is_watertight:  # ragged holes: let manifold3d rebuild a valid manifold when it accepts the surface
        try:
            import manifold3d as mf

            mm = _to_mf(m)
            if mm.status() == mf.Error.NoError and not mm.is_empty():
                o = mm.to_mesh()
                m, ops = trimesh.Trimesh(o.vert_properties[:, :3], o.tri_verts, process=False), ops + ["manifold3d_rebuild"]
            else:
                ops.append(f"manifold3d_refused:{mm.status().name}")
        except Exception as e:
            ops.append(f"manifold3d_failed:{type(e).__name__}")
    if not m.is_watertight:
        m, ops = voxel_rebuild(m), ops + ["voxel_rebuild(0.35mm; softens detail < 0.7mm: DESTRUCTIVE, check the look)"]
    return m, ops


def voxel_rebuild(mesh: trimesh.Trimesh, pitch_mm: float = 0.35) -> trimesh.Trimesh:
    """Solid reconstruction of a leaky, thin-shell generator mesh (Neural4D-style: extract a SOLID from the occupancy).

    24/12 : l'ancien "surface -> closing -> fill -> opening -> plus grosse composante" TRONQUAIT la figurine (195 -> 109 mm) :
    `binary_fill_holes` ne remplit pas un intérieur qui fuit par un ourlet ouvert (la robe est une coque à une paroi), et
    `binary_opening` fragmentait la coque en 450 morceaux, puis on ne gardait que le plus gros (le bas du corps).

    Robuste : on SCELLE l'ourlet ouvert par un bouchon plat sous l'empreinte du maillage (hors marges, avec une couche vide
    dessous pour que le marching-cubes referme le dessous), on dilate un peu pour fermer les petits trous de paroi, on remplit
    l'intérieur (`binary_fill_holes`), on garde le plus gros solide, puis on LISSE LE CHAMP (gaussienne 2,5 voxels) avant
    d'extraire l'isosurface 0,5. Sur l'occupation binaire, marching cubes produisait des terrasses de 0,35 mm très visibles
    (contour lines) ; le champ lissé les gomme (angle dièdre moyen 1,7°) sans perte notable d'épaisseur.
    Toujours étanche et de pleine hauteur ; adoucit les détails < ~2*pitch (signalé comme destructif)."""
    from scipy import ndimage
    from skimage import measure as skm

    vox = mesh.voxelized(pitch_mm)
    M = vox.matrix
    Nx, Ny, Nz = M.shape
    pad = 4
    Mp = np.pad(M, pad, constant_values=False)
    Mp[pad:pad + Nx, pad:pad + Ny, 1:pad] = True  # bouchon sous l'empreinte (une couche vide en z=0, pas de contact des marges)
    Mp = ndimage.binary_dilation(Mp, structure=ndimage.generate_binary_structure(3, 2), iterations=2)
    Mp[:, :, 0] = False
    filled = ndimage.binary_fill_holes(Mp)
    lab, n = ndimage.label(filled)
    if n > 1:
        filled = lab == (1 + int(np.argmax(ndimage.sum(filled, lab, range(1, n + 1)))))
    # lissage du CHAMP avant l'isosurface (sinon terrasses de voxels) ; le padding evite que la gaussienne touche le bord
    extra = 8
    field = ndimage.gaussian_filter(np.pad(filled, extra, constant_values=False).astype(np.float32), 2.5)
    verts, faces, _, _ = skm.marching_cubes(field, 0.5, spacing=(pitch_mm,) * 3)
    out = trimesh.Trimesh(verts, faces[:, ::-1], process=False)
    out.apply_translation(vox.transform[:3, 3] - pad * pitch_mm - extra * pitch_mm)
    return out


def _thin_samples(mesh: trimesh.Trimesh, n: int = 4000, seed: int = 7):
    """Surface points and their inward thickness (ray to the opposite face; NaN when nothing is hit)."""
    pts, fidx = trimesh.sample.sample_surface(mesh, n, seed=seed)
    nrm = -mesh.face_normals[fidx]
    org = pts + nrm * 1e-4
    try:
        d = _ray_distances(mesh, org, nrm)
    except Exception:
        return pts, np.full(len(pts), np.nan)
    return pts, d

def thicken_thin_walls(mesh: trimesh.Trimesh, min_wall_mm: float = MIN_WALL_MM, passes: int = 5,
                       influence_mm: float = 1.0, max_delta_mm: float = 0.45) -> tuple[trimesh.Trimesh, list[str]]:
    """Épaissit LOCALEMENT les parois fines : les sommets proches d'un point de surface dont l'épaisseur mesurée est sous
    min_wall_mm sont repoussés le long de leur normale de la moitié du manque (plafonné). La silhouette n'est touchée que sur
    ces zones (ajout <= 2*max_delta, quelques dixièmes de mm sur 200 mm). Mesure avant/après, jusqu'à passes ou plus rien sous
    le seuil. Rend (maillage, journal) ; le maillage d'origine n'est jamais modifié en place."""
    import scipy.spatial as _sp

    m = mesh.copy()
    log: list[str] = []
    for k in range(passes):
        th = thickness_stats(m, n=4000, seed=7)
        p5 = th.get("p5_mm")
        if p5 is None:
            break
        if p5 >= min_wall_mm and th.get("share_below_wall", 1.0) <= 0.02:
            break
        pts, d = _thin_samples(m)
        ok = ~np.isnan(d) & (d < min_wall_mm)
        if not ok.any():
            break
        thin_pts, thin_d = pts[ok], d[ok]
        tree = _sp.cKDTree(thin_pts)
        dist, idx = tree.query(m.vertices, k=1)
        sel = dist <= influence_mm
        if not sel.any():
            break
        delta = np.clip((min_wall_mm + 0.05 - thin_d[idx]) / 2.0, 0.0, max_delta_mm)
        delta[~sel] = 0.0
        nrm = np.asarray(m.vertex_normals)
        m = trimesh.Trimesh(vertices=m.vertices + nrm * delta[:, None], faces=m.faces.copy(), process=False)
        trimesh.repair.fix_normals(m, multibody=True)
        log.append(f"passe {k + 1}: p5={p5} mm -> {int(sel.sum())} sommets repoussés (max {float(delta.max()):.3f} mm), "
                   f"nouvelle mesure: p5={thickness_stats(m).get('p5_mm')} mm")
    return m, log


def make_base(diameter_mm: float, height_mm: float) -> trimesh.Trimesh:
    base = trimesh.creation.cylinder(radius=diameter_mm / 2, height=height_mm, sections=96)
    base.apply_translation([0, 0, -height_mm / 2])  # top face at z = 0, the figure stands on it
    return base


def fuse(figure: trimesh.Trimesh, base: trimesh.Trimesh, sink_mm: float = 1.0) -> trimesh.Trimesh | None:
    """Watertight union (the figure sinks sink_mm into the base so they overlap, never merely touch)."""
    import manifold3d as mf

    f = figure.copy()
    f.apply_translation([0, 0, -sink_mm])
    a, b = _to_mf(f), _to_mf(base)
    if a.status() != mf.Error.NoError or b.status() != mf.Error.NoError:
        return None
    o = (a + b).to_mesh()
    return trimesh.Trimesh(o.vert_properties[:, :3], o.tri_verts, process=False)


def run(src: Path, out: Path, height_mm: float, base_mm: float, base_d_mm: float, up: str) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    raw = load_welded(src)
    rep: dict = {"source": str(src), "target_total_height_mm": height_mm}
    body, dropped = keep_body(raw)
    rep["dropped_fragments"] = {"count": len(dropped), "faces_total": sum(d["faces"] for d in dropped), "largest": dropped[:8]}
    fig = orient_scale(body, height_mm - base_mm, up)
    rep["raw_measure"] = measure(fig, "after fragment removal, before repair")
    fixed, ops = repair(fig)
    rep["repair_ops"] = ops
    rep["fixed_measure"] = measure(fixed, "after repair")
    thick, thick_ops = thicken_thin_walls(fixed)
    if thick_ops:
        fixed = thick
        rep["thicken_ops"] = thick_ops
        rep["thickened_measure"] = measure(fixed, "after local thickening of thin walls")
    if len(fixed.faces) < 0.5 * len(fig.faces):
        rep["warning"] = "repair removed more than half of the triangles: the sculpt may be damaged"
    base_d = max(base_d_mm, max(fixed.extents[0], fixed.extents[1]) * 1.15)
    base = make_base(base_d, base_mm)
    fused = fuse(fixed, base) if fixed.is_watertight else None
    rep["base"] = {"diameter_mm": round(base_d, 1), "height_mm": base_mm, "fused_watertight": bool(fused is not None and fused.is_watertight)}
    rep["assembly_measure"] = measure(fused, "figure fused with base") if fused is not None else None
    rep["footprint_vertices_within_0.6mm_of_ground"] = int((fixed.vertices[:, 2] < 0.6).sum())
    fixed.export(out / "personnage.stl")
    base.export(out / "socle.stl")
    # glTF est Y-up : nos maillages sont en Z-up (imprimante) -> on tourne une copie pour les .glb
    def yup(m):
        c = m.copy()
        c.apply_transform(trimesh.transformations.rotation_matrix(-np.pi / 2, [1, 0, 0]))
        return c
    yup(fixed).export(out / "personnage.glb")
    if fused is not None:
        fused.export(out / "figurine_assemblee.stl")
        yup(fused).export(out / "figurine_assemblee.glb")
        trimesh.Scene({"personnage": fixed, "socle": base}).export(out / "assemblage.3mf")
    rep["files"] = sorted(p.name for p in out.iterdir())
    th = (rep["assembly_measure"] or rep.get("thickened_measure") or rep["fixed_measure"]).get("thickness", {})
    hh = round(float(fixed.extents[2]), 2)
    target_h = height_mm - base_mm  # orient_scale met la FIGURE à height_mm - base_mm (le socle complète)
    height_ok = abs(hh - target_h) <= max(2.5, 0.02 * target_h)  # 24/12: la réparation voxel TRONQUAIT (195->109); 2,5 mm = flou de reconstruction (dilatation)
    rep["verdict"] = {
        "printable_by_mesh_checks": bool(fixed.is_watertight and fused is not None and fused.is_watertight and height_ok),
        "height_mm": hh, "height_target_mm": target_h, "height_preserved": height_ok,
        "thin_wall_share": th.get("share_below_wall"),
        "to_verify_in_slicer": ["supports and orientation", "thin parts (hair tips, weapon, fingers)", "fit of separated parts"],
        "not_validated": ["physical print", "slicer result"],
    }
    (out / "report.json").write_text(json.dumps(rep, indent=1, ensure_ascii=False), encoding="utf-8")
    return rep


def apply_memory_limit(gb: float = MEMORY_LIMIT_GB) -> bool:
    """Apply the process memory cap from impression3d/memlimit.py; fail closed if it cannot be installed."""
    root = os.environ.get("IMPRESSION3D_HOME", r"<WORKDIR>")
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        from impression3d import memlimit
        ok = bool(memlimit.apply(gb))
    except Exception as exc:  # do not run a mesh job unbounded because the limiter is missing or broken
        print(f"resin_prep: cannot load the memory limiter from {root}: {exc}", file=sys.stderr)
        return False
    if not ok:
        print(f"resin_prep: cannot apply the {gb:g} GB process memory cap; refusing to run without it", file=sys.stderr)
    return ok


if __name__ == "__main__":
    if not apply_memory_limit():
        raise SystemExit(2)
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("out")
    ap.add_argument("--height-mm", type=float, default=200.0)
    ap.add_argument("--base-mm", type=float, default=5.0)
    ap.add_argument("--base-diameter-mm", type=float, default=70.0)
    ap.add_argument("--up", default="y", choices=["y", "z"])
    a = ap.parse_args()
    json.dump(run(Path(a.src), Path(a.out), a.height_mm, a.base_mm, a.base_diameter_mm, a.up)["verdict"], sys.stdout)
