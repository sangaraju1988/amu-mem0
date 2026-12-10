"""Reclassified-source fixture (fixtures/reclassification): validity vs. authorization.

The fixture is plain JSON shared with other systems. These tests check it is well-formed,
run it against amu-mem0 through the public API, and hold the gate to the fixture's
allow/deny expectations and to the rule that a denial reveals nothing about ancestors.
"""

import ast
import json
import sys
from pathlib import Path

import pytest

from amu_mem0 import METADATA_KEY

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "reclassification"
sys.path.insert(0, str(FIXTURE))

import fixturecheck  # noqa: E402
import run_amu  # noqa: E402

CASES = json.loads((FIXTURE / "cases.json").read_text())
SCHEMA = json.loads((FIXTURE / "schema.json").read_text())
EXPECTED = [(c["id"], x) for c in CASES["cases"] for x in c["expected"]]
DECIDED = [(cid, x) for cid, x in EXPECTED if x["access"] != "host_defined"]


@pytest.fixture(scope="module")
def run():
    """Run every case once; keep the raw public responses for leak checks."""
    captured: list = []
    result = run_amu.run(CASES, capture=captured)
    return result, captured


def observed(result, case_id, descendant, requester):
    case = next(c for c in result["cases"] if c["id"] == case_id)
    return next(
        o for o in case["observed"]["amu_gate"] if o["descendant"] == descendant and o["requester"] == requester
    )


# ------------------------------------------------------------------ fixture shape


def test_cases_json_is_valid():
    assert fixturecheck.validate(CASES, SCHEMA) == []
    assert fixturecheck.check_references(CASES) == []
    for case in CASES["cases"]:
        assert case["observed"] == {"amu_gate": None, "repair_operator": None}


def test_cases_json_is_valid_under_jsonschema_if_installed():
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.Draft202012Validator(SCHEMA).validate(CASES)


def test_fixture_covers_required_cases():
    by_id = {c["id"]: c for c in CASES["cases"]}
    assert {f"R{i}" for i in range(1, 9)} <= set(by_id)
    assert {by_id[f"R{i}"]["event"]["type"] for i in range(1, 8)} == {
        "reclassify",
        "correct",
        "reclassify_and_correct",
        "delete",
        "relax",
    }
    # Deleting an ancestor and changing its authority are separate cases.
    assert by_id["R1"]["event"]["type"] == "reclassify" and by_id["R6"]["event"]["type"] == "delete"
    assert any(n.get("lineageComplete") is False for n in by_id["R8"]["graph"]["nodes"])


@pytest.mark.parametrize(
    "mutate, needle",
    [
        (lambda d: d["cases"][0]["expected"][0].update(access="maybe"), "not one of"),
        (lambda d: d["cases"][0]["expected"][0].update(validity="fine"), "not one of"),
        (lambda d: d["cases"][4]["event"].pop("content"), "missing required 'content'"),
        (lambda d: d["cases"][0]["event"].update(content="x"), "'not' schema"),
        (lambda d: d["cases"][0]["graph"]["edges"][0].update(operation="merge"), "not one of"),
        (lambda d: d["cases"][0]["graph"]["nodes"][0].update(extra=1), "not allowed"),
        (lambda d: d["cases"][0]["observed"].update(repair_operator=[{"descendant": "R1.C"}]), "anyOf"),
    ],
)
def test_schema_rejects_malformed_cases(mutate, needle):
    bad = json.loads(json.dumps(CASES))
    mutate(bad)
    errors = fixturecheck.validate(bad, SCHEMA)
    assert any(needle in e for e in errors), errors


def test_reference_check_rejects_broken_graphs():
    bad = json.loads(json.dumps(CASES))
    bad["cases"][0]["graph"]["edges"].append({"parent": "R1.C", "child": "R1.P", "operation": "copy"})
    assert any("cycle" in e for e in fixturecheck.check_references(bad))
    bad = json.loads(json.dumps(CASES))
    bad["cases"][0]["expected"][0]["descendant"] = "R1.P"
    assert any("not a descendant" in e for e in fixturecheck.check_references(bad))
    bad = json.loads(json.dumps(CASES))
    bad["cases"][0]["event"]["labels"] = ["hr.internal"]
    assert any("must add labels" in e for e in fixturecheck.check_references(bad))


def test_validator_refuses_unknown_keywords():
    with pytest.raises(fixturecheck.UnsupportedKeyword):
        fixturecheck.validate({}, {"type": "object", "maxProperties": 3})


def test_portable_files_need_only_the_standard_library():
    allowed = set(sys.stdlib_module_names) | {"fixturecheck", "__future__"}
    for name in ("fixturecheck.py", "run_external_template.py"):
        tree = ast.parse((FIXTURE / name).read_text())
        mods = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        mods |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        assert mods <= allowed, (name, mods - allowed)


# --------------------------------------------------------------------- amu gate


def test_results_match_schema(run):
    result, _ = run
    assert fixturecheck.validate(result, SCHEMA) == []
    assert result["run"]["system"] == "amu-mem0"
    for case in result["cases"]:
        assert case["observed"]["repair_operator"] is None  # never filled in by us


@pytest.mark.parametrize(
    "case_id, exp", DECIDED, ids=[f"{cid}-{x['descendant']}-{x['requester']}" for cid, x in DECIDED]
)
def test_amu_gate_matches_expected_access(run, case_id, exp):
    result, _ = run
    got = observed(result, case_id, exp["descendant"], exp["requester"])
    assert got["access"] == exp["access"]


def test_all_three_read_paths_agree(run):
    result, _ = run
    for case in result["cases"]:
        for o in case["observed"]["amu_gate"]:
            assert o["paths_agree"], (case["id"], o)
            assert set(o["paths"].values()) == {o["access"]}


def test_denied_responses_reveal_no_ancestor_ids_labels_or_counts(run):
    _, captured = run
    denied = [c for c in captured if c[1]["access"] == "deny"]
    assert denied
    for case_id, row, responses, hidden_ids, hidden_labels in denied:
        tag = (case_id, row["descendant"], row["requester"])
        assert row["leak_free"], tag
        assert responses["get"] is None, tag
        for path in ("search", "get_all"):
            res = responses[path]
            assert set(res) == {"results"}, tag  # no denial list, no count
            text = json.dumps(res, default=str)
            for h in hidden_ids:
                assert h not in text, tag
            for label in hidden_labels:
                assert label not in text, tag
            for item in res["results"]:
                assert METADATA_KEY not in (item.get("metadata") or {}), tag
    # The check is not vacuous: R1's unauthorized requester must not learn of the parent or its new label.
    r1 = next(c for c in denied if c[0] == "R1")
    assert len(r1[3]) == 2 and "hr.restricted" in r1[4]


def test_r1_validity_and_access_diverge(run):
    """The core claim: reclassifying a parent leaves the child valid but changes who may read it."""
    result, _ = run
    exp = {x["requester"]: x for x in next(c for c in CASES["cases"] if c["id"] == "R1")["expected"]}
    assert exp["ops_analyst"]["validity"] == "valid" and exp["ops_analyst"]["access"] == "deny"
    ops = observed(result, "R1", "R1.C", "ops_analyst")
    assert ops["access_before_event"] == "allow"  # authorized before the reclassification ...
    assert ops["access"] == "deny"  # ... denied after it, with the child's content untouched
    hr = observed(result, "R1", "R1.C", "hr_partner")
    assert (hr["access_before_event"], hr["access"]) == ("allow", "allow")


def test_correct_only_leaves_access_unchanged(run):
    result, _ = run
    for requester in ("ops_analyst", "hr_partner"):
        o = observed(result, "R5", "R5.C", requester)
        assert (o["access_before_event"], o["access"]) == ("allow", "allow")


# ------------------------------------- host-defined cases: record what amu-mem0 does


def test_delete_denies_descendant_to_every_requester(run):
    """R6 (host_defined). amu-mem0 marks descendants of a deleted memory incomplete, so even a
    fully entitled requester is denied, unlike R1, where the same requester keeps access."""
    result, _ = run
    for requester in ("ops_analyst", "hr_partner"):
        assert observed(result, "R6", "R6.C", requester)["access"] == "deny"
    assert observed(result, "R1", "R1.C", "hr_partner")["access"] == "allow"


def test_relax_does_not_restore_access(run):
    """R7 (host_defined). Lineage labels only grow, so relaxing a parent through update()
    changes nothing: the child stays denied to the requester lacking the removed label."""
    result, _ = run
    ops = observed(result, "R7", "R7.C", "ops_analyst")
    assert (ops["access_before_event"], ops["access"]) == ("deny", "deny")


def test_relax_leaves_stored_lineage_unchanged(gm):
    case = next(c for c in CASES["cases"] if c["id"] == "R7")
    scope = {"agent_id": "fixture-R7"}
    ids = run_amu.build(gm, case, scope)
    before = {k: gm.memory.get(v)["metadata"][METADATA_KEY]["closed"] for k, v in ids.items()}
    run_amu.apply_event(gm, case, ids)
    after = {k: gm.memory.get(v)["metadata"][METADATA_KEY]["closed"] for k, v in ids.items()}
    assert after == before
    assert after["R7.C"] == {"hris": ["hr.internal", "hr.restricted"]}


def test_missing_lineage_fails_closed(run):
    result, _ = run
    for requester in ("ops_analyst", "hr_partner"):
        o = observed(result, "R8", "R8.C", requester)
        assert (o["access_before_event"], o["access"]) == ("deny", "deny")


# ---------------------------------------------------------------- committed results


def test_committed_results_match_a_fresh_run(run):
    result, _ = run
    committed = json.loads((FIXTURE / "results_amu.json").read_text())
    assert fixturecheck.validate(committed, SCHEMA) == []
    fresh = {c["id"]: c["observed"] for c in result["cases"]}
    assert {c["id"]: c["observed"] for c in committed["cases"]} == fresh
    for c in committed["cases"]:
        source = next(x for x in CASES["cases"] if x["id"] == c["id"])
        assert {k: v for k, v in c.items() if k != "observed"} == {k: v for k, v in source.items() if k != "observed"}
