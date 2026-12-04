# Homelab `common` namespace

Shared services of the k3s node pc01. One RustFS for every service that needs object storage, plus the SSO (Casdoor) and the shared Postgres it runs on.

| What | Where |
|---|---|
| RustFS S3 API | in cluster `http://rustfs.common.svc:9000`; host `127.0.0.1:30950` (NodePort `rustfs-host`, for Podman/cloudflared); WARP `https://rustfs-s3.homelab.kyng.io.vn` |
| RustFS console | `https://rustfs.homelab.kyng.io.vn/rustfs/console/` (WARP only, SSO) |
| Casdoor (SSO, passkeys) | `https://sso.kyng.io.vn` (public, Cloudflare tunnel MiniPC -> NodePort 30951) |
| DBX (SQL workbench) | `https://dbx.homelab.kyng.io.vn` (WARP only), admin password in `~/dbx-password.txt` |

WARP-only publishing comes from `homelab-gateway` (it watches Services; no change needed here).

## Files

```
00-namespace.yaml  10-rustfs.yaml  11-rustfs-env.yaml  12-k8s-oidc.yaml  15-postgres.yaml  20-casdoor.yaml  30-dbx.yaml
scripts/bootstrap-secrets.sh   random secrets, created once (rustfs-root, postgres-admin, casdoor-env, dbx-admin)
scripts/sync-k8s-oidc.sh       copy the API server's OIDC discovery + JWKS into ConfigMap k8s-oidc
iam/services.json + apply.py   buckets, per-service policies/users, Secrets in the consumer namespaces
postgres/apply.sh              one role + database per service on the shared Postgres (Secret <service>-db)
casdoor/spec.json + apply.py   Casdoor organization, roles, users, OIDC applications (secret -> Kubernetes Secret)
casdoor/apps/<app>/           per-application sign-in page CSS/HTML (spec `settingsFiles`)
dbx/spec.json + apply.py       DBX Trino driver, saved connections, 9router AI config
cutover/{dms,noti}.py          the one-off migrations (kept as a record; do not rerun)
```

Fresh install: `kubectl apply -f 00-namespace.yaml`, `scripts/bootstrap-secrets.sh`, `scripts/sync-k8s-oidc.sh`, apply the rest in
file order, then `postgres/apply.sh casdoor`, `casdoor/apply.py` and `iam/apply.py` (needs `rc` with alias `common` = root credentials from
Secret `rustfs-root`, e.g. `rc alias set common http://127.0.0.1:30950 rustfs-root "$(kubectl -n common get secret rustfs-root -o jsonpath='{.data.RUSTFS_SECRET_KEY}' | base64 -d)"`).

## Who can touch what (`iam/services.json`)

Nobody uses the root key. One IAM user + policy `svc-<service>` per service, limited to bucket (and prefix) and to read or read/write:

| Service | Buckets | Credential delivery |
|---|---|---|
| `dms-app` (control-plane, worker, seed) | `dms-local` rw, `lake` rw + S3 Tables admin | Secret `dms/rustfs-dms-app` |
| `dms-athena` (athena shim) | `lake` rw, table metadata read | Secret `dms/rustfs-dms-athena` |
| `dms-trino` | `lake` read, `lake/athena-results/` rw, table metadata read | Secret `dms/rustfs-dms-trino` |
| `noti-app` | `non-prod-uat-{bronze,gold,operations}-123456789012-ap-southeast-1` rw | Secret `noti/rustfs-noti-app` |
| `noti-cleanup` (CronJob) | `…-operations-…` prefixes `noti/runs/`, `noti/athena/`, `athena-results/` | **STS only** (no user, no key; see below) |
| `casdoor` | `casdoor-files` rw (private) | Secret `common/rustfs-casdoor`, used by the Casdoor storage provider `rustfs` |
| `lobehub` (Podman) | `lobehub-files` rw (+ anonymous read, CORS set on the bucket) | `~/lobehub/.env`, copy in `~/.rustfs-keys/lobehub` |

Secrets hold `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_ENDPOINT_URL_S3`. `apply.py` is idempotent and keeps existing keys;
to rotate, delete the Secret (or `~/.rustfs-keys/<service>`) and rerun it. New service: add an entry, run `apply.py`, mount the Secret.
`lake` is an S3 Tables bucket: object reads/writes under a table also need the `admin:*Table*` actions, which is why trino/athena
get `GetTableMetadata` (without it Trino fails with "Error accessing metadata file").

## STS for pods (no stored secret)

RustFS validates Kubernetes ServiceAccount tokens (`AssumeRoleWithWebIdentity`) through the static `k8s-oidc` discovery copy. One hidden OIDC
provider per identity in `11-rustfs-env.yaml` (`RUSTFS_IDENTITY_OPENID_*_<id>`): its `CLIENT_ID` is the token audience, `ROLE_POLICY` the
policy the session gets. Live today: `noticleanup` (audience `rustfs-noti-cleanup`, policy `svc-noti-cleanup`), used by CronJob
`noti/s3-cleanup`. Pod side (boto3/AWS SDK pick it up by themselves):

```yaml
env: [AWS_ENDPOINT_URL_S3=http://rustfs.common.svc:9000, AWS_ENDPOINT_URL_STS=http://rustfs.common.svc:9000,
      AWS_ROLE_ARN=arn:aws:iam::rustfs:role/<anything>, AWS_WEB_IDENTITY_TOKEN_FILE=/var/run/secrets/rustfs/token]
volumes: [{name: rustfs-token, projected: {sources: [{serviceAccountToken: {audience: rustfs-noti-cleanup, expirationSeconds: 3600, path: token}}]}}]
```

Limit: RustFS maps by audience only (a Kubernetes token has no flat claim for a policy name), so any pod that can mint a token with that audience gets
that policy. Keep audiences unguessable per sensitive service and do not grant STS identities broad policies. If the API server's SA signing key is
ever rotated, rerun `scripts/sync-k8s-oidc.sh`. Clients that cannot do web identity (Trino, PyIceberg, LobeHub) use the static keys above.

## Shared Postgres

`postgres-0` (Postgres 17, 5 Gi) in `common`; the superuser is only in Secret `postgres-admin`. A service gets its own role and database with
`postgres/apply.sh <service>` (Secret `<service>-db`: user, database, password). Today: `casdoor`, `mailgate` (usage history). It is separate from the dms and noti Postgres on purpose.

## Console SSO and passkeys

Console login goes to Casdoor (application `rustfs-console`, PKCE S256, database on the shared Postgres). There is one organization: `built-in`, display name
**Homelab**. It has to be `built-in`: Casdoor hardcodes that name as the root organization, and only its users are global admins who can manage Casdoor itself (an
organization of another name can never be root). So every user here can sign in to all applications (`rustfs-console`, `9router`) *and* open the Casdoor admin UI. Users:
`built-in/kyle` (role `consoleAdmin`; the account you use) and the undeletable `built-in/admin` (email `admin@example.com`, unused). Log in with just `kyle`.
Adding another person needs *Has privilege consent* on the organization (enabled) and makes them a global admin too; RustFS limits by role, 9router checks nothing.
Password of `built-in/kyle`: initial one in `~/casdoor-kyle-builtin-password.txt` (change it in the UI).
The issuer is Casdoor's fixed `origin` (`https://sso.kyng.io.vn`), so RustFS discovers it over that public name (allowlisted in `RUSTFS_OUTBOUND_ALLOW_ORIGINS`; it works
from pods over the internet). It is also the WebAuthn RP ID, so passkeys only work on that name (moved from auth.homelab.kyng.io.vn on 2026-11-30; no passkey existed yet, so none were lost). Casdoor is public on purpose (it is the identity provider): its login has a 5-failure / 15 min lockout, so use passkeys and strong passwords. The DNS record is in the `cloudflare` repo, the ingress rule in the host `~/.cloudflared/config.yml`; Cloudflare blocks the default Python user agent (error 1010), so `apply.py` sends its own.
Roles are named after RustFS policies (`consoleAdmin`, `readwrite`, `readonly`) and arrive as the flat `roles` claim (the application uses token format
JWT-Custom with a `roles` attribute). Sessions last 8 h. The RustFS root key stays as break-glass.

`casdoor/apply.py` authenticates with the `app-built-in` client id/secret read from the database, so it does not depend on any user password.
Enrol a passkey in `https://sso.kyng.io.vn/account` (WebAuthn credentials -> Add), then use the WebAuthn tab on the login page.
Storage provider `rustfs` (type MinIO = S3 with path-style, bucket `casdoor-files`, key `svc-casdoor`, attached to `app-built-in` and `rustfs-console`) is what Face ID and uploads need.
Applications whose users upload avatars need a public URL, which RustFS (cluster-only) cannot give: storage provider `casdoor-files`
(Local File System, attached to `mailgate`) writes to PVC `casdoor-data` mounted at `/files` and Casdoor serves it at
`https://sso.kyng.io.vn/files/...`. Casdoor lists directories there; the tunnel (`~/.cloudflared/config.yml`) answers 404 to any
`/files/.../` URL, so only exact file names are reachable.
The URL Casdoor returns for an object is `http://rustfs.common.svc:9000/<key>` (no bucket, in-cluster host), so images are not viewable from a browser through it.
Verified: RustFS and 9router SSO login as `built-in/kyle` (password). Not verified: passkey login, `built-in/kyle` opening the Casdoor admin UI.

## 9router login via Casdoor

9router (Podman quadlet on the host, not in k8s) supports OIDC for its dashboard (and SAML). `9router/apply.py` sets `authMode: both` with issuer `https://sso.kyng.io.vn`,
client `9router` (Casdoor application in `homelab`, secret in Secret `oidc-9router`): the login page shows *Sign in with Casdoor* next to the password.
The password stays as break-glass (the initial one in Podman secret `9router_initial_password`). 9router checks no claim or group: whoever Casdoor
authenticates for the application gets the dashboard. The application is in the single `built-in` organization like RustFS (verified end to end as `built-in/kyle`).

Passkeys are per account, not copyable: Casdoor uses the account id (`owner/name`) as the WebAuthn user handle, and go-webauthn rejects a login whose handle differs from the account's (`userHandle and User ID do not match`), while a discoverable (no username) login looks the credential up across all accounts and would pick the first one. Enrol a separate passkey on each account (`https://sso.kyng.io.vn/account`).

Known 9router bug: choosing "OIDC only" in its dashboard stores `authMode: sso`, which its OIDC code rejects (`/login?error=oidc_not_configured`). Use *Both*, or set
`authMode` to `oidc` directly (recipe in `9router/apply.py`; hit on 2026-11-30 and fixed that way, DB backup `data.sqlite.bak-before-authmode` in the 9router data dir).

Application logos (`casdoor/spec.json`: `logo`, `favicon`): RustFS uses the wordmark from its docs site (`docs.rustfs.com/images/logo.svg`) and favicon from `rustfs.com`;
9router has no logo link on its homepage (`9router.com` only embeds a data-URI icon), so the "9R" icon served by the dashboard itself
(`https://9router.kyng.io.vn/icons/icon-512.svg`) is used. `app-built-in` keeps Casdoor's own logo.

## DBX (database workbench)

One admin login (DBX has a single password: Secret `dbx-admin`, copy in `~/dbx-password.txt`; no SSO). Connections are saved server-side by `dbx/apply.py`
(upsert by id, so ones you add in the UI stay): `dms / Postgres` (every database of the server), `dms / Trino` (all catalogs: hive, iceberg, system, ...),
and the same two for noti, which show as failing while noti is scaled to 0. Postgres is read-only on purpose: role `dbx_reader`
(`pg_read_all_data`, `pg_read_all_settings`, `pg_monitor`; password in Secret `dbx-readers`, created in `dms/db-0` and `noti/postgres-0` with
`CREATE ROLE dbx_reader LOGIN` + `GRANT ...`); a `CREATE TABLE` is refused with *permission denied for schema public*. Trino has no authentication, so
anyone with DBX can write to catalogs that allow it (hive, iceberg): that is the Trino config, not DBX. The Trino JDBC driver is installed by the script
(it needs internet once, then lives on the PVC).

AI assistant: provider `9router` (OpenAI-compatible, `https://9router.kyng.io.vn/v1`, default model `ag/claude-sonnet-4-6`) with its own 9router API key `dbx-homelab`
(Secret `dbx-9router`; revoke or rotate it in the 9router dashboard, then update the Secret and rerun `apply.py`). The public URL is used because the Podman-only
9router listens on host loopback, which pods cannot reach. Upstream model availability on 9router varies (some `ag/` and `gc/` models answered 404/403 today);
change the model in `dbx/spec.json` or in the DBX AI settings.

Not covered: LobeHub's Postgres (ParadeDB in Podman, not published outside its network).

## Leftovers to delete once you are happy

Old data is kept for rollback: PVCs `dms/data-rustfs-dms-0`, `dms/data-rustfs-lake-0`, `noti/data-s3-0` (reclaim policy Delete: removing the PVC removes the data)
`lab/spark-parquet-minio` is a self-contained MinIO experiment (own docker-compose); not part of this.
