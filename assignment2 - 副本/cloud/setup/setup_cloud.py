"""One-shot AWS infrastructure setup for Assignment 2.

Run once on your development machine (with AWS credentials configured):
    pip install boto3
    python setup_cloud.py

The script creates all required AWS resources in sequence and writes
the generated configuration to  ../../frontend/static/config.js
so the frontend can connect immediately after setup.

Resources created:
    • DynamoDB tables (EnvMonitorReadings, EnvMonitorSettings, EnvMonitorAlerts)
    • SNS topic  (EnvMonitorAlerts)
    • IAM role   (EnvMonitorLambdaRole)
    • Lambda functions (env-monitor-ingest, env-monitor-api, env-monitor-notify)
    • API Gateway HTTP API + Cognito JWT authorizer
    • IoT Core   Thing / Policy / Rule
    • Cognito    User Pool + App Client
"""

from __future__ import annotations

import io
import json
import os
import sys
import time
import zipfile
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

# ── Configuration ──────────────────────────────────────────────
REGION = os.environ.get("AWS_REGION", "us-east-1")
ACCOUNT_ID = boto3.client("sts").get_caller_identity()["Account"]

PREFIX = "EnvMonitor"
DEVICE_ID = "env-monitor-pi"
THING_NAME = "EnvMonitor"
IOT_ENDPOINT = "ak93cgfzdmukd-ats.iot.us-east-1.amazonaws.com"

TABLE_READINGS = f"{PREFIX}Readings"
TABLE_SETTINGS = f"{PREFIX}Settings"
TABLE_ALERTS = f"{PREFIX}Alerts"
SNS_TOPIC_NAME = f"{PREFIX}Alerts"
LAMBDA_ROLE_NAME = f"{PREFIX}LambdaRole"
LAMBDA_INGEST = "env-monitor-ingest"
LAMBDA_API = "env-monitor-api"
LAMBDA_NOTIFY = "env-monitor-notify"
API_NAME = "env-monitor-api"
USER_POOL_NAME = f"{PREFIX}UserPool"
APP_CLIENT_NAME = f"{PREFIX}WebApp"
COGNITO_DOMAIN_PREFIX = f"env-monitor-{ACCOUNT_ID[-6:]}"

BASE = Path(__file__).resolve().parent.parent  # cloud/
LAMBDA_DIR = BASE / "lambda"
FRONTEND_STATIC = BASE.parent.parent / "frontend" / "static"

print(f"Region: {REGION}  Account: {ACCOUNT_ID}")

# ── AWS clients ────────────────────────────────────────────────
session = boto3.Session(region_name=REGION)
ddb = session.client("dynamodb")
sns = session.client("sns")
iam = session.client("iam")
lmb = session.client("lambda")
apigw = session.client("apigatewayv2")
iot = session.client("iot")
cognito = session.client("cognito-idp")


# ── Helpers ────────────────────────────────────────────────────

def wait(seconds: float, msg: str = "") -> None:
    if msg:
        print(f"  ⏳ {msg} ({seconds:.0f}s) …")
    time.sleep(seconds)


def zip_lambda(src_dir: Path) -> bytes:
    """Package a Lambda source directory into a ZIP bytes object."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for py_file in src_dir.glob("*.py"):
            zf.write(py_file, py_file.name)
    return buf.getvalue()


def resource_arn(service: str, resource: str) -> str:
    return f"arn:aws:{service}:{REGION}:{ACCOUNT_ID}:{resource}"


# ── Step 1: DynamoDB tables ─────────────────────────────────────

def create_dynamodb_tables() -> None:
    print("\n[1/9] Creating DynamoDB tables …")
    tables = [
        {
            "TableName": TABLE_READINGS,
            "KeySchema": [
                {"AttributeName": "device_id", "KeyType": "HASH"},
                {"AttributeName": "timestamp", "KeyType": "RANGE"},
            ],
            "AttributeDefinitions": [
                {"AttributeName": "device_id", "AttributeType": "S"},
                {"AttributeName": "timestamp", "AttributeType": "S"},
            ],
            "BillingMode": "PAY_PER_REQUEST",
        },
        {
            "TableName": TABLE_SETTINGS,
            "KeySchema": [{"AttributeName": "device_id", "KeyType": "HASH"}],
            "AttributeDefinitions": [{"AttributeName": "device_id", "AttributeType": "S"}],
            "BillingMode": "PAY_PER_REQUEST",
        },
        {
            "TableName": TABLE_ALERTS,
            "KeySchema": [
                {"AttributeName": "device_id", "KeyType": "HASH"},
                {"AttributeName": "timestamp", "KeyType": "RANGE"},
            ],
            "AttributeDefinitions": [
                {"AttributeName": "device_id", "AttributeType": "S"},
                {"AttributeName": "timestamp", "AttributeType": "S"},
            ],
            "BillingMode": "PAY_PER_REQUEST",
        },
    ]
    for spec in tables:
        try:
            ddb.create_table(**spec)
            print(f"  ✓ Created {spec['TableName']}")
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceInUseException":
                print(f"  - {spec['TableName']} already exists, skipping")
            else:
                raise

    # Wait for ACTIVE
    waiter = ddb.get_waiter("table_exists")
    for name in [TABLE_READINGS, TABLE_SETTINGS, TABLE_ALERTS]:
        waiter.wait(TableName=name)
    print("  ✓ All tables ACTIVE")

    # Enable TTL on readings and alerts
    for name in [TABLE_READINGS, TABLE_ALERTS]:
        try:
            ddb.update_time_to_live(
                TableName=name,
                TimeToLiveSpecification={"Enabled": True, "AttributeName": "ttl"},
            )
            print(f"  ✓ TTL enabled on {name}")
        except ClientError:
            pass


# ── Step 2: SNS topic ───────────────────────────────────────────

def create_sns_topic() -> str:
    print("\n[2/9] Creating SNS topic …")
    resp = sns.create_topic(Name=SNS_TOPIC_NAME)
    arn = resp["TopicArn"]
    print(f"  ✓ SNS topic: {arn}")
    return arn


# ── Step 3: IAM role ────────────────────────────────────────────

def create_lambda_role() -> str:
    print("\n[3/9] Creating IAM role for Lambda …")
    trust = json.dumps({
        "Version": "2012-10-17",
        "Statement": [{
            "Effect": "Allow",
            "Principal": {"Service": "lambda.amazonaws.com"},
            "Action": "sts:AssumeRole",
        }],
    })
    try:
        resp = iam.create_role(RoleName=LAMBDA_ROLE_NAME, AssumeRolePolicyDocument=trust)
        role_arn = resp["Role"]["Arn"]
        print(f"  ✓ Role created: {role_arn}")
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "EntityAlreadyExists":
            role_arn = iam.get_role(RoleName=LAMBDA_ROLE_NAME)["Role"]["Arn"]
            print(f"  - Role already exists: {role_arn}")
        else:
            raise

    # Attach managed policies (least-privilege inline would be better for prod)
    for policy in [
        "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
        "arn:aws:iam::aws:policy/AmazonDynamoDBFullAccess",
        "arn:aws:iam::aws:policy/AmazonSNSFullAccess",
        "arn:aws:iam::aws:policy/AWSIoTFullAccess",
    ]:
        try:
            iam.attach_role_policy(RoleName=LAMBDA_ROLE_NAME, PolicyArn=policy)
        except ClientError:
            pass

    wait(10, "waiting for IAM role propagation")
    return role_arn


# ── Step 4: Lambda functions ────────────────────────────────────

def _upsert_lambda(name: str, handler: str, env_vars: dict, role_arn: str, zip_bytes: bytes) -> str:
    kwargs = dict(
        FunctionName=name,
        Runtime="python3.12",
        Role=role_arn,
        Handler=handler,
        Code={"ZipFile": zip_bytes},
        Timeout=30,
        MemorySize=256,
        Environment={"Variables": env_vars},
    )
    try:
        resp = lmb.create_function(**kwargs)
        arn = resp["FunctionArn"]
        print(f"  ✓ Created Lambda {name}")
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceConflictException":
            lmb.update_function_code(FunctionName=name, ZipFile=zip_bytes)
            lmb.update_function_configuration(
                FunctionName=name,
                Environment={"Variables": env_vars},
                Timeout=30,
            )
            arn = lmb.get_function(FunctionName=name)["Configuration"]["FunctionArn"]
            print(f"  - Updated Lambda {name}")
        else:
            raise
    return arn


def create_lambda_functions(role_arn: str, sns_arn: str) -> tuple[str, str, str]:
    print("\n[4/9] Packaging and deploying Lambda functions …")

    common_env = {
        "READINGS_TABLE": TABLE_READINGS,
        "SETTINGS_TABLE": TABLE_SETTINGS,
        "ALERTS_TABLE": TABLE_ALERTS,
        "AWS_REGION": REGION,
    }

    ingest_arn = _upsert_lambda(
        LAMBDA_INGEST, "handler.handler",
        {**common_env, "SNS_TOPIC_ARN": sns_arn, "DEFAULT_DEVICE": DEVICE_ID},
        role_arn, zip_lambda(LAMBDA_DIR / "ingest"),
    )
    api_arn = _upsert_lambda(
        LAMBDA_API, "handler.handler",
        {**common_env, "IOT_ENDPOINT": IOT_ENDPOINT, "THING_NAME": THING_NAME, "DEFAULT_DEVICE": DEVICE_ID},
        role_arn, zip_lambda(LAMBDA_DIR / "api"),
    )
    notify_arn = _upsert_lambda(
        LAMBDA_NOTIFY, "handler.handler",
        {**common_env},
        role_arn, zip_lambda(LAMBDA_DIR / "notify"),
    )

    wait(5, "Lambda functions settling")
    return ingest_arn, api_arn, notify_arn


# ── Step 5: API Gateway ─────────────────────────────────────────

def create_api_gateway(api_lambda_arn: str, cognito_pool_arn: str) -> str:
    print("\n[5/9] Creating API Gateway HTTP API …")

    # Create API
    try:
        resp = apigw.create_api(
            Name=API_NAME,
            ProtocolType="HTTP",
            CorsConfiguration={
                "AllowOrigins": ["*"],
                "AllowMethods": ["GET", "POST", "OPTIONS"],
                "AllowHeaders": ["Content-Type", "Authorization"],
                "MaxAge": 300,
            },
        )
        api_id = resp["ApiId"]
        print(f"  ✓ API created: {api_id}")
    except ClientError as exc:
        print(f"  ✗ API Gateway creation failed: {exc}")
        raise

    # Grant API Gateway permission to invoke Lambda
    try:
        lmb.add_permission(
            FunctionName=LAMBDA_API,
            StatementId="ApiGatewayInvoke",
            Action="lambda:InvokeFunction",
            Principal="apigateway.amazonaws.com",
            SourceArn=f"arn:aws:execute-api:{REGION}:{ACCOUNT_ID}:{api_id}/*",
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceConflictException":
            raise

    # Cognito JWT authorizer
    auth_resp = apigw.create_authorizer(
        ApiId=api_id,
        AuthorizerType="JWT",
        IdentitySource="$request.header.Authorization",
        Name="CognitoAuthorizer",
        JwtConfiguration={
            "Audience": [],  # filled after Cognito client created
            "Issuer": f"https://cognito-idp.{REGION}.amazonaws.com/placeholder",
        },
    )
    auth_id = auth_resp["AuthorizerId"]

    # Lambda integration
    integ_resp = apigw.create_integration(
        ApiId=api_id,
        IntegrationType="AWS_PROXY",
        IntegrationUri=api_lambda_arn,
        PayloadFormatVersion="2.0",
    )
    integ_id = integ_resp["IntegrationId"]

    # Routes
    for method, path in [
        ("GET", "/api/readings"),
        ("GET", "/api/status"),
        ("GET", "/api/settings"),
        ("POST", "/api/settings"),
        ("GET", "/api/alerts"),
        ("GET", "/api/export"),
        ("OPTIONS", "/api/{proxy+}"),
    ]:
        apigw.create_route(
            ApiId=api_id,
            RouteKey=f"{method} {path}",
            AuthorizationType="JWT" if method != "OPTIONS" else "NONE",
            AuthorizerId=auth_id if method != "OPTIONS" else None,
            Target=f"integrations/{integ_id}",
        )

    # Default stage with auto-deploy
    apigw.create_stage(ApiId=api_id, StageName="$default", AutoDeploy=True)

    api_url = f"https://{api_id}.execute-api.{REGION}.amazonaws.com"
    print(f"  ✓ API Gateway URL: {api_url}")
    return api_url, api_id, auth_id


# ── Step 6: Cognito ─────────────────────────────────────────────

def create_cognito(api_url: str, api_id: str, auth_id: str) -> tuple[str, str, str]:
    print("\n[6/9] Creating Cognito User Pool …")

    # User Pool
    pool_resp = cognito.create_user_pool(
        PoolName=USER_POOL_NAME,
        AutoVerifiedAttributes=["email"],
        UsernameAttributes=["email"],
        Policies={
            "PasswordPolicy": {
                "MinimumLength": 8,
                "RequireUppercase": True,
                "RequireLowercase": True,
                "RequireNumbers": True,
                "RequireSymbols": False,
            }
        },
    )
    pool_id = pool_resp["UserPool"]["Id"]
    pool_arn = f"arn:aws:cognito-idp:{REGION}:{ACCOUNT_ID}:userpool/{pool_id}"
    print(f"  ✓ User Pool: {pool_id}")

    # App Client (no secret — SPA)
    client_resp = cognito.create_user_pool_client(
        UserPoolId=pool_id,
        ClientName=APP_CLIENT_NAME,
        GenerateSecret=False,
        AllowedOAuthFlows=["code"],
        AllowedOAuthScopes=["openid", "email", "profile"],
        AllowedOAuthFlowsUserPoolClient=True,
        CallbackURLs=[f"{api_url}/callback", "http://localhost:8080/callback.html"],
        LogoutURLs=[f"{api_url}", "http://localhost:8080/"],
        SupportedIdentityProviders=["COGNITO"],
    )
    client_id = client_resp["UserPoolClient"]["ClientId"]
    print(f"  ✓ App Client: {client_id}")

    # Hosted UI domain
    try:
        cognito.create_user_pool_domain(Domain=COGNITO_DOMAIN_PREFIX, UserPoolId=pool_id)
        print(f"  ✓ Cognito domain: {COGNITO_DOMAIN_PREFIX}.auth.{REGION}.amazoncognito.com")
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "InvalidParameterException":
            print(f"  ! Domain setup skipped: {exc}")

    # Update API Gateway authorizer with real pool info
    apigw.update_authorizer(
        ApiId=api_id,
        AuthorizerId=auth_id,
        JwtConfiguration={
            "Audience": [client_id],
            "Issuer": f"https://cognito-idp.{REGION}.amazonaws.com/{pool_id}",
        },
    )
    print("  ✓ API Gateway authorizer updated with Cognito pool")

    cognito_domain = f"{COGNITO_DOMAIN_PREFIX}.auth.{REGION}.amazoncognito.com"
    return pool_id, client_id, cognito_domain


# ── Step 7: IoT Core ────────────────────────────────────────────

def setup_iot(ingest_lambda_arn: str) -> None:
    print("\n[7/9] Configuring AWS IoT Core …")

    # Create Thing
    try:
        iot.create_thing(thingName=THING_NAME)
        print(f"  ✓ IoT Thing: {THING_NAME}")
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceAlreadyExistsException":
            raise
        print(f"  - IoT Thing {THING_NAME} already exists")

    # Create IoT Policy
    policy_name = f"{PREFIX}DevicePolicy"
    policy_doc = json.dumps({
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": ["iot:Connect"],
                "Resource": f"arn:aws:iot:{REGION}:{ACCOUNT_ID}:client/${{iot:ClientId}}",
            },
            {
                "Effect": "Allow",
                "Action": ["iot:Publish", "iot:Retain"],
                "Resource": f"arn:aws:iot:{REGION}:{ACCOUNT_ID}:topic/sensing/*",
            },
            {
                "Effect": "Allow",
                "Action": ["iot:Subscribe"],
                "Resource": f"arn:aws:iot:{REGION}:{ACCOUNT_ID}:topicfilter/sensing/*",
            },
            {
                "Effect": "Allow",
                "Action": ["iot:Receive"],
                "Resource": f"arn:aws:iot:{REGION}:{ACCOUNT_ID}:topic/sensing/*",
            },
            {
                "Effect": "Allow",
                "Action": ["iot:GetThingShadow", "iot:UpdateThingShadow", "iot:DeleteThingShadow"],
                "Resource": f"arn:aws:iot:{REGION}:{ACCOUNT_ID}:thing/{THING_NAME}",
            },
        ],
    })
    try:
        iot.create_policy(policyName=policy_name, policyDocument=policy_doc)
        print(f"  ✓ IoT Policy created: {policy_name}")
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceAlreadyExistsException":
            raise
        print(f"  - IoT Policy {policy_name} already exists")

    # Grant IoT Core permission to invoke the ingest Lambda
    try:
        lmb_client = boto3.client("lambda", region_name=REGION)
        lmb_client.add_permission(
            FunctionName=LAMBDA_INGEST,
            StatementId="IoTRuleInvoke",
            Action="lambda:InvokeFunction",
            Principal="iot.amazonaws.com",
            SourceArn=f"arn:aws:iot:{REGION}:{ACCOUNT_ID}:rule/EnvMonitorIngestRule",
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceConflictException":
            raise

    # IoT Rule
    rule_name = "EnvMonitorIngestRule"
    try:
        iot.create_topic_rule(
            ruleName=rule_name,
            topicRulePayload={
                "sql": "SELECT *, topic(2) AS device_id FROM 'sensing/+/readings'",
                "description": "Route sensor readings to ingest Lambda",
                "actions": [{"lambda": {"functionArn": ingest_lambda_arn}}],
                "errorAction": {
                    "cloudwatchLogs": {
                        "roleArn": f"arn:aws:iam::{ACCOUNT_ID}:role/{LAMBDA_ROLE_NAME}",
                        "logGroupName": "/aws/iot/EnvMonitor",
                    }
                },
                "ruleDisabled": False,
                "awsIotSqlVersion": "2016-03-23",
            },
        )
        print(f"  ✓ IoT Rule created: {rule_name}")
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceAlreadyExistsException":
            raise
        print(f"  - IoT Rule {rule_name} already exists")


# ── Step 8: SNS subscriptions ────────────────────────────────────

def setup_sns_subscriptions(sns_arn: str, notify_lambda_arn: str) -> None:
    print("\n[8/9] Setting up SNS subscriptions …")
    # Lambda subscription
    try:
        lmb.add_permission(
            FunctionName=LAMBDA_NOTIFY,
            StatementId="SNSInvoke",
            Action="lambda:InvokeFunction",
            Principal="sns.amazonaws.com",
            SourceArn=sns_arn,
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceConflictException":
            raise

    sns.subscribe(TopicArn=sns_arn, Protocol="lambda", Endpoint=notify_lambda_arn)

    # Prompt for email subscription
    email = input("\n  Enter your email for alert notifications (or press Enter to skip): ").strip()
    if email:
        sns.subscribe(TopicArn=sns_arn, Protocol="email", Endpoint=email)
        print(f"  ✓ Email subscription created for {email} (confirm via email)")
    print("  ✓ SNS subscriptions configured")


# ── Step 9: Write frontend config ───────────────────────────────

def write_frontend_config(api_url: str, pool_id: str, client_id: str, cognito_domain: str) -> None:
    print("\n[9/9] Writing frontend configuration …")
    FRONTEND_STATIC.mkdir(parents=True, exist_ok=True)
    config_path = FRONTEND_STATIC / "config.js"
    config_js = f"""// Auto-generated by setup_cloud.py — do not edit manually
window.APP_CONFIG = {{
    apiEndpoint: '{api_url}',
    cognitoDomain: '{cognito_domain}',
    cognitoClientId: '{client_id}',
    cognitoRegion: '{REGION}',
    cognitoUserPoolId: '{pool_id}',
    defaultDeviceId: '{DEVICE_ID}',
    redirectUri: window.location.origin + '/callback.html',
}};
"""
    config_path.write_text(config_js, encoding="utf-8")
    print(f"  ✓ Config written to {config_path}")
    print(f"\n{'='*60}")
    print("Setup complete! Summary:")
    print(f"  API endpoint : {api_url}")
    print(f"  Cognito Login: https://{cognito_domain}/login")
    print(f"  User Pool ID : {pool_id}")
    print(f"  App Client ID: {client_id}")
    print(f"  IoT Endpoint : {IOT_ENDPOINT}")
    print(f"{'='*60}")
    print("\nNext steps:")
    print("  1. Copy device/certs/ files from the AWS folder to device/certs/")
    print("  2. Run:  cd device && python main.py")
    print("  3. Open: frontend/index.html  (or serve with python -m http.server 8080)")
    print("  4. Create a user at the Cognito Hosted UI URL above")


# ── Main ────────────────────────────────────────────────────────

def main() -> None:
    print(f"{'='*60}")
    print("EnvMonitor Cloud Setup — Assignment 2")
    print(f"{'='*60}")

    create_dynamodb_tables()
    sns_arn = create_sns_topic()
    role_arn = create_lambda_role()
    ingest_arn, api_arn, notify_arn = create_lambda_functions(role_arn, sns_arn)
    api_url, api_id, auth_id = create_api_gateway(api_arn, "placeholder")
    pool_id, client_id, cognito_domain = create_cognito(api_url, api_id, auth_id)
    setup_iot(ingest_arn)
    setup_sns_subscriptions(sns_arn, notify_arn)
    write_frontend_config(api_url, pool_id, client_id, cognito_domain)


if __name__ == "__main__":
    main()
