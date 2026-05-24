"""AWS resource cleanup — run BEFORE submission to avoid ongoing charges.

WARNING: This permanently deletes all created resources.
Run:  python teardown.py
"""

from __future__ import annotations

import os
import boto3
from botocore.exceptions import ClientError

REGION = os.environ.get("AWS_REGION", "us-east-1")
ACCOUNT_ID = boto3.client("sts", region_name=REGION).get_caller_identity()["Account"]

PREFIX = "EnvMonitor"
TABLE_READINGS = f"{PREFIX}Readings"
TABLE_SETTINGS = f"{PREFIX}Settings"
TABLE_ALERTS = f"{PREFIX}Alerts"
LAMBDA_ROLE_NAME = f"{PREFIX}LambdaRole"
LAMBDA_INGEST = "env-monitor-ingest"
LAMBDA_API = "env-monitor-api"
LAMBDA_NOTIFY = "env-monitor-notify"
THING_NAME = PREFIX
IOT_RULE_NAME = "EnvMonitorIngestRule"
IOT_POLICY_NAME = f"{PREFIX}DevicePolicy"
SNS_TOPIC_NAME = f"{PREFIX}Alerts"
COGNITO_DOMAIN_PREFIX = f"env-monitor-{ACCOUNT_ID[-6:]}"

session = boto3.Session(region_name=REGION)
ddb = session.client("dynamodb")
iam = session.client("iam")
lmb = session.client("lambda")
iot = session.client("iot")
sns = session.client("sns")
cognito = session.client("cognito-idp")
apigw = session.client("apigatewayv2")


def safe(fn, *a, **kw):
    try:
        fn(*a, **kw)
        return True
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code not in ("ResourceNotFoundException", "NoSuchEntityException",
                        "ResourceInUseException", "InvalidParameterException"):
            print(f"  ! {fn.__name__}: {exc}")
        return False


print("⚠️  Deleting all EnvMonitor AWS resources …\n")

# DynamoDB tables
for table in [TABLE_READINGS, TABLE_SETTINGS, TABLE_ALERTS]:
    if safe(ddb.delete_table, TableName=table):
        print(f"  ✓ Deleted DynamoDB table {table}")

# Lambda functions
for fn in [LAMBDA_INGEST, LAMBDA_API, LAMBDA_NOTIFY]:
    if safe(lmb.delete_function, FunctionName=fn):
        print(f"  ✓ Deleted Lambda {fn}")

# IAM role — detach policies first
try:
    attached = iam.list_attached_role_policies(RoleName=LAMBDA_ROLE_NAME)["AttachedPolicies"]
    for p in attached:
        iam.detach_role_policy(RoleName=LAMBDA_ROLE_NAME, PolicyArn=p["PolicyArn"])
    iam.delete_role(RoleName=LAMBDA_ROLE_NAME)
    print(f"  ✓ Deleted IAM role {LAMBDA_ROLE_NAME}")
except ClientError:
    pass

# IoT Rule
if safe(iot.delete_topic_rule, ruleName=IOT_RULE_NAME):
    print(f"  ✓ Deleted IoT Rule {IOT_RULE_NAME}")

# IoT Thing — detach principals first
try:
    principals = iot.list_thing_principals(thingName=THING_NAME).get("principals", [])
    for p in principals:
        iot.detach_thing_principal(thingName=THING_NAME, principal=p)
    iot.delete_thing(thingName=THING_NAME)
    print(f"  ✓ Deleted IoT Thing {THING_NAME}")
except ClientError:
    pass

# IoT Policy
if safe(iot.delete_policy, policyName=IOT_POLICY_NAME):
    print(f"  ✓ Deleted IoT Policy {IOT_POLICY_NAME}")

# SNS topic
try:
    topics = sns.list_topics()["Topics"]
    for t in topics:
        if SNS_TOPIC_NAME in t["TopicArn"]:
            sns.delete_topic(TopicArn=t["TopicArn"])
            print(f"  ✓ Deleted SNS topic {t['TopicArn']}")
except ClientError:
    pass

# API Gateway
try:
    apis = apigw.get_apis()["Items"]
    for api in apis:
        if "env-monitor" in api["Name"]:
            apigw.delete_api(ApiId=api["ApiId"])
            print(f"  ✓ Deleted API Gateway {api['Name']} ({api['ApiId']})")
except ClientError:
    pass

# Cognito User Pools
try:
    pools = cognito.list_user_pools(MaxResults=60)["UserPools"]
    for pool in pools:
        if PREFIX in pool["Name"]:
            try:
                cognito.delete_user_pool_domain(
                    Domain=COGNITO_DOMAIN_PREFIX, UserPoolId=pool["Id"]
                )
            except ClientError:
                pass
            cognito.delete_user_pool(UserPoolId=pool["Id"])
            print(f"  ✓ Deleted Cognito User Pool {pool['Name']} ({pool['Id']})")
except ClientError:
    pass

print("\n✅ Teardown complete. Check the AWS Billing Dashboard to confirm no charges.")
