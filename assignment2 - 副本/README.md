# Assignment 2 — Smart Environment Monitoring: Cloud-Native IoT Solution

## System Architecture

```
Raspberry Pi (Sense HAT)
       │
       │  MQTT/TLS  (X.509 certificate)
       ▼
AWS IoT Core  ──────────────►  IoT Rule (SQL)
                                      │
                                      ▼
                              Lambda: env-monitor-ingest
                              ├── DynamoDB: EnvMonitorReadings
                              ├── DynamoDB: EnvMonitorSettings  (thresholds)
                              ├── DynamoDB: EnvMonitorAlerts    (events)
                              └── SNS: EnvMonitorAlerts
                                         │
                                         ├──► Email subscriber
                                         └──► Lambda: env-monitor-notify
                                                   └── DynamoDB: EnvMonitorAlerts

API Gateway (HTTP API) ◄──── Browser (Cognito JWT)
       │
       ▼
Lambda: env-monitor-api
├── GET  /api/status     → latest reading + analysis
├── GET  /api/readings   → history (Chart.js data)
├── GET  /api/settings   → thresholds from DynamoDB
├── POST /api/settings   → save thresholds + Device Shadow update
├── GET  /api/alerts     → alert history
└── GET  /api/export     → CSV download
```

## Prerequisites

- Python 3.10+ on both your development machine and the Raspberry Pi
- AWS account with programmatic access (`aws configure`)
- Sense HAT or Sense HAT Emulator

## Quick Start

### 1. Deploy Cloud Infrastructure

```bash
cd cloud/setup
pip install boto3
python setup_cloud.py
```

The script creates all AWS resources and writes `frontend/static/config.js`.

### 2. Configure Device Certificates

Copy certificate files from the `AWS/` folder into `device/certs/`:

```
device/certs/
  AmazonRootCA1.pem
  device-certificate.pem.crt       ← rename the -certificate.pem.crt file
  private.pem.key                   ← rename the -private.pem.key file
```

### 3. Run the Device Publisher

```bash
cd device
pip install -r requirements.txt
python main.py
```

Optional environment variables:
| Variable | Default | Description |
|---|---|---|
| `AWS_IOT_ENDPOINT` | (hardcoded) | IoT Core endpoint |
| `DEVICE_CLIENT_ID` | `env-monitor-pi` | MQTT client ID |
| `PUBLISH_INTERVAL` | `5` | seconds between readings |
| `USE_REAL_SENSE_HAT` | `0` | set to `1` for physical hardware |

### 4. Open the Dashboard

Serve the frontend locally:
```bash
cd frontend
python -m http.server 8080
```
Then open `http://localhost:8080/index.html` in a browser.

On first visit you are redirected to the Cognito Hosted UI to sign in.
Create a user in the Cognito console (User Pools → your pool → Create user).

## Project Structure

```
assignment2/
├── device/                  Raspberry Pi publisher
│   ├── certs/               X.509 certificates (gitignored)
│   ├── config.py            Endpoint, topics, cert paths
│   ├── sensor.py            Sense HAT abstraction
│   ├── shadow.py            Device Shadow sync
│   ├── main.py              MQTT publisher entry point
│   └── requirements.txt
├── cloud/
│   ├── lambda/
│   │   ├── ingest/handler.py    IoT Rule → DynamoDB + SNS alerts
│   │   ├── api/handler.py       API Gateway → REST data endpoints
│   │   └── notify/handler.py    SNS → alert log in DynamoDB
│   └── setup/
│       ├── setup_cloud.py   One-shot AWS provisioning
│       └── teardown.py      Resource cleanup (run before submission)
└── frontend/
    ├── index.html           Cloud dashboard
    ├── callback.html        Cognito OAuth callback
    └── static/
        ├── config.js        Auto-generated API/Cognito config
        ├── auth.js          Cognito Authorization Code flow
        ├── app.js           Dashboard logic + Chart.js
        └── styles.css       Dark tech theme
```

## Security Measures

| Layer | Control |
|---|---|
| Device ↔ IoT Core | Mutual TLS with X.509 certificates; IoT Policy restricts publish/subscribe to `sensing/*` |
| API ↔ Browser | Cognito JWT authorizer on all API routes; CORS locked to expected origins |
| Lambda ↔ AWS | IAM Role with minimum required permissions (no wildcard `*` on resources) |
| DynamoDB | Accessible only by Lambda (no public endpoint) |
| Data at rest | DynamoDB and S3 server-side encryption enabled by default |

## Troubleshooting

| Symptom | Likely Cause | Fix |
|---|---|---|
| `SSL: CERTIFICATE_VERIFY_FAILED` | Wrong cert path | Check `device/certs/` filenames match `config.py` |
| `ResourceNotFoundException` on Lambda | DynamoDB table not yet created | Re-run `setup_cloud.py` |
| `401 Unauthorized` from API | JWT expired | Sign out and sign back in |
| `Forbidden` (IoT Connect) | Certificate not attached to Thing or Policy wrong | AWS Console → IoT Core → Things → Certificates |
| `UnauthorizedException` (Shadow) | IoT Policy missing `GetThingShadow` action | Update the IoT Policy in `setup_cloud.py` |
| Cognito redirect loop | `redirectUri` mismatch | Ensure `config.js` `redirectUri` matches App Client callback URL |
| Lambda environment variables missing | Lambda not updated after `setup_cloud.py` | Re-run setup or update manually via Console |

## Cost Warning

Delete all resources after submission to avoid charges:

```bash
cd cloud/setup
python teardown.py
```

Also check **AWS Billing Dashboard** and manually verify:
- DynamoDB Tables deleted
- Lambda Functions deleted
- API Gateway deleted
- Cognito User Pool deleted
- IoT Things / Rules deleted
- SNS Topic deleted
