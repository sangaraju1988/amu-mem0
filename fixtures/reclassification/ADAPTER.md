# Running this fixture against another system

The fixture is plain JSON. You need none of mem0, amu-mem0 or this repository's Python
package to read it; three files are enough:

- `cases.json`: the cases (input)
- `schema.json`: JSON Schema (draft 2020-12) for both the input and your results
- `fixturecheck.py`: optional standard-library validator for that schema

**What a case contains.** A small provenance graph: `nodes` with `id`, `content`, `labels`,
`authority`, and optionally `lineageComplete: false`, plus `edges` (`parent` → `child`, with
`operation` set to `copy`, `summary`, `aggregate` or `transform`). Each case also has one
`event` on one node and the `expected` outcome for each descendant. `expected` has two
independent fields:

- `validity` (`valid` / `stale` / `unknown`): is the descendant still factually correct?
- `access` (`allow` / `deny` / `host_defined`): may this requester still read it?

`requesters`, `labels` and `access` concern authorization. If your system does not model
authorization, ignore them.

**What to do.**

1. Read `cases.json`. For each case, build the graph in your system in `topological_order`.
2. Apply `event` through your system's normal API: `reclassify` (labels gain a value,
   content unchanged), `correct` (new content), `reclassify_and_correct`, `delete`, or `relax`
   (labels lose a value). `event.labels` is the full new label set.
3. For every descendant listed in `expected`, record what your repair step did with it in
   `observed.repair_operator`:

   ```json
   {"descendant": "R1.C", "decision": "repair", "note": "flagged: parent metadata changed"}
   ```

   `decision` is `repair`, `leave` or `other`; `note` is free text. Use `other` and say why if
   an event has no meaning in your system.
4. Leave `observed.amu_gate` as it is, set a top-level `"run": {"system": "<name>"}`, and
   write the file (for example `results_external.json`). Check it against `schema.json`.

`run_external_template.py` does steps 1, 3 and 4 and leaves three functions for you to fill
in: `load_case`, `apply_event` and `decide`.

> **TODO (input format):** we have not yet been told what input format your system expects.
> Until we know, `load_case` is where a case is translated into it. Tell us the format and we
> will add a converter here.

**What we compare.** Your `decision` against `expected.validity`, and our gate's `access`
against `expected.access`. The comparison of interest is R1: the parent is reclassified and
its content is not changed, so the expected `validity` is `valid` and the expected `access`
for one requester is `deny`. Nothing about your system's behaviour is assumed: its column
stays empty until your results file fills it.
