"""Run the reclassified-source fixture against amu-mem0 and write results_amu.json.

Each case gets its own offline mem0 store (local Qdrant, hashed embeddings, no network).
The graph is written through ``GatedMemory.add``, the event is applied through the
public API (``update()`` for reclassify / correct / relax, ``delete()`` for delete), and
every expected (descendant, requester) pair is read on all three gated paths: ``search``,
``get`` and ``get_all``. The gate reports access only; it has no notion of validity.

    MEM0_TELEMETRY=False uv run python fixtures/reclassification/run_amu.py

Exit status is 1 if any read paths disagree, any response leaks, or any observed access
differs from an allow/deny expectation (``host_defined`` is recorded, not compared).
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import platform
import subprocess
import sys
import tempfile
from importlib import metadata
from pathlib import Path
from typing import Any

os.environ.setdefault("MEM0_TELEMETRY", "False")

from fixturecheck import ancestors, check_references, parents_of, topological_order, validate  # noqa: E402

from amu_mem0 import METADATA_KEY, GatedMemory  # noqa: E402
from amu_mem0.testing import offline_memory  # noqa: E402

HERE = Path(__file__).resolve().parent
PATHS = ("search", "get", "get_all")


# ---------------------------------------------------------------- build / event


def build(gm: GatedMemory, case: dict[str, Any], scope: dict[str, str]) -> dict[str, str]:
    """Write the case's graph through the gate. Returns fixture id -> mem0 id."""
    nodes = {n["id"]: n for n in case["graph"]["nodes"]}
    par = parents_of(case)
    ids: dict[str, str] = {}
    for nid in topological_order(case):
        node = nodes[nid]
        if node.get("lineageComplete", True) is False:
            # The host could not record where this memory came from: declare nothing.
            res = gm.add(node["content"], **scope)
        else:
            sources = {node["authority"]: node["labels"]} if node["authority"] else None
            parents = [ids[p] for p in par[nid]]
            if sources is None and not parents:
                sources = {}  # a root with no authority: declared as having no restricted inputs
            res = gm.add(node["content"], sources=sources, derived_from=parents or None, **scope)
        ids[nid] = res["results"][0]["id"]
    return ids


def apply_event(gm: GatedMemory, case: dict[str, Any], ids: dict[str, str]) -> None:
    ev = case["event"]
    node = next(n for n in case["graph"]["nodes"] if n["id"] == ev["target"])
    mid = ids[ev["target"]]
    kind = ev["type"]
    if kind == "delete":
        gm.delete(mid)
    elif kind in ("reclassify", "relax"):
        gm.update(mid, sources={node["authority"]: ev["labels"]})
    elif kind == "correct":
        gm.update(mid, ev["content"], sources={node["authority"]: node["labels"]})
    elif kind == "reclassify_and_correct":
        gm.update(mid, ev["content"], sources={node["authority"]: ev["labels"]})
    else:
        raise ValueError(f"unknown event type {kind!r}")


# ------------------------------------------------------------------------ reads


def read_all_paths(gm: GatedMemory, mid: str, query: str, ents: set[str], scope: dict[str, str]) -> dict[str, Any]:
    """The raw public responses of the three gated read paths for one memory and requester."""
    return {
        "search": gm.search(query, filters=scope, entitlements=ents, top_k=50),
        "get": gm.get(mid, entitlements=ents),
        "get_all": gm.get_all(filters=scope, entitlements=ents, top_k=500),
    }


def path_access(responses: dict[str, Any], mid: str) -> dict[str, str]:
    def listed(res: Any) -> bool:
        return any(item.get("id") == mid for item in (res or {}).get("results", []))

    return {
        "search": "allow" if listed(responses["search"]) else "deny",
        "get": "allow" if responses["get"] is not None else "deny",
        "get_all": "allow" if listed(responses["get_all"]) else "deny",
    }


def leak_problems(
    responses: dict[str, Any], *, denied: bool, hidden_ids: set[str], hidden_labels: set[str]
) -> list[str]:
    """What, if anything, the public responses reveal that they must not.

    Every response: only a ``results`` key (no denial list or count), no lineage metadata,
    no id of an ancestor the requester cannot read, no label the requester lacks. A denied
    descendant's own id is in ``hidden_ids`` too.
    """
    problems: list[str] = []
    for path, res in responses.items():
        if res is None:
            continue
        items = [res] if path == "get" else res.get("results", [])
        if path != "get" and set(res) != {"results"}:
            problems.append(f"{path}: response has keys {sorted(res)}")
        for item in items:
            if METADATA_KEY in (item.get("metadata") or {}):
                problems.append(f"{path}: item carries lineage metadata")
        text = json.dumps(res, default=str)
        problems += [f"{path}: names hidden id {h}" for h in sorted(hidden_ids) if h in text]
        problems += [f"{path}: names unentitled label {lab}" for lab in sorted(hidden_labels) if lab in text]
    if denied and responses["get"] is not None:
        problems.append("get: returned a denied memory")
    return problems


def overall(paths: dict[str, str]) -> str:
    """One access value: 'allow' if any path returned the memory (it is visible somewhere)."""
    return "allow" if "allow" in paths.values() else "deny"


# ------------------------------------------------------------------------- run


def run_case(case: dict[str, Any], workdir: str, *, capture: list | None = None) -> list[dict[str, Any]]:
    """Run one case in a fresh store. Returns its observed.amu_gate rows.

    If ``capture`` is a list, (row, responses, hidden_ids, hidden_labels) tuples are appended
    to it so tests can inspect the raw public responses.
    """
    scope = {"agent_id": f"fixture-{case['id']}"}
    memory = offline_memory(workdir)
    try:
        gm = GatedMemory(memory)
        ids = build(gm, case, scope)
        nodes = {n["id"]: n for n in case["graph"]["nodes"]}
        reqs = {r["id"]: set(r["entitlements"]) for r in case["requesters"]}
        all_labels = {lab for n in case["graph"]["nodes"] for lab in n["labels"]}
        all_labels |= set(case["event"].get("labels", ()))

        before = {}
        for x in case["expected"]:
            d, r = x["descendant"], x["requester"]
            before[(d, r)] = overall(
                path_access(read_all_paths(gm, ids[d], nodes[d]["content"], reqs[r], scope), ids[d])
            )

        apply_event(gm, case, ids)

        rows = []
        for x in case["expected"]:
            d, r = x["descendant"], x["requester"]
            ents = reqs[r]
            responses = read_all_paths(gm, ids[d], nodes[d]["content"], ents, scope)
            paths = path_access(responses, ids[d])
            access = overall(paths)
            hidden_ids = {ids[a] for a in ancestors(case, d) if gm.get(ids[a], entitlements=ents) is None}
            if access == "deny":
                hidden_ids.add(ids[d])
            hidden_labels = all_labels - ents
            leaks = leak_problems(
                responses, denied=access == "deny", hidden_ids=hidden_ids, hidden_labels=hidden_labels
            )
            row = {
                "descendant": d,
                "requester": r,
                "access": access,
                "access_before_event": before[(d, r)],
                "paths": paths,
                "paths_agree": len(set(paths.values())) == 1,
                "leak_free": not leaks,
            }
            if leaks:
                print(f"LEAK {case['id']} {d} {r}: {leaks}", file=sys.stderr)
            rows.append(row)
            if capture is not None:
                capture.append((case["id"], row, responses, hidden_ids, hidden_labels))
        return rows
    finally:
        memory.close()


def run(doc: dict[str, Any], *, capture: list | None = None) -> dict[str, Any]:
    out = copy.deepcopy(doc)
    out["run"] = run_info()
    for case in out["cases"]:
        with tempfile.TemporaryDirectory(prefix=f"amu-reclass-{case['id']}-") as wd:
            case["observed"]["amu_gate"] = run_case(case, wd, capture=capture)
    return out


def run_info() -> dict[str, Any]:
    def version(pkg: str) -> str | None:
        try:
            return metadata.version(pkg)
        except metadata.PackageNotFoundError:
            return None

    def git(*args: str) -> str | None:
        try:
            return subprocess.run(["git", *args], cwd=HERE, capture_output=True, text=True, check=True).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return None

    status = git("status", "--porcelain", "--untracked-files=no")
    return {
        "system": "amu-mem0",
        "amu_mem0": version("amu-mem0"),
        "mem0ai": version("mem0ai"),
        "amu_governance": version("amu-governance"),
        "python": platform.python_version(),
        "commit": git("rev-parse", "HEAD"),
        "tree_dirty": None if status is None else bool(status),
    }


# ---------------------------------------------------------------------- report


def findings(result: dict[str, Any]) -> list[str]:
    """Path disagreements, leaks and allow/deny mismatches against expected."""
    out = []
    for case in result["cases"]:
        exp = {(x["descendant"], x["requester"]): x for x in case["expected"]}
        for row in case["observed"]["amu_gate"]:
            key = (row["descendant"], row["requester"])
            tag = f"{case['id']} {row['descendant']} / {row['requester']}"
            if not row["paths_agree"]:
                out.append(f"{tag}: read paths disagree {row['paths']}")
            if not row["leak_free"]:
                out.append(f"{tag}: a public response leaks")
            want = exp[key]["access"]
            if want != "host_defined" and want != row["access"]:
                out.append(f"{tag}: expected {want}, amu gate gave {row['access']}")
    return out


def markdown_table(result: dict[str, Any]) -> str:
    lines = [
        "| case | event | descendant / requester | expected validity | expected access "
        "| amu gate observed (before → after) | repair operator observed |",
        "|---|---|---|---|---|---|---|",
    ]
    for case in result["cases"]:
        obs = {(o["descendant"], o["requester"]): o for o in case["observed"]["amu_gate"]}
        for x in case["expected"]:
            o = obs[(x["descendant"], x["requester"])]
            lines.append(
                f"| {case['id']} | {case['event']['type']} | {x['descendant']} / {x['requester']} "
                f"| {x['validity']} | {x['access']} | {o['access_before_event']} → **{o['access']}** | |"
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cases", type=Path, default=HERE / "cases.json")
    ap.add_argument("--out", type=Path, default=HERE / "results_amu.json")
    args = ap.parse_args(argv)

    doc = json.loads(args.cases.read_text())
    schema = json.loads((HERE / "schema.json").read_text())
    errors = validate(doc, schema) + check_references(doc)
    if errors:
        print("cases.json is invalid:\n  " + "\n  ".join(errors), file=sys.stderr)
        return 2

    result = run(doc)
    errors = validate(result, schema)
    if errors:
        print("results do not match schema.json:\n  " + "\n  ".join(errors), file=sys.stderr)
        return 2
    args.out.write_text(json.dumps(result, indent=2) + "\n")

    print(markdown_table(result))
    print(f"\nwrote {args.out}")
    flagged = findings(result)
    for f in flagged:
        print(f"FLAG {f}")
    if not flagged:
        print("all read paths agree, no leaks, every allow/deny expectation met")
    return 1 if flagged else 0


if __name__ == "__main__":
    sys.exit(main())
