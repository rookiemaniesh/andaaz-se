"""Data: DynamoDB tables for recordings and runs (artifacts stay in S3)."""

from __future__ import annotations

from aws_cdk import RemovalPolicy
from aws_cdk import aws_dynamodb as ddb
from constructs import Construct


class Data(Construct):
    """``recordings``: pk ``recording_id``; GSI ``by_owner`` (``owner_sub``, ``created_at``).
    ``runs``: pk ``recording_id``, sk ``run_id`` (RunStatus fields + ``execution_arn``).
    Key names match andaaz/cloud/api.py and andaaz/cloud/status.py.
    """

    def __init__(self, scope: Construct, id: str) -> None:
        super().__init__(scope, id)
        common = dict(
            billing_mode=ddb.BillingMode.PAY_PER_REQUEST,
            point_in_time_recovery_specification=ddb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True),
            encryption=ddb.TableEncryption.AWS_MANAGED,
            removal_policy=RemovalPolicy.RETAIN,
        )
        self.recordings = ddb.Table(
            self, "Recordings",
            partition_key=ddb.Attribute(name="recording_id", type=ddb.AttributeType.STRING), **common)
        self.recordings.add_global_secondary_index(
            index_name="by_owner",
            partition_key=ddb.Attribute(name="owner_sub", type=ddb.AttributeType.STRING),
            sort_key=ddb.Attribute(name="created_at", type=ddb.AttributeType.STRING),
            projection_type=ddb.ProjectionType.INCLUDE,
            non_key_attributes=["title", "latest_run_id", "status"],
        )
        self.runs = ddb.Table(
            self, "Runs",
            partition_key=ddb.Attribute(name="recording_id", type=ddb.AttributeType.STRING),
            sort_key=ddb.Attribute(name="run_id", type=ddb.AttributeType.STRING), **common)
