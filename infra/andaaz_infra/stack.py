"""The application stack: storage, data, pipeline, API, web and observability constructs.

One stack keeps cross-references simple (no export locks) for a single-account deployment.
"""

from __future__ import annotations

from aws_cdk import CfnOutput, Stack
from constructs import Construct

from andaaz_infra.api import Api
from andaaz_infra.data import Data
from andaaz_infra.nag import suppress_app_stack
from andaaz_infra.observability import Observability
from andaaz_infra.pipeline import LambdaImage, Pipeline
from andaaz_infra.storage import Storage
from andaaz_infra.web import Web


class AndaazSeStack(Stack):
    def __init__(self, scope: Construct, id: str, *, settings, deploy_web_dist: bool | None = None,
                 **kwargs) -> None:
        super().__init__(scope, id, **kwargs)
        storage = Storage(self, "Storage")
        data = Data(self, "Data")
        image = LambdaImage(self, "Image")
        pipeline = Pipeline(self, "Pipeline", image=image, bucket=storage.data_bucket,
                            recordings=data.recordings, runs=data.runs, settings=settings)
        api = Api(self, "Api", image=image, bucket=storage.data_bucket, recordings=data.recordings,
                  runs=data.runs, state_machine=pipeline.state_machine, settings=settings)
        web = Web(self, "Web", http_api=api.http_api, log_bucket=storage.log_bucket,
                  user_pool=api.user_pool, user_pool_client=api.client, deploy_dist=deploy_web_dist)
        storage.allow_browser_uploads([web.url, *settings.web_dev_origins])
        Observability(self, "Observability", state_machine=pipeline.state_machine,
                      functions=pipeline.functions, api_function=api.function, http_api=api.http_api,
                      alert_email=settings.alert_email, budget_usd=settings.budget_usd)

        CfnOutput(self, "WebUrl", value=web.url)
        CfnOutput(self, "ApiEndpoint", value=api.http_api.api_endpoint)
        CfnOutput(self, "DataBucketName", value=storage.data_bucket.bucket_name)
        CfnOutput(self, "SiteBucketName", value=web.site_bucket.bucket_name)
        CfnOutput(self, "DistributionId", value=web.distribution.distribution_id)
        CfnOutput(self, "StateMachineArn", value=pipeline.state_machine.state_machine_arn)
        CfnOutput(self, "UserPoolId", value=api.user_pool.user_pool_id)
        CfnOutput(self, "UserPoolClientId", value=api.client.user_pool_client_id)
        CfnOutput(self, "RecordingsTableName", value=data.recordings.table_name)
        CfnOutput(self, "RunsTableName", value=data.runs.table_name)
        suppress_app_stack(self)
