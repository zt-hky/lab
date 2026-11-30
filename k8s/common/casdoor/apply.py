#!/usr/bin/env python3
"""Idempotent Casdoor provisioning from spec.json: organization, roles, users, OIDC applications (client secret -> Kubernetes Secret).

Logs in as built-in/admin (password: Secret common/casdoor-env initAdminPassword) through the WARP-only URL, so run it on the node or
with WARP on. Roles are named after RustFS policies; the application emits them as the flat `roles` claim of the ID token (JWT-Custom
format + a token attribute), which is what RustFS maps to policies.

  ./apply.py
"""
import base64, http.cookiejar, json, os, secrets, string, subprocess, sys, urllib.error, urllib.request
from pathlib import Path

ALPHABET = string.ascii_letters + string.digits
rand = lambda n: "".join(secrets.choice(ALPHABET) for _ in range(n))


def sh(*cmd, input=None):
    p = subprocess.run(cmd, input=input, capture_output=True, text=True)
    if p.returncode:
        sys.exit(f"{' '.join(cmd)}\n{p.stdout}{p.stderr}")
    return p.stdout


def k8s_get(ref):
    p = subprocess.run(["kubectl", "-n", ref["namespace"], "get", "secret", ref["name"], "-o", "json"], capture_output=True, text=True)
    if p.returncode:
        return None
    v = json.loads(p.stdout).get("data", {}).get(ref["key"])
    return base64.b64decode(v).decode() if v else None


def k8s_put(ref, value):
    sh("kubectl", "apply", "-f", "-", input=json.dumps({"apiVersion": "v1", "kind": "Secret",
       "metadata": {"name": ref["name"], "namespace": ref["namespace"]}, "stringData": {ref["key"]: value}}))


class Casdoor:
    def __init__(self, url):
        self.url = url.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        pw = k8s_get({"namespace": "common", "name": "casdoor-env", "key": "initAdminPassword"})
        r = self.call("POST", "/api/login", {"application": "app-built-in", "organization": "built-in", "username": "admin",
                                              "password": pw, "type": "login", "autoSignin": False})
        if r.get("status") != "ok":
            sys.exit(f"admin login failed: {r}")

    def call(self, method, path, body=None):
        req = urllib.request.Request(self.url + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with self.opener.open(req, timeout=60) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            sys.exit(f"{method} {path}: {e.code} {e.read().decode()[:300]}")

    def ok(self, r, what):
        if r.get("status") != "ok":
            sys.exit(f"{what}: {r}")
        return r


def main():
    spec = json.loads((Path(__file__).parent / "spec.json").read_text())
    api = Casdoor(spec["url"])
    org = spec["organization"]["name"]

    if not api.call("GET", f"/api/get-organization?id=admin/{org}").get("data"):
        api.ok(api.call("POST", "/api/add-organization", {
            "owner": "admin", "name": org, "displayName": spec["organization"]["displayName"], "websiteUrl": spec["url"],
            "passwordType": "bcrypt", "passwordOptions": ["AtLeast6"], "defaultAvatar": "", "tags": [], "languages": ["en"],
            "masterPassword": "", "enableSoftDeletion": False, "isProfilePublic": False, "mfaItems": []}), "add organization")
        print("organization created:", org)

    for role in spec["roles"]:
        if not api.call("GET", f"/api/get-role?id={org}/{role}").get("data"):
            api.ok(api.call("POST", "/api/add-role", {"owner": org, "name": role, "displayName": role, "isEnabled": True,
                                                       "users": [], "groups": [], "roles": [], "domains": []}), f"add role {role}")
            print("role created:", role)

    for app in spec["applications"]:
        secret = k8s_get(app["secret"]) or rand(40)
        existing = api.call("GET", f"/api/get-application?id=admin/{app['name']}").get("data")
        body = {
            "owner": "admin", "name": app["name"], "displayName": app["displayName"], "organization": org, "cert": "cert-built-in",
            "homepageUrl": app.get("homepageUrl", ""), "clientId": app["name"], "clientSecret": secret,
            "redirectUris": app["redirectUris"], "grantTypes": ["authorization_code", "refresh_token"],
            "tokenFormat": "JWT-Custom", "tokenFields": ["Name", "Email", "DisplayName"],
            "tokenAttributes": [{"name": "roles", "value": "Roles", "type": "Array", "category": "Existing Field"}],
            "enablePassword": True, "enableWebAuthn": True, "enableSignUp": False, "disableSignin": False,
            "expireInHours": 8, "refreshExpireInHours": 24, "enableSigninSession": True,
            "signupItems": [], "signinItems": [], "providers": [], "scopes": [],
        }
        if existing:
            body = existing | {k: v for k, v in body.items() if k not in ("signupItems", "signinItems", "providers", "scopes")}
            api.ok(api.call("POST", f"/api/update-application?id=admin/{app['name']}", body), "update application")
        else:
            api.ok(api.call("POST", "/api/add-application", body), "add application")
            print("application created:", app["name"])
        k8s_put(app["secret"], secret)
        print(f"application {app['name']}: client_id {app['name']}, secret in {app['secret']['namespace']}/{app['secret']['name']}")

    for u in spec["users"]:
        path = Path(os.path.expanduser(u["password_file"]))
        existing = api.call("GET", f"/api/get-user?id={org}/{u['name']}").get("data")
        if not existing:
            pw = rand(24)
            path.write_text(pw + "\n"); path.chmod(0o600)
            api.ok(api.call("POST", "/api/add-user", {
                "owner": org, "name": u["name"], "displayName": u["displayName"], "email": u["email"], "password": pw,
                "type": "normal-user", "signupApplication": "", "isAdmin": False, "isForbidden": False, "emailVerified": True,
                "properties": {}}), "add user")
            print("user created:", u["name"], "- initial password in", path)
        for role in spec["roles"]:
            r = api.call("GET", f"/api/get-role?id={org}/{role}")["data"]
            members = set(r.get("users") or []); me = f"{org}/{u['name']}"
            want = role in u.get("roles", [])
            if want and me not in members:
                r["users"] = sorted(members | {me}); api.ok(api.call("POST", f"/api/update-role?id={org}/{role}", r), "update role")
                print(f"role {role}: + {u['name']}")


main()
