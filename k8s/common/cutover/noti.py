#!/usr/bin/env python3
"""One-off: point the noti namespace at the common RustFS (per-service keys; the cleanup CronJob uses STS), drop SeaweedFS.
Data was copied beforehand with `rc mirror`. PVC data-s3-0 is kept until you delete it."""
import json, subprocess, sys

EP = "http://rustfs.common.svc:9000"
NS = "noti"


def k(*a, inp=None, check=True):
    p = subprocess.run(["kubectl", "-n", NS, *a], input=inp, capture_output=True, text=True)
    if p.returncode and check:
        sys.exit(f"{a}: {p.stderr}")
    return p.stdout


def sk(secret, key):
    return {"secretKeyRef": {"name": secret, "key": key}}


def setenv(c, name, value=None, secret=None, key=None):
    c["env"] = [e for e in c.get("env", []) if e["name"] != name]
    c["env"].append({"name": name, "valueFrom": sk(secret, key)} if secret else {"name": name, "value": value})


def drop(c, *names):
    c["env"] = [e for e in c.get("env", []) if e["name"] not in names]


def edit(kind, name, fn, pod=lambda o: o["spec"]["template"]["spec"]):
    o = json.loads(k("get", kind, name, "-o", "json"))
    o["metadata"].pop("annotations", None)
    fn(pod(o)["containers"][0], pod(o))
    k("replace", "-f", "-", inp=json.dumps(o))


def cmedit(name, fn):
    o = json.loads(k("get", "cm", name, "-o", "json"))
    o["metadata"].pop("annotations", None)
    fn(o["data"])
    k("replace", "-f", "-", inp=json.dumps(o))


cmedit("noti-env", lambda d: (d.pop("AWS_ACCESS_KEY_ID", None), d.__setitem__("AWS_ENDPOINT_URL_S3", EP)))
cmedit("noti-runner-env", lambda d: d.__setitem__("AWS_ENDPOINT_URL_S3", EP))


def app_envfrom(c, _):
    c["envFrom"] = [e for e in c.get("envFrom", []) if e.get("secretRef", {}).get("name") != "rustfs-noti-app"]
    c["envFrom"].append({"secretRef": {"name": "rustfs-noti-app"}})  # last wins over Secret sandbox


for d in ("web", "worker", "runner-test"):
    edit("deploy", d, app_envfrom)


def athena(c, _):
    setenv(c, "S3_ENDPOINT", EP)
    setenv(c, "AWS_ENDPOINT_URL_S3", EP)
    setenv(c, "AWS_ACCESS_KEY_ID", secret="rustfs-noti-app", key="AWS_ACCESS_KEY_ID")
    setenv(c, "AWS_SECRET_ACCESS_KEY", secret="rustfs-noti-app", key="AWS_SECRET_ACCESS_KEY")


edit("deploy", "athena", athena)


def trino(c, _):
    setenv(c, "S3_ENDPOINT", EP)
    setenv(c, "S3_ACCESS_KEY", secret="rustfs-noti-app", key="AWS_ACCESS_KEY_ID")
    setenv(c, "S3_SECRET_KEY", secret="rustfs-noti-app", key="AWS_SECRET_ACCESS_KEY")


edit("deploy", "trino", trino)


def trino_cfg(d):
    for f in ("hive.properties", "iceberg.properties"):
        v = d[f]
        v = v.replace("s3.endpoint=http://s3.noti.svc:8333", "s3.endpoint=${ENV:S3_ENDPOINT}")
        v = v.replace("s3.aws-access-key=sandbox", "s3.aws-access-key=${ENV:S3_ACCESS_KEY}")
        d[f] = v


cmedit("trino-config", trino_cfg)


def cleanup(c, pod):
    drop(c, "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")
    setenv(c, "AWS_ENDPOINT_URL_S3", EP)
    setenv(c, "AWS_ENDPOINT_URL_STS", EP)
    setenv(c, "AWS_ROLE_ARN", "arn:aws:iam::rustfs:role/noti-cleanup")  # any value; RustFS maps the token's audience to svc-noti-cleanup
    setenv(c, "AWS_WEB_IDENTITY_TOKEN_FILE", "/var/run/secrets/rustfs/token")
    setenv(c, "AWS_ROLE_SESSION_NAME", "noti-s3-cleanup")
    c.setdefault("volumeMounts", []).append({"name": "rustfs-token", "mountPath": "/var/run/secrets/rustfs", "readOnly": True})
    pod.setdefault("volumes", []).append({"name": "rustfs-token", "projected": {"sources": [
        {"serviceAccountToken": {"audience": "rustfs-noti-cleanup", "expirationSeconds": 3600, "path": "token"}}]}})


edit("cronjob", "s3-cleanup", cleanup, pod=lambda o: o["spec"]["jobTemplate"]["spec"]["template"]["spec"])

# SeaweedFS goes away; PVC data-s3-0 stays
for kind, names in (("sts", ["s3"]), ("deploy", ["s3-admin"]), ("svc", ["s3", "s3-admin"]), ("secret", ["s3-config", "s3-admin"])):
    k("delete", kind, *names, "--ignore-not-found")
ir = json.loads(k("get", "ingressroute", "sandbox", "-o", "json"))
ir["metadata"].pop("annotations", None)
ir["spec"]["routes"] = [r for r in ir["spec"]["routes"] if "/s3" not in r["match"]]
k("replace", "-f", "-", inp=json.dumps(ir))
k("patch", "secret", "sandbox", "--type=json", "-p",
  json.dumps([{"op": "remove", "path": f"/data/{x}"} for x in ("S3_SECRET_KEY", "AWS_SECRET_ACCESS_KEY")]))
print("noti done")
