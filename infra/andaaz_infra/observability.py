"""Observability: dashboard, alarms to an SNS topic, and a monthly AWS Budget."""

from __future__ import annotations

from aws_cdk import Duration, Stack
from aws_cdk import aws_apigatewayv2 as apigw
from aws_cdk import aws_budgets as budgets
from aws_cdk import aws_cloudwatch as cw
from aws_cdk import aws_cloudwatch_actions as cw_actions
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sns_subscriptions as subs
from aws_cdk import aws_stepfunctions as sfn
from constructs import Construct

FIVE_MIN = Duration.minutes(5)


class Observability(Construct):
    def __init__(self, scope: Construct, id: str, *, state_machine: sfn.StateMachine,
                 functions: dict[str, lambda_.IFunction], api_function: lambda_.IFunction,
                 http_api: apigw.HttpApi, alert_email: str | None, budget_usd: int) -> None:
        super().__init__(scope, id)
        stack = Stack.of(self)

        self.topic = sns.Topic(self, "Alerts", display_name="Andaaz Se alerts", enforce_ssl=True)
        if alert_email:
            self.topic.add_subscription(subs.EmailSubscription(alert_email))
        action = cw_actions.SnsAction(self.topic)

        def alarm(name: str, metric: cw.IMetric, threshold: float, description: str) -> cw.Alarm:
            a = cw.Alarm(self, name, metric=metric, threshold=threshold, evaluation_periods=1,
                         comparison_operator=cw.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
                         treat_missing_data=cw.TreatMissingData.NOT_BREACHING, alarm_description=description)
            a.add_alarm_action(action)
            return a

        all_fns = {**functions, "api": api_function}
        throttles = cw.MathExpression(
            expression="+".join(f"t{i}" for i in range(len(all_fns))),
            using_metrics={f"t{i}": fn.metric_throttles(period=FIVE_MIN, statistic="Sum")
                           for i, fn in enumerate(all_fns.values())},
            label="Lambda throttles (all functions)", period=FIVE_MIN)
        self.alarms = [
            alarm("PipelineFailed", state_machine.metric_failed(period=FIVE_MIN, statistic="Sum"), 1,
                  "A pipeline execution failed (see runs/<run>/status.json and the state machine logs)."),
            alarm("PipelineTimedOut", state_machine.metric_timed_out(period=FIVE_MIN, statistic="Sum"), 1,
                  "A pipeline execution hit the 2 hour state machine timeout."),
            alarm("ApiServerErrors", http_api.metric_server_error(period=FIVE_MIN, statistic="Sum"), 5,
                  "The HTTP API returned 5xx responses."),
            alarm("LambdaThrottles", throttles, 5,
                  "Lambda throttling: the account concurrency limit (10) is being hit."),
        ]

        dash = cw.Dashboard(self, "Dashboard", dashboard_name=f"{stack.stack_name}-pipeline",
                            default_interval=Duration.hours(6))
        dash.add_widgets(cw.TextWidget(
            markdown="# Andaaz Se\nIngest → (Transcribe ∥ FrameIndex → Discovery) → Understand → Finalize. "
                     "Model usage comes from the handlers' EMF metrics (namespace `AndaazSe`).",
            width=24, height=2))
        dash.add_widgets(
            cw.GraphWidget(title="Executions", width=8, left=[
                state_machine.metric_started(period=FIVE_MIN, statistic="Sum"),
                state_machine.metric_succeeded(period=FIVE_MIN, statistic="Sum"),
                state_machine.metric_failed(period=FIVE_MIN, statistic="Sum"),
                state_machine.metric_timed_out(period=FIVE_MIN, statistic="Sum")]),
            cw.GraphWidget(title="Execution time (p50 / p90)", width=8, left=[
                state_machine.metric_time(period=FIVE_MIN, statistic="p50"),
                state_machine.metric_time(period=FIVE_MIN, statistic="p90")]),
            cw.AlarmStatusWidget(title="Alarms", width=8, alarms=self.alarms),
        )
        dash.add_widgets(
            cw.GraphWidget(title="Stage errors", width=8,
                           left=[fn.metric_errors(period=FIVE_MIN, statistic="Sum", label=name)
                                 for name, fn in all_fns.items()]),
            cw.GraphWidget(title="Stage duration p90", width=8,
                           left=[fn.metric_duration(period=FIVE_MIN, statistic="p90", label=name)
                                 for name, fn in all_fns.items()]),
            cw.GraphWidget(title="Throttles / concurrency", width=8,
                           left=[fn.metric_throttles(period=FIVE_MIN, statistic="Sum", label=name)
                                 for name, fn in all_fns.items()],
                           right=[cw.Metric(namespace="AWS/Lambda", metric_name="ConcurrentExecutions",
                                            statistic="Maximum", period=FIVE_MIN,
                                            label="account concurrency (limit 10)")]),
        )

        def search(namespace_dims: str, metric: str, stat: str, label: str) -> cw.MathExpression:
            return cw.MathExpression(
                expression=f"SEARCH('{{{namespace_dims}}} MetricName=\"{metric}\"', '{stat}', 300)",
                label=label, period=FIVE_MIN, using_metrics={})

        dash.add_widgets(
            cw.GraphWidget(title="Bedrock invocations / throttles (AWS/Bedrock)", width=8, left=[
                search("AWS/Bedrock,ModelId", "Invocations", "Sum", "invocations"),
                search("AWS/Bedrock,ModelId", "InvocationThrottles", "Sum", "throttles")]),
            cw.GraphWidget(title="Tokens by stage (AndaazSe EMF)", width=8, left=[
                search("AndaazSe,Stage,ModelId", "InputTokens", "Sum", "input"),
                search("AndaazSe,Stage,ModelId", "OutputTokens", "Sum", "output")]),
            cw.GraphWidget(title="API requests / errors / latency", width=8, left=[
                http_api.metric_count(period=FIVE_MIN),
                http_api.metric_client_error(period=FIVE_MIN),
                http_api.metric_server_error(period=FIVE_MIN)],
                right=[http_api.metric_latency(period=FIVE_MIN, statistic="p90")]),
        )

        if alert_email:
            notify = [budgets.CfnBudget.SubscriberProperty(subscription_type="EMAIL", address=alert_email)]

            def notification(kind: str, amount: float):
                return budgets.CfnBudget.NotificationWithSubscribersProperty(
                    notification=budgets.CfnBudget.NotificationProperty(
                        comparison_operator="GREATER_THAN", notification_type=kind, threshold=amount,
                        threshold_type="ABSOLUTE_VALUE"),
                    subscribers=notify)

            budgets.CfnBudget(
                self, "MonthlyBudget",
                budget=budgets.CfnBudget.BudgetDataProperty(
                    budget_name=f"{stack.stack_name}-monthly", budget_type="COST", time_unit="MONTHLY",
                    budget_limit=budgets.CfnBudget.SpendProperty(amount=budget_usd, unit="USD")),
                notifications_with_subscribers=[
                    notification("ACTUAL", budget_usd / 2),
                    notification("ACTUAL", budget_usd),
                    notification("FORECASTED", budget_usd),
                ],
            )
