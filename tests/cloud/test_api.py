from __future__ import annotations

import json
from urllib.parse import urlparse

import boto3
import pytest
from conftest import BUCKET, RECORDINGS, RUNS

from andaaz.cloud import api


def _event(method: str, path: str, *, sub: str | None = None, token: str | None = None,
           body: dict | None = None) -> dict:
    ctx: dict = {"http": {"method": method, "path": path}}
    if sub:
        ctx["authorizer"] = {"jwt": {"claims": {"sub": sub}, "scopes": None}}
    headers = {"authorization": f"Bearer {token}"} if token else {}
    return {"version": "2.0", "rawPath": path, "requestContext": ctx, "headers": headers,
            "body": json.dumps(body) if body is not None else None, "isBase64Encoded": False}


def call(method: str, path: str, **kw) -> tuple[int, object]:
    resp = api.handler(_event(method, path, **kw))
    assert resp["headers"]["content-type"] == "application/json"
    return resp["statusCode"], json.loads(resp["body"]) if resp["body"] else None


@pytest.fixture
def env(aws, monkeypatch):
    sfn = boto3.client("stepfunctions")
    arn = sfn.create_state_machine(
        name="andaaz-pipeline", roleArn="arn:aws:iam::123456789012:role/sfn",
        definition=json.dumps({"StartAt": "Done", "States": {"Done": {"Type": "Succeed"}}}),
    )["stateMachineArn"]
    idp = boto3.client("cognito-idp")
    pool = idp.create_user_pool(PoolName="andaaz")["UserPool"]["Id"]
    client = idp.create_user_pool_client(UserPoolId=pool, ClientName="web",
                                         ExplicitAuthFlows=["ALLOW_USER_PASSWORD_AUTH",
                                                            "ALLOW_REFRESH_TOKEN_AUTH"])
    client_id = client["UserPoolClient"]["ClientId"]
    monkeypatch.setenv("STATE_MACHINE_ARN", arn)
    monkeypatch.setenv("USER_POOL_ID", pool)
    monkeypatch.setenv("USER_POOL_CLIENT_ID", client_id)
    for var in ("DEMO_RECORDING_ID", "DEMO_RUN_ID", "DEMO_TITLE"):
        monkeypatch.delenv(var, raising=False)

    def login(username: str) -> tuple[str, str]:
        idp.admin_create_user(UserPoolId=pool, Username=username, TemporaryPassword="Temp-pass-123!",
                              MessageAction="SUPPRESS")
        idp.admin_set_user_password(UserPoolId=pool, Username=username, Password="Real-pass-123!",
                                    Permanent=True)
        auth = idp.initiate_auth(ClientId=client_id, AuthFlow="USER_PASSWORD_AUTH",
                                 AuthParameters={"USERNAME": username, "PASSWORD": "Real-pass-123!"})
        token = auth["AuthenticationResult"]["AccessToken"]
        attrs = idp.get_user(AccessToken=token)["UserAttributes"]
        return token, next(a["Value"] for a in attrs if a["Name"] == "sub")

    return {"sfn": sfn, "arn": arn, "login": login}


def _create(sub: str, **body) -> dict:
    payload = {"title": "Gajar halwa", "filename": "halwa.MP4", "content_type": "video/mp4", **body}
    status, out = call("POST", "/api/recordings", sub=sub, body=payload)
    assert status == 201, out
    return out


def _upload(rid: str, ext: str = "mp4") -> None:
    boto3.client("s3").put_object(Bucket=BUCKET, Key=f"{rid}/media/original.{ext}", Body=b"video")


def test_routes_and_methods(env):
    assert call("GET", "/api/nope")[0] == 404
    status, out = call("DELETE", "/api/recordings")
    assert status == 405 and set(out["allowed"]) == {"GET", "POST"}


def test_demo_route(env, monkeypatch):
    status, out = call("GET", "/api/demo")
    assert status == 404 and out["error"] == "no_demo"
    monkeypatch.setenv("DEMO_RECORDING_ID", "rec-demo")
    monkeypatch.setenv("DEMO_RUN_ID", "run-demo")
    monkeypatch.setenv("DEMO_TITLE", "Dadi's gajar halwa")
    assert call("GET", "/api/demo") == (200, {"recording_id": "rec-demo", "run_id": "run-demo",
                                              "title": "Dadi's gajar halwa"})


def test_create_recording_presigns_regional_put(env):
    out = _create("user-a")
    rid = out["recording_id"]
    assert rid.startswith("rec-")
    upload = out["upload"]
    assert upload["method"] == "PUT" and upload["headers"] == {"Content-Type": "video/mp4"}
    url = urlparse(upload["url"])
    assert url.hostname == f"{BUCKET}.s3.us-east-1.amazonaws.com"
    assert url.path == f"/{rid}/media/original.mp4" and "X-Amz-Signature" in url.query
    item = boto3.resource("dynamodb").Table(RECORDINGS).get_item(Key={"recording_id": rid})["Item"]
    assert item["owner_sub"] == "user-a" and item["status"] == "created"


@pytest.mark.parametrize("body,code", [
    ({"content_type": "image/png"}, "invalid_content_type"),
    ({"filename": "notes.txt", "content_type": "video/x-unknown"}, "unsupported_format"),
    ({"filename": ""}, "invalid_filename"),
])
def test_create_recording_validation(env, body, code):
    payload = {"title": "t", "filename": "a.mp4", "content_type": "video/mp4", **body}
    status, out = call("POST", "/api/recordings", sub="user-a", body=payload)
    assert status == 400 and out["error"] == code


def test_user_routes_require_auth(env):
    assert call("GET", "/api/recordings")[0] == 401
    assert call("POST", "/api/recordings", body={})[0] == 401


def test_list_only_own_recordings(env):
    mine = _create("user-a")["recording_id"]
    _create("user-b")
    status, out = call("GET", "/api/recordings", sub="user-a")
    assert status == 200 and [r["recording_id"] for r in out] == [mine]
    assert out[0]["status"] == "created" and out[0]["latest_run_id"] is None


def test_start_run_lifecycle(env):
    rid = _create("user-a")["recording_id"]
    status, out = call("POST", f"/api/recordings/{rid}/runs", sub="user-a")
    assert status == 409 and out["error"] == "upload_missing"
    _upload(rid)
    assert call("POST", f"/api/recordings/{rid}/runs", sub="user-b")[0] == 404  # not the owner

    status, out = call("POST", f"/api/recordings/{rid}/runs", sub="user-a")
    assert status == 202
    run = out["run_id"]
    executions = env["sfn"].list_executions(stateMachineArn=env["arn"])["executions"]
    assert len(executions) == 1 and executions[0]["name"] == f"{rid}-{run}"
    desc = env["sfn"].describe_execution(executionArn=executions[0]["executionArn"])
    assert json.loads(desc["input"]) == {"recording_id": rid, "run_id": run,
                                         "source_key": f"{rid}/media/original.mp4"}
    item = boto3.resource("dynamodb").Table(RUNS).get_item(Key={"recording_id": rid, "run_id": run})["Item"]
    assert item["status"] == "queued" and item["execution_arn"] == executions[0]["executionArn"]

    status, out = call("POST", f"/api/recordings/{rid}/runs", sub="user-a")
    assert status == 409 and out["error"] == "run_in_progress"

    status, out = call("GET", f"/api/recordings/{rid}/runs/{run}/status", sub="user-a")
    assert status == 200 and out["status"] == "queued" and out["run_id"] == run
    _, listed = call("GET", "/api/recordings", sub="user-a")
    assert listed[0]["latest_run_id"] == run and listed[0]["status"] == "queued"


def test_owner_or_demo_routes_with_bearer_token(env, monkeypatch):
    token_a, sub_a = env["login"]("cook@example.com")
    token_b, _ = env["login"]("other@example.com")
    rid = _create(sub_a)["recording_id"]
    _upload(rid)
    _, out = call("POST", f"/api/recordings/{rid}/runs", sub=sub_a)
    run = out["run_id"]
    path = f"/api/recordings/{rid}/runs/{run}/status"

    assert call("GET", path)[0] == 401  # anonymous, not the demo
    assert call("GET", path, token=token_a)[0] == 200
    assert call("GET", path, token=token_b)[0] == 404  # someone else's recording looks absent
    assert call("GET", path, token="not.a.jwt")[0] == 401

    monkeypatch.setenv("DEMO_RECORDING_ID", rid)
    assert call("GET", path)[0] == 200  # demo is public


def test_bearer_token_from_other_client_is_rejected(env, monkeypatch):
    token, _ = env["login"]("cook@example.com")
    monkeypatch.setenv("USER_POOL_CLIENT_ID", "some-other-client")
    rid = _create("x")["recording_id"]
    status, out = call("GET", f"/api/recordings/{rid}/media", token=token)
    assert status == 401 and out["error"] == "unauthorized"


def test_recipe_media_and_frames(env, monkeypatch):
    rid = _create("user-a")["recording_id"]
    s3 = boto3.client("s3")
    base = f"/api/recordings/{rid}"
    assert call("GET", f"{base}/runs/run-1/recipe", sub="user-a")[1]["error"] == "not_ready"
    s3.put_object(Bucket=BUCKET, Key=f"{rid}/runs/run-1/recipe.json",
                  Body=json.dumps({"recording_id": rid, "steps": []}).encode())
    assert call("GET", f"{base}/runs/run-1/recipe", sub="user-a") == (200, {"recording_id": rid, "steps": []})

    assert call("GET", f"{base}/media", sub="user-a")[0] == 404
    s3.put_object(Bucket=BUCKET, Key=f"{rid}/media/working.mp4", Body=b"v")
    boto3.resource("dynamodb").Table(RECORDINGS).update_item(
        Key={"recording_id": rid}, UpdateExpression="SET duration_ms = :d",
        ExpressionAttributeValues={":d": 61000})
    status, out = call("GET", f"{base}/media", sub="user-a")
    assert status == 200 and out["duration_ms"] == 61000 and out["poster_url"] is None
    assert urlparse(out["video_url"]).path == f"/{rid}/media/working.mp4"

    assert call("GET", f"{base}/frames/..", sub="user-a")[0] == 400
    assert call("GET", f"{base}/frames/f0001", sub="user-a")[0] == 404
    s3.put_object(Bucket=BUCKET, Key=f"{rid}/media/frames/f0001.jpg", Body=b"jpg")
    status, out = call("GET", f"{base}/frames/f0001", sub="user-a")
    assert status == 200 and urlparse(out["url"]).path == f"/{rid}/media/frames/f0001.jpg"


def test_demo_media_without_recording_row(env, monkeypatch):
    monkeypatch.setenv("DEMO_RECORDING_ID", "rec-demo")
    monkeypatch.setenv("DEMO_RUN_ID", "run-demo")
    s3 = boto3.client("s3")
    s3.put_object(Bucket=BUCKET, Key="rec-demo/media/working.mp4", Body=b"v")
    s3.put_object(Bucket=BUCKET, Key="rec-demo/media/poster.jpg", Body=b"p")
    s3.put_object(Bucket=BUCKET, Key="rec-demo/runs/run-demo/ingest.json",
                  Body=json.dumps({"payload": {"duration_ms": 90000}}).encode())
    status, out = call("GET", "/api/recordings/rec-demo/media")
    assert status == 200 and out["duration_ms"] == 90000 and out["poster_url"]


def test_media_uses_original_when_ingest_kept_it(env, monkeypatch):
    """H.264 uploads need no working copy: ingest's working_ref points at the original."""
    rid = _create("user-a")["recording_id"]
    s3 = boto3.client("s3")
    boto3.resource("dynamodb").Table(RECORDINGS).update_item(
        Key={"recording_id": rid}, UpdateExpression="SET latest_run_id = :r",
        ExpressionAttributeValues={":r": "run-1"})
    base = f"/api/recordings/{rid}"
    assert call("GET", f"{base}/media", sub="user-a")[0] == 404  # ingest not finished
    s3.put_object(Bucket=BUCKET, Key=f"{rid}/media/original.mp4", Body=b"v")
    s3.put_object(Bucket=BUCKET, Key=f"{rid}/runs/run-1/ingest.json", Body=json.dumps(
        {"payload": {"working_ref": f"{rid}/media/original.mp4", "duration_ms": 40000}}).encode())
    status, out = call("GET", f"{base}/media", sub="user-a")
    assert status == 200 and out["duration_ms"] == 40000
    assert urlparse(out["video_url"]).path == f"/{rid}/media/original.mp4"
    # A working_ref outside this recording is never served.
    s3.put_object(Bucket=BUCKET, Key=f"{rid}/runs/run-1/ingest.json", Body=json.dumps(
        {"payload": {"working_ref": "other-rec/media/original.mp4"}}).encode())
    assert call("GET", f"{base}/media", sub="user-a")[0] == 404


def test_upload_size_limits(env, monkeypatch):
    monkeypatch.setenv("MAX_UPLOAD_BYTES", "1000")
    assert call("POST", "/api/recordings", sub="user-a", body={
        "title": "t", "filename": "a.mp4", "content_type": "video/mp4", "size_bytes": 1001})[0] == 413
    assert call("POST", "/api/recordings", sub="user-a", body={
        "title": "t", "filename": "a.mp4", "content_type": "video/mp4", "size_bytes": "9"})[0] == 400
    out = _create("user-a", size_bytes=900)
    assert "content-length" in out["upload"]["url"].lower()
    # A stored object over the limit (e.g. an old unsigned upload) cannot start a run.
    rid = _create("user-a")["recording_id"]
    boto3.client("s3").put_object(Bucket=BUCKET, Key=f"{rid}/media/original.mp4", Body=b"x" * 1001)
    assert call("POST", f"/api/recordings/{rid}/runs", sub="user-a")[0] == 413
