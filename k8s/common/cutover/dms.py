#!/usr/bin/env python3
"""One-off: point the dms namespace at the common RustFS with per-service keys (secrets from ../iam/apply.py), then rerun seed."""
import json, subprocess, sys

EP = "http://rustfs.common.svc:9000"
NS = "dms"


def kj(*a, inp=None):
    p = subprocess.run(["kubectl", "-n", NS, *a], input=inp, capture_output=True, text=True)
    if p.returncode:
        sys.exit(p.stderr)
    return p.stdout


def sk(secret, key):
    return {"secretKeyRef": {"name": secret, "key": key}}


def setenv(c, name, value=None, secret=None, key=None):
    c["env"] = [e for e in c.get("env", []) if e["name"] != name]
    c["env"].append({"name": name, "valueFrom": sk(secret, key)} if secret else {"name": name, "value": value})


# 1. shared env: endpoints only, no credentials
cm = json.loads(kj("get", "cm", "dms-env", "-o", "json"))
d = cm["data"]
for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "PYICEBERG_CATALOG__DEFAULT__S3__ACCESS_KEY_ID",
          "PYICEBERG_CATALOG__DEFAULT__S3__SECRET_ACCESS_KEY"):
    d.pop(k, None)
d["AWS_ENDPOINT_URL_S3"] = EP
d["PYICEBERG_CATALOG__DEFAULT__S3__ENDPOINT"] = EP
d["PYICEBERG_CATALOG__DEFAULT__URI"] = EP + "/iceberg"
cm["metadata"].pop("annotations", None)
kj("replace", "-f", "-", inp=json.dumps(cm))


def app_creds(c):
    c["envFrom"] = [{"configMapRef": {"name": "dms-env"}}, {"secretRef": {"name": "rustfs-dms-app"}}]
    setenv(c, "PYICEBERG_CATALOG__DEFAULT__S3__ACCESS_KEY_ID", secret="rustfs-dms-app", key="AWS_ACCESS_KEY_ID")
    setenv(c, "PYICEBERG_CATALOG__DEFAULT__S3__SECRET_ACCESS_KEY", secret="rustfs-dms-app", key="AWS_SECRET_ACCESS_KEY")
    if any(e["name"] == "DMS_S3_ENDPOINT" for e in c.get("env", [])):
        setenv(c, "DMS_S3_ENDPOINT", EP)
        setenv(c, "DMS_S3_ACCESS_KEY_ID", secret="rustfs-dms-app", key="AWS_ACCESS_KEY_ID")
        setenv(c, "DMS_S3_SECRET_ACCESS_KEY", secret="rustfs-dms-app", key="AWS_SECRET_ACCESS_KEY")


def edit(kind, name, fn):
    o = json.loads(kj("get", kind, name, "-o", "json"))
    o["metadata"].pop("annotations", None)
    fn(o["spec"]["template"]["spec"]["containers"][0])
    kj("replace", "-f", "-", inp=json.dumps(o))


edit("deploy", "control-plane", app_creds)
edit("deploy", "worker", app_creds)


def athena(c):
    setenv(c, "S3_ENDPOINT", EP)
    setenv(c, "AWS_ACCESS_KEY_ID", secret="rustfs-dms-athena", key="AWS_ACCESS_KEY_ID")
    setenv(c, "AWS_SECRET_ACCESS_KEY", secret="rustfs-dms-athena", key="AWS_SECRET_ACCESS_KEY")


edit("deploy", "athena", athena)


def trino(c):
    setenv(c, "S3_ENDPOINT", EP)
    setenv(c, "S3_ACCESS_KEY", secret="rustfs-dms-trino", key="AWS_ACCESS_KEY_ID")
    setenv(c, "S3_SECRET_KEY", secret="rustfs-dms-trino", key="AWS_SECRET_ACCESS_KEY")


edit("deploy", "trino", trino)
tc = json.loads(kj("get", "cm", "trino-config", "-o", "json"))
for k in ("hive.properties", "iceberg.properties"):
    v = tc["data"][k]
    v = v.replace("s3.endpoint=http://rustfs-lake:9000", "s3.endpoint=${ENV:S3_ENDPOINT}")
    v = v.replace("s3.aws-access-key=lakeadmin", "s3.aws-access-key=${ENV:S3_ACCESS_KEY}")
    v = v.replace("s3.aws-secret-key=lakeadmin123", "s3.aws-secret-key=${ENV:S3_SECRET_KEY}")
    tc["data"][k] = v
tc["metadata"].pop("annotations", None)
kj("replace", "-f", "-", inp=json.dumps(tc))

# 2. seed Job (immutable): recreate with the new env, run it
job = json.loads(kj("get", "job", "seed", "-o", "json"))
kj("delete", "job", "seed", "--wait=true")
c = job["spec"]["template"]["spec"]["containers"][0]
app_creds(c)
new = {"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": "seed", "namespace": NS},
       "spec": {"backoffLimit": job["spec"].get("backoffLimit", 6),
                "template": {"metadata": {"labels": {"app": "seed"}}, "spec": job["spec"]["template"]["spec"]}}}
new["spec"]["template"]["spec"].pop("nodeName", None)
kj("create", "-f", "-", inp=json.dumps(new))
