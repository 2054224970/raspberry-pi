/**
 * auth.js — Cognito Authorization Code flow (PKCE-less, SPA with no client secret).
 *
 * Flow:
 *   1. index.html loads → requireAuth() checks localStorage for a valid id_token.
 *   2. If missing/expired → redirect to Cognito Hosted UI login page.
 *   3. Cognito redirects back to callback.html?code=...
 *   4. callback.html calls exchangeCode() → stores tokens → redirects to index.html.
 *   5. All API calls attach the id_token as a Bearer token.
 */

const _cfg = () => window.APP_CONFIG;

// ── Token storage ──────────────────────────────────────────────

function getIdToken() {
    return localStorage.getItem("env_id_token");
}

function getExpiresAt() {
    return parseInt(localStorage.getItem("env_token_expires") || "0", 10);
}

function isAuthenticated() {
    const token = getIdToken();
    return !!token && Date.now() < getExpiresAt();
}

function storeTokens(data) {
    localStorage.setItem("env_id_token", data.id_token);
    localStorage.setItem("env_access_token", data.access_token);
    localStorage.setItem("env_token_expires", String(Date.now() + data.expires_in * 1000));
    // Decode sub (user email) from id_token for display
    try {
        const payload = JSON.parse(atob(data.id_token.split(".")[1]));
        localStorage.setItem("env_user_email", payload.email || payload["cognito:username"] || "User");
    } catch (_) {}
}

function clearTokens() {
    ["env_id_token", "env_access_token", "env_token_expires", "env_user_email"].forEach(
        (k) => localStorage.removeItem(k)
    );
}

// ── Auth actions ───────────────────────────────────────────────

function login() {
    const cfg = _cfg();
    const params = new URLSearchParams({
        client_id: cfg.cognitoClientId,
        response_type: "code",
        scope: "openid email profile",
        redirect_uri: cfg.redirectUri,
    });
    window.location.href = `https://${cfg.cognitoDomain}/oauth2/authorize?${params}`;
}

function logout() {
    clearTokens();
    const cfg = _cfg();
    const params = new URLSearchParams({
        client_id: cfg.cognitoClientId,
        logout_uri: window.location.origin + "/index.html",
    });
    window.location.href = `https://${cfg.cognitoDomain}/logout?${params}`;
}

async function exchangeCode(code) {
    const cfg = _cfg();
    const body = new URLSearchParams({
        grant_type: "authorization_code",
        client_id: cfg.cognitoClientId,
        code,
        redirect_uri: cfg.redirectUri,
    });
    const resp = await fetch(`https://${cfg.cognitoDomain}/oauth2/token`, {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: body.toString(),
    });
    if (!resp.ok) {
        throw new Error(`Token exchange failed: ${resp.status}`);
    }
    const data = await resp.json();
    storeTokens(data);
    return data;
}

// ── Guard ──────────────────────────────────────────────────────

function requireAuth() {
    if (!isAuthenticated()) {
        login();
        return false;
    }
    return true;
}

// ── API fetch wrapper ──────────────────────────────────────────

async function apiFetch(path, options = {}) {
    const cfg = _cfg();
    const token = getIdToken();
    const url = `${cfg.apiEndpoint}${path}`;
    const headers = {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
        ...(options.headers || {}),
    };
    const resp = await fetch(url, { ...options, headers });
    if (resp.status === 401) {
        clearTokens();
        login();
        throw new Error("Session expired");
    }
    return resp;
}
