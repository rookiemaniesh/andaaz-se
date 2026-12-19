"""Storage: the private data bucket (artifacts + media) and the access-log bucket."""

from __future__ import annotations

from aws_cdk import Duration, RemovalPolicy
from aws_cdk import aws_s3 as s3
from constructs import Construct

SCRATCH_PREFIX = "tmp/"
SCRATCH_TAG = ("andaaz:scratch", "true")


class Storage(Construct):
    """``data_bucket`` layout follows andaaz/runtime.py: ``<recording_id>/media/...`` and ``.../runs/...``.

    Scratch objects (Transcribe output, intermediate clips) go under ``tmp/`` or carry the tag
    ``andaaz:scratch=true``; both expire after 7 days.
    """

    def __init__(self, scope: Construct, id: str) -> None:
        super().__init__(scope, id)

        self.log_bucket = s3.Bucket(
            self, "AccessLogs",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            # CloudFront standard logs are delivered with an ACL grant to the log-delivery account.
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_PREFERRED,
            lifecycle_rules=[s3.LifecycleRule(id="expire-logs", expiration=Duration.days(90))],
            removal_policy=RemovalPolicy.RETAIN,
        )

        self.data_bucket = s3.Bucket(
            self, "Data",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            minimum_tls_version=1.2,
            versioned=True,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
            server_access_logs_bucket=self.log_bucket,
            server_access_logs_prefix="s3/data/",
            lifecycle_rules=[
                s3.LifecycleRule(id="scratch-prefix", prefix=SCRATCH_PREFIX, expiration=Duration.days(7),
                                 noncurrent_version_expiration=Duration.days(1)),
                s3.LifecycleRule(id="scratch-tag", tag_filters={SCRATCH_TAG[0]: SCRATCH_TAG[1]},
                                 expiration=Duration.days(7), noncurrent_version_expiration=Duration.days(1)),
                s3.LifecycleRule(id="old-versions", noncurrent_version_expiration=Duration.days(30),
                                 abort_incomplete_multipart_upload_after=Duration.days(1)),
            ],
            removal_policy=RemovalPolicy.RETAIN,
        )

    def allow_browser_uploads(self, origins: list[str]) -> None:
        """CORS for presigned PUT uploads and presigned GETs from the web origin(s) only."""
        self.data_bucket.add_cors_rule(
            allowed_methods=[s3.HttpMethods.PUT, s3.HttpMethods.GET, s3.HttpMethods.HEAD],
            allowed_origins=origins,
            allowed_headers=["Content-Type", "Range"],
            exposed_headers=["ETag", "Content-Length", "Content-Range"],
            max_age=3000,
        )
