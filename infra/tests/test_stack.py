from __future__ import annotations

import json

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Annotations, Match, Template

from andaaz_infra.api import ROUTES
from andaaz_infra.config import BEDROCK_ROUTED_REGIONS, STAGES, bedrock_profiles, model_sets
from app import build

ACCOUNT = "377131740527"


@pytest.fixture(scope="module")
def stacks():
    app = cdk.App(context={"alertEmail": "alerts@example.com", "skipWebDist": "true"})
    main, oidc = build(app)
    return app, main, oidc, Template.from_stack(main), Template.from_stack(oidc)


@pytest.fixture(scope="module")
def tpl(stacks):
    return stacks[3]


def _statements(tpl: Template) -> list[dict]:
    out = []
    for policy in tpl.find_resources("AWS::IAM::Policy").values():
        out += policy["Properties"]["PolicyDocument"]["Statement"]
    return out


def _actions(st: dict) -> list[str]:
    return [st["Action"]] if isinstance(st["Action"], str) else st["Action"]


def _resources(st: dict) -> list:
    return [st["Resource"]] if not isinstance(st["Resource"], list) else st["Resource"]


def test_no_cdk_nag_errors(stacks):
    app, main, oidc, *_ = stacks
    for stack in (main, oidc):
        errors = Annotations.from_stack(stack).find_error("*", Match.string_like_regexp("AwsSolutions-.*"))
        assert errors == [], errors


def test_buckets_private_encrypted_tls(tpl):
    buckets = tpl.find_resources("AWS::S3::Bucket")
    assert len(buckets) == 3  # data, access logs, site
    for bucket in buckets.values():
        props = bucket["Properties"]
        assert props["PublicAccessBlockConfiguration"] == {
            "BlockPublicAcls": True, "BlockPublicPolicy": True, "IgnorePublicAcls": True,
            "RestrictPublicBuckets": True}
        sse = props["BucketEncryption"]["ServerSideEncryptionConfiguration"][0]
        assert sse["ServerSideEncryptionByDefault"]["SSEAlgorithm"] == "AES256"
    for policy in tpl.find_resources("AWS::S3::BucketPolicy").values():
        statements = policy["Properties"]["PolicyDocument"]["Statement"]
        assert any(s["Effect"] == "Deny"
                   and s["Condition"].get("Bool", {}).get("aws:SecureTransport") == "false"
                   for s in statements)
        assert not any(s["Effect"] == "Allow" and s.get("Principal") in ("*", {"AWS": "*"})
                       for s in statements)


def test_data_bucket_versioning_lifecycle_cors(tpl):
    tpl.has_resource_properties("AWS::S3::Bucket", {
        "VersioningConfiguration": {"Status": "Enabled"},
        "LifecycleConfiguration": {"Rules": Match.array_with([
            Match.object_like({"Id": "scratch-prefix", "Prefix": "tmp/", "ExpirationInDays": 7})])},
        "CorsConfiguration": {"CorsRules": [Match.object_like({
            "AllowedMethods": ["PUT", "GET", "HEAD"],
            "AllowedOrigins": Match.array_with(["http://localhost:5173"])})]},
    })


def test_tables_on_demand_with_pitr(tpl):
    tables = tpl.find_resources("AWS::DynamoDB::Table")
    assert len(tables) == 2
    for table in tables.values():
        props = table["Properties"]
        assert props["BillingMode"] == "PAY_PER_REQUEST"
        assert props["PointInTimeRecoverySpecification"]["PointInTimeRecoveryEnabled"] is True
    tpl.has_resource_properties("AWS::DynamoDB::Table", {
        "GlobalSecondaryIndexes": [Match.object_like({"IndexName": "by_owner"})]})


def test_lambdas_use_one_container_image(tpl):
    fns = tpl.find_resources("AWS::Lambda::Function")
    images = {}
    commands = set()
    for logical, fn in fns.items():
        props = fn["Properties"]
        if props.get("PackageType") != "Image":
            assert "CDKBucketDeployment" in logical  # CDK's own deployment helper only
            continue
        images[logical] = json.dumps(props["Code"]["ImageUri"], sort_keys=True)
        commands.add(props["ImageConfig"]["Command"][0])
        assert props["TracingConfig"] == {"Mode": "Active"}
        assert props["LoggingConfig"]["LogFormat"] == "JSON"
        assert props["Architectures"] == ["x86_64"]
    assert len(set(images.values())) == 1
    assert commands == {s.handler for s in STAGES} | {"andaaz.cloud.api.handler"}


def test_heavy_stages_sized_for_video(tpl):
    # Default is the new-account cap (3008 MB); raise with -c maxMemoryMb=10240 when allowed.
    tpl.has_resource_properties("AWS::Lambda::Function", {
        "ImageConfig": {"Command": ["andaaz.cloud.handlers.ingest"]},
        "MemorySize": 3008, "Timeout": 900, "EphemeralStorage": {"Size": 10240}})


def test_memory_cap_context():
    app = cdk.App(context={"maxMemoryMb": "3008", "skipWebDist": "true"})
    main, _ = build(app)
    for fn in Template.from_stack(main).find_resources("AWS::Lambda::Function").values():
        assert fn["Properties"].get("MemorySize", 128) <= 3008


def test_model_set_env_default_nova(tpl):
    tpl.has_resource_properties("AWS::Lambda::Function", {
        "ImageConfig": {"Command": ["andaaz.cloud.handlers.understand"]},
        "Environment": {"Variables": Match.object_like({"ANDAAZ_MODEL_SET": "nova"})}})


def test_invalid_model_set_rejected():
    with pytest.raises(ValueError, match="modelSet"):
        build(cdk.App(context={"modelSet": "gpt", "skipWebDist": "true"}))


def test_state_machine_shape(tpl):
    machines = tpl.find_resources("AWS::StepFunctions::StateMachine")
    assert len(machines) == 1
    props = next(iter(machines.values()))["Properties"]
    assert props["StateMachineType"] == "STANDARD"
    assert props["TracingConfiguration"] == {"Enabled": True}
    assert props["LoggingConfiguration"]["Level"] == "ALL"
    body = "".join(p if isinstance(p, str) else "<ref>" for p in props["DefinitionString"]["Fn::Join"][1])
    for state in ("Ingest", "TranscribeAndIndex", "Transcribe", "FrameIndex", "Discovery", "Understand",
                  "Finalize", "MarkFailed", "RunFailed"):
        assert f'"{state}"' in body, state
    assert '"RetryableStageError"' in body and '"Lambda.TooManyRequestsException"' in body
    # any Map state must respect the account's 10-concurrent-Lambda limit
    for chunk in body.split('"Type":"Map"')[1:]:
        assert '"MaxConcurrency":' in chunk
        value = int(chunk.split('"MaxConcurrency":')[1].split(",")[0].split("}")[0])
        assert value <= 4


def test_bedrock_policy_scoped(tpl):
    bedrock = [s for s in _statements(tpl) if any(a.startswith("bedrock:") for a in _actions(s))]
    assert bedrock, "no Bedrock statements"
    expected = set()
    for model_id in bedrock_profiles():
        base = model_id.split(".", 1)[1]
        expected.add(f"arn:aws:bedrock:us-east-1:{ACCOUNT}:inference-profile/{model_id}")
        expected |= {f"arn:aws:bedrock:{r}::foundation-model/{base}" for r in BEDROCK_ROUTED_REGIONS}
    for st in bedrock:
        assert set(_actions(st)) == {"bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"}
        resources = _resources(st)
        assert "*" not in resources and all(isinstance(r, str) and "*" not in r for r in resources)
        assert set(resources) == expected


def test_bedrock_covers_both_model_sets():
    every = {m for models in model_sets().values() for m in models.values()}
    assert every <= set(bedrock_profiles())
    assert {"us.amazon.nova-2-lite-v1:0", "us.amazon.nova-pro-v1:0", "us.twelvelabs.pegasus-1-5-v1:0",
            "us.anthropic.claude-opus-4-6-v1"} <= every


def test_no_admin_or_star_actions(tpl):
    for st in _statements(tpl):
        assert not any(a == "*" or a.endswith(":*") for a in _actions(st)), st


def test_api_routes_and_auth(tpl):
    routes = tpl.find_resources("AWS::ApiGatewayV2::Route")
    by_key = {r["Properties"]["RouteKey"]: r["Properties"] for r in routes.values()}
    assert set(by_key) == {f"{m} {p}" for m, p, _ in ROUTES}
    for method, path, auth in ROUTES:
        props = by_key[f"{method} {path}"]
        if auth == "user":
            assert props["AuthorizationType"] == "JWT"
        else:
            assert props.get("AuthorizationType", "NONE") == "NONE"
    tpl.has_resource_properties("AWS::ApiGatewayV2::Stage", {
        "StageName": "$default",
        "DefaultRouteSettings": Match.object_like({"ThrottlingRateLimit": 25}),
        "AccessLogSettings": Match.object_like({}),
        "RouteSettings": {"POST /api/recordings/{rid}/runs": Match.object_like({"ThrottlingRateLimit": 1})},
    })


def test_cloudfront_api_behaviour_and_oac(tpl):
    dist = next(iter(tpl.find_resources("AWS::CloudFront::Distribution").values()))
    cfg = dist["Properties"]["DistributionConfig"]
    behaviours = {b["PathPattern"]: b for b in cfg["CacheBehaviors"]}
    assert "/api/*" in behaviours
    api = behaviours["/api/*"]
    assert api["ViewerProtocolPolicy"] == "https-only"
    assert set(api["AllowedMethods"]) >= {"GET", "POST", "OPTIONS"}
    assert cfg["DefaultCacheBehavior"]["ViewerProtocolPolicy"] == "redirect-to-https"
    assert cfg["DefaultCacheBehavior"]["FunctionAssociations"][0]["EventType"] == "viewer-request"
    assert "ResponseHeadersPolicyId" in cfg["DefaultCacheBehavior"]
    s3_origin = next(o for o in cfg["Origins"] if "S3OriginConfig" in o)
    assert "OriginAccessControlId" in s3_origin
    tpl.resource_count_is("AWS::CloudFront::OriginAccessControl", 1)


def test_web_deploy_excludes_demo_media():
    from andaaz_infra.web import DIST_EXCLUDES

    assert "demo/*.mp4" in DIST_EXCLUDES and any(p.startswith("demo/frames") for p in DIST_EXCLUDES)


def test_observability(tpl):
    tpl.resource_count_is("AWS::CloudWatch::Dashboard", 1)
    assert len(tpl.find_resources("AWS::CloudWatch::Alarm")) >= 4
    tpl.has_resource_properties("AWS::Budgets::Budget", {
        "Budget": Match.object_like({"BudgetLimit": {"Amount": 50, "Unit": "USD"}, "TimeUnit": "MONTHLY"}),
        "NotificationsWithSubscribers": Match.array_with([
            Match.object_like({"Notification": Match.object_like(
                {"Threshold": t, "NotificationType": "ACTUAL"})}) for t in (25, 50)
        ]),
    })
    tpl.has_resource_properties("AWS::SNS::Subscription", {"Protocol": "email",
                                                           "Endpoint": "alerts@example.com"})


def test_github_oidc_role_restricted(stacks):
    oidc = stacks[4]
    oidc.has_resource_properties("AWS::IAM::OIDCProvider", {
        "Url": "https://token.actions.githubusercontent.com", "ClientIdList": ["sts.amazonaws.com"]})
    role = next(iter(oidc.find_resources("AWS::IAM::Role").values()))
    cond = role["Properties"]["AssumeRolePolicyDocument"]["Statement"][0]["Condition"]
    assert cond["StringEquals"]["token.actions.githubusercontent.com:sub"] == [
        "repo:rookiemaniesh/andaaz-se:ref:refs/heads/main",
        "repo:rookiemaniesh@156989437/andaaz-se@1500628592:ref:refs/heads/main",
    ]
    statements = _statements(oidc)
    assume = next(s for s in statements if "sts:AssumeRole" in _actions(s))
    assert all("cdk-hnb659fds-" in r for r in _resources(assume))
