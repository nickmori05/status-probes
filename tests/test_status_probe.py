"""Synthesized probe stack: env vars, the write policy, log retention, and the error alarm."""

from __future__ import annotations

import json

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Template
from infra.status_probe import StatusProbeStack

from probe.checker import DEFAULT_LATENCY_THRESHOLD_MS

ACCOUNT = "123456789012"
PROBE_REGIONS = ("us-west-2", "us-east-1", "eu-west-1")


def _stack(region: str, endpoints: str = "https://example.com") -> Template:
    app = cdk.App()
    stack = StatusProbeStack(
        app,
        f"StatusProbe-{region}",
        endpoints=endpoints,
        env=cdk.Environment(account=ACCOUNT, region=region),
    )
    return Template.from_stack(stack)


def _arn_text(value: object) -> str:
    """Render a synthesized ARN, filling the partition token with ``aws``."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(_arn_text(part) for part in value)
    if isinstance(value, dict) and set(value) == {"Fn::Join"}:
        separator, parts = value["Fn::Join"]
        return separator.join(
            "aws" if part == {"Ref": "AWS::Partition"} else _arn_text(part) for part in parts
        )
    raise AssertionError(f"unexpected ARN shape: {value!r}")


def _statements(template: Template) -> list[dict[str, object]]:
    policies = template.find_resources("AWS::IAM::Policy")
    assert len(policies) == 1
    document = next(iter(policies.values()))["Properties"]["PolicyDocument"]
    statement = document["Statement"]
    if isinstance(statement, dict):
        return [statement]
    return list(statement)


@pytest.mark.parametrize("region", PROBE_REGIONS)
def test_probe_writes_the_replica_in_its_own_region(region: str) -> None:
    template = _stack(region, endpoints="https://example.com,https://example.org")

    functions = template.find_resources("AWS::Lambda::Function")
    assert len(functions) == 1
    variables = next(iter(functions.values()))["Properties"]["Environment"]["Variables"]
    assert variables == {
        "ENDPOINTS": "https://example.com,https://example.org",
        "TABLE_NAME": "probe-results",
        "TABLE_REGION": region,
        "LATENCY_THRESHOLD_MS": "1000",
    }
    assert float(variables["LATENCY_THRESHOLD_MS"]) == DEFAULT_LATENCY_THRESHOLD_MS

    statements = _statements(template)
    assert len(statements) == 1
    statement = statements[0]
    assert statement["Effect"] == "Allow"
    assert statement["Sid"] == "WriteProbeResults"
    assert sorted(statement["Action"]) == ["dynamodb:BatchWriteItem", "dynamodb:PutItem"]
    assert _arn_text(statement["Resource"]) == (
        f"arn:aws:dynamodb:{region}:{ACCOUNT}:table/probe-results"
    )
    assert "ImportValue" not in json.dumps(template.to_json())


@pytest.mark.parametrize("region", PROBE_REGIONS)
def test_probe_logs_expire_after_two_weeks(region: str) -> None:
    template = _stack(region)
    groups = template.find_resources("AWS::Logs::LogGroup")
    assert len(groups) == 1
    log_id, group = next(iter(groups.items()))
    assert group["Properties"]["LogGroupName"] == "/aws/lambda/status-probe"
    assert group["Properties"]["RetentionInDays"] == 14
    assert group["DeletionPolicy"] == "Delete"
    assert group["UpdateReplacePolicy"] == "Delete"

    function = next(iter(template.find_resources("AWS::Lambda::Function").values()))
    assert function["Properties"]["LoggingConfig"] == {"LogGroup": {"Ref": log_id}}
    assert template.find_resources("Custom::LogRetention") == {}


@pytest.mark.parametrize("region", PROBE_REGIONS)
def test_probe_error_alarm_has_no_action(region: str) -> None:
    template = _stack(region)
    alarms = template.find_resources("AWS::CloudWatch::Alarm")
    assert len(alarms) == 1
    props = next(iter(alarms.values()))["Properties"]
    function_id = next(iter(template.find_resources("AWS::Lambda::Function")))
    assert props["AlarmName"] == "status-probe-errors"
    assert props["AlarmDescription"] == (
        "At least one status-probe invocation failed in five minutes."
    )
    assert props["Namespace"] == "AWS/Lambda"
    assert props["MetricName"] == "Errors"
    assert props["Statistic"] == "Sum"
    assert props["Period"] == 300
    assert props["EvaluationPeriods"] == 1
    assert props["Threshold"] == 1
    assert props["ComparisonOperator"] == "GreaterThanOrEqualToThreshold"
    assert props["TreatMissingData"] == "notBreaching"
    assert props["Dimensions"] == [{"Name": "FunctionName", "Value": {"Ref": function_id}}]
    assert "AlarmActions" not in props
    assert "OKActions" not in props
    assert "InsufficientDataActions" not in props
    assert template.find_resources("AWS::SNS::Topic") == {}
    assert template.find_resources("AWS::SNS::TopicPolicy") == {}


def test_probe_role_keeps_the_basic_execution_policy() -> None:
    template = _stack("us-west-2")
    roles = template.find_resources("AWS::IAM::Role")
    assert len(roles) == 1
    managed = next(iter(roles.values()))["Properties"]["ManagedPolicyArns"]
    assert len(managed) == 1
    assert _arn_text(managed[0]).endswith(":policy/service-role/AWSLambdaBasicExecutionRole")
