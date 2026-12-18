from __future__ import annotations

import functools

import boto3
import pytest
from moto import mock_aws

BUCKET = "andaaz-test-data"
RECORDINGS = "andaaz-recordings"
RUNS = "andaaz-runs"


@pytest.fixture
def aws(monkeypatch, tmp_path):
    """Mocked S3 + DynamoDB shaped like the CDK stack (same keys and GSI)."""
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
                 "AWS_SESSION_TOKEN": "testing", "AWS_DEFAULT_REGION": "us-east-1",
                 "AWS_REGION": "us-east-1", "DATA_BUCKET": BUCKET, "RECORDINGS_TABLE": RECORDINGS,
                 "RUNS_TABLE": RUNS, "ANDAAZ_CACHE": str(tmp_path / "cache")}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        boto3.client("s3").create_bucket(Bucket=BUCKET)
        ddb = boto3.client("dynamodb")
        ddb.create_table(
            TableName=RECORDINGS, BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "recording_id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": a, "AttributeType": "S"}
                                  for a in ("recording_id", "owner_sub", "created_at")],
            GlobalSecondaryIndexes=[{"IndexName": "by_owner", "Projection": {"ProjectionType": "ALL"},
                                     "KeySchema": [{"AttributeName": "owner_sub", "KeyType": "HASH"},
                                                   {"AttributeName": "created_at", "KeyType": "RANGE"}]}],
        )
        ddb.create_table(
            TableName=RUNS, BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "recording_id", "KeyType": "HASH"},
                       {"AttributeName": "run_id", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "recording_id", "AttributeType": "S"},
                                  {"AttributeName": "run_id", "AttributeType": "S"}],
        )
        _clear_api_clients()
        yield boto3
        _clear_api_clients()


def _clear_api_clients():
    from andaaz.cloud import api

    for fn in (api._s3, api._s3_presign, api._ddb, api._sfn, api._cognito):
        if isinstance(fn, functools._lru_cache_wrapper):
            fn.cache_clear()
    api._token_cache.clear()
