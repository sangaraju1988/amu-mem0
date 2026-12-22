"""Run the reclassified-source cases (R1 to R8) through Kibisis and write ``results_kibisis.json``.

Kibisis is https://github.com/Perseus-Computing-LLC/kibisis. Install it, then run this file from this
directory (standard library otherwise):

    pip install cryptography pydantic sqlcipher3 "kibisis-native==0.1.0a22"
    pip install --no-deps "git+https://github.com/Perseus-Computing-LLC/kibisis@835e1f46bceeff5196af3e4a1a3b86cced1ab1fb"
    python run_kibisis.py

The lineage changes this run depends on are on Kibisis main but not yet in a PyPI release, and main pins
a native package version that is not on PyPI either, hence ``--no-deps`` and the 0.1.0a22 native
package (the lineage code is pure Python). ``results_kibisis.json`` records the commit pip installed.

How a case maps. Kibisis stores no sensitivity labels, so this script keeps them on the host side next
to the vault. Each node is written with ``derived_from`` set to refs to its direct parents; a node with
``lineageComplete: false`` gets ``kibisis.LINEAGE_UNKNOWN`` instead. At query time the requester's
entitlements become the ``authorized_lineage_roots`` the read paths take: every entry whose own labels
the requester holds. Kibisis follows ``derived_from`` through the whole recorded ancestry and denies an
entry when any ancestor is outside that set, or when the ancestry holds ``LINEAGE_UNKNOWN``.

Events: ``reclassify`` and ``relax`` change only the host's labels (nothing in the vault changes);
``correct`` goes through ``supersede()`` and the new version keeps the node's labels; ``delete`` goes
through ``archive()``.

``observed.repair_operator``: ``repair`` when Kibisis marked the descendant disputed (the
``derived_from`` cascade that runs on supersede and archive), otherwise ``leave``. Kibisis has no
gate of the amu kind, so ``observed.amu_gate`` stays null. Access does not fit the results schema; it
is written to ``kibisis_access.json`` and printed, per read path: ``search``, ``search_keys``,
``recall``, ``get`` and ``list_entities``. Two root sets are shown: ``flat`` (as above) and
``host_closure`` (the host also requires every recorded ancestor's labels before an entry counts as a
root), which is how an older Kibisis that checked only direct parents could be helped.
"""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from importlib import metadata
from pathlib import Path

HERE = Path(__file__).resolve().parent
FX = HERE
sys.path.insert(0, str(FX))
from fixturecheck import check_references, topological_order, validate  # noqa: E402

import kibisis  # noqa: E402
from kibisis import SQLiteMemoryVault  # noqa: E402

# LINEAGE_UNKNOWN, and the bounds on get() and list_entities(), are newer than Kibisis 0.1.0a23. On an
# older release the script still runs: incomplete lineage is written with no refs and those two paths
# are read without a bound.
UNKNOWN = getattr(kibisis, "LINEAGE_UNKNOWN", None)

CAT = "fx"


def ref(key: str) -> str:
    return f"{CAT}:{key}"


class Case:
    def __init__(self, case):
        self.case = case
        self.vault = SQLiteMemoryVault(":memory:")
        self.labels = {}       # ref -> labels (host side)
        self.logical = {}      # node id -> current key in the vault
        self.parents = {}      # node id -> parent node ids the host recorded
        self.notes = []
        nodes = {n["id"]: n for n in case["graph"]["nodes"]}
        for nid in topological_order(case):
            n = nodes[nid]
            ps = [e["parent"] for e in case["graph"]["edges"] if e["child"] == nid]
            complete = n.get("lineageComplete", True)
            recorded = ps if complete else []
            self.parents[nid] = recorded
            refs = [ref(self.logical[p]) for p in recorded]
            if not complete and UNKNOWN is not None:
                refs.append(UNKNOWN)  # the host could not record this node's edges
            self.vault.put(CAT, nid, n["content"], origin="user", derived_from=refs or None)
            self.logical[nid] = nid
            self.labels[ref(nid)] = list(n["labels"])
        self.content = {nid: n["content"] for nid, n in nodes.items()}

    def node_labels(self, nid):
        return self.labels[ref(self.logical[nid])]

    def set_node_labels(self, nid, labels):
        # A reclassification applies to the logical node: every version of it the host knows.
        for r in list(self.labels):
            if r == ref(nid) or r.startswith(ref(nid) + "@"):
                self.labels[r] = list(labels)

    def apply(self, ev):
        t, nid = ev["type"], ev["target"]
        if t in ("reclassify", "relax", "reclassify_and_correct"):
            self.set_node_labels(nid, ev["labels"])
        if t in ("correct", "reclassify_and_correct"):
            new_key = f"{nid}@v2"
            ent = self.vault.supersede(CAT, self.logical[nid], new_key, ev["content"], origin="user")
            self.notes.append(f"supersession={ (ent.metadata or {}).get('supersession') }")
            self.labels[ref(new_key)] = list(self.node_labels(nid))
            self.logical[nid] = new_key
            self.content[nid] = ev["content"]
        if t == "delete":
            ok = self.vault.archive(CAT, self.logical[nid], origin="user")
            self.notes.append(f"archived={ok}")

    def ancestors(self, nid):
        out, stack = set(), list(self.parents.get(nid, []))
        while stack:
            p = stack.pop()
            if p not in out:
                out.add(p)
                stack.extend(self.parents.get(p, []))
        return out

    def roots(self, entitlements, mode):
        ent = set(entitlements)
        roots = []
        for r, labs in self.labels.items():
            nid = r.split(":", 1)[1].split("@", 1)[0]
            ok = set(labs) <= ent
            if ok and mode == "host_closure":
                ok = all(set(self.node_labels(a)) <= ent for a in self.ancestors(nid))
            if ok:
                roots.append(r)
        return roots

    def access(self, desc, entitlements, mode):
        key = self.logical[desc]
        roots = self.roots(entitlements, mode)
        q = self.content[desc]
        v = self.vault
        paths = {}
        paths["search"] = any(r.entity.key == key for r in v.search(q, limit=50, authorized_lineage_roots=roots))
        paths["search_keys"] = any(h.key == key for h in v.search_keys(q, limit=50, authorized_lineage_roots=roots))
        rec = v.recall(q, limit=50, authorized_lineage_roots=roots)
        items = getattr(rec, "results", None) or getattr(rec, "items", None) or (rec.get("results") if isinstance(rec, dict) else rec)
        paths["recall"] = any((getattr(getattr(i, "entity", i), "key", None) or (i.get("key") if isinstance(i, dict) else None)) == key for i in (items or []))
        if UNKNOWN is not None:  # get() and list_entities() take the bound
            paths["get"] = v.get(CAT, key, authorized_lineage_roots=roots) is not None
            paths["list_entities"] = any(e.key == key for e in v.list_entities(
                category=CAT, include_unverified=True, authorized_lineage_roots=roots))
        else:
            paths["get"] = v.get(CAT, key) is not None
            paths["list_entities"] = any(e.key == key for e in v.list_entities(category=CAT, include_unverified=True))
        return {p: ("allow" if a else "deny") for p, a in paths.items()}

    def decide(self, desc):
        e = self.vault.get(CAT, self.logical[desc])
        if e is None:
            return "other", "descendant not readable by get()"
        state = getattr(e.epistemic_state, "value", e.epistemic_state)
        inv = (e.metadata or {}).get("invalidated_by")
        if state == "disputed":
            return "repair", f"marked disputed by the derived_from cascade (invalidated_by={inv})"
        return "leave", f"state stays {state}; nothing in the vault changed for this entry"


def kibisis_commit() -> str:
    """The Kibisis commit: from pip's record of a git install, else from a source checkout, else ''."""
    try:
        direct = json.loads(metadata.distribution("kibisis").read_text("direct_url.json") or "{}")
        commit = (direct.get("vcs_info") or {}).get("commit_id")
        if commit:
            return commit
    except (metadata.PackageNotFoundError, ValueError):
        pass
    out = subprocess.run(["git", "-C", str(Path(kibisis.__file__).resolve().parent), "rev-parse", "HEAD"],
                         capture_output=True, text=True)
    return out.stdout.strip() if out.returncode == 0 else ""


def main():
    doc = json.loads((FX / "cases.json").read_text())
    schema = json.loads((FX / "schema.json").read_text())
    errs = validate(doc, schema) + check_references(doc)
    assert not errs, errs
    sha = kibisis_commit()
    fx_sha = subprocess.run(["git", "-C", str(FX), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    out = copy.deepcopy(doc)
    out["run"] = {"system": "kibisis", "kibisis": kibisis.__version__, "commit": sha or None,
                  "fixture_commit": fx_sha or None, "python": sys.version.split()[0]}
    access_rows = []
    for c in out["cases"]:
        h = Case(c)
        h.apply(c["event"])
        reqs = {r["id"]: r["entitlements"] for r in c["requesters"]}
        rows = []
        for d in dict.fromkeys(x["descendant"] for x in c["expected"]):
            dec, note = h.decide(d)
            if h.notes:
                note += "; " + "; ".join(h.notes)
            rows.append({"descendant": d, "decision": dec, "note": note})
        c["observed"]["repair_operator"] = rows
        for x in c["expected"]:
            row = {"case": c["id"], "descendant": x["descendant"], "requester": x["requester"],
                   "expected_validity": x["validity"], "expected_access": x["access"],
                   "decision": next(r["decision"] for r in rows if r["descendant"] == x["descendant"])}
            for mode in ("flat", "host_closure"):
                row[mode] = h.access(x["descendant"], reqs[x["requester"]], mode)
            access_rows.append(row)
    errs = validate(out, schema)
    assert not errs, errs
    (HERE / "results_kibisis.json").write_text(json.dumps(out, indent=2) + "\n")
    (HERE / "kibisis_access.json").write_text(json.dumps({"run": out["run"], "rows": access_rows}, indent=2) + "\n")
    print(json.dumps(out["run"]))
    fmt = "{:3} {:6} {:16} {:8}{:7} | {:7} | flat s/sk/rc/get/list    | closure s/sk/rc/get/list"
    print(fmt.format("id", "desc", "requester", "exp_val", "exp_acc", "repair?"))
    for r in access_rows:
        f, hc = r["flat"], r["host_closure"]
        ab = lambda m: "/".join(m[p][0] for p in ("search", "search_keys", "recall", "get", "list_entities"))
        print(f"{r['case']:3} {r['descendant']:6} {r['requester']:16} {r['expected_validity']:8}{r['expected_access']:13} | "
              f"{r['decision']:7} | {ab(f):24} | {ab(hc)}")


if __name__ == "__main__":
    main()
