#!/usr/bin/env python3
"""Idempotent DBX provisioning from spec.json: Trino driver, saved connections (secrets read from Kubernetes Secrets), the 9router AI config.

DBX has one admin password (Secret common/dbx-admin). Connections are upserted by id, so connections you add in the UI are kept.
Run on the node or with WARP on:  ./apply.py
"""
import base64, http.cookiejar, json, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path


def secret(ref):
    p = subprocess.run(["kubectl", "-n", ref["namespace"], "get", "secret", ref["name"], "-o", "json"], capture_output=True, text=True)
    if p.returncode:
        sys.exit(p.stderr)
    return base64.b64decode(json.loads(p.stdout)["data"][ref["key"]]).decode().strip()


class Dbx:
    def __init__(self, url, password):
        self.url = url.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.call("POST", "/api/auth/login", {"password": password})

    def call(self, method, path, body=None, timeout=120):
        req = urllib.request.Request(self.url + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with self.opener.open(req, timeout=timeout) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            sys.exit(f"{method} {path}: {e.code} {e.read().decode()[:400]}")


def main():
    spec = json.loads((Path(__file__).parent / "spec.json").read_text())
    api = Dbx(spec["url"], secret({"namespace": "common", "name": "dbx-admin", "key": "DBX_PASSWORD"}))

    have = {i["db_type"] for i in api.call("GET", "/api/agents/installed") or [] if i.get("installed")}
    for d in spec["drivers"]:
        if d not in have:
            api.call("POST", "/api/agents/install", {"dbType": d}, timeout=600)
            print("driver installed:", d)

    configs = []
    for c in spec["connections"]:
        cfg = {k: v for k, v in c.items() if k != "password_from"}
        cfg["password"] = secret(c["password_from"]) if "password_from" in c else ""
        configs.append(cfg)
    api.call("POST", "/api/connection/save", {"configs": configs})
    print("connections saved:", ", ".join(c["id"] for c in spec["connections"]))

    ai = spec["ai"]
    api.call("POST", "/api/ai/config-item", {"config": {
        "id": ai["id"], "name": ai["name"], "isDefault": True, "provider": ai["provider"], "apiKey": secret(ai["api_key_from"]),
        "authMethod": "bearer", "endpoint": ai["endpoint"], "model": ai["model"], "apiStyle": "completions"}})
    api.call("POST", "/api/ai/default-config", {"configId": ai["id"]})
    print("AI config saved:", ai["name"], ai["model"])


main()
