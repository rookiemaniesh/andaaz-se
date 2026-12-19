"""Lenient structured output for the text stages, written for models that drift from a schema.

Nova answers schema-in-prompt JSON well most of the time, but each failure used to cost a whole
chunk or the whole graph. This layer keeps every item that is valid:

- recovery: code fences, prose before or after, a bare top-level list, a wrapper key, and output cut
  off mid-array (the last complete item is kept, the open brackets are closed);
- validation per item, recursively: an invalid nested item or an invalid optional field is dropped
  (and reported), not the whole object;
- one repair round that sends only the rejected items with their exact errors;
- truncation (``stop_reason`` max_tokens) is reported so the caller can split the input and retry.

The schema is always embedded in the system prompt and the answer read as text, so the same
fixtures replay offline (``FixtureClient.complete``) for every model family.
"""

from __future__ import annotations

import json
import re
import types
import typing
from dataclasses import dataclass, field, replace
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from andaaz.model import ModelClient, ModelError, ModelRequest, ModelResponse

M = TypeVar("M", bound=BaseModel)

TRUNCATED = {"max_tokens", "length", "max_output_tokens"}
_FENCE = re.compile(r"```(?:json|JSON)?\s*\n(.*?)(?:```|\Z)", re.S)


@dataclass
class Dropped:
    path: str
    error: str
    item: Any = None


@dataclass
class ItemsResult:
    value: Any
    dropped: list[Dropped] = field(default_factory=list)
    repaired: int = 0
    truncated: bool = False
    responses: list[ModelResponse] = field(default_factory=list)

    @property
    def model_id(self) -> str | None:
        return self.responses[-1].model_id if self.responses else None


# ---------------------------------------------------------------------------
# JSON recovery
# ---------------------------------------------------------------------------


def _close_truncated(s: str) -> str | None:
    """Cut ``s`` after the last complete array element or object and close what is still open."""
    stack: list[str] = []
    in_str = esc = False
    safe: tuple[int, list[str]] | None = None
    for i, ch in enumerate(s):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append(ch)
        elif ch in "}]":
            if not stack:
                break
            stack.pop()
            if not stack:
                return s[: i + 1]
            if stack[-1] == "[":
                safe = (i, list(stack))
    if safe is None:
        return None
    i, open_ = safe
    closers = "".join("]" if c == "[" else "}" for c in reversed(open_))
    return s[: i + 1] + closers


def recover_json(text: str) -> tuple[Any, bool]:
    """(parsed JSON, was it repaired from a truncated answer). Raises ModelError if nothing parses."""
    candidates = [m.group(1) for m in _FENCE.finditer(text)] + [text]
    decoder = json.JSONDecoder()
    for cand in candidates:
        for i, ch in enumerate(cand):
            if ch not in "{[":
                continue
            try:
                obj, _ = decoder.raw_decode(cand[i:])
                return obj, False
            except json.JSONDecodeError:
                pass
            closed = _close_truncated(cand[i:])
            if closed is not None:
                try:
                    return json.loads(closed), True
                except json.JSONDecodeError:
                    pass
            break  # only the first opening bracket of each candidate is a real start
    raise ModelError("no JSON object found in model output", raw_text=text)


# ---------------------------------------------------------------------------
# Per-item validation
# ---------------------------------------------------------------------------


def _list_item_model(annotation: Any) -> type[BaseModel] | None:
    origin = typing.get_origin(annotation)
    if origin in (typing.Union, types.UnionType):
        for arg in typing.get_args(annotation):
            if (m := _list_item_model(arg)) is not None:
                return m
        return None
    if origin is list:
        (arg,) = typing.get_args(annotation) or (None,)
        if isinstance(arg, type) and issubclass(arg, BaseModel):
            return arg
    return None


def _shape(data: Any, schema: type[BaseModel]) -> Any:
    """Undo common wrappers: a bare list for the only list field, or {"result": {...}}."""
    lists = [n for n, f in schema.model_fields.items() if _list_item_model(f.annotation) is not None]
    if isinstance(data, list) and lists:
        return {lists[0]: data}
    if isinstance(data, dict) and not set(data) & set(schema.model_fields):
        inner = [v for v in data.values() if isinstance(v, (dict, list))]
        if len(inner) == 1:
            return _shape(inner[0], schema)
    return data


def salvage(schema: type[M], data: Any, path: str = "") -> tuple[M | None, list[Dropped]]:  # noqa: UP047
    """Validate ``data``; drop invalid list items and invalid optional fields until it fits."""
    dropped: list[Dropped] = []
    if not isinstance(data, dict):
        try:
            return schema.model_validate(data), dropped
        except ValidationError as exc:
            return None, [Dropped(path or "$", str(exc)[:400], data)]
    data = dict(data)
    for name, f in schema.model_fields.items():
        item_model = _list_item_model(f.annotation)
        if item_model is None or not isinstance(data.get(name), list):
            continue
        kept = []
        for n, item in enumerate(data[name]):
            ok, d = salvage(item_model, item, f"{path}{name}[{n}].")
            dropped += d
            if ok is not None:
                kept.append(ok)  # a validated instance: nested numbers keep their strict types
        data[name] = kept
    for _ in range(len(schema.model_fields) + 1):
        try:
            return schema.model_validate(data), dropped
        except ValidationError as exc:
            fixed = False
            for err in exc.errors():
                loc = err.get("loc") or ()
                key = loc[0] if loc else None
                f = schema.model_fields.get(key) if isinstance(key, str) else None
                if key == "__root__" or key is None or f is None:
                    if isinstance(key, str) and key in data and key not in schema.model_fields:
                        data.pop(key)  # unknown key on an extra=forbid model
                        dropped.append(Dropped(f"{path}{key}", "unknown field"))
                        fixed = True
                    continue
                if not f.is_required() and key in data:
                    dropped.append(Dropped(f"{path}{key}", err.get("msg", "invalid")[:200], data.pop(key)))
                    fixed = True
            if not fixed:
                return None, dropped + [Dropped(path.rstrip(".") or "$", _short(exc), data)]
    return None, dropped


def _short(exc: ValidationError) -> str:
    return "; ".join(f"{'.'.join(map(str, e.get('loc', ())))}: {e.get('msg')}" for e in exc.errors()[:6])


# ---------------------------------------------------------------------------
# The call
# ---------------------------------------------------------------------------


def schema_instructions(schema: type[BaseModel]) -> str:
    return (
        "\n\n"
        + SCHEMA_MARK
        + " No prose, no code fence.\n"
        + json.dumps(schema.model_json_schema(), separators=(",", ":"), ensure_ascii=False)
    )


SCHEMA_MARK = "Return only one JSON object that matches this JSON schema."


def with_schema(request: ModelRequest, schema: type[BaseModel]) -> ModelRequest:
    """The request as sent: the schema in the system prompt (idempotent, so builders may add it)."""
    if SCHEMA_MARK in request.system:
        return request
    system = request.system.replace("Return the result with the submit_result tool.", "").rstrip()
    return replace(request, system=system + schema_instructions(schema))


def complete_items(  # noqa: UP047
    client: ModelClient, request: ModelRequest, schema: type[M], *, repair: bool = True
) -> ItemsResult:
    """Call the model for ``schema`` and keep every valid item (see module docstring)."""
    req = with_schema(request, schema)
    resp = client.complete(req)
    responses = [resp]
    truncated = (resp.stop_reason or "").lower() in TRUNCATED
    try:
        data, cut = recover_json(resp.text)
    except ModelError:
        if not repair:
            raise
        resp = client.complete(
            replace(
                req,
                user_text=req.user_text + "\n\nYour previous answer contained no "
                "JSON object. Return the JSON object only.",
            )
        )
        responses.append(resp)
        data, cut = recover_json(resp.text)
    truncated = truncated or cut
    value, dropped = salvage(schema, _shape(data, schema))
    if value is None:
        raise ModelError(
            f"schema validation failed: {dropped[-1].error if dropped else 'invalid'}", raw_text=resp.text
        )
    repaired = 0
    rejected = [d for d in dropped if d.item is not None and re.fullmatch(r"\w+\[\d+\]", d.path)]
    if repair and rejected:
        field_name = rejected[0].path.split("[")[0]
        same = [d for d in rejected if d.path.startswith(field_name + "[")]
        body = json.dumps(
            [{"item": d.item, "errors": d.error} for d in same], ensure_ascii=False, default=str
        )[:12000]
        fix_req = replace(
            req,
            user_text=req.user_text + f"\n\n<rejected_{field_name}>\n{body}\n"
            f"</rejected_{field_name}>\nThese {field_name} items failed validation for the "
            f'errors shown. Return a JSON object {{"{field_name}": [...]}} with only the '
            "corrected items, using the allowed values from the schema.",
        )
        try:
            fix_resp = client.complete(fix_req)
            responses.append(fix_resp)
            fix_data, _ = recover_json(fix_resp.text)
            fix_data = _shape(fix_data, schema)
            item_model = _list_item_model(schema.model_fields[field_name].annotation)
            fixed_items = fix_data.get(field_name, []) if isinstance(fix_data, dict) else []
            good = []
            for n, item in enumerate(fixed_items if isinstance(fixed_items, list) else []):
                ok, _ = salvage(item_model, item, f"{field_name}[repair {n}].")
                if ok is not None:
                    good.append(ok)
            if good:
                value = value.model_copy(update={field_name: [*getattr(value, field_name), *good]})
                repaired = len(good)
        except ModelError:
            pass
    return ItemsResult(
        value=value, dropped=dropped, repaired=repaired, truncated=truncated, responses=responses
    )
