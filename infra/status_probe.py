"""A regional probe: one Lambda and a one-minute EventBridge rule.

The log group is kept for 14 days. A CloudWatch alarm counts failed
invocations. It has no action: the only topic is in us-east-1, and an
alarm action has to be in the alarm's own region.
"""

from __future__ import annotations

from pathlib import Path

from aws_cdk import ArnFormat, Duration, RemovalPolicy, Stack
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from constructs import Construct

from infra.status_data import TABLE_NAME

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
FUNCTION_NAME = "status-probe"


class StatusProbeStack(Stack):
    """Probe Lambda triggered every minute. ``ENDPOINTS`` is a comma-separated list.

    The function writes each observation to the ``probe-results`` replica in
    this stack's region. The table ARN is built from the table name, this
    stack's account, and that region, so the stack does not import the table
    and can be deployed on its own. Logs go to ``/aws/lambda/status-probe``
    and expire after 14 days. ``status-probe-errors`` is a Sum of Lambda
    ``Errors`` over five minutes, with a threshold of one. The alarm does
    not notify anyone.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        endpoints: str,
        **kwargs: object,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        log_group = logs.LogGroup(
            self,
            "ProbeLogs",
            log_group_name=f"/aws/lambda/{FUNCTION_NAME}",
            retention=logs.RetentionDays.TWO_WEEKS,
            removal_policy=RemovalPolicy.DESTROY,
        )
        table_region = self.region
        table_arn = self.format_arn(
            service="dynamodb",
            region=table_region,
            resource="table",
            resource_name=TABLE_NAME,
            arn_format=ArnFormat.SLASH_RESOURCE_NAME,
        )
        self.probe = lambda_.Function(
            self,
            "Probe",
            function_name=FUNCTION_NAME,
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="probe.handler.handler",
            code=lambda_.Code.from_asset(str(SRC_DIR), exclude=["**/__pycache__/**", "**/*.pyc"]),
            timeout=Duration.seconds(20),
            memory_size=128,
            environment={
                "ENDPOINTS": endpoints,
                "TABLE_NAME": TABLE_NAME,
                "TABLE_REGION": table_region,
                # 1000 matches probe.checker.DEFAULT_LATENCY_THRESHOLD_MS.
                # This stack does not import that module.
                "LATENCY_THRESHOLD_MS": "1000",
            },
            log_group=log_group,
            description=(
                "GET each ENDPOINTS URL, return the observation, and write it to probe-results."
            ),
        )
        # PutItem covers a single observation. BatchWriteItem covers the rest.
        # The table uses an AWS owned key, so this role has no KMS grant.
        self.probe.add_to_role_policy(
            iam.PolicyStatement(
                sid="WriteProbeResults",
                actions=["dynamodb:PutItem", "dynamodb:BatchWriteItem"],
                resources=[table_arn],
            )
        )

        rule = events.Rule(
            self,
            "EveryMinute",
            schedule=events.Schedule.rate(Duration.minutes(1)),
            description="Run the HTTP probe once a minute.",
        )
        rule.add_target(targets.LambdaFunction(self.probe))

        # Errors counts failed invocations. A check that got a response is
        # stored and does not raise, so a down endpoint does not trip this.
        # There is no action. status-changes is in us-east-1, and CloudWatch
        # can only notify a topic in the alarm's own region. This stack does
        # not import that topic, including when the stack itself is us-east-1.
        cloudwatch.Alarm(
            self,
            "ProbeErrors",
            alarm_name=f"{FUNCTION_NAME}-errors",
            alarm_description="At least one status-probe invocation failed in five minutes.",
            metric=self.probe.metric_errors(period=Duration.minutes(5), statistic="Sum"),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
