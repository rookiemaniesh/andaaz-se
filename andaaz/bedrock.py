"""Live Amazon Bedrock client implementing ``andaaz.model.ModelClient``.

- Claude / Nova: Converse API. JSON output is forced through a single tool whose input schema is
  the requested Pydantic model, then validated; one repair round on validation failure.
- TwelveLabs Pegasus: InvokeModel with ``inputPrompt`` + ``mediaSource`` (+ ``extra_body``).
- Throttling and transient errors retry with exponential backoff and jitter.
"""

from __future__ import annotations

import base64
import json
import random
import time
from dataclasses import replace
from typing import Any, TypeVar

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from pydantic import BaseModel, ValidationError

from andaaz.model import ModelError, ModelRequest, ModelResponse, extract_json
from andaaz.runtime import model_for
from andaaz.schemas import ModelRun

M = TypeVar("M", bound=BaseModel)

_RETRYABLE = {
    "ThrottlingException",
    "ServiceUnavailableException",
    "ModelNotReadyException",
    "InternalServerException",
    "ModelTimeoutException",
    "TooManyRequestsException",
}
_TOOL = "submit_result"


def tool_schema(schema: type[BaseModel]) -> dict[str, Any]:
    """Pydantic JSON schema cleaned for Bedrock tool input (drops keys the API rejects)."""
    raw = schema.model_json_schema()

    def clean(node: Any) -> Any:
        if isinstance(node, dict):
            # OpenAPI-style "discriminator" objects are not JSON Schema; "oneOf" + const kinds
            # already carry the same information.
            return {k: clean(v) for k, v in node.items() if k not in {"discriminator", "examples"}}
        if isinstance(node, list):
            return [clean(v) for v in node]
        return node

    cleaned = clean(raw)
    cleaned.setdefault("type", "object")
    return cleaned


class BedrockClient:
    def __init__(self, *, profile: str | None = None, region: str = "us-east-1",
                 max_attempts: int = 6, session: boto3.Session | None = None):
        sess = session or boto3.Session(profile_name=profile, region_name=region)
        cfg = Config(retries={"max_attempts": 1, "mode": "standard"}, read_timeout=600,
                     connect_timeout=20)
        self.rt = sess.client("bedrock-runtime", config=cfg, region_name=region)
        self.max_attempts = max_attempts
        self._runs: dict[tuple[str, str], ModelRun] = {}

    # ------------------------------------------------------------------ public API

    def complete(self, request: ModelRequest) -> ModelResponse:
        model_id = request.model_id or model_for(request.role)
        if "twelvelabs.pegasus" in model_id:
            return self._invoke_pegasus(request, model_id, json_schema=None)
        return self._converse(request, model_id, tool=None)

    def complete_json(self, request: ModelRequest, schema: type[M]) -> tuple[M, ModelResponse]:
        model_id = request.model_id or model_for(request.role)
        if "twelvelabs.pegasus" in model_id:
            resp = self._invoke_pegasus(request, model_id, json_schema=tool_schema(schema))
            return self._validate(schema, extract_json(resp.text), resp), resp
        if "amazon.nova" in model_id:
            # Nova often stops with malformed_tool_use on nested schemas: ask for JSON text instead.
            return self._complete_json_text(request, schema, model_id)

        tool = {"toolSpec": {"name": _TOOL, "description": f"Return the {schema.__name__} result.",
                             "inputSchema": {"json": tool_schema(schema)}}}
        resp = self._converse(request, model_id, tool=tool)
        payload = self._tool_payload(resp)
        try:
            return schema.model_validate(payload), resp
        except ValidationError as exc:
            # One repair round: show the model its own output and the validation errors.
            repair = ModelRequest(
                stage=request.stage, prompt_version=request.prompt_version, system=request.system,
                user_text=(request.user_text + "\n\n<previous_output>\n"
                           + json.dumps(payload, ensure_ascii=False)[:20000]
                           + "\n</previous_output>\n<validation_errors>\n" + str(exc)[:6000]
                           + "\n</validation_errors>\nReturn a corrected result that satisfies the schema."),
                images=request.images, video=request.video, model_id=model_id, role=request.role,
                max_tokens=request.max_tokens, temperature=request.temperature,
            )
            resp2 = self._converse(repair, model_id, tool=tool)
            run = self._runs.get((str(request.stage), model_id))
            if run:
                run.retries += 1
            return self._validate(schema, self._tool_payload(resp2), resp2), resp2

    def _complete_json_text(self, request: ModelRequest, schema: type[M], model_id: str
                            ) -> tuple[M, ModelResponse]:
        system = (request.system.replace("Return the result with the submit_result tool.", "").rstrip()
                  + "\n\nReturn only one JSON object that matches this JSON schema. No prose, no code fence."
                  + "\n" + json.dumps(tool_schema(schema), separators=(",", ":"), ensure_ascii=False))
        req = replace(request, system=system, model_id=model_id)
        resp = self._converse(req, model_id, tool=None)
        try:
            return schema.model_validate(extract_json(resp.text)), resp
        except (ModelError, ValidationError) as exc:
            repair = replace(req, user_text=req.user_text + "\n\n<previous_output>\n" + resp.text[:20000]
                             + "\n</previous_output>\n<validation_errors>\n" + str(exc)[:6000]
                             + "\n</validation_errors>\nReturn a corrected JSON object only.")
            resp2 = self._converse(repair, model_id, tool=None)
            run = self._runs.get((str(request.stage), model_id))
            if run:
                run.retries += 1
            try:
                payload = extract_json(resp2.text)
            except ModelError:
                self._fail(model_id, "no_json", stage=str(request.stage))
                raise
            return self._validate(schema, payload, resp2), resp2

    def usage(self) -> list[ModelRun]:
        return list(self._runs.values())

    # ------------------------------------------------------------------ internals

    def _validate(self, schema: type[M], payload: Any, resp: ModelResponse) -> M:
        try:
            return schema.model_validate(payload)
        except ValidationError as exc:
            self._fail(resp.model_id, "schema_validation")
            raise ModelError(f"schema validation failed: {exc}", raw_text=resp.text) from exc

    @staticmethod
    def _tool_payload(resp: ModelResponse) -> Any:
        for block in (resp.raw or {}).get("output", {}).get("message", {}).get("content", []):
            if "toolUse" in block and block["toolUse"].get("name") == _TOOL:
                return block["toolUse"].get("input")
        return extract_json(resp.text)

    def _content(self, request: ModelRequest) -> list[dict[str, Any]]:
        content: list[dict[str, Any]] = []
        if request.video is not None:
            v = request.video
            if v.s3_uri:
                source: dict[str, Any] = {"s3Location": {"uri": v.s3_uri}}
            elif v.data is not None:
                source = {"bytes": v.data}
            else:
                raise ModelError("video part needs s3_uri or data")
            content.append({"video": {"format": v.format, "source": source}})
        for img in request.images:
            if img.label:
                content.append({"text": img.label})
            content.append({"image": {"format": img.format, "source": {"bytes": img.data}}})
        content.append({"text": request.user_text})
        return content

    def _converse(self, request: ModelRequest, model_id: str, tool: dict | None) -> ModelResponse:
        kwargs: dict[str, Any] = {
            "modelId": model_id,
            "messages": [{"role": "user", "content": self._content(request)}],
            "inferenceConfig": {"maxTokens": request.max_tokens, "temperature": request.temperature},
        }
        if request.system:
            kwargs["system"] = [{"text": request.system}]
        if "amazon.nova" in model_id and request.temperature == 0:
            # greedy decoding: temperature 0 alone still samples on Nova; topK=1 makes reruns repeatable
            kwargs["additionalModelRequestFields"] = {"inferenceConfig": {"topK": 1}}
        if tool:
            kwargs["toolConfig"] = {"tools": [tool], "toolChoice": {"tool": {"name": _TOOL}}}
        start = time.monotonic()
        out = self._call(lambda: self.rt.converse(**kwargs), request, model_id)
        latency = int((time.monotonic() - start) * 1000)
        text = "".join(b.get("text", "") for b in out.get("output", {}).get("message", {}).get("content", []))
        usage = out.get("usage", {})
        resp = ModelResponse(text=text, model_id=model_id, input_tokens=usage.get("inputTokens"),
                             output_tokens=usage.get("outputTokens"), latency_ms=latency,
                             stop_reason=out.get("stopReason"),
                             raw={"output": out.get("output"), "stopReason": out.get("stopReason")})
        if tool and not text:
            resp.text = json.dumps(self._tool_payload(resp) or {}, ensure_ascii=False)
        self._track(request, resp)
        return resp

    def _invoke_pegasus(self, request: ModelRequest, model_id: str,
                        json_schema: dict | None) -> ModelResponse:
        v = request.video
        if v is None:
            raise ModelError("Pegasus requires a video part")
        if v.s3_uri:
            bucket_owner = (request.extra_body or {}).get("bucketOwner")
            media: dict[str, Any] = {"s3Location": {"uri": v.s3_uri, **({"bucketOwner": bucket_owner}
                                                                        if bucket_owner else {})}}
        elif v.data is not None:
            media = {"base64String": base64.b64encode(v.data).decode()}
        else:
            raise ModelError("video part needs s3_uri or data")
        body: dict[str, Any] = {"inputPrompt": request.user_text, "mediaSource": media,
                                "temperature": request.temperature}
        if json_schema:
            body["responseFormat"] = {"jsonSchema": json_schema}
        for k, val in (request.extra_body or {}).items():
            if k != "bucketOwner":
                body[k] = val
        start = time.monotonic()
        out = self._call(lambda: self.rt.invoke_model(modelId=model_id, body=json.dumps(body),
                                                      contentType="application/json",
                                                      accept="application/json"), request, model_id)
        data = json.loads(out["body"].read())
        resp = ModelResponse(text=data.get("message", "") if isinstance(data.get("message"), str)
                             else json.dumps(data.get("message", data), ensure_ascii=False),
                             model_id=model_id, input_tokens=data.get("input_tokens"),
                             output_tokens=data.get("output_tokens"),
                             latency_ms=int((time.monotonic() - start) * 1000),
                             stop_reason=data.get("stopReason"), raw=data)
        self._track(request, resp)
        return resp

    def _call(self, fn, request: ModelRequest, model_id: str):
        delay = 2.0
        for attempt in range(1, self.max_attempts + 1):
            try:
                return fn()
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code", "")
                if code in _RETRYABLE and attempt < self.max_attempts:
                    time.sleep(delay + random.uniform(0, delay / 2))
                    delay = min(delay * 2, 40)
                    continue
                self._fail(model_id, code or "client_error", stage=str(request.stage))
                raise ModelError(f"{model_id}: {code}: {exc}", retryable=code in _RETRYABLE) from exc
        raise ModelError(f"{model_id}: exhausted retries", retryable=True)

    def _track(self, request: ModelRequest, resp: ModelResponse) -> None:
        key = (str(request.stage), resp.model_id)
        run = self._runs.setdefault(key, ModelRun(stage=request.stage, model_id=resp.model_id,
                                                  prompt_version=request.prompt_version,
                                                  input_tokens=0, output_tokens=0, latency_ms=0))
        run.calls += 1
        run.input_tokens = (run.input_tokens or 0) + (resp.input_tokens or 0)
        run.output_tokens = (run.output_tokens or 0) + (resp.output_tokens or 0)
        run.latency_ms = (run.latency_ms or 0) + (resp.latency_ms or 0)

    def _fail(self, model_id: str, reason: str, stage: str = "unknown") -> None:
        for (st, mid), run in self._runs.items():
            if mid == model_id and (stage == "unknown" or st == stage):
                run.failures.append(reason)
                return
