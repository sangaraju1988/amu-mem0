"""Template: run the reclassified-source fixture against another memory system.

Standard library only. Fill in the three functions marked TODO, then:

    python run_external_template.py --out results_external.json

For each case this loads the graph into your system, applies the event, and records, for
every descendant named in ``expected``, what your repair step did with it:

    {"descendant": "R1.C", "decision": "repair" | "leave" | "other", "note": "free text"}

into ``observed.repair_operator``. ``observed.amu_gate`` is left as it is in the input.
Nothing here assumes anything about your system's internals.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any

from fixturecheck import check_references, topological_order, validate  # noqa: F401  (topological_order: for load_case)

HERE = Path(__file__).resolve().parent


# TODO(input format): the expected input format for the external system is not known yet;
# its author will specify it. Until then, translate a case into whatever your system
# ingests here. A case gives you:
#   case["graph"]["nodes"]: {id, content, labels, authority, lineageComplete?}
#   case["graph"]["edges"]: {parent, child, operation: copy|summary|aggregate|transform}
#   topological_order(case): node ids, parents before children
# Labels and requesters can be ignored if your system does not model authorization.
def load_case(case: dict[str, Any]) -> Any:
    """Build the case's graph in your system; return a handle passed to the next two calls."""
    raise NotImplementedError("TODO: load the case graph into your system")


def apply_event(handle: Any, event: dict[str, Any]) -> None:
    """Apply case["event"] through your system's normal API.

    event["type"] is one of:
      reclassify             labels change (event["labels"] = full new set), content unchanged
      correct                content changes (event["content"]), labels unchanged
      reclassify_and_correct both
      delete                 the target node is removed
      relax                  labels change to a smaller set, content unchanged
    If your system has no notion of an event type, say so in the note instead of guessing.
    """
    raise NotImplementedError("TODO: apply the event in your system")


def decide(handle: Any, descendant_id: str) -> tuple[str, str]:
    """Return (decision, note) for one descendant after the event.

    decision: "repair" (your system repaired or flagged it for repair), "leave" (left as is),
    or "other" (anything else; explain in the note).
    """
    raise NotImplementedError("TODO: report what your repair step did with this descendant")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run the reclassified-source fixture against another system.")
    ap.add_argument("--cases", type=Path, default=HERE / "cases.json")
    ap.add_argument("--out", type=Path, default=HERE / "results_external.json")
    ap.add_argument("--system", default="external", help="name recorded in run.system")
    args = ap.parse_args(argv)

    doc = json.loads(args.cases.read_text())
    schema = json.loads((HERE / "schema.json").read_text())
    errors = validate(doc, schema) + check_references(doc)
    if errors:
        print("cases.json is invalid:\n  " + "\n  ".join(errors), file=sys.stderr)
        return 2

    out = copy.deepcopy(doc)
    out["run"] = {"system": args.system}
    for case in out["cases"]:
        handle = load_case(case)
        apply_event(handle, case["event"])
        descendants = list(dict.fromkeys(x["descendant"] for x in case["expected"]))
        rows = []
        for d in descendants:
            decision, note = decide(handle, d)
            rows.append({"descendant": d, "decision": decision, "note": note})
        case["observed"]["repair_operator"] = rows

    errors = validate(out, schema)
    if errors:
        print("results do not match schema.json:\n  " + "\n  ".join(errors), file=sys.stderr)
        return 2
    args.out.write_text(json.dumps(out, indent=2) + "\n")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
