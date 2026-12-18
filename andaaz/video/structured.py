"""Structured model output for the media stages.

Claude models: ``ModelClient.complete_json`` (forced tool use). Nova 2 Lite frequently stops with
``malformed_tool_use`` on nested schemas, so for Nova the schema goes into the system prompt and the
JSON text answer is parsed and validated here, with one repair round.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from andaaz.model import ModelClient, ModelError, ModelRequest, ModelResponse, extract_json
from andaaz.runtime import model_for

M = TypeVar("M", bound=BaseModel)


def uses_text_json(model_id: str | None) -> bool:
    return bool(model_id) and "amazon.nova" in model_id


def complete_structured(  # noqa: UP047
    client: ModelClient, req: ModelRequest, schema: type[M]
) -> tuple[M, ModelResponse]:
    model_id = req.model_id or model_for(req.role)
    if not uses_text_json(model_id):
        return client.complete_json(req, schema)
    system = (req.system.replace("Return the result with the submit_result tool.", "").rstrip()
              + "\n\nReturn only one JSON object that matches this JSON schema. No prose.\n"
              + json.dumps(schema.model_json_schema(), separators=(",", ":")))
    text_req = replace(req, system=system, model_id=model_id)
    resp = client.complete(text_req)
    try:
        return schema.model_validate(extract_json(resp.text)), resp
    except (ModelError, ValidationError) as exc:
        repair = replace(text_req, user_text=text_req.user_text + "\n\n<previous_output>\n"
                         + resp.text[:12000] + "\n</previous_output>\n<errors>\n" + str(exc)[:3000]
                         + "\n</errors>\nReturn a corrected JSON object only.")
        resp2 = client.complete(repair)
        try:
            return schema.model_validate(extract_json(resp2.text)), resp2
        except (ModelError, ValidationError) as exc2:
            raise ModelError(f"schema validation failed after repair: {str(exc2)[:400]}",
                             raw_text=resp2.text) from exc2
