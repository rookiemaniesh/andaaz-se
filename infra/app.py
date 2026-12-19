#!/usr/bin/env python3
"""CDK app for Andaaz Se. See infra/README.md for bootstrap/deploy commands and context values."""

from __future__ import annotations

import aws_cdk as cdk
from cdk_nag import AwsSolutionsChecks

from andaaz_infra.config import Settings
from andaaz_infra.github_oidc import GithubOidcStack
from andaaz_infra.nag import suppress_oidc_stack
from andaaz_infra.stack import AndaazSeStack


def build(app: cdk.App) -> tuple[AndaazSeStack, GithubOidcStack]:
    account = app.node.try_get_context("account") or "377131740527"
    env = cdk.Environment(account=account, region="us-east-1")
    settings = Settings.from_context(app)
    skip = str(app.node.try_get_context("skipWebDist") or "").lower() in {"1", "true", "yes"}
    main = AndaazSeStack(app, "AndaazSe", env=env, settings=settings,
                         deploy_web_dist=False if skip else None,
                         description="Andaaz Se: narrated cooking video -> evidence-linked recipe")
    oidc = GithubOidcStack(app, "AndaazSeGithubOidc", env=env, repo=settings.github_repo,
                           branch=settings.github_branch,
                           immutable_repo=app.node.try_get_context("githubImmutableRepo")
                           or "rookiemaniesh@156989437/andaaz-se@1500628592",
                           existing_provider_arn=app.node.try_get_context("githubOidcProviderArn"),
                           description="GitHub Actions OIDC deploy role for Andaaz Se")
    suppress_oidc_stack(oidc)
    for stack in (main, oidc):
        cdk.Tags.of(stack).add("project", "andaaz-se")
    cdk.Aspects.of(app).add(AwsSolutionsChecks(verbose=True))
    return main, oidc


if __name__ == "__main__":
    app = cdk.App()
    build(app)
    app.synth()
