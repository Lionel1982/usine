"""The factory designs chains: from what it HAS and what it must MAKE, over the typed operations it can run on this machine.

`chains(want, have, hw)` searches the operation registry for sequences that turn the given input types into the wanted type and
returns them as ordinary workflow documents (cheapest first, each by a different generating method). It is the C of the brief:
auto-generated workflows that combine internal and external operations, or none external at all. A chain is a candidate method; the
solver (solver.py) tries them in the order the factory's own experience gives (learning.py), and keeps what worked (store.py).

Operations that only inspect, report, import or repair are not generators: they are added around a chain by the solver, according to
what the diagnosis finds, not by the search.
"""

from __future__ import annotations

from typing import Any

from . import ops as O

NOT_GENERATORS = {"mesh.refine", "mesh.render_views", "mesh.import", "blender.script", "mesh.inspect", "image.inspect"}


def _generators(reg: dict[str, O.Op], hw: dict[str, Any] | None, include_unavailable: bool) -> list[O.Op]:
    out = []
    for o in reg.values():
        if o.name in NOT_GENERATORS or o.output == "report":
            continue
        if hw is not None and not include_unavailable and not O.available(o, hw)[0]:
            continue
        out.append(o)
    return out


def chains(want: str, have: dict[str, str], hw: dict[str, Any] | None = None, registry: dict[str, O.Op] | None = None,
           limit: int = 8, max_depth: int = 4, include_unavailable: bool = False, goal: str = "") -> list[dict[str, Any]]:
    """`have`: {workflow input name: type}. Returns workflow documents whose single output `result` has type `want`."""
    reg = registry if registry is not None else O.REGISTRY
    gens = _generators(reg, hw, include_unavailable)
    found: list[tuple[float, list[tuple[O.Op, dict[str, Any]]]]] = []

    def search(avail: list[tuple[str, Any]], plan: list[tuple[O.Op, dict[str, Any]]], cost: float) -> None:
        if len(plan) > max_depth or len(found) > 400:
            return
        if plan and O.accepts(plan[-1][0].output, want):
            found.append((cost, list(plan)))
            return
        used = {o.name for o, _ in plan}
        for o in gens:
            if o.name in used:
                continue
            wiring: dict[str, Any] = {}
            ok = True
            for iname, itype in o.inputs.items():
                src = _pick(iname, itype, avail)
                if src is None:
                    ok = False
                    break
                wiring[iname] = src
            for iname, itype in o.optional.items():
                named = next((r for t, r in avail if r.get("$in") == iname and O.accepts(t, itype)), None) if ok else None
                if named is not None:
                    wiring[iname] = named
            if not ok:
                continue
            # an operation that makes a type already in hand adds nothing (image.prepare on an image is the one exception: it refines it)
            if any(t == o.output for t, _ in avail) and o.output != "image":
                continue
            nid = f"n{len(plan) + 1}"
            search(avail + [(o.output, {"$ref": nid})], plan + [(o, {**wiring, "_id": nid})], cost + o.cost)

    search([(t, {"$in": n}) for n, t in have.items()], [], 0.0)
    docs: list[dict[str, Any]] = []
    seen: set[tuple[str, ...]] = set()
    for cost, plan in sorted(found, key=lambda x: (x[0], len(x[1]))):
        # a chain that does not use its predecessors is not a chain: every step must feed on something made before it or an input
        sig = tuple(o.name for o, _ in plan)
        if sig in seen or not _connected(plan):
            continue
        # one chain per distinct generating method: keep the cheapest of those sharing the same first producer of a mesh
        method = next((o.name for o, _ in plan if o.output.startswith("mesh")), sig)
        if any(method == d["method"] for d in docs):
            continue
        seen.add(sig)
        nodes = []
        for o, wiring in plan:
            args = dict(wiring)  # plans share their prefixes: never edit the shared dict
            nid = args.pop("_id")
            nodes.append({"id": nid, "op": o.name, "args": args})
        docs.append({"name": f"{goal or want}/{method.replace('.', '-')}", "goal": goal or want, "origin": "generated", "inputs": dict(have),
                     "nodes": nodes, "outputs": {"result": nodes[-1]["id"]}, "method": method, "cost": round(cost, 1), "tags": []})
        if len(docs) >= limit:
            break
    return docs


PRIORITY = ("image", "front", "sheet", "side", "back")


def _pick(iname: str, itype: str, avail: list[tuple[str, Any]]) -> Any:
    """What feeds the input `iname`: the workflow input of that very name, else the latest value a step made, else a workflow input
    by convention (the picture before its side and back views)."""
    for t, ref in avail:
        if ref.get("$in") == iname and O.accepts(t, itype):
            return ref
    if iname in ("side", "back", "left", "right"):
        return None  # a view that was not given is not the front picture again
    for t, ref in reversed(avail):
        if "$ref" in ref and O.accepts(t, itype):
            return ref
    given = [(t, ref) for t, ref in avail if "$in" in ref and O.accepts(t, itype)]
    given.sort(key=lambda x: PRIORITY.index(x[1]["$in"]) if x[1]["$in"] in PRIORITY else 99)
    return given[0][1] if given else None


def _connected(plan: list[tuple[O.Op, dict[str, Any]]]) -> bool:
    """Every step except the last is used by a later one."""
    used: set[str] = set()
    for _, wiring in plan:
        for v in wiring.values():
            if isinstance(v, dict) and "$ref" in v:
                used.add(v["$ref"])
    return all(w["_id"] in used for _, w in plan[:-1])
