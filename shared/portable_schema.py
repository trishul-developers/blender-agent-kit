"""Portable JSON reader and bounded schema validator for host and Blender.

The Kit ships a small subset of JSON Schema assertions and validates them
without third-party packages so the same schemas work in stock Blender Python
and on minimal hosts. Unsupported schema keywords raise instead of being
silently ignored.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path


def _object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Duplicate JSON key: {key!r}")
        obj[key] = value
    return obj


def _finite(value):
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError(f"Non-finite JSON number: {value}")
    return parsed


def read_json(path):
    return json.loads(Path(path).expanduser().read_text(encoding="utf-8"),
                      object_pairs_hook=_object, parse_float=_finite, parse_constant=_finite)


_TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: type(v) is bool,
    "number": lambda v: type(v) in (int, float),
    "integer": lambda v: type(v) is int or (type(v) is float and v.is_integer()),
    "null": lambda v: v is None,
}
_KEYWORDS = set("""
    $schema $id $defs $ref title description default examples
    type const enum properties required additionalProperties minProperties
    items minItems maxItems uniqueItems minLength pattern
    minimum maximum exclusiveMinimum exclusiveMaximum
    allOf anyOf oneOf if then else
""".split())


def _equal(a, b):
    if type(a) is bool or type(b) is bool:
        return type(a) is type(b) and a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_equal(a[k], b[k]) for k in a)
    return a == b


class _Violation(ValueError):
    pass


def _check_vocabulary(rule):
    if isinstance(rule, bool):
        return
    unknown = set(rule) - _KEYWORDS
    if unknown:
        raise RuntimeError(f"Unsupported portable schema keyword(s): {sorted(unknown)}")
    for key in ("$defs", "properties"):
        for sub in rule.get(key, {}).values():
            _check_vocabulary(sub)
    for key in ("items", "additionalProperties", "if", "then", "else"):
        if key in rule:
            _check_vocabulary(rule[key])
    for key in ("allOf", "anyOf", "oneOf"):
        for sub in rule.get(key, []):
            _check_vocabulary(sub)


def validate_schema(value, schema):
    """Raise on schema violations; do not silently ignore new schema keywords."""
    _check_vocabulary(schema)

    def visit(v, rule, path):
        def reject(why):
            raise _Violation(f"{path}: {why}")

        def accepts(candidate):
            try:
                visit(v, candidate, path)
            except _Violation:
                return False
            return True

        if isinstance(rule, bool):
            if not rule:
                reject("not permitted")
            return
        if "$ref" in rule:
            ref = rule["$ref"]
            if not ref.startswith("#/"):
                raise RuntimeError(f"Only local schema references are supported: {ref}")
            node = schema
            for name in ref[2:].split("/"):
                node = node[name.replace("~1", "/").replace("~0", "~")]
            visit(v, node, path)
        for sub in rule.get("allOf", []):
            visit(v, sub, path)
        for key in ("anyOf", "oneOf"):
            if key in rule:
                options = rule[key]
                # Tagged unions can validate the selected branch with a precise error path.
                if key == "oneOf" and isinstance(v, dict) and "kind" in v and all(
                    set(o) == {"$ref"} and o["$ref"].startswith("#/$defs/") for o in options
                ):
                    subs = [schema["$defs"][o["$ref"].split("/")[-1]] for o in options]
                    tagged = [s for s in subs if s.get("properties", {}).get("kind", {}).get("const") == v["kind"]]
                    if len(tagged) == 1 and all("kind" in s.get("required", []) and
                                                 "const" in s.get("properties", {}).get("kind", {}) for s in subs):
                        visit(v, tagged[0], path)
                        continue
                count = sum(accepts(s) for s in options)
                if count == 0 or (key == "oneOf" and count != 1):
                    reject(f"does not match {key} alternatives")
        if "if" in rule:
            branch = "then" if accepts(rule["if"]) else "else"
            if branch in rule:
                visit(v, rule[branch], path)
        if "type" in rule:
            types = rule["type"] if isinstance(rule["type"], list) else [rule["type"]]
            if not any(_TYPES[t](v) for t in types):
                reject(f"expected {' or '.join(types)}")
        if "const" in rule and not _equal(v, rule["const"]):
            reject(f"expected {rule['const']!r}")
        if "enum" in rule and not any(_equal(v, item) for item in rule["enum"]):
            reject(f"expected one of {rule['enum']!r}")
        if isinstance(v, dict):
            for key in rule.get("required", []):
                if key not in v:
                    reject(f"missing required property {key!r}")
            if len(v) < rule.get("minProperties", 0):
                reject("too few properties")
            props = rule.get("properties", {})
            for key, item in v.items():
                visit(item, props.get(key, rule.get("additionalProperties", True)), f"{path}.{key}")
        elif isinstance(v, list):
            if len(v) < rule.get("minItems", 0) or len(v) > rule.get("maxItems", len(v)):
                reject("invalid item count")
            if rule.get("uniqueItems"):
                # All uniqueItems arrays in these schemas are scalar index lists.
                seen = set()
                for item in v:
                    if not isinstance(item, (int, float, str)) or type(item) is bool:
                        reject("expected unique scalar items")
                    if item in seen:
                        reject("duplicate items")
                    seen.add(item)
            if "items" in rule:
                for index, item in enumerate(v):
                    visit(item, rule["items"], f"{path}[{index}]")
        elif isinstance(v, str):
            if len(v) < rule.get("minLength", 0):
                reject("string too short")
            if "pattern" in rule and re.search(rule["pattern"], v) is None:
                reject(f"does not match {rule['pattern']}")
        elif type(v) in (int, float):
            if (("minimum" in rule and v < rule["minimum"]) or
                ("maximum" in rule and v > rule["maximum"]) or
                ("exclusiveMinimum" in rule and v <= rule["exclusiveMinimum"]) or
                ("exclusiveMaximum" in rule and v >= rule["exclusiveMaximum"])):
                reject("number outside allowed bounds")

    visit(value, schema, "$")


def load_schema_instance(path, schema_path, label):
    """Read and validate the exact shipped schema in stock Python and Blender."""
    try:
        data = read_json(path)
        validate_schema(data, read_json(schema_path))
    except ValueError as exc:
        raise ValueError(f"{label}: {exc}") from exc
    return data
