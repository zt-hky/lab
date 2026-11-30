#!/usr/bin/env python3
"""Idempotent Pocket ID provisioning from spec.json: groups, users, OIDC clients (+ allowed groups, client secrets).

Uses the static admin API key (Secret common/pocket-id-env STATIC_API_KEY) through the WARP-only URL, so run it on the node
or with WARP on. A client secret is generated once and stored in the Kubernetes Secret named in the spec (or reused if it exists);
`--rotate <client>` mints a new one. Groups are named after RustFS policies on purpose: Pocket ID sends them as the flat `groups` claim.

  ./apply.py                      apply spec.json
  ./apply.py --login-link kyle    print a 24 h one-time sign-in link (use it to enrol the first passkey)
"""
import argparse, base64, json, secrets, string, subprocess, sys, urllib.request, urllib.error
from pathlib import Path

ALPHABET = string.ascii_letters + string.digits


def sh(*cmd, input=None, check=True):
    p = subprocess.run(cmd, input=input, capture_output=True, text=True)
    if check and p.returncode:
        sys.exit(f"{' '.join(cmd)}\n{p.stdout}{p.stderr}")
    return p


class API:
    def __init__(self, url):
        self.url = url.rstrip("/")
        self.key = base64.b64decode(json.loads(sh("kubectl", "-n", "common", "get", "secret", "pocket-id-env", "-o", "json").stdout)
                                    ["data"]["STATIC_API_KEY"]).decode()

    def call(self, method, path, body=None):
        req = urllib.request.Request(self.url + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"X-API-KEY": self.key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            sys.exit(f"{method} {path}: {e.code} {e.read().decode()[:300]}")

    def all(self, path):
        out, page = [], 1
        while True:
            r = self.call("GET", f"{path}{'&' if '?' in path else '?'}pagination[page]={page}&pagination[limit]=100")
            out += r["data"] or []
            if page >= r["pagination"]["totalPages"]:
                return out
            page += 1


def k8s_secret_value(ref):
    p = sh("kubectl", "-n", ref["namespace"], "get", "secret", ref["name"], "-o", "json", check=False)
    if p.returncode:
        return None
    v = json.loads(p.stdout).get("data", {}).get(ref["key"])
    return base64.b64decode(v).decode() if v else None


def store_secret(ref, value):
    manifest = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": ref["name"], "namespace": ref["namespace"]},
                "stringData": {ref["key"]: value}}
    sh("kubectl", "apply", "-f", "-", input=json.dumps(manifest))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rotate", action="append", default=[], metavar="CLIENT")
    ap.add_argument("--login-link", metavar="USER")
    a = ap.parse_args()
    spec = json.loads((Path(__file__).parent / "spec.json").read_text())
    api = API(spec["url"])

    groups = {g["name"]: g for g in api.all("/api/user-groups")}
    for g in spec["groups"]:
        if g["name"] not in groups:
            groups[g["name"]] = api.call("POST", "/api/user-groups", g)
            print("group created:", g["name"])

    users = {u["username"]: u for u in api.all("/api/users")}
    for u in spec["users"]:
        if u["username"] not in users:
            body = {k: v for k, v in u.items() if k != "groups"} | {"emailVerified": True,
                                                                     "displayName": u.get("firstName", u["username"])}
            users[u["username"]] = api.call("POST", "/api/users", body)
            print("user created:", u["username"])
    for g in spec["groups"]:
        want = {users[u["username"]]["id"] for u in spec["users"] if g["name"] in u.get("groups", [])}
        have = {m["id"] for m in api.call("GET", f"/api/user-groups/{groups[g['name']]['id']}")["users"] or []}
        if want - have:
            api.call("PUT", f"/api/user-groups/{groups[g['name']]['id']}/users", {"userIds": sorted(want | have)})
            print("group members:", g["name"], "+", len(want - have))

    clients = {c["id"]: c for c in api.all("/api/oidc/clients")}  # the client id is what apps send as client_id
    for c in spec["clients"]:
        body = {"id": c["name"], "name": c["name"], "callbackURLs": c["callbackURLs"], "logoutCallbackURLs": c.get("logoutCallbackURLs", []),
                "launchURL": c.get("launchURL", ""), "isPublic": False, "pkceEnabled": True, "isGroupRestricted": True,
                "skipConsent": True}
        created = c["name"] not in clients
        if not created:
            cid = c["name"]
            api.call("PUT", f"/api/oidc/clients/{cid}", body)
        else:
            cid = api.call("POST", "/api/oidc/clients", body)["id"]
            print("client created:", c["name"])
        api.call("PUT", f"/api/oidc/clients/{cid}/allowed-user-groups",
                 {"userGroupIds": [groups[n]["id"] for n in c["allowedGroups"]]})
        current = k8s_secret_value(c["secret"])
        if created or current is None or c["name"] in a.rotate:
            new = "".join(secrets.choice(ALPHABET) for _ in range(48))
            old = {s["id"] for s in api.call("GET", f"/api/oidc/clients/{cid}/secrets") or []}
            mine = api.call("POST", f"/api/oidc/clients/{cid}/secrets", {"secret": new})["id"]
            store_secret(c["secret"], new)
            for sid in old - {mine}:
                api.call("DELETE", f"/api/oidc/clients/{cid}/secrets/{sid}")
            print("client secret stored in", f"{c['secret']['namespace']}/{c['secret']['name']}")
        print(f"client {c['name']}: id {cid}")

    if a.login_link:
        t = api.call("POST", f"/api/users/{users[a.login_link]['id']}/one-time-access-token", {"ttl": "24h"})["token"]
        print(f"{spec['url']}/lc/{t}")


main()
