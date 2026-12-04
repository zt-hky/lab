#!/usr/bin/env python3
"""Idempotent Casdoor provisioning from spec.json: organization, roles, users, OIDC applications (client secret -> Kubernetes Secret).

Authenticates as the built-in application (client id/secret read from the database) through the WARP-only URL, so run it on the node or
with WARP on. Roles are named after RustFS policies; the application emits them as the flat `roles` claim of the ID token (JWT-Custom
format + a token attribute), which is what RustFS maps to policies.

  ./apply.py
"""
import base64, json, os, secrets, string, subprocess, sys, urllib.error, urllib.request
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
        # Basic auth with the client id/secret of app-built-in (an application of the built-in organization acts as admin), read from the
        # database: it keeps working after the admin password is changed in the UI.
        row = sh("kubectl", "-n", "common", "exec", "postgres-0", "--", "psql", "-U", "postgres", "-d", "casdoor", "-Atc",
                 "select client_id || ':' || client_secret from application where name='app-built-in'").strip()
        self.url = url.rstrip("/")
        self.auth = "Basic " + base64.b64encode(row.encode()).decode()
        self.opener = urllib.request.build_opener()

    def call(self, method, path, body=None):
        req = urllib.request.Request(self.url + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "Authorization": self.auth, "User-Agent": "casdoor-apply/1"})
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

    orgs = {org: spec["organization"]["displayName"]}
    for extra in spec.get("organizations", []):
        orgs[extra["name"]] = extra["displayName"]
    for name, display in orgs.items():
        if not api.call("GET", f"/api/get-organization?id=admin/{name}").get("data"):
            api.ok(api.call("POST", "/api/add-organization", {
                "owner": "admin", "name": name, "displayName": display, "websiteUrl": spec["url"],
                "passwordType": "bcrypt", "passwordOptions": ["AtLeast6"], "defaultAvatar": "", "tags": [], "languages": ["en"],
                "masterPassword": "", "enableSoftDeletion": False, "isProfilePublic": False, "mfaItems": []}), "add organization")
            print("organization created:", name)

    for extra in spec.get("organizations", []):
        if "languages" in extra:
            o = api.call("GET", f"/api/get-organization?id=admin/{extra['name']}")["data"]
            if o.get("languages") != extra["languages"]:
                o["languages"] = extra["languages"]
                api.ok(api.call("POST", f"/api/update-organization?id=admin/{extra['name']}", o), "update organization languages")
                print(f"organization {extra['name']}: languages {extra['languages']}")

    cur = api.call("GET", f"/api/get-organization?id=admin/{org}")["data"]
    if cur.get("displayName") != spec["organization"]["displayName"]:
        cur["displayName"] = spec["organization"]["displayName"]
        api.ok(api.call("POST", f"/api/update-organization?id=admin/{org}", cur), "update organization")
        print("organization display name:", cur["displayName"])

    # roles and groups get created here; memberships beyond the ones listed per user are managed in the Casdoor UI
    org_roles = {org: spec["roles"]} | {e["name"]: e.get("roles", []) for e in spec.get("organizations", [])}
    for rorg, roles in org_roles.items():
        for role in roles:
            if not api.call("GET", f"/api/get-role?id={rorg}/{role}").get("data"):
                api.ok(api.call("POST", "/api/add-role", {"owner": rorg, "name": role, "displayName": role, "isEnabled": True,
                                                           "users": [], "groups": [], "roles": [], "domains": []}), f"add role {role}")
                print(f"role created: {rorg}/{role}")
    for e in spec.get("organizations", []):
        for g in e.get("groups", []):
            if not api.call("GET", f"/api/get-group?id={e['name']}/{g}").get("data"):
                api.ok(api.call("POST", "/api/add-group", {"owner": e["name"], "name": g, "displayName": g, "type": "Virtual",
                                                            "parentId": e["name"], "isTopGroup": True, "isEnabled": True}), f"add group {g}")
                print(f"group created: {e['name']}/{g}")

    for app in spec["applications"]:
        secret = k8s_get(app["secret"]) or rand(40)
        existing = api.call("GET", f"/api/get-application?id=admin/{app['name']}").get("data")
        body = {
            "owner": "admin", "name": app["name"], "displayName": app["displayName"], "organization": app.get("organization", org), "cert": "cert-built-in",
            "homepageUrl": app.get("homepageUrl", ""), "clientId": app["name"], "clientSecret": secret,
            "redirectUris": app["redirectUris"], "grantTypes": ["authorization_code", "refresh_token"],
            "tokenFormat": "JWT-Custom", "tokenFields": ["Name", "Email", "DisplayName"],
            "tokenAttributes": [{"name": "roles", "value": "Roles", "type": "Array", "category": "Existing Field"}],
            "enablePassword": True, "enableWebAuthn": True, "enableSignUp": False, "disableSignin": False,
            "expireInHours": 8, "refreshExpireInHours": 24, "enableSigninSession": True,
            "signupItems": [], "signinItems": [], "providers": [], "scopes": [],
            "logo": app.get("logo", ""), "favicon": app.get("favicon", ""),
        }
        if existing:
            body = existing | {k: v for k, v in body.items() if k not in ("signupItems", "signinItems", "providers", "scopes")}
        # per-application overrides: plain values from `settings`, long ones (CSS, HTML) from files next to spec.json
        body |= app.get("settings", {})
        body |= {k: (Path(__file__).parent / f).read_text() for k, f in app.get("settingsFiles", {}).items()}
        # sign-in items by name: fields to override (visible, rule, label, customCss...)
        items = app.get("signinItems", {})
        body["signinItems"] = [i | items.get(i.get("name"), {}) for i in body.get("signinItems") or []]
        if existing:
            api.ok(api.call("POST", f"/api/update-application?id=admin/{app['name']}", body), "update application")
        else:
            api.ok(api.call("POST", "/api/add-application", body), "add application")
            print("application created:", app["name"])
        k8s_put(app["secret"], secret)
        print(f"application {app['name']}: client_id {app['name']}, secret in {app['secret']['namespace']}/{app['secret']['name']}")

    if any(u.get("organization") == "built-in" for u in spec["users"]):
        # every user of built-in is a global Casdoor admin; adding one needs the organization's privilege consent
        bi = api.call("GET", "/api/get-organization?id=admin/built-in")["data"]
        if not bi.get("hasPrivilegeConsent"):
            bi["hasPrivilegeConsent"] = True
            api.ok(api.call("POST", "/api/update-organization?id=admin/built-in", bi), "privilege consent")
            print("built-in: privilege consent enabled")

    for u in spec["users"]:
        uorg = u.get("organization", org)
        path = Path(os.path.expanduser(u["password_file"]))
        existing = api.call("GET", f"/api/get-user?id={uorg}/{u['name']}").get("data")
        # isAdmin on a user of another organization = admin of that organization only
        admin = u.get("isAdmin", existing.get("isAdmin", False) if existing else False)
        if existing and (existing.get("email") != u["email"] or existing.get("displayName") != u["displayName"] or existing.get("isAdmin") != admin):
            existing["email"], existing["displayName"], existing["isAdmin"] = u["email"], u["displayName"], admin
            api.ok(api.call("POST", f"/api/update-user?id={uorg}/{u['name']}", existing), "update user")
            print("user updated:", u["name"])
        if not existing:
            pw = rand(24)
            path.write_text(pw + "\n"); path.chmod(0o600)
            api.ok(api.call("POST", "/api/add-user", {
                "owner": uorg, "name": u["name"], "displayName": u["displayName"], "email": u["email"], "password": pw,
                "type": "normal-user", "signupApplication": "", "isAdmin": admin, "isForbidden": False, "emailVerified": True,
                "properties": {}}), "add user")
            print("user created:", u["name"], "- initial password in", path)
        for role in org_roles.get(uorg, []):
            r = api.call("GET", f"/api/get-role?id={uorg}/{role}")["data"]
            members = set(r.get("users") or []); me = f"{uorg}/{u['name']}"
            want = role in u.get("roles", [])
            if want and me not in members:
                r["users"] = sorted(members | {me}); api.ok(api.call("POST", f"/api/update-role?id={uorg}/{role}", r), "update role")
                print(f"role {uorg}/{role}: + {u['name']}")
        want_groups = {f"{uorg}/{g}" for g in u.get("groups", [])}
        if want_groups:
            cur = api.call("GET", f"/api/get-user?id={uorg}/{u['name']}")["data"]
            have = set(cur.get("groups") or [])
            if not want_groups <= have:
                cur["groups"] = sorted(have | want_groups)
                api.ok(api.call("POST", f"/api/update-user?id={uorg}/{u['name']}", cur), "update user groups")
                print(f"user {uorg}/{u['name']}: groups + {sorted(want_groups - have)}")

    apply_storage(api, spec.get("storage", []))


def apply_storage(api, storages):
    """Storage providers (uploads: avatars, Face ID), each attached to its applications; an application uses its first one."""
    for st in storages:
        if st.get("type", "MinIO") == "Local File System":
            # files land in the pod's /files (a volume) and are served publicly at <domain>/files/...
            prov = {"owner": "admin", "name": st["name"], "displayName": st["displayName"], "category": "Storage",
                    "type": "Local File System", "domain": st["domain"], "pathPrefix": "", "enableSignAuthnRequest": False}
        else:
            key = k8s_get({**st["secret"], "key": "AWS_ACCESS_KEY_ID"})
            sec = k8s_get({**st["secret"], "key": "AWS_SECRET_ACCESS_KEY"})
            prov = {"owner": "admin", "name": st["name"], "displayName": st["displayName"], "category": "Storage", "type": "MinIO",
                    "clientId": key, "clientSecret": sec, "regionId": st["region"], "bucket": st["bucket"], "endpoint": st["endpoint"],
                    "domain": "", "enableSignAuthnRequest": False}
        if api.call("GET", f"/api/get-provider?id=admin/{st['name']}").get("data"):
            api.ok(api.call("POST", f"/api/update-provider?id=admin/{st['name']}", prov), "update provider")
        else:
            api.ok(api.call("POST", "/api/add-provider", prov), "add provider")
            print("storage provider created:", st["name"])
        for name in st["applications"]:
            app = api.call("GET", f"/api/get-application?id=admin/{name}")["data"]
            provs = app.get("providers") or []
            if not any(p.get("name") == st["name"] for p in provs):
                provs.append({"name": st["name"], "canSignUp": False, "canSignIn": False, "canUnlink": False, "prompted": False,
                              "signupGroup": "", "rule": "None"})
                app["providers"] = provs
                api.ok(api.call("POST", f"/api/update-application?id=admin/{name}", app), f"attach provider to {name}")
                print(f"storage provider {st['name']} attached to {name}")

main()
