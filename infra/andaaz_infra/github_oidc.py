"""GitHub Actions OIDC provider + a deploy role usable only from the main branch of the repo.

The role can only assume the CDK bootstrap roles (deploy, file/image publishing, lookup), so
CloudFormation does the actual changes with the bootstrap execution role.
"""

from __future__ import annotations

from aws_cdk import CfnOutput, Duration, Stack
from aws_cdk import aws_iam as iam
from constructs import Construct

GITHUB_OIDC_URL = "https://token.actions.githubusercontent.com"
CDK_QUALIFIER = "hnb659fds"


class GithubOidcStack(Stack):
    def __init__(self, scope: Construct, id: str, *, repo: str, branch: str = "main",
                 existing_provider_arn: str | None = None, immutable_repo: str | None = None,
                 **kwargs) -> None:
        super().__init__(scope, id, **kwargs)
        if existing_provider_arn:
            provider_arn = existing_provider_arn
        else:
            provider = iam.OidcProviderNative(self, "GithubProvider", url=GITHUB_OIDC_URL,
                                              client_ids=["sts.amazonaws.com"])
            provider_arn = provider.oidc_provider_arn

        subject = f"repo:{repo}:ref:refs/heads/{branch}"
        # Repos using GitHub's immutable subject send "repo:<owner>@<id>/<name>@<id>:ref:...".
        subjects = [subject] + ([f"repo:{immutable_repo}:ref:refs/heads/{branch}"] if immutable_repo else [])
        self.role = iam.Role(
            self, "DeployRole",
            role_name="andaaz-se-github-deploy",
            description=f"GitHub Actions deploy for {subject}",
            max_session_duration=Duration.hours(1),
            assumed_by=iam.WebIdentityPrincipal(provider_arn, conditions={
                "StringEquals": {
                    "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
                    "token.actions.githubusercontent.com:sub": subjects if len(subjects) > 1 else subject,
                },
            }),
        )
        self.role.add_to_policy(iam.PolicyStatement(
            sid="AssumeCdkBootstrapRoles", actions=["sts:AssumeRole", "sts:TagSession"],
            resources=[f"arn:aws:iam::{self.account}:role/cdk-{CDK_QUALIFIER}-{kind}-role-{self.account}-{self.region}"
                       for kind in ("deploy", "file-publishing", "image-publishing", "lookup")],
        ))
        # Read-only lookups used by the deploy workflow (stack outputs for the web build).
        self.role.add_to_policy(iam.PolicyStatement(
            sid="ReadStackOutputs", actions=["cloudformation:DescribeStacks"],
            resources=[f"arn:aws:cloudformation:{self.region}:{self.account}:stack/AndaazSe/*"],
        ))
        CfnOutput(self, "DeployRoleArn", value=self.role.role_arn)
