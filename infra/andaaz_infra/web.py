"""Web: private S3 bucket for web/dist behind CloudFront (OAC), with /api/* on the same origin."""

from __future__ import annotations

from aws_cdk import Duration, Fn, RemovalPolicy, Stack
from aws_cdk import aws_apigatewayv2 as apigw
from aws_cdk import aws_cloudfront as cf
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_deployment as s3deploy
from constructs import Construct

from andaaz_infra.config import REPO_ROOT

WEB_DIST = REPO_ROOT / "web" / "dist"
# Local demo media is not ours to redistribute; the live demo streams from the data bucket via
# /api/demo + /api/recordings/{rid}/media (see infra/scripts/publish-demo.sh).
# Local demo media (footage we don't own) never ships with the site; the live demo streams from S3.
DIST_EXCLUDES = [
    "demo/*.mp4", "demo/*.jpg", "demo/*.jpeg", "demo/*.png", "demo/frames/*", "demo/frames", "**/*.mp4",
]

# SPA fallback on the default (S3) behaviour only, so /api/* errors stay JSON.
SPA_REWRITE = """
function handler(event) {
  var request = event.request;
  var uri = request.uri;
  var last = uri.substring(uri.lastIndexOf('/') + 1);
  if (last === '' || last.indexOf('.') === -1) {
    request.uri = '/index.html';
  }
  return request;
}
"""


def content_security_policy(region: str) -> str:
    s3_hosts = f"https://*.s3.{region}.amazonaws.com https://s3.{region}.amazonaws.com"
    return "; ".join([
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        f"img-src 'self' data: blob: {s3_hosts}",
        f"media-src 'self' blob: {s3_hosts}",
        f"connect-src 'self' {s3_hosts} https://cognito-idp.{region}.amazonaws.com",
        "font-src 'self' data:",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ])


class Web(Construct):
    def __init__(self, scope: Construct, id: str, *, http_api: apigw.HttpApi, log_bucket: s3.IBucket,
                 user_pool: cognito.IUserPool, user_pool_client: cognito.IUserPoolClient,
                 deploy_dist: bool | None = None) -> None:
        super().__init__(scope, id)
        region = Stack.of(self).region

        self.site_bucket = s3.Bucket(
            self, "Site",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
            server_access_logs_bucket=log_bucket,
            server_access_logs_prefix="s3/site/",
            removal_policy=RemovalPolicy.RETAIN,
        )

        headers = cf.ResponseHeadersPolicy(
            self, "SecurityHeaders",
            comment="Andaaz Se security headers",
            security_headers_behavior=cf.ResponseSecurityHeadersBehavior(
                content_security_policy=cf.ResponseHeadersContentSecurityPolicy(
                    content_security_policy=content_security_policy(region), override=True),
                content_type_options=cf.ResponseHeadersContentTypeOptions(override=True),
                frame_options=cf.ResponseHeadersFrameOptions(frame_option=cf.HeadersFrameOption.DENY,
                                                             override=True),
                referrer_policy=cf.ResponseHeadersReferrerPolicy(
                    referrer_policy=cf.HeadersReferrerPolicy.STRICT_ORIGIN_WHEN_CROSS_ORIGIN, override=True),
                strict_transport_security=cf.ResponseHeadersStrictTransportSecurity(
                    access_control_max_age=Duration.days(365), include_subdomains=True, override=True),
                xss_protection=cf.ResponseHeadersXSSProtection(protection=True, mode_block=True,
                                                               override=True),
            ),
        )
        # API responses are per-user and no-store; the Authorization header is part of the key so
        # CloudFront forwards it, and the 1 s max TTL means nothing is effectively shared.
        api_cache = cf.CachePolicy(
            self, "ApiCachePolicy", comment="Andaaz Se /api/* (pass-through)",
            default_ttl=Duration.seconds(0), min_ttl=Duration.seconds(0), max_ttl=Duration.seconds(1),
            header_behavior=cf.CacheHeaderBehavior.allow_list("Authorization"),
            query_string_behavior=cf.CacheQueryStringBehavior.all(),
            cookie_behavior=cf.CacheCookieBehavior.none(),
            enable_accept_encoding_gzip=True, enable_accept_encoding_brotli=True,
        )
        api_domain = Fn.select(2, Fn.split("/", http_api.api_endpoint))

        self.distribution = cf.Distribution(
            self, "Distribution",
            comment="Andaaz Se web + /api",
            default_root_object="index.html",
            price_class=cf.PriceClass.PRICE_CLASS_200,  # includes India edge locations
            http_version=cf.HttpVersion.HTTP2_AND_3,
            enable_logging=True, log_bucket=log_bucket, log_file_prefix="cloudfront/",
            default_behavior=cf.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(self.site_bucket),
                viewer_protocol_policy=cf.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                cache_policy=cf.CachePolicy.CACHING_OPTIMIZED,
                response_headers_policy=headers,
                compress=True,
                function_associations=[cf.FunctionAssociation(
                    event_type=cf.FunctionEventType.VIEWER_REQUEST,
                    function=cf.Function(self, "SpaRewrite", code=cf.FunctionCode.from_inline(SPA_REWRITE),
                                         runtime=cf.FunctionRuntime.JS_2_0,
                                         comment="SPA fallback to /index.html"),
                )],
            ),
            additional_behaviors={
                "/api/*": cf.BehaviorOptions(
                    origin=origins.HttpOrigin(api_domain, protocol_policy=cf.OriginProtocolPolicy.HTTPS_ONLY,
                                              origin_ssl_protocols=[cf.OriginSslPolicy.TLS_V1_2]),
                    viewer_protocol_policy=cf.ViewerProtocolPolicy.HTTPS_ONLY,
                    allowed_methods=cf.AllowedMethods.ALLOW_ALL,
                    cache_policy=api_cache,
                    origin_request_policy=cf.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
                    response_headers_policy=headers,
                    compress=True,
                ),
            },
        )
        self.url = f"https://{self.distribution.distribution_domain_name}"

        # Runtime config for the SPA (fetch('/config.json')), so the build needs no stack outputs.
        sources = [s3deploy.Source.json_data("config.json", {
            "apiBase": "/api",
            "region": region,
            "userPoolId": user_pool.user_pool_id,
            "userPoolClientId": user_pool_client.user_pool_client_id,
        })]
        if deploy_dist is None:
            deploy_dist = (WEB_DIST / "index.html").exists()
        if deploy_dist:
            s3deploy.BucketDeployment(
                self, "DeployAssets", destination_bucket=self.site_bucket,
                sources=[s3deploy.Source.asset(str(WEB_DIST),
                                                exclude=["index.html", "config.json", *DIST_EXCLUDES])],
                cache_control=[s3deploy.CacheControl.from_string("public, max-age=31536000, immutable")],
                prune=False, memory_limit=512,
            )
            sources.append(s3deploy.Source.asset(str(WEB_DIST), exclude=["*", "!index.html"]))
        s3deploy.BucketDeployment(
            self, "DeployIndexAndConfig", destination_bucket=self.site_bucket, sources=sources,
            cache_control=[s3deploy.CacheControl.from_string("no-cache")],
            prune=False, memory_limit=512,
            distribution=self.distribution, distribution_paths=["/index.html", "/config.json"],
        )
