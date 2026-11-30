#!/usr/bin/env python3
"""Idempotent IAM for the homelab RustFS: one bucket-scoped policy + one user per service (services.json).

Needs `rc` and `kubectl` on PATH and an rc alias for the root account (default `common`).
Existing users keep their secret key (read back from their first k8s Secret, or ~/.rustfs-keys/<service> for services
outside k8s); rotate by deleting that Secret/file and rerunning.

  ./apply.py [--alias common] [--only dms-app,lobehub]
"""
import argparse, base64, json, os, secrets, string, subprocess, sys, tempfile
from pathlib import Path

RO = ["s3:GetObject", "s3:GetObjectVersion", "s3:GetObjectTagging"]
RW = RO + ["s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload", "s3:PutObjectTagging"]
LIST = ["s3:ListBucket", "s3:GetBucketLocation", "s3:ListBucketMultipartUploads"]
TABLES = ["admin:" + n for n in (
    "GetTableCatalog GetTableBucket SetTableBucket GetTableNamespace SetTableNamespace UpdateTableNamespaceProperties "
    "DeleteTableNamespace GetTable SetTable CreateTable ClaimTableLocation RegisterTable CommitTable DeleteTable "
    "GetTableMetadataLocation SetTableMetadataLocation GetTableMetadata SetTableMetadata").split()]
TABLES_RO = ["admin:" + n for n in "GetTableCatalog GetTableBucket GetTableNamespace GetTable GetTableMetadataLocation GetTableMetadata".split()]
ALPHABET = string.ascii_letters + string.digits


def run(*cmd, input=None, check=True):
    p = subprocess.run(cmd, input=input, capture_output=True, text=True)
    if check and p.returncode:
        sys.exit(f"{' '.join(cmd)}\n{p.stdout}{p.stderr}")
    return p


def policy_doc(grants):
    stmts = []
    for g in grants:
        b, prefix = g["bucket"], g.get("prefix", "")
        actions = RW if g["mode"] == "rw" else RO
        stmts.append({"Effect": "Allow", "Action": actions, "Resource": [f"arn:aws:s3:::{b}/{prefix}*"]})
        cond = {"StringLike": {"s3:prefix": [f"{prefix}*"]}} if prefix else None
        stmt = {"Effect": "Allow", "Action": LIST, "Resource": [f"arn:aws:s3:::{b}"]}
        if cond:
            stmt["Condition"] = cond
        stmts.append(stmt)
        if g.get("tables"):  # S3 Tables (Iceberg REST catalog) admin actions; scoped to the bucket ARN
            stmts.append({"Effect": "Allow", "Action": TABLES if g["tables"] == "rw" else TABLES_RO, "Resource": [f"arn:aws:s3:::{b}", f"arn:aws:s3:::{b}/*"]})
    stmts.append({"Effect": "Allow", "Action": ["s3:ListAllMyBuckets"], "Resource": ["arn:aws:s3:::*"]})
    return {"Version": "2012-10-17", "Statement": stmts}


def existing_secret(svc, spec):
    for s in spec["secrets"]:
        p = run("kubectl", "-n", s["namespace"], "get", "secret", s["name"], "-o", "json", check=False)
        if p.returncode == 0:
            return base64.b64decode(json.loads(p.stdout)["data"]["AWS_SECRET_ACCESS_KEY"]).decode()
    f = Path.home() / ".rustfs-keys" / svc
    if f.exists():
        return f.read_text().strip()
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--alias", default="common")
    ap.add_argument("--only")
    ap.add_argument("--endpoint-in-secret", default="http://rustfs.common.svc:9000")
    a = ap.parse_args()
    spec = json.loads((Path(__file__).parent / "services.json").read_text())
    for b in spec["buckets"]:
        run("rc", "mb", f"{a.alias}/{b}", "--ignore-existing")
    only = set(a.only.split(",")) if a.only else None
    for svc, s in spec["services"].items():
        if only and svc not in only:
            continue
        pol = f"svc-{svc}"
        with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
            json.dump(policy_doc(s["grants"]), f); f.flush()
            run("rc", "admin", "policy", "create", a.alias, pol, f.name)
        if s.get("stsOnly"):  # the policy is assumed through STS (11-rustfs-env.yaml ROLE_POLICY_*); no user, no key
            run("rc", "admin", "user", "rm", a.alias, f"svc-{svc}", check=False)
            print(f"{svc}: policy {pol} (STS only)")
            continue
        secret = existing_secret(svc, s) or "".join(secrets.choice(ALPHABET) for _ in range(40))
        user = f"svc-{svc}"
        run("rc", "admin", "user", "add", a.alias, user, secret)
        run("rc", "admin", "policy", "attach", a.alias, pol, "--user", user)
        if not s["secrets"]:
            d = Path.home() / ".rustfs-keys"; d.mkdir(mode=0o700, exist_ok=True)
            (d / svc).write_text(secret + "\n"); (d / svc).chmod(0o600)
        for t in s["secrets"]:
            manifest = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": t["name"], "namespace": t["namespace"],
                        "labels": {"app.kubernetes.io/managed-by": "rustfs-iam", "rustfs.homelab/service": svc}},
                        "stringData": {"AWS_ACCESS_KEY_ID": user, "AWS_SECRET_ACCESS_KEY": secret,
                                       "AWS_ENDPOINT_URL_S3": a.endpoint_in_secret}}
            run("kubectl", "apply", "-f", "-", input=json.dumps(manifest))
        print(f"{svc}: user {user}, policy {pol}, secrets {[x['namespace'] + '/' + x['name'] for x in s['secrets']] or '~/.rustfs-keys/' + svc}")


main()
