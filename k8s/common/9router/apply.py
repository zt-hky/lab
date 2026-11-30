#!/usr/bin/env python3
"""Point 9router's dashboard login at Casdoor (OIDC). 9router runs as a Podman quadlet on the host, so this talks to 127.0.0.1:20128.

authMode "both": the password login stays as break-glass next to "Sign in with Casdoor". 9router does not check any claim: whoever Casdoor
authenticates for the application `9router` (organization homelab) gets the dashboard, so keep that organization small.
9router bug: the dashboard's "OIDC only" button stores authMode "sso", but the OIDC code only accepts "oidc" or "both", so the login page
fails with ?error=oidc_not_configured. Use "both" (this script) or "oidc"; if it ever ends up on "sso", fix it in the database:
  podman exec 9router node -e "const D=require('/app/node_modules/better-sqlite3');const db=new D('/app/data/db/data.sqlite');
  const s=JSON.parse(db.prepare('select data from settings where id=1').get().data);s.authMode='oidc';
  db.prepare('update settings set data=? where id=1').run(JSON.stringify(s))"
In an SSO-only mode the password login is refused, so this script can only run while the mode is "both" or "password".
Needs: Casdoor application 9router (casdoor/apply.py) and the current dashboard password in $NINEROUTER_PASSWORD or the Podman secret
9router_initial_password (only valid while you have not changed the password in the dashboard).
"""
import base64, http.cookiejar, json, os, subprocess, sys, urllib.error, urllib.request

BASE = "http://127.0.0.1:20128"


def sh(*cmd):
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode:
        sys.exit(f"{' '.join(cmd)}\n{p.stderr}")
    return p.stdout.strip()


secret = json.loads(sh("kubectl", "-n", "common", "get", "secret", "oidc-9router", "-o", "json"))["data"]["client_secret"]
secret = base64.b64decode(secret).decode()
password = os.environ.get("NINEROUTER_PASSWORD") or sh("podman", "secret", "inspect", "9router_initial_password", "--showsecret",
                                                       "--format", "{{.SecretData}}")
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def call(method, path, body):
    req = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with opener.open(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        sys.exit(f"{method} {path}: {e.code} {e.read().decode()[:300]}")


call("POST", "/api/auth/login", {"password": password})
call("PATCH", "/api/settings", {
    "authMode": "both", "ssoType": "oidc", "oidcIssuerUrl": "https://sso.kyng.io.vn", "oidcClientId": "9router",
    "oidcClientSecret": secret, "oidcScopes": "openid profile email", "oidcLoginLabel": "Sign in with Casdoor"})
print("9router: OIDC login configured (authMode both)")
