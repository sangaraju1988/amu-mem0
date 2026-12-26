# amu-mem0

Derivation-gated reads for [mem0](https://github.com/mem0ai/mem0). A memory is
returned only if the requester is entitled to every sensitive label anywhere in
its lineage, including the sources of the memories it was derived from.

mem0 scopes memories by identity (`user_id`, `agent_id`, `run_id`). That
answers *whose* memory it is, not *what it was derived from*. When several
teams share one agent's memory, a summary written from restricted records looks
like any other memory and is returned to anyone who can search that scope.
`amu-mem0` records where each memory came from and checks it on every read.

The check is the rule from Sangaraju & Vissa, *Lineage-Aware Memory Governance*,
IEEE Access 14 (2026), [doi:10.1109/ACCESS.2026.3730363](https://doi.org/10.1109/ACCESS.2026.3730363):
serve a stored result only if `S(a) ⊆ P(d)`, where `S(a)` is the set of sensitive labels in
its derivation and `P(d)` is the set of labels the requester holds. The decision is made by
[`amu-governance`](https://github.com/sangaraju1988/amu-governance), not reimplemented here.

## Install

```bash
pip install amu-mem0
```

Requires Python 3.10+, `mem0ai>=2.2,<3`, `amu-governance>=0.1.2,<0.2`. No other
dependencies.

## Quickstart

```python
from mem0 import Memory
from amu_mem0 import GatedMemory

memory = GatedMemory(Memory())  # wrap your existing instance

payroll = memory.add(
    "Q3 payroll total is 4.2M",
    agent_id="analyst",
    sources={"hris": ["hr.salary"]},  # raw source -> its labels
)["results"][0]["id"]
memory.add("Payroll cost grew 8% QoQ", agent_id="analyst", derived_from=[payroll])

memory.search("payroll", filters={"agent_id": "analyst"}, entitlements={"mkt.campaign"})
# {'results': []}  (nothing about the denied memories is returned)

memory.search("payroll", filters={"agent_id": "analyst"}, entitlements={"hr.salary"})
# both memories
```

`examples/quickstart.py` is the same code running fully offline. It prints:

```
marketing sees: []
marketing response keys: ['results']
operator check: unentitled ['hr.salary']
finance sees: ['Payroll cost grew 8% QoQ', 'Q3 payroll total is 4.2M']
```

## How it works

- **Writes.** `add(..., sources=..., derived_from=...)` stores lineage under the
  reserved metadata key `amu`. Here `sources` maps each raw source to its labels,
  and `derived_from` lists the ids of mem0 memories the new one was written from.
  The transitive closure (`closed`) is computed once, at write time, from the
  parents' stored closures. A summary of a summary of a summary therefore carries
  every label beneath it, and a memory with mixed sources carries the union.
- **Reads.** `search`, `get` and `get_all` require `entitlements=` and keep a
  result only if every sensitive label in its closed lineage is in that set.
  `search` and `get_all` return `{"results": [...]}` with allowed memories only.
  The response reveals nothing about denied candidates: no ids, labels, reasons
  or counts, so a short page is simply short. `get` returns `None` both for a
  denied memory and for a missing one. Returned memories carry **no lineage**:
  the `amu` record (sources, labels, `derived_from` parent ids) is removed from
  each result's `metadata`, on a copy, so results never name a parent or source
  the caller might not be able to read. Your own metadata keys are kept, and the
  stored record is unchanged (read it with `gated.memory.get(id)`, which is
  ungated). Denial details are **internal diagnostics
  only**: they are logged on the `amu_mem0` logger (ids, reason codes and label
  names, never memory text), and `check(item, entitlements=...)` returns the
  `Decision` for a single item. (The released 0.1.0 also returned an
  `amu_denied` list; it was removed because it told the caller which restricted
  records exist.)
- **Labels.** By default every label gates a read. Pass
  `GatedMemory(memory, sensitive_labels={...})` to gate only on a registry
  (the paper's semantics). Labels outside the registry are then ignored.
- **Entitlement changes** take effect on the next read. Verdicts are never
  stored; only labels are.
- **Recall.** Filtering after retrieval would starve `top_k`, so the gate
  over-fetches. It doubles the fetch until it has `top_k` allowed results, the
  fetch reaches `max_fetch` (default 1000), or a larger fetch adds no new
  candidates.

### Fail-closed defaults

| Situation | Default | Reason code |
|---|---|---|
| Memory has no `amu` metadata (e.g. written with plain mem0) | denied | `missing_lineage` |
| `add()` with neither `sources` nor `derived_from` | stored, then denied | `incomplete_lineage` |
| `update()` replaces the text without declaring `sources` or `derived_from` | stored, then denied | `incomplete_lineage` |
| A `derived_from` id is missing, or the parent has no or incomplete lineage | stored, then denied | `incomplete_lineage` |
| An ancestor is deleted later, through `GatedMemory.delete()` | every descendant rewritten as unverified, then denied | `incomplete_lineage` |
| `amu` metadata is malformed | denied | `malformed_lineage` |
| `add(infer=True)` | raises `InferNotAllowedError` | n/a |

`on_missing_lineage="allow"` or `"allow_with_warning"` relaxes the first four
rows. A label already known to be forbidden still denies. `sources={}`
explicitly declares "no restricted inputs".

`infer=True` is rejected because mem0's extraction step shows the LLM up to 10
existing memories from the same scope. The facts it writes can draw on any of
them, and the caller cannot declare which. With `GatedMemory(allow_infer=True)`
such memories are stored but marked incomplete, so they stay hidden under the
default policy.

### Updates and source restrictions (0.2.0)

**`update(memory_id, text=None, *, sources=None, derived_from=None, metadata=None, **kwargs)`**
rewrites a memory through mem0's `update()` and recomputes its lineage in the
same call. Lineage only grows: the new record is the existing sources, parents
and closure **unioned** with what you declare. An update can therefore never
lower a memory's restrictions.

```python
mid = memory.add("Office closed Friday", agent_id="analyst", sources={"intranet": []})["results"][0]["id"]
memory.update(mid, "Q3 payroll total is 4.2M", sources={"hris": ["hr.salary"]})
memory.get(mid, entitlements={"mkt.campaign"})  # None: the rewrite carries hr.salary now
```

Replacing the text without declaring where it came from marks the lineage
incomplete, so the memory is hidden by default (as with `add()`). Pass
`sources={}` to declare "no restricted inputs". If an update adds labels to the
memory's lineage (a tightening), those labels cascade to all of its descendants,
the same way `restrict_source()` does, so a child written before the update is
denied just as if it had been written after it. Updates that add no labels
leave descendants untouched.

**`restrict_source(source, labels)`** adds labels to a source and cascades them
to every memory whose lineage names it, and to all of their descendants:

```python
result = memory.restrict_source("hris", ["hr.salary"])
result.updated  # ids whose stored lineage now carries hr.salary
```

The cascade walks `derived_from` links with a visited set, so cycles terminate.
It also restricts descendants whose stored lineage predates the source (for
example, a child written before its parent gained that source). This
over-approximates, failing closed. Labels are only ever added; there is no
declassification.

The cascade uses an **in-memory reverse index** (source to memories, parent to
children). It is built on the first `restrict_source()` or `delete()` call by scanning the
whole collection through the vector store's `list()`, because mem0's `get_all`
requires a scope and a restriction must reach every scope. The scan is bounded
by `GatedMemory(max_index_scan=100_000)`; above that it raises
`IndexScanLimitError` rather than cascading over part of the store. After that,
this instance's `add`, `update` and `delete` keep the index current. Writes made
directly on `gated.memory`, or by another process, are not seen until a new
`GatedMemory` rebuilds the index.

**Deleting an ancestor** (`delete(memory_id)`) marks every memory derived from
it, directly or transitively, as unverified (`complete=False`, with an
`incomplete_reason` naming the deleted id). Once an ancestor is gone, its full
source closure can't be proven, so descendants are denied by default, even to
requesters who hold every label, until their lineage is repaired. There is no
repair API yet. The index is built before anything is deleted, so if
`max_index_scan` is exceeded, `delete()` raises and deletes nothing. This is a
different case from **changing an ancestor's authority** with
`restrict_source()`: the ancestor still exists, and descendants are denied only
to requesters missing the new labels.

Design and probe results: [`DESIGN-update-path.md`](DESIGN-update-path.md) and
[`DESIGN-revocation-fixture.md`](DESIGN-revocation-fixture.md).

## Benchmark

> **Synthetic multi-team setup, deterministic embedder, 420 memories.** These
> results describe this benchmark only. They are not estimates of leak rates in
> production.

`make bench` runs a deterministic benchmark: fixed seed, offline hashed
bag-of-words embedder, local Qdrant, no LLM. Two teams share one mem0 scope
containing 420 memories: 180 raw records and 240 agent-written summaries,
aggregates, and 2- and 3-hop summaries. It runs 240 queries at `top_k=10`.
Full results, definitions, versions and the commit hash are in
[`results/BENCH.md`](results/BENCH.md).

Run at commit `cc01b7e` (0.2.0), 2026-11-17 (synthetic multi-team setup, deterministic
embedder, 420 memories):

| Condition | Leaked / returned | Leak rate | Queries with a leak | Recall@10 for entitled users | p50 / p95 search ms |
|---|---|---|---|---|---|
| Plain mem0 | 857 / 2400 | 35.7% | 71.2% | 0.650 | 2.05 / 2.15 |
| Content-only filter (each memory's own labels) | 563 / 2400 | 23.5% | 62.9% | 0.816 | 2.91 / 3.00 |
| amu-mem0 gate | 0 / 2164 | 0.0% | 0.0% | 0.999 | 3.06 / 12.58 |

- **Content-only filtering misses derived memories.** It removes raw restricted
  records, but none of what was derived from them: all 563 of its leaks are
  derived memories.
- **Recall@10, exactly.** For each query, mem0 is searched with `top_k=500` and
  the results are kept, in mem0's order, only if the requester is truly entitled
  to them. The first min(10, n) of those form the ideal set. A returned memory is
  a hit if it is in that entitled list with a score, in the same `top_k=500`
  call, at least that of the 10th ideal item, so ties at rank 10 are not
  penalised. Recall@10 = min(hits, |ideal|) / |ideal|, averaged over all 240
  queries (every query has at least one entitled memory).
- **Plain mem0's lower recall is displacement.** It always returns 10 results,
  and restricted memories take slots entitled ones would otherwise fill. In 170
  of the 171 queries where it misses entitled memories, every miss is matched by
  a restricted memory in its top 10. The remainder reflects mem0's ranking
  depending on `top_k`.
- **The denominators differ: 2,164 vs 2,400.** The gate returns fewer than 10
  results in 34 queries (236 empty slots). In all 34 it returned every entitled
  memory mem0 surfaces for that query at any depth, because fewer than 10
  entitled memories pass mem0's own score threshold. Leak rates are per returned
  item, so each uses its own denominator.
- **Latency is tail overhead from over-fetch, at small scale.** When most top
  candidates are restricted, the gate issues several underlying searches. That
  shows up in p95, not p50. These are in-process timings on 420 memories with
  local Qdrant. Latency was not measured at production scale, with a remote
  vector store, or with real embeddings.
- **The benchmark measures reads only.** It exercises `add` and `search`, not
  `update()` or `restrict_source()`. The 0.2.0 run gives the same counts, rates
  and recall as 0.1.0, with read latency within noise; the write-path cost of
  updates and cascades has not been benchmarked.
- **Comparison with the paper.** The content-only leak rate falls inside the
  paper's 18.8–25.5% range for naive memory. That is not a replication: the
  workload, store and leak definition all differ.

**Lineage coverage sweep (gate only; synthetic multi-team setup, deterministic
embedder, 420 memories).** Each `derived_from` edge is recorded with
probability c, and dropped edges are silent.

| Derivation edges recorded | Queries with a leak | Leak rate | Recall@10 |
|---|---|---|---|
| 100% | 0.0% | 0.0% | 0.999 |
| 90.2% | 11.7% | 1.4% | 0.995 |
| 75.9% | 22.9% | 4.8% | 0.983 |
| 49.9% | 35.4% | 11.2% | 0.949 |

The paper's recommendation of at least 90% lineage completeness is superseded.
It rested on a rounding problem in the paper's Experiment 3, which dropped no
columns at all at 90%. In the [corrected experiment](https://github.com/sangaraju1988/Lineage-Aware-Memory/pull/4),
which drops columns independently, the synthetic schema leaks 9.6% at 90%
completeness and 6.8% at 95%, and TPC-H leaks 0.2% at 90%. Only complete lineage
guarantees zero leakage. This repo's sweep also leaks at every coverage level
tested below 100%. The two workloads differ, so the rates are not comparable:
this one drops whole derivation edges in a multi-hop graph, where the paper
drops columns within a flat result.

## Threat model

**In scope.** A requester using the same mem0 scope as other teams receives a
memory derived, directly or through other memories, from a source whose label
they do not hold. Callers are trusted to pass the requester's real
entitlements and to declare lineage truthfully.

**Out of scope.**
- Calls made on the wrapped `Memory` directly (`gated.memory.search(...)`,
  `gated.memory.update(...)`, `history()`). These bypass the gate and the
  reverse index. mem0's own `update()` keeps the old lineage record, so text
  rewritten that way keeps its old (possibly public) lineage. Use
  `GatedMemory.update()`; a test pins this boundary.
- Anyone who can write mem0 metadata or the vector store directly. They can
  forge or strip `amu` lineage. The gate is an application-level filter, not
  storage-level enforcement. (For storage-level enforcement on Postgres, see
  [amu-pgvector](https://github.com/sangaraju1988/amu-pgvector).)
- Content that encodes restricted information without naming its source
  (inference through undeclared derived features, threat T4 in the paper), and
  aggregation across many permitted reads (T6).
- mem0's SQLite history and message log, entity store and graph memory.

## Limitations

- **Zero leakage depends on lineage coverage.** The guarantee holds only if
  every derivation is declared. An undeclared edge is invisible to the gate.
  In the synthetic benchmark, with 90% of derivation edges recorded, 11.7% of
  queries still returned at least one leaked memory. The paper's
  recommendation of at least 90% lineage completeness is superseded: its
  [corrected experiment](https://github.com/sangaraju1988/Lineage-Aware-Memory/pull/4)
  also leaks at 90%, and only complete lineage guarantees zero leakage. See the
  coverage sweep in `results/BENCH.md`.
- **Derived-feature inference remains open.** A memory whose text paraphrases
  restricted data without a declared source is not caught.
- **`infer=True` is unsupported** for gated data (see above).
- **Only the sync OSS `Memory` is supported.** `AsyncMemory` and the hosted
  `MemoryClient` are not wrapped or tested.
- **Only gated writes propagate.** A child's closure is computed when the child
  is written. A tightening `GatedMemory.update()` on a parent (one that adds
  labels to its closed lineage), and `restrict_source()` for the source you
  name, push the new labels to descendants. Deleting a memory through
  `GatedMemory.delete()` marks its descendants unverified. Direct
  `gated.memory.update()` and `gated.memory.delete()` calls do neither.
- **`delete()` scans the store on first use.** It builds the reverse index
  before deleting, so the first `delete()` per `GatedMemory` costs a full,
  bounded scan, and on a store larger than `max_index_scan` it raises instead
  of deleting.
- **The reverse index is in memory only.** It is rebuilt by a full, bounded
  scan per `GatedMemory` instance, it is not locked for concurrent writers, and
  it does not see writes made outside this instance.
- **Revocation after write is tested as a deterministic fixture, not measured
  at scale.** `tests/test_revocation.py` covers allow, then revoke, then re-read
  on `search`, `get` and `get_all` with mixed sources. It runs on the offline
  test store (hashed embedder, local Qdrant). amu-mem0 keeps no permission
  cache: every read re-evaluates current entitlements.
- **Search cost grows with filtering.** When most top candidates are denied,
  the gate issues several underlying searches. This was measured only as
  small-scale tail overhead (p95 in the benchmark), not at production scale.
- Tested against mem0ai 2.2.1 with local Qdrant. Other vector stores are
  expected to work because only metadata round-tripping is required, but they
  are untested.

## Upstream discussion

The behaviour this package addresses is described for mem0's maintainers in
[mem0ai/mem0#7927](https://github.com/mem0ai/mem0/issues/7927). The issue
proposes no change to mem0's core; it asks whether a docs link would be welcome.

## Development

```bash
make install   # uv sync
make test      # pytest, against a real offline mem0 Memory (nothing mocked)
make lint
make bench
```

## Citation

If you use this, please cite the paper:

> V. Sangaraju and S. Vissa, "Lineage-Aware Memory Governance: A Derivation-Gated
> Framework for Privacy-Preserving Column-Level Access Control in Enterprise AI
> Agents," *IEEE Access*, vol. 14, pp. 139683–139693, 2026,
> doi:10.1109/ACCESS.2026.3730363.

MIT licensed. Not affiliated with or endorsed by Mem0.
