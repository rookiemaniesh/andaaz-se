"""HTTP API Lambda (API Gateway HTTP API, payload format 2.0), contract in docs/ARCHITECTURE.md.

Routes and auth:

| Route | Auth |
|---|---|
| ``GET /api/demo`` | public |
| ``GET``/``POST /api/recordings``, ``POST /api/recordings/{rid}/runs`` | user (JWT authorizer claims) |
| ``GET .../runs/{run}/status``, ``.../recipe``, ``.../media``, ``.../frames/{frame_id}`` | owner or demo |

"Owner or demo" routes have no API Gateway authorizer, because the demo recording must be readable
anonymously. For any other recording the handler requires ``Authorization: Bearer <Cognito access
token>``: it checks the token's issuer and client against this deployment's user pool and then
validates it with Cognito ``GetUser`` (signature, expiry, revocation) to obtain ``sub``. A recording
that exists but belongs to someone else returns 404, like one that does not exist.

Environment: ``DATA_BUCKET``, ``RECORDINGS_TABLE`` (GSI ``by_owner``: ``owner_sub`` + ``created_at``),
``RUNS_TABLE``, ``STATE_MACHINE_ARN``, ``USER_POOL_ID``, ``USER_POOL_CLIENT_ID``,
``DEMO_RECORDING_ID`` / ``DEMO_RUN_ID`` / ``DEMO_TITLE`` (optional), ``UPLOAD_URL_TTL_SECONDS``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import secrets
import time
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from functools import cache
from typing import Any

from andaaz.cloud.status import StatusWriter, now_iso, status_from_item
from andaaz.runtime import S3Store

log = logging.getLogger("andaaz.api")
log.setLevel(os.environ.get("ANDAAZ_LOG_LEVEL", "INFO"))

RID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
FRAME_ID = re.compile(r"^[A-Za-z0-9_:-][A-Za-z0-9_.:-]{0,199}$")
VIDEO_EXTENSIONS = {"mp4", "mov", "m4v", "webm", "mkv"}
CONTENT_TYPE_EXT = {"video/mp4": "mp4", "video/quicktime": "mov", "video/x-m4v": "m4v",
                    "video/webm": "webm", "video/x-matroska": "mkv"}
ACTIVE = {"queued", "running"}
STALE_RUN_SECONDS = 2 * 3600  # a run "in progress" for longer than this no longer blocks a new one
GET_URL_TTL = 900


class HttpError(Exception):
    def __init__(self, status: int, code: str, message: str = ""):
        super().__init__(message or code)
        self.status, self.code, self.message = status, code, message or code


# --------------------------------------------------------------------------- AWS clients


def _region() -> str:
    return os.environ.get("AWS_REGION", "us-east-1")


@cache
def _s3():
    import boto3

    return boto3.client("s3", region_name=_region())


@cache
def _s3_presign():
    """Regional virtual-hosted SigV4 URLs (no global-endpoint redirects for a fresh bucket)."""
    import boto3
    from botocore.config import Config

    return boto3.client("s3", region_name=_region(), endpoint_url=f"https://s3.{_region()}.amazonaws.com",
                        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))


@cache
def _ddb():
    import boto3

    return boto3.resource("dynamodb", region_name=_region())


@cache
def _sfn():
    import boto3

    return boto3.client("stepfunctions", region_name=_region())


@cache
def _cognito():
    import boto3

    return boto3.client("cognito-idp", region_name=_region())


def _bucket() -> str:
    return os.environ["DATA_BUCKET"]


def _recordings():
    return _ddb().Table(os.environ["RECORDINGS_TABLE"])


def _runs():
    return _ddb().Table(os.environ["RUNS_TABLE"])


def _store() -> S3Store:
    return S3Store(_bucket(), client=_s3())


# --------------------------------------------------------------------------- auth


def _authorizer_sub(event: dict[str, Any]) -> str | None:
    claims = (((event.get("requestContext") or {}).get("authorizer") or {}).get("jwt") or {}).get("claims")
    sub = (claims or {}).get("sub")
    return sub if isinstance(sub, str) and sub else None


def _jwt_payload(token: str) -> dict[str, Any]:
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError):
        raise HttpError(401, "unauthorized", "malformed token") from None


_token_cache: dict[str, tuple[str, float]] = {}


def _bearer_sub(event: dict[str, Any]) -> str | None:
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    auth = headers.get("authorization") or ""
    if not auth.lower().startswith("bearer "):
        return None
    token = auth[7:].strip()
    digest = hashlib.sha256(token.encode()).hexdigest()
    cached = _token_cache.get(digest)
    if cached and cached[1] > time.time():
        return cached[0]
    claims = _jwt_payload(token)
    pool, client = os.environ.get("USER_POOL_ID", ""), os.environ.get("USER_POOL_CLIENT_ID", "")
    issuer = f"https://cognito-idp.{_region()}.amazonaws.com/{pool}"
    if not pool or claims.get("iss") != issuer or claims.get("token_use") != "access" \
            or claims.get("client_id") != client:
        raise HttpError(401, "unauthorized", "token is not an access token for this app")
    try:
        user = _cognito().get_user(AccessToken=token)  # verifies signature, expiry and revocation
    except Exception as exc:
        code = getattr(exc, "response", {}).get("Error", {}).get("Code", type(exc).__name__)
        log.info("auth.rejected", extra={"aws_code": code})
        raise HttpError(401, "unauthorized", "token rejected") from None
    sub = next((a["Value"] for a in user.get("UserAttributes", []) if a.get("Name") == "sub"), None)
    if not sub:
        raise HttpError(401, "unauthorized", "token has no subject")
    if len(_token_cache) > 1000:
        _token_cache.clear()
    _token_cache[digest] = (sub, min(float(claims.get("exp", 0)), time.time() + 300))
    return sub


def _require_user(event: dict[str, Any]) -> str:
    sub = _authorizer_sub(event) or _bearer_sub(event)
    if not sub:
        raise HttpError(401, "unauthorized", "sign in required")
    return sub


def _demo_recording_id() -> str | None:
    return os.environ.get("DEMO_RECORDING_ID") or None


def _owned(rid: str, sub: str) -> dict[str, Any]:
    item = _recordings().get_item(Key={"recording_id": rid}).get("Item")
    if not item or item.get("owner_sub") != sub:
        raise HttpError(404, "not_found", "recording not found")
    return item


def _readable(event: dict[str, Any], rid: str) -> dict[str, Any] | None:
    """Recording row if the caller may read ``rid`` (owner, or anyone for the demo)."""
    if rid == _demo_recording_id():
        return _recordings().get_item(Key={"recording_id": rid}).get("Item")
    return _owned(rid, _require_user(event))


# --------------------------------------------------------------------------- helpers


def _json(status: int, body: Any, *, raw: str | None = None) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json", "cache-control": "no-store",
                    "x-content-type-options": "nosniff"},
        "body": raw if raw is not None else json.dumps(body, default=_default, ensure_ascii=False),
    }


def _default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return int(obj) if obj == obj.to_integral_value() else float(obj)
    raise TypeError(type(obj).__name__)


def _body(event: dict[str, Any]) -> dict[str, Any]:
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode()
    if len(raw) > 16_384:
        raise HttpError(413, "body_too_large")
    try:
        data = json.loads(raw or "{}")
    except json.JSONDecodeError:
        raise HttpError(400, "invalid_json") from None
    if not isinstance(data, dict):
        raise HttpError(400, "invalid_json", "expected a JSON object")
    return data


def _check_id(value: str, pattern: re.Pattern[str] = RID) -> str:
    if not pattern.match(value) or ".." in value:
        raise HttpError(400, "invalid_id")
    return value


def _presign_get(key: str) -> str:
    return _s3_presign().generate_presigned_url("get_object", Params={"Bucket": _bucket(), "Key": key},
                                                ExpiresIn=GET_URL_TTL)


def _exists(key: str) -> bool:
    return _store().exists(key)


# --------------------------------------------------------------------------- routes


def demo(event: dict[str, Any], **_: str) -> dict[str, Any]:
    rid = _demo_recording_id()
    if not rid:
        raise HttpError(404, "no_demo", "no demo recording is configured")
    run = os.environ.get("DEMO_RUN_ID")
    title = os.environ.get("DEMO_TITLE")
    if not run or not title:
        item = _recordings().get_item(Key={"recording_id": rid}).get("Item") or {}
        run = run or item.get("latest_run_id")
        title = title or item.get("title")
    if not run:
        raise HttpError(404, "no_demo", "the demo recording has no run")
    return _json(200, {"recording_id": rid, "run_id": run, "title": title or "Demo recording"})


def list_recordings(event: dict[str, Any], **_: str) -> dict[str, Any]:
    from boto3.dynamodb.conditions import Key

    sub = _require_user(event)
    out = _recordings().query(IndexName="by_owner", KeyConditionExpression=Key("owner_sub").eq(sub),
                              ScanIndexForward=False, Limit=100)
    return _json(200, [{"recording_id": i["recording_id"], "title": i.get("title"),
                        "created_at": i.get("created_at"), "latest_run_id": i.get("latest_run_id"),
                        "status": i.get("status", "created")} for i in out.get("Items", [])])


def _max_upload_bytes() -> int:
    return int(os.environ.get("MAX_UPLOAD_BYTES", str(500 * 1024 * 1024)))


def _too_large_message() -> str:
    return f"videos up to {_max_upload_bytes() // (1024 * 1024)} MB are supported"


def create_recording(event: dict[str, Any], **_: str) -> dict[str, Any]:
    sub = _require_user(event)
    data = _body(event)
    filename, content_type = data.get("filename"), data.get("content_type")
    title = data.get("title") or filename
    if not isinstance(filename, str) or not filename or len(filename) > 255:
        raise HttpError(400, "invalid_filename")
    if not isinstance(content_type, str) or not content_type.startswith("video/") or len(content_type) > 100:
        raise HttpError(400, "invalid_content_type", "content_type must be a video/* type")
    if not isinstance(title, str) or len(title) > 200:
        raise HttpError(400, "invalid_title")
    size = data.get("size_bytes")
    if size is not None and (isinstance(size, bool) or not isinstance(size, int) or size <= 0):
        raise HttpError(400, "invalid_size", "size_bytes must be a positive integer")
    if size is not None and size > _max_upload_bytes():
        raise HttpError(413, "too_large", _too_large_message())
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in VIDEO_EXTENSIONS:
        ext = CONTENT_TYPE_EXT.get(content_type.split(";")[0].strip().lower(), "")
    if not ext:
        raise HttpError(400, "unsupported_format", f"supported: {', '.join(sorted(VIDEO_EXTENSIONS))}")

    rid = f"rec-{secrets.token_hex(8)}"
    key = f"{rid}/media/original.{ext}"
    _recordings().put_item(Item={
        "recording_id": rid, "owner_sub": sub, "title": title.strip(), "filename": filename,
        "content_type": content_type, "original_key": key, "created_at": now_iso(), "status": "created",
    }, ConditionExpression="attribute_not_exists(recording_id)")
    ttl = int(os.environ.get("UPLOAD_URL_TTL_SECONDS", "900"))
    params: dict[str, Any] = {"Bucket": _bucket(), "Key": key, "ContentType": content_type}
    if size is not None:
        params["ContentLength"] = size  # signed: S3 rejects a body of any other size
    url = _s3_presign().generate_presigned_url("put_object", Params=params, ExpiresIn=ttl)
    log.info("recording.created", extra={"recording_id": rid})
    return _json(201, {"recording_id": rid,
                       "upload": {"url": url, "method": "PUT", "headers": {"Content-Type": content_type}}})


def _age_seconds(ts: str | None) -> float:
    if not ts:
        return float("inf")
    try:
        return (datetime.now(UTC) - datetime.fromisoformat(ts)).total_seconds()
    except ValueError:
        return float("inf")


def start_run(event: dict[str, Any], *, rid: str) -> dict[str, Any]:
    sub = _require_user(event)
    item = _owned(_check_id(rid), sub)
    key = item.get("original_key") or ""
    if not key or not _exists(key):
        raise HttpError(409, "upload_missing", "upload the video before starting a run")
    stored = _s3().head_object(Bucket=_bucket(), Key=key).get("ContentLength", 0)
    if stored > _max_upload_bytes():
        raise HttpError(413, "too_large", _too_large_message())
    latest = item.get("latest_run_id")
    if latest and item.get("status") in ACTIVE:
        run_item = _runs().get_item(Key={"recording_id": rid, "run_id": latest}).get("Item") or {}
        if run_item.get("status") in ACTIVE and _age_seconds(run_item.get("updated_at")) < STALE_RUN_SECONDS:
            raise HttpError(409, "run_in_progress", f"run {latest} is still in progress")

    run_id = f"run-{datetime.now(UTC):%Y%m%d%H%M%S}-{secrets.token_hex(3)}"
    _recordings().update_item(Key={"recording_id": rid},
                              UpdateExpression="SET latest_run_id = :r, #s = :s, updated_at = :u",
                              ExpressionAttributeNames={"#s": "status"},
                              ExpressionAttributeValues={":r": run_id, ":s": "queued", ":u": now_iso()})
    writer = StatusWriter(_store())
    writer.update(rid, run_id, status="queued", progress=0.0)
    try:
        out = _sfn().start_execution(
            stateMachineArn=os.environ["STATE_MACHINE_ARN"], name=f"{rid}-{run_id}"[:80],
            input=json.dumps({"recording_id": rid, "run_id": run_id, "source_key": key}))
    except Exception as exc:
        log.error("run.start_failed", extra={"recording_id": rid, "error_type": type(exc).__name__})
        writer.update(rid, run_id, status="failed", message="could not start the pipeline")
        raise HttpError(502, "start_failed", "could not start the pipeline") from None
    _runs().update_item(Key={"recording_id": rid, "run_id": run_id},
                        UpdateExpression="SET execution_arn = :a",
                        ExpressionAttributeValues={":a": out["executionArn"]})
    log.info("run.started", extra={"recording_id": rid, "run_id": run_id})
    return _json(202, {"run_id": run_id})


def run_status(event: dict[str, Any], *, rid: str, run: str) -> dict[str, Any]:
    _readable(event, _check_id(rid))
    item = _runs().get_item(Key={"recording_id": rid, "run_id": _check_id(run)}).get("Item")
    if item:
        return _json(200, status_from_item(item).model_dump(mode="json"))
    key = f"{rid}/runs/{run}/status.json"
    if _exists(key):
        return _json(200, None, raw=_store().get_bytes(key).decode())
    raise HttpError(404, "not_found", "run not found")


def recipe(event: dict[str, Any], *, rid: str, run: str) -> dict[str, Any]:
    _readable(event, _check_id(rid))
    key = f"{rid}/runs/{_check_id(run)}/recipe.json"
    if not _exists(key):
        raise HttpError(404, "not_ready", "no recipe for this run yet")
    return _json(200, None, raw=_store().get_bytes(key).decode())


def _duration_ms(rid: str, item: dict[str, Any] | None) -> int | None:
    if item and item.get("duration_ms") is not None:
        return int(item["duration_ms"])
    run = (item or {}).get("latest_run_id") or (os.environ.get("DEMO_RUN_ID")
                                                if rid == _demo_recording_id() else None)
    key = f"{rid}/runs/{run}/ingest.json"
    if run and _exists(key):
        return json.loads(_store().get_bytes(key)).get("payload", {}).get("duration_ms")
    return None


def _playable_key(rid: str, item: dict[str, Any] | None) -> str | None:
    """The browser-safe video: a transcoded working copy, else the original ingest accepted as-is."""
    working = f"{rid}/media/working.mp4"
    if _exists(working):
        return working
    run = (item or {}).get("latest_run_id") or (os.environ.get("DEMO_RUN_ID")
                                                if rid == _demo_recording_id() else None)
    ingest = f"{rid}/runs/{run}/ingest.json"
    if not (run and _exists(ingest)):
        return None
    ref = json.loads(_store().get_bytes(ingest)).get("payload", {}).get("working_ref") or ""
    key = ref.split("://", 1)[-1].split("/", 1)[-1] if "://" in ref else ref
    if key.startswith(f"{rid}/") and _exists(key):
        return key
    return None


def media(event: dict[str, Any], *, rid: str) -> dict[str, Any]:
    item = _readable(event, _check_id(rid))
    working = _playable_key(rid, item)
    if working is None:
        raise HttpError(404, "not_ready", "the video is not ready yet")
    poster = f"{rid}/media/poster.jpg"
    return _json(200, {"video_url": _presign_get(working),
                       "poster_url": _presign_get(poster) if _exists(poster) else None,
                       "duration_ms": _duration_ms(rid, item)})


def frame(event: dict[str, Any], *, rid: str, frame_id: str) -> dict[str, Any]:
    _readable(event, _check_id(rid))
    key = f"{rid}/media/frames/{_check_id(frame_id, FRAME_ID)}.jpg"
    if not _exists(key):
        raise HttpError(404, "not_found", "frame not found")
    return _json(200, {"url": _presign_get(key)})


_SEG = r"(?P<{}>[^/]+)"
ROUTES: list[tuple[str, re.Pattern[str], Callable[..., dict[str, Any]]]] = [
    ("GET", re.compile(r"^/api/demo$"), demo),
    ("GET", re.compile(r"^/api/recordings$"), list_recordings),
    ("POST", re.compile(r"^/api/recordings$"), create_recording),
    ("POST", re.compile(rf"^/api/recordings/{_SEG.format('rid')}/runs$"), start_run),
    ("GET", re.compile(rf"^/api/recordings/{_SEG.format('rid')}/runs/{_SEG.format('run')}/status$"),
     run_status),
    ("GET", re.compile(rf"^/api/recordings/{_SEG.format('rid')}/runs/{_SEG.format('run')}/recipe$"),
     recipe),
    ("GET", re.compile(rf"^/api/recordings/{_SEG.format('rid')}/media$"), media),
    ("GET", re.compile(rf"^/api/recordings/{_SEG.format('rid')}/frames/{_SEG.format('frame_id')}$"), frame),
]


def handler(event: dict[str, Any], _context: Any = None) -> dict[str, Any]:
    http = (event.get("requestContext") or {}).get("http") or {}
    method = (http.get("method") or "").upper()
    path = (event.get("rawPath") or http.get("path") or "").rstrip("/") or "/"
    allowed: list[str] = []
    for route_method, pattern, fn in ROUTES:
        match = pattern.match(path)
        if not match:
            continue
        if route_method != method:
            allowed.append(route_method)
            continue
        try:
            return fn(event, **match.groupdict())
        except HttpError as err:
            return _json(err.status, {"error": err.code, "message": err.message})
        except Exception:
            log.exception("api.unhandled", extra={"route": f"{method} {pattern.pattern}"})
            return _json(500, {"error": "internal", "message": "internal error"})
    if allowed:
        return _json(405, {"error": "method_not_allowed", "allowed": allowed})
    return _json(404, {"error": "not_found", "message": "no such route"})
