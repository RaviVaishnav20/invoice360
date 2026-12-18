"""Convert any JSON schema to the strict form GPT's structured outputs accept, and results back
(architecture §5.1, §14).

Strict mode (`response_format: json_schema, strict: true`) rejects most schemas as written:

- every object must list all its properties in `required` and set `additionalProperties: false`
- `allOf`, `$ref` siblings, `oneOf`, `not`, `if`/`then`/`else` and many keywords are not supported

`to_strict` therefore:

1. inlines local `$ref`s and merges `allOf` layers (base + category + type) into one schema
2. makes every property required; a property that was optional becomes nullable instead
3. closes every object and keeps only keywords strict mode understands (`oneOf` becomes `anyOf`,
   `const` becomes a one-value `enum`)

`from_strict` undoes step 2 on a result: a null in a field that was optional and not nullable in
the original schema is dropped. The caller then validates the result against the *original*
schema, so constraints step 3 dropped (e.g. `minLength`, `oneOf`) are still enforced.

Errors are `LLMConfigError`: a schema strict mode cannot express is a setup problem, not a model
failure.
"""

from typing import Any

from app.llm.base import JsonSchema, LLMConfigError

# Keywords strict mode accepts. Everything else is dropped from the request schema only.
_KEEP = frozenset(
    {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "enum",
        "anyOf",
        "description",
        "pattern",
        "format",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minItems",
        "maxItems",
    }
)
_STRICT_FORMATS = frozenset(
    {"date-time", "time", "date", "duration", "email", "hostname", "ipv4", "ipv6", "uuid"}
)
# Annotations: when allOf layers disagree, the later (more specific) layer wins.
_ANNOTATIONS = frozenset({"description", "title", "$comment", "examples", "default"})


def flatten(schema: JsonSchema) -> JsonSchema:
    """`schema` with local `$ref`s inlined and `allOf` layers merged into one schema (step 1 only):
    every other keyword is kept. Claude's tool `input_schema` rejects `allOf`, `anyOf` and `oneOf`
    at the top level, which is where `compose_schema` puts the layers. `schema` is not changed."""
    return _normalise(schema, schema, (), "<root>")


def to_strict(schema: JsonSchema) -> JsonSchema:
    """The strict-mode form of `schema`. `schema` itself is not changed."""
    return _strict(_normalise(schema, schema, (), "<root>"), "<root>")


def from_strict(data: Any, schema: JsonSchema) -> Any:
    """Turn a result of `to_strict(schema)` back into the shape `schema` expects: nulls the
    adapter allowed in place of a missing optional field are removed. `data` is not changed."""
    return _restore(data, _normalise(schema, schema, (), "<root>"))


# --- Step 1: inline $ref, merge allOf ---------------------------------------------------------


def _normalise(raw: Any, root: JsonSchema, refs: tuple[str, ...], path: str) -> JsonSchema:
    if not isinstance(raw, dict):
        raise LLMConfigError(f"schema at {path} must be an object, not {type(raw).__name__}")
    node: JsonSchema = dict(raw)
    node.pop("$defs", None)
    node.pop("definitions", None)
    node.pop("$schema", None)
    node.pop("$id", None)

    ref = node.pop("$ref", None)
    if ref is not None:
        if ref in refs:
            raise LLMConfigError(f"schema at {path}: recursive $ref {ref} is not supported")
        target = _normalise(_resolve(ref, root, path), root, (*refs, ref), path)
        node = _merge(target, _normalise(node, root, refs, path), path) if node else target

    parts = node.pop("allOf", None)
    if parts is not None:
        merged = _normalise(node, root, refs, path)
        for i, part in enumerate(parts):
            merged = _merge(merged, _normalise(part, root, refs, f"{path}/allOf/{i}"), path)
        return merged

    if "properties" in node:
        node["properties"] = {
            name: _normalise(sub, root, refs, f"{path}/{name}")
            for name, sub in node["properties"].items()
        }
    if isinstance(node.get("items"), dict):
        node["items"] = _normalise(node["items"], root, refs, f"{path}/items")
    if isinstance(node.get("additionalProperties"), dict):
        node["additionalProperties"] = _normalise(
            node["additionalProperties"], root, refs, f"{path}/additionalProperties"
        )
    for key in ("anyOf", "oneOf"):
        if key in node:
            node[key] = [
                _normalise(sub, root, refs, f"{path}/{key}/{i}") for i, sub in enumerate(node[key])
            ]
    return node


def _resolve(ref: str, root: JsonSchema, path: str) -> Any:
    if not ref.startswith("#/"):
        raise LLMConfigError(f"schema at {path}: only local $ref (#/...) is supported, not {ref}")
    target: Any = root
    for token in ref[2:].split("/"):
        token = token.replace("~1", "/").replace("~0", "~")
        if not isinstance(target, dict) or token not in target:
            raise LLMConfigError(f"schema at {path}: $ref {ref} does not resolve")
        target = target[token]
    return target


def _merge(a: JsonSchema, b: JsonSchema, path: str) -> JsonSchema:
    """Merge two allOf layers. Properties and items merge recursively, `required` is the union,
    `additionalProperties: false` wins, and any other disagreement is an error."""
    result = dict(a)
    for key, value in b.items():
        if key not in result:
            result[key] = value
        elif key == "properties":
            props = dict(result[key])
            for name, sub in value.items():
                props[name] = _merge(props[name], sub, f"{path}/{name}") if name in props else sub
            result[key] = props
        elif key == "required":
            result[key] = [*result[key], *(r for r in value if r not in result[key])]
        elif key == "items" and isinstance(value, dict) and isinstance(result[key], dict):
            result[key] = _merge(result[key], value, f"{path}/items")
        elif key == "additionalProperties":
            result[key] = False if False in (result[key], value) else result[key]
        elif key in _ANNOTATIONS:
            result[key] = value
        elif result[key] != value:
            raise LLMConfigError(f"schema at {path}: allOf layers disagree on '{key}'")
    return result


# --- Steps 2 and 3: strict form ---------------------------------------------------------------


def _strict(node: JsonSchema, path: str) -> JsonSchema:
    out: JsonSchema = {}
    for key, value in node.items():
        if key == "oneOf":
            key = "anyOf"
        if key == "const":
            key, value = "enum", [value]
        if key not in _KEEP or (key == "format" and value not in _STRICT_FORMATS):
            continue
        out[key] = value

    if "anyOf" in out:
        out["anyOf"] = [_strict(sub, f"{path}/anyOf/{i}") for i, sub in enumerate(out["anyOf"])]
    if "type" not in out and "properties" in out:
        out["type"] = "object"
    if "type" not in out and "enum" not in out and "anyOf" not in out:
        raise LLMConfigError(f"schema at {path}: strict mode needs a type")

    types = _types(out)
    if "object" in types:
        props = out.get("properties")
        if not props:
            raise LLMConfigError(
                f"schema at {path}: strict mode needs every field named; an open object "
                "(no properties) cannot be sent"
            )
        if isinstance(node.get("additionalProperties"), dict):
            raise LLMConfigError(
                f"schema at {path}: additionalProperties with a schema is not supported"
            )
        required = set(node.get("required", []))
        out["properties"] = {
            name: _strict(sub, f"{path}/{name}")
            if name in required
            else _nullable(_strict(sub, f"{path}/{name}"))
            for name, sub in props.items()
        }
        out["required"] = list(props)
        out["additionalProperties"] = False
    if "array" in types:
        if not isinstance(out.get("items"), dict):
            raise LLMConfigError(f"schema at {path}: strict mode needs 'items' on every array")
        out["items"] = _strict(out["items"], f"{path}/items")
    return out


def _types(node: JsonSchema) -> list[str]:
    value = node.get("type", [])
    return [value] if isinstance(value, str) else list(value)


def _nullable(node: JsonSchema) -> JsonSchema:
    if _allows_null(node):
        return node
    if "anyOf" in node:
        return {**node, "anyOf": [*node["anyOf"], {"type": "null"}]}
    out = dict(node)
    if "type" in out and "null" not in _types(out):
        out["type"] = [*_types(out), "null"]
    if "enum" in out and None not in out["enum"]:
        out["enum"] = [*out["enum"], None]
    return out


def _allows_null(node: JsonSchema) -> bool:
    if "null" in _types(node):
        return "enum" not in node or None in node["enum"]
    if "type" not in node and "enum" in node:
        return None in node["enum"]
    if "const" in node and "type" not in node:
        return node["const"] is None
    return any(_allows_null(sub) for sub in node.get("anyOf", []) + node.get("oneOf", []))


# --- Back from strict ---------------------------------------------------------------------------


def _restore(value: Any, node: JsonSchema) -> Any:
    branches = node.get("anyOf", []) + node.get("oneOf", [])
    if branches:
        for branch in branches:
            if _same_kind(value, branch):
                return _restore(value, branch)
        return value
    if isinstance(value, dict) and "properties" in node:
        props: dict[str, JsonSchema] = node["properties"]
        required = set(node.get("required", []))
        result: dict[str, Any] = {}
        for name, item in value.items():
            sub = props.get(name)
            if sub is None:
                result[name] = item  # not in the schema: validation reports it
            elif item is None and name not in required and not _allows_null(sub):
                continue  # the adapter's stand-in for "missing"
            else:
                result[name] = _restore(item, sub)
        return result
    if isinstance(value, list) and isinstance(node.get("items"), dict):
        return [_restore(item, node["items"]) for item in value]
    return value


def _same_kind(value: Any, node: JsonSchema) -> bool:
    """Whether an anyOf branch is the one to restore `value` with (objects and arrays only)."""
    types = _types(node)
    if isinstance(value, dict):
        return "object" in types or "properties" in node
    if isinstance(value, list):
        return "array" in types or "items" in node
    return False
