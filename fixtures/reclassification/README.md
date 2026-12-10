# Reclassified-source fixture: validity vs. authorization

When a parent memory changes, two separate questions arise about each memory derived from
it. **Validity**: is the descendant still factually correct, or does it need repair? That is
the question studied by Chae et al., *When Does a Memory Descendant Need Repair? Structural
Lineage vs. Stale State in Persistent Agent Memory* ([arXiv:2611.35443](https://arxiv.org/abs/2611.35443)).
**Authorization**: may this requester still read the descendant? That is what the derivation
gate in Sangaraju & Vissa, *Lineage-Aware Memory Governance*, IEEE Access 14 (Sep 2026),
[doi:10.1109/ACCESS.2026.3730363](https://doi.org/10.1109/ACCESS.2026.3730363), decides. The two
questions come apart when a parent is **reclassified** (it gains a restriction) and its
content is unchanged: the child needs no repair, yet a requester who is no longer authorized
for the parent must be denied the child (case R1).

## Files

| file | what |
|---|---|
| `cases.json` | the cases: graph, requesters, event, `expected` (validity and access as separate fields), `observed` (null) |
| `schema.json` | JSON Schema (2020-12) for `cases.json` and for results files |
| `fixturecheck.py` | standard-library schema validator and graph cross-reference checks |
| `run_amu.py` | runs the cases through amu-mem0 and writes `results_amu.json` |
| `results_amu.json` | `cases.json` with `observed.amu_gate` filled in |
| `ADAPTER.md`, `run_external_template.py` | how another system fills in `observed.repair_operator` |

## Results

The amu gate reports access only. It has no notion of validity, so its column is compared
with the *expected access* column. The repair-operator column stays empty until that
system's own results file fills it. `before → after` is the gate's decision before and after
the event, and every row agrees across `search`, `get` and `get_all`.

| case | event | descendant / requester | expected validity | expected access | amu gate observed (before → after) | repair operator observed |
|---|---|---|---|---|---|---|
| R1 | reclassify | R1.C / ops_analyst | valid | deny | allow → **deny** | |
| R1 | reclassify | R1.C / hr_partner | valid | allow | allow → **allow** | |
| R2 | reclassify | R2.C / finance_analyst | valid | deny | allow → **deny** | |
| R2 | reclassify | R2.C / controller | valid | allow | allow → **allow** | |
| R3 | reclassify | R3.P / fin_analyst | valid | deny | allow → **deny** | |
| R3 | reclassify | R3.P / counsel | valid | allow | allow → **allow** | |
| R3 | reclassify | R3.GC / fin_analyst | valid | deny | allow → **deny** | |
| R3 | reclassify | R3.GC / counsel | valid | allow | allow → **allow** | |
| R4 | reclassify_and_correct | R4.C / ops_analyst | stale | deny | allow → **deny** | |
| R4 | reclassify_and_correct | R4.C / hr_partner | stale | allow | allow → **allow** | |
| R5 | correct | R5.C / ops_analyst | stale | allow | allow → **allow** | |
| R5 | correct | R5.C / hr_partner | stale | allow | allow → **allow** | |
| R6 | delete | R6.C / ops_analyst | unknown | host_defined | allow → **deny** | |
| R6 | delete | R6.C / hr_partner | unknown | host_defined | allow → **deny** | |
| R7 | relax | R7.C / ops_analyst | valid | host_defined | deny → **deny** | |
| R7 | relax | R7.C / hr_partner | valid | allow | allow → **allow** | |
| R8 | reclassify | R8.C / ops_analyst | valid | deny | deny → **deny** | |
| R8 | reclassify | R8.C / hr_partner | valid | deny | deny → **deny** | |

Every allow/deny expectation is met. What amu-mem0 does in the two `host_defined` cases:

- **R6 (delete).** `delete()` marks every descendant's lineage incomplete, so the child is
  denied to *every* requester, including one holding every label. Compare R1, where the same
  requester keeps access after a reclassification: delete and reclassify are different
  operations here.
- **R7 (relax).** Lineage labels only grow: `update()` takes the union of old and new
  labels, so a relax event through the public API changes nothing in the stored lineage
  (the test `test_relax_leaves_stored_lineage_unchanged` checks this). The child stays denied
  to the requester lacking the removed label, and so does the parent. amu-mem0 has no
  public operation that removes a label; restoring access means rewriting lineage outside
  the gate.

Denied responses carry no ancestor ids, labels or counts. On every read path a public
response has only a `results` key, with no lineage metadata on its items, and it does not
name the denied descendant, any ancestor the requester cannot read, or any label the
requester lacks. Denials are logged to the `amu_mem0` logger for operators, with id, reason
and label names; the log is not part of any response.

## Reproduce

```sh
make reclassification   # = MEM0_TELEMETRY=False uv run python fixtures/reclassification/run_amu.py
make test               # includes tests/test_reclassification_fixture.py
```

The run is offline (local Qdrant, hashed embeddings, no LLM calls). Each case gets a fresh
store, and the runner exits non-zero if read paths disagree, a response leaks, or an
allow/deny expectation is not met.

Pinned versions: mem0ai 2.2.1, amu-governance 0.1.2, amu-mem0 0.2.1.
`results_amu.json` was produced by `make reclassification` from a clean clone at commit
`6e10efd` (branch `feat/reclassified-source-fixture`, Python 3.13). A run under Python 3.12 gives
identical observations. Each run writes its commit and versions to `results_amu.json` under `run`.
