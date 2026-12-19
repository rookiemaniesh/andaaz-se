"""Pipeline: one container image, one Lambda per stage, and the Step Functions workflow.

    Ingest → Parallel(Transcribe ∥ FrameIndex → Discovery) → Extraction → Requests
           → Map(Inspection, MaxConcurrency 4) → Verification → Resolution → Finalize

Every task gets the small state ``{recording_id, run_id, source_key}``; artifacts stay in S3.
Throttling and Lambda service errors retry with backoff; anything else is caught, recorded by
``mark_failed`` and ends the execution in ``RunFailed``. A failed inspection only skips that request.
"""

from __future__ import annotations

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as ddb
from aws_cdk import aws_ecr_assets as ecr_assets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_stepfunctions as sfn
from aws_cdk import aws_stepfunctions_tasks as tasks
from constructs import Construct

from andaaz_infra.config import (
    INSPECTION_MAX_CONCURRENCY,
    REPO_ROOT,
    STAGES,
    Settings,
    StageSpec,
    bedrock_resource_arns,
)

LOG_RETENTION = logs.RetentionDays.ONE_MONTH
LAMBDA_SERVICE_ERRORS = [
    "Lambda.ServiceException", "Lambda.AWSLambdaException", "Lambda.SdkClientException",
    "Lambda.ClientExecutionTimeoutException", "Lambda.TooManyRequestsException",
]


class LambdaImage(Construct):
    """The single image built from docker/Dockerfile.lambda (linux/amd64)."""

    def __init__(self, scope: Construct, id: str) -> None:
        super().__init__(scope, id)
        self.asset = ecr_assets.DockerImageAsset(
            self, "Asset", directory=str(REPO_ROOT), file="docker/Dockerfile.lambda",
            platform=ecr_assets.Platform.LINUX_AMD64,
        )

    def code(self, handler: str) -> lambda_.DockerImageCode:
        return lambda_.DockerImageCode.from_ecr(self.asset.repository, tag_or_digest=self.asset.image_tag,
                                                cmd=[handler])


def image_function(scope: Construct, id: str, image: LambdaImage, *, handler: str, memory_mb: int,
                   timeout: Duration, environment: dict[str, str], ephemeral=None,
                   description: str = "") -> lambda_.DockerImageFunction:
    log_group = logs.LogGroup(scope, f"{id}Logs", retention=LOG_RETENTION,
                              removal_policy=RemovalPolicy.DESTROY)
    return lambda_.DockerImageFunction(
        scope, id, code=image.code(handler), description=description,
        architecture=lambda_.Architecture.X86_64, memory_size=memory_mb, timeout=timeout,
        ephemeral_storage_size=ephemeral, environment=environment,
        tracing=lambda_.Tracing.ACTIVE, log_group=log_group,
        logging_format=lambda_.LoggingFormat.JSON,
        application_log_level_v2=lambda_.ApplicationLogLevel.INFO,
        system_log_level_v2=lambda_.SystemLogLevel.WARN,
        retry_attempts=0,  # Step Functions owns retries
    )


class Pipeline(Construct):
    def __init__(self, scope: Construct, id: str, *, image: LambdaImage, bucket: s3.IBucket,
                 recordings: ddb.ITable, runs: ddb.ITable, settings: Settings) -> None:
        super().__init__(scope, id)
        stack = Stack.of(self)
        env = {
            "DATA_BUCKET": bucket.bucket_name,
            "RECORDINGS_TABLE": recordings.table_name,
            "RUNS_TABLE": runs.table_name,
            "BEDROCK_REGION": stack.region,
            "ANDAAZ_MAX_INSPECTION_REQUESTS": str(settings.max_inspection_requests),
            "ANDAAZ_METRIC_NAMESPACE": "AndaazSe",
        }
        bedrock = iam.PolicyStatement(
            sid="InvokeBedrockModels",
            actions=["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
            resources=bedrock_resource_arns(stack.account, stack.region),
        )
        self.functions: dict[str, lambda_.DockerImageFunction] = {}
        for spec in STAGES:
            fn = image_function(
                self, _camel(spec.name), image, handler=spec.handler,
                memory_mb=min(spec.memory_mb, settings.max_memory_mb), timeout=spec.timeout,
                ephemeral=spec.ephemeral, environment=env, description=f"Andaaz Se pipeline: {spec.name}",
            )
            self._grant(fn, spec, bucket, recordings, runs, bedrock)
            self.functions[spec.name] = fn

        self.state_machine = self._state_machine()

    # ------------------------------------------------------------------ IAM

    @staticmethod
    def _grant(fn: lambda_.IFunction, spec: StageSpec, bucket: s3.IBucket, recordings: ddb.ITable,
               runs: ddb.ITable, bedrock: iam.PolicyStatement) -> None:
        role = fn.role
        assert role is not None
        # Artifacts and media: read/write objects in the data bucket only (no delete).
        role.add_to_principal_policy(iam.PolicyStatement(
            sid="ArtifactsReadWrite", actions=["s3:GetObject", "s3:PutObject", "s3:PutObjectTagging"],
            resources=[bucket.arn_for_objects("*")]))
        role.add_to_principal_policy(iam.PolicyStatement(
            sid="ArtifactsList", actions=["s3:ListBucket"], resources=[bucket.bucket_arn]))
        runs.grant(fn, "dynamodb:GetItem", "dynamodb:UpdateItem")
        recordings.grant(fn, "dynamodb:UpdateItem")
        if spec.bedrock:
            role.add_to_principal_policy(bedrock)
        if spec.transcribe:
            # StartTranscriptionJob has no resource type; constrain where results may be written.
            role.add_to_principal_policy(iam.PolicyStatement(
                sid="TranscribeStart", actions=["transcribe:StartTranscriptionJob"], resources=["*"],
                conditions={"StringEqualsIfExists": {"transcribe:OutputBucketName": bucket.bucket_name}}))
            stack = Stack.of(fn)
            role.add_to_principal_policy(iam.PolicyStatement(
                sid="TranscribeJobs",
                actions=["transcribe:GetTranscriptionJob", "transcribe:DeleteTranscriptionJob"],
                resources=[f"arn:aws:transcribe:{stack.region}:{stack.account}:transcription-job/*"]))

    # ------------------------------------------------------------------ workflow

    def _task(self, name: str, state_name: str, *, with_request: bool = False) -> tasks.LambdaInvoke:
        payload = {
            "recording_id": sfn.JsonPath.string_at("$.recording_id"),
            "run_id": sfn.JsonPath.string_at("$.run_id"),
        }
        if with_request:
            payload["request_id"] = sfn.JsonPath.string_at("$.request_id")
        else:
            payload["source_key"] = sfn.JsonPath.string_at("$.source_key")
        spec = next(s for s in STAGES if s.name == name)
        task = tasks.LambdaInvoke(
            self, state_name, state_name=state_name, lambda_function=self.functions[name],
            payload=sfn.TaskInput.from_object(payload), payload_response_only=True,
            retry_on_service_exceptions=False,
            result_path=sfn.JsonPath.DISCARD if with_request else f"$.results.{name}",
            task_timeout=sfn.Timeout.duration(spec.timeout.plus(Duration.minutes(1))),
        )
        task.add_retry(errors=LAMBDA_SERVICE_ERRORS, interval=Duration.seconds(5), max_attempts=4,
                       backoff_rate=2, jitter_strategy=sfn.JitterType.FULL)
        task.add_retry(errors=["RetryableStageError"], interval=Duration.seconds(20), max_attempts=4,
                       backoff_rate=2, jitter_strategy=sfn.JitterType.FULL)
        return task

    def _state_machine(self) -> sfn.StateMachine:
        mark_failed = tasks.LambdaInvoke(
            self, "MarkFailed", state_name="MarkFailed", lambda_function=self.functions["mark_failed"],
            payload=sfn.TaskInput.from_object({
                "recording_id": sfn.JsonPath.string_at("$.recording_id"),
                "run_id": sfn.JsonPath.string_at("$.run_id"),
                "error": sfn.JsonPath.object_at("$.error"),
            }),
            payload_response_only=True, result_path=sfn.JsonPath.DISCARD,
        )
        failed = mark_failed.next(sfn.Fail(self, "RunFailed", state_name="RunFailed",
                                           cause="A pipeline stage failed; see runs/<run>/status.json",
                                           error="AndaazStageFailed"))

        def guarded(state):
            state.add_catch(failed, errors=["States.ALL"], result_path="$.error")
            return state

        ingest = guarded(self._task("ingest", "Ingest"))
        media = guarded(sfn.Parallel(self, "TranscribeAndIndex", state_name="TranscribeAndIndex",
                                     result_path=sfn.JsonPath.DISCARD))
        media.branch(self._task("transcribe", "Transcribe"))
        media.branch(self._task("frame_index", "FrameIndex").next(self._task("discovery", "Discovery")))
        extraction = guarded(self._task("extraction", "Extraction"))
        requests = guarded(self._task("requests", "Requests"))

        inspect_map = guarded(sfn.Map(
            self, "InspectRequests", state_name="InspectRequests",
            items_path="$.results.requests.request_ids",
            max_concurrency=INSPECTION_MAX_CONCURRENCY,
            item_selector={
                "recording_id": sfn.JsonPath.string_at("$.recording_id"),
                "run_id": sfn.JsonPath.string_at("$.run_id"),
                "request_id": sfn.JsonPath.string_at("$$.Map.Item.Value"),
            },
            result_path=sfn.JsonPath.DISCARD,
        ))
        inspect = self._task("inspection", "Inspect", with_request=True)
        # One failed request leaves it uninspected (verification reports it); the run continues.
        inspect.add_catch(sfn.Pass(self, "InspectionSkipped", state_name="InspectionSkipped"),
                          errors=["States.ALL"], result_path="$.error")
        inspect_map.item_processor(inspect)

        verification = guarded(self._task("verification", "Verification"))
        resolution = guarded(self._task("resolution", "Resolution"))
        finalize = guarded(self._task("finalize", "Finalize"))

        definition = (ingest.next(media).next(extraction).next(requests).next(inspect_map)
                      .next(verification).next(resolution).next(finalize)
                      .next(sfn.Succeed(self, "Done", state_name="Done")))

        log_group = logs.LogGroup(self, "StateMachineLogs", retention=LOG_RETENTION,
                                  removal_policy=RemovalPolicy.DESTROY,
                                  log_group_name=f"/aws/vendedlogs/states/{Stack.of(self).stack_name}-pipeline")
        return sfn.StateMachine(
            self, "StateMachine", definition_body=sfn.DefinitionBody.from_chainable(definition),
            state_machine_type=sfn.StateMachineType.STANDARD, timeout=Duration.hours(2),
            tracing_enabled=True,
            # Execution data is IDs and counts only (handlers never return payloads).
            logs=sfn.LogOptions(destination=log_group, level=sfn.LogLevel.ALL, include_execution_data=True),
            comment="Andaaz Se: narrated cooking video -> evidence-linked recipe",
        )


def _camel(name: str) -> str:
    return "".join(part.capitalize() for part in name.split("_")) + "Fn"
