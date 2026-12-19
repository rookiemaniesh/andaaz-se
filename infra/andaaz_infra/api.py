"""Api: Cognito user pool + HTTP API (`/api/*`) backed by one Lambda (andaaz/cloud/api.py)."""

from __future__ import annotations

import jsii
from aws_cdk import Duration, RemovalPolicy
from aws_cdk import aws_apigateway as apigw_v1
from aws_cdk import aws_apigatewayv2 as apigw
from aws_cdk import aws_apigatewayv2_authorizers as authorizers
from aws_cdk import aws_apigatewayv2_integrations as integrations
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_dynamodb as ddb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_stepfunctions as sfn
from constructs import Construct

from andaaz_infra.config import Settings
from andaaz_infra.pipeline import LOG_RETENTION, LambdaImage, image_function

# (method, path, auth) — must match the table in docs/ARCHITECTURE.md.
# "user": JWT authorizer. "public": no authorizer (the demo, and owner-or-demo routes where the
# handler itself validates the bearer token unless the recording is the public demo).
ROUTES: tuple[tuple[str, str, str], ...] = (
    ("GET", "/api/demo", "public"),
    ("GET", "/api/recordings", "user"),
    ("POST", "/api/recordings", "user"),
    ("POST", "/api/recordings/{rid}/runs", "user"),
    ("GET", "/api/recordings/{rid}/runs/{run}/status", "public"),
    ("GET", "/api/recordings/{rid}/runs/{run}/recipe", "public"),
    ("GET", "/api/recordings/{rid}/media", "public"),
    ("GET", "/api/recordings/{rid}/frames/{frame_id}", "public"),
)
START_RUN_ROUTE = "POST /api/recordings/{rid}/runs"


class Api(Construct):
    def __init__(self, scope: Construct, id: str, *, image: LambdaImage, bucket: s3.IBucket,
                 recordings: ddb.ITable, runs: ddb.ITable, state_machine: sfn.IStateMachine,
                 settings: Settings) -> None:
        super().__init__(scope, id)

        self.user_pool = cognito.UserPool(
            self, "Users",
            self_sign_up_enabled=True,
            sign_in_aliases=cognito.SignInAliases(email=True),
            auto_verify=cognito.AutoVerifiedAttrs(email=True),
            standard_attributes=cognito.StandardAttributes(
                email=cognito.StandardAttribute(required=True, mutable=True)),
            password_policy=cognito.PasswordPolicy(min_length=10, require_lowercase=True,
                                                   require_uppercase=True, require_digits=True,
                                                   require_symbols=True),
            account_recovery=cognito.AccountRecovery.EMAIL_ONLY,
            mfa=cognito.Mfa.OPTIONAL,
            mfa_second_factor=cognito.MfaSecondFactor(sms=False, otp=True),
            deletion_protection=True,
            removal_policy=RemovalPolicy.RETAIN,
        )
        self.client = self.user_pool.add_client(
            "Web",
            auth_flows=cognito.AuthFlow(user_srp=True),
            generate_secret=False,
            prevent_user_existence_errors=True,
            enable_token_revocation=True,
            access_token_validity=Duration.hours(1),
            id_token_validity=Duration.hours(1),
            refresh_token_validity=Duration.days(30),
        )

        self.function = image_function(
            self, "ApiFn", image, handler="andaaz.cloud.api.handler", memory_mb=1024,
            timeout=Duration.seconds(15), description="Andaaz Se HTTP API",
            environment={
                "DATA_BUCKET": bucket.bucket_name,
                "RECORDINGS_TABLE": recordings.table_name,
                "RUNS_TABLE": runs.table_name,
                "STATE_MACHINE_ARN": state_machine.state_machine_arn,
                "USER_POOL_ID": self.user_pool.user_pool_id,
                "USER_POOL_CLIENT_ID": self.client.user_pool_client_id,
                "DEMO_RECORDING_ID": settings.demo_recording_id,
                "DEMO_RUN_ID": settings.demo_run_id,
                "DEMO_TITLE": settings.demo_title,
                "UPLOAD_URL_TTL_SECONDS": "900",
            },
        )
        role = self.function.role
        assert role is not None
        role.add_to_principal_policy(iam.PolicyStatement(
            sid="ReadArtifactsAndMedia", actions=["s3:GetObject"], resources=[bucket.arn_for_objects("*")]))
        role.add_to_principal_policy(iam.PolicyStatement(
            sid="ListForNotFound", actions=["s3:ListBucket"], resources=[bucket.bucket_arn]))
        # Presigned PUT for originals, and the initial status.json of a run.
        role.add_to_principal_policy(iam.PolicyStatement(
            sid="WriteUploadsAndStatus", actions=["s3:PutObject"],
            resources=[bucket.arn_for_objects("*/media/original.*"),
                       bucket.arn_for_objects("*/runs/*/status.json")]))
        recordings.grant(self.function, "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem",
                         "dynamodb:Query")
        runs.grant(self.function, "dynamodb:GetItem", "dynamodb:UpdateItem")
        state_machine.grant_start_execution(self.function)

        access_logs = logs.LogGroup(self, "AccessLogs", retention=LOG_RETENTION,
                                    removal_policy=RemovalPolicy.DESTROY)
        self.http_api = apigw.HttpApi(self, "HttpApi", api_name="andaaz-se", create_default_stage=False,
                                      description="Andaaz Se API (served under /api/* through CloudFront)")
        self.stage = apigw.HttpStage(
            self, "DefaultStage", http_api=self.http_api, stage_name="$default", auto_deploy=True,
            throttle=apigw.ThrottleSettings(rate_limit=25, burst_limit=50),
            access_log_settings=_AccessLogs(access_logs),
            detailed_metrics_enabled=True,
        )
        integration = integrations.HttpLambdaIntegration("ApiIntegration", self.function)
        authorizer = authorizers.HttpUserPoolAuthorizer(
            "CognitoAuthorizer", self.user_pool, user_pool_clients=[self.client])
        self.routes: list[apigw.HttpRoute] = []
        for method, path, auth in ROUTES:
            self.routes += self.http_api.add_routes(
                path=path, methods=[apigw.HttpMethod(method)], integration=integration,
                authorizer=authorizer if auth == "user" else apigw.HttpNoneAuthorizer(),
            )
        # Starting a run costs Bedrock/Lambda time: throttle it hard at the edge.
        cfn_stage: apigw.CfnStage = self.stage.node.default_child  # type: ignore[assignment]
        cfn_stage.route_settings = {START_RUN_ROUTE: {"ThrottlingRateLimit": 1, "ThrottlingBurstLimit": 2}}
        for route in self.routes:
            cfn_stage.node.add_dependency(route)


@jsii.implements(apigw.IAccessLogSettings)
class _AccessLogs:
    """Access log settings for HttpStage (JSON, no auth headers or bodies)."""

    def __init__(self, log_group: logs.ILogGroup):
        self.destination = apigw.LogGroupLogDestination(log_group)
        self.format = apigw_v1.AccessLogFormat.custom(
            '{"requestId":"$context.requestId","ip":"$context.identity.sourceIp",'
            '"requestTime":"$context.requestTime","routeKey":"$context.routeKey",'
            '"status":"$context.status","latency":"$context.responseLatency",'
            '"integrationError":"$context.integrationErrorMessage",'
            '"authorizerError":"$context.authorizer.error","sub":"$context.authorizer.claims.sub"}'
        )
