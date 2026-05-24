// Placeholder — overwritten by setup_cloud.py after infrastructure setup.
// To set manually, replace each value with the outputs from AWS console.
window.APP_CONFIG = {
    apiEndpoint: "https://REPLACE_API_GATEWAY_URL",
    cognitoDomain: "REPLACE.auth.us-east-1.amazoncognito.com",
    cognitoClientId: "REPLACE_CLIENT_ID",
    cognitoRegion: "us-east-1",
    cognitoUserPoolId: "us-east-1_REPLACE",
    defaultDeviceId: "env-monitor-pi",
    redirectUri: window.location.origin + "/callback.html",
};
