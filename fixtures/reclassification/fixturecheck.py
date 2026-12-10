"""Standard-library checks for the reclassified-source fixture. No third-party imports.

- ``validate(doc, schema)``: a JSON Schema validator for exactly the keywords schema.json
  uses. Any other keyword raises ``UnsupportedKeyword`` instead of being ignored, so the
  check cannot silently pass. If ``jsonschema`` is installed, use it as well.
- ``check_references(doc)``: the cross-references JSON Schema cannot express (edges name
  real nodes, the graph is acyclic, expectations name real descendants and requesters, ...).

Both return a list of error strings; empty means valid.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

_ANNOTATIONS = {"$schema", "$id", "$defs", "title", "description"}
_TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
}


class UnsupportedKeyword(ValueError):
    pass


def validate(doc: Any, schema: Mapping[str, Any]) -> list[str]:
    errors: list[str] = []
    _check(doc, schema, schema, "$", errors)
    return errors


def _check(v: Any, s: Mapping[str, Any] | bool, root: Mapping[str, Any], path: str, errors: list[str]) -> None:
    if s is True:
        return
    if s is False:
        errors.append(f"{path}: not allowed")
        return
    for key in s:
        if key not in _ANNOTATIONS and key not in _KEYWORDS:
            raise UnsupportedKeyword(f"schema keyword {key!r} at {path} is not supported by fixturecheck")
    for key, arg in s.items():
        if key in _KEYWORDS:
            _KEYWORDS[key](v, arg, s, root, path, errors)


def _ok(v: Any, s: Any, root: Mapping[str, Any], path: str) -> bool:
    sub: list[str] = []
    _check(v, s, root, path, sub)
    return not sub


def _kw_ref(v, ref, s, root, path, errors):
    if not ref.startswith("#/"):
        raise UnsupportedKeyword(f"only local $ref is supported, got {ref!r}")
    target: Any = root
    for part in ref[2:].split("/"):
        target = target[part]
    _check(v, target, root, path, errors)


def _kw_type(v, t, s, root, path, errors):
    types = [t] if isinstance(t, str) else t
    if not any(_TYPES[x](v) for x in types):
        errors.append(f"{path}: expected type {t}, got {type(v).__name__}")


def _kw_properties(v, props, s, root, path, errors):
    if isinstance(v, dict):
        for k, sub in props.items():
            if k in v:
                _check(v[k], sub, root, f"{path}.{k}", errors)


def _kw_additional(v, extra, s, root, path, errors):
    if isinstance(v, dict):
        for k in v:
            if k not in s.get("properties", {}):
                _check(v[k], extra, root, f"{path}.{k}", errors)


def _kw_required(v, req, s, root, path, errors):
    if isinstance(v, dict):
        for k in req:
            if k not in v:
                errors.append(f"{path}: missing required {k!r}")


def _kw_items(v, sub, s, root, path, errors):
    if isinstance(v, list):
        for i, item in enumerate(v):
            _check(item, sub, root, f"{path}[{i}]", errors)


def _kw_enum(v, options, s, root, path, errors):
    if v not in options:
        errors.append(f"{path}: {v!r} not one of {options}")


def _kw_const(v, c, s, root, path, errors):
    if v != c:
        errors.append(f"{path}: expected {c!r}, got {v!r}")


def _kw_min_items(v, n, s, root, path, errors):
    if isinstance(v, list) and len(v) < n:
        errors.append(f"{path}: fewer than {n} items")


def _kw_min_length(v, n, s, root, path, errors):
    if isinstance(v, str) and len(v) < n:
        errors.append(f"{path}: shorter than {n}")


def _kw_pattern(v, p, s, root, path, errors):
    if isinstance(v, str) and not re.search(p, v):
        errors.append(f"{path}: {v!r} does not match {p!r}")


def _kw_unique(v, flag, s, root, path, errors):
    if flag and isinstance(v, list) and len({repr(x) for x in v}) != len(v):
        errors.append(f"{path}: items not unique")


def _kw_any_of(v, subs, s, root, path, errors):
    if not any(_ok(v, sub, root, path) for sub in subs):
        errors.append(f"{path}: matches none of anyOf")


def _kw_all_of(v, subs, s, root, path, errors):
    for sub in subs:
        _check(v, sub, root, path, errors)


def _kw_not(v, sub, s, root, path, errors):
    if _ok(v, sub, root, path):
        errors.append(f"{path}: matches a 'not' schema")


def _kw_if(v, cond, s, root, path, errors):
    branch = s.get("then") if _ok(v, cond, root, path) else s.get("else")
    if branch is not None:
        _check(v, branch, root, path, errors)


def _kw_noop(*_args):
    """then/else are applied by ``if``."""


_KEYWORDS = {
    "$ref": _kw_ref,
    "type": _kw_type,
    "properties": _kw_properties,
    "additionalProperties": _kw_additional,
    "required": _kw_required,
    "items": _kw_items,
    "enum": _kw_enum,
    "const": _kw_const,
    "minItems": _kw_min_items,
    "minLength": _kw_min_length,
    "pattern": _kw_pattern,
    "uniqueItems": _kw_unique,
    "anyOf": _kw_any_of,
    "allOf": _kw_all_of,
    "not": _kw_not,
    "if": _kw_if,
    "then": _kw_noop,
    "else": _kw_noop,
}


# ------------------------------------------------------------------ graph checks


def parents_of(case: Mapping[str, Any]) -> dict[str, list[str]]:
    """node id -> parent ids, in edge order."""
    out: dict[str, list[str]] = {n["id"]: [] for n in case["graph"]["nodes"]}
    for e in case["graph"]["edges"]:
        out[e["child"]].append(e["parent"])
    return out


def ancestors(case: Mapping[str, Any], node_id: str) -> list[str]:
    """Every node ``node_id`` is derived from, directly or transitively."""
    par = parents_of(case)
    seen: list[str] = []
    stack = list(par.get(node_id, ()))
    while stack:
        p = stack.pop()
        if p not in seen:
            seen.append(p)
            stack.extend(par.get(p, ()))
    return seen


def topological_order(case: Mapping[str, Any]) -> list[str]:
    """Node ids, parents before children. Raises ValueError on a cycle."""
    par = parents_of(case)
    done: list[str] = []
    state: dict[str, int] = {}

    def visit(n: str) -> None:
        if state.get(n) == 2:
            return
        if state.get(n) == 1:
            raise ValueError(f"cycle through {n}")
        state[n] = 1
        for p in par[n]:
            visit(p)
        state[n] = 2
        done.append(n)

    for n in par:
        visit(n)
    return done


def check_references(doc: Mapping[str, Any]) -> list[str]:
    errors: list[str] = []
    case_ids = [c["id"] for c in doc["cases"]]
    if len(set(case_ids)) != len(case_ids):
        errors.append("case ids are not unique")
    for case in doc["cases"]:
        cid = case["id"]
        nodes = {n["id"]: n for n in case["graph"]["nodes"]}
        if len(nodes) != len(case["graph"]["nodes"]):
            errors.append(f"{cid}: node ids are not unique")
        for n in nodes.values():
            if n["labels"] and n["authority"] is None:
                errors.append(f"{cid}: node {n['id']} has labels but no authority")
        for e in case["graph"]["edges"]:
            for end in ("parent", "child"):
                if e[end] not in nodes:
                    errors.append(f"{cid}: edge {end} {e[end]!r} is not a node")
        if errors:
            continue
        try:
            topological_order(case)
        except ValueError as exc:
            errors.append(f"{cid}: {exc}")
            continue
        requesters = [r["id"] for r in case["requesters"]]
        if len(set(requesters)) != len(requesters):
            errors.append(f"{cid}: requester ids are not unique")
        ev = case["event"]
        target = nodes.get(ev["target"])
        if target is None:
            errors.append(f"{cid}: event target {ev['target']!r} is not a node")
            continue
        if ev["type"] != "delete" and target["authority"] is None:
            errors.append(f"{cid}: {ev['type']} target {target['id']} has no authority to change")
        if ev["type"] == "reclassify" and not set(target["labels"]) < set(ev["labels"]):
            errors.append(f"{cid}: reclassify must add labels to {target['id']}")
        if ev["type"] == "relax" and not set(ev["labels"]) < set(target["labels"]):
            errors.append(f"{cid}: relax must remove labels from {target['id']}")
        if ev["type"] == "reclassify_and_correct" and not set(target["labels"]) < set(ev["labels"]):
            errors.append(f"{cid}: reclassify_and_correct must add labels to {target['id']}")
        pairs = set()
        for x in case["expected"]:
            if x["descendant"] not in nodes or ev["target"] not in ancestors(case, x["descendant"]):
                errors.append(f"{cid}: {x['descendant']!r} is not a descendant of {ev['target']}")
            if x["requester"] not in requesters:
                errors.append(f"{cid}: unknown requester {x['requester']!r}")
            pair = (x["descendant"], x["requester"])
            if pair in pairs:
                errors.append(f"{cid}: duplicate expectation {pair}")
            pairs.add(pair)
    return errors
