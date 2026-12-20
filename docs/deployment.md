# Deployment

This document is a reference for packaging and optional deployment experiments.
Deployment infrastructure is not a completion criterion for NEXORA's
portfolio-focused engineering goal. The primary evidence for code quality is
the repository's architecture, reproducible evaluation, automated tests, and
exact-head CI checks.

## Current integration verification (2026-12-20)

PR #30 head `54d3c3212d79e12f6e559d1786e6e76c828b2bc5` passed GitHub Actions run
[#677](https://github.com/Sujeet-Kona/NEXORA/actions/runs/50629157414).
The PostgreSQL/Qdrant test job completed production Compose configuration and
stack smoke checks, database migrations, dependency security audit, backend
byte-compilation, Ruff lint, the deterministic offline retrieval benchmark,
and **769 tests** (149.14 seconds). The separate native ARM64 production API
image build also passed.

The Playwright browser suite uses mocked API responses; it validates frontend
behavior but is not a live browser-to-backend end-to-end run. This is
repository/CI evidence, not a live deployment claim. It does not establish
target-host model performance, external-provider availability, off-host
backup, or a completed isolated restore drill. The successful Compose smoke
test validates the CI environment only.

## OCI Always Free target sizing (checked 2026-12-19)

Oracle's current Always Free allowance for `VM.Standard.A1.Flex` is the first
1,500 OCPU-hours and 9,000 GB-hours per month, equivalent to **2 OCPUs and
12 GB RAM for one continuously running VM**. Do not plan this deployment around
the older 4-OCPU/24-GB figures sometimes quoted in tutorials.

The published Always Free storage allowance includes **200 GB total block
volume** (boot and attached volumes combined) and **20 GB Object Storage** with
50,000 Object Storage API requests per month. Object Storage is the intended
destination for encrypted off-host backups, subject to those quotas.

Important region and capacity constraints:

- Always Free A1 compute and Always Free block volumes must be provisioned in
  the tenancy's home region.
- The home region cannot be changed after the tenancy is provisioned.
- Oracle warns that A1 capacity can be temporarily unavailable; an
  out-of-host-capacity error may require trying another availability domain or
  waiting. It does not guarantee capacity in either Indian region.
- Oracle lists Hyderabad (`ap-hyderabad-1`) and Mumbai (`ap-mumbai-1`) as
  Indian regions. Choose the home region before account creation.
- Account verification may require a phone number and a credit card.

For this 2-OCPU/12-GB target, use the OpenRouter free route for LLM generation
rather than running the default 8B Ollama model locally. Keep BGE-M3 embeddings
and the cross-encoder local only if measured memory and latency are acceptable
on the actual VM. This has not yet been verified. OpenRouter receives retrieved
document passages; use only public or synthetic demo documents unless its
current data-handling terms are suitable.

Official references:
- [Always Free resource limits](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)
- [OCI home-region rules](https://docs.oracle.com/en-us/iaas/Content/Identity/Tasks/managingregions.htm)
- [OCI regions and availability domains](https://docs.oracle.com/en-us/iaas/Content/General/Concepts/regions.htm)
- [Oracle Cloud Free Tier](https://www.oracle.com/cloud/free/)

No OCI VM, DNS record, or public deployment is claimed until the account owner
creates the tenancy, chooses its home region, and provisions the Always Free
resources.

The production Compose file uses project-scoped container names (no fixed `container_name`) so a separate `-p` project can be used for restore testing. Only the API port is published and it defaults to loopback.

See [backup and restore](backup-restore.md) for the encrypted single-host backup and isolated restore scripts. A successful script invocation is not a completed disaster-recovery sign-off until the application-level checks are recorded.

## Packaging artifacts

| File | Purpose |
|------|---------|
| `Dockerfile` | Multi-stage build → slim, non-root API image (uvicorn on 8000). |
| `docker-entrypoint.sh` | Waits for Postgres, runs `alembic upgrade head`, then `exec`s the CMD. |
| `docker-compose.prod.yml` | Wires API + `postgres:17` + `qdrant:v1.19.1` with named volumes. |
| `docker-compose.yml` | Dev-only: Postgres + Qdrant (no API). |
| `.dockerignore` | Keeps `.git`, `.venv`, `.env`, tests, caches, and `*.md` out of the image. |
| `.github/workflows/ci.yml` | CI: PostgreSQL 17 + Qdrant services, production Compose build/start/readiness and frontend smoke, migrations, `pip-audit`, compileall, Ruff, Playwright browser E2E, pytest, and native ARM64 image build. |

## The API image

- Base `python:3.12-slim`, `# syntax=docker/dockerfile:1`, multi-stage.
- **Builder** stage installs build-essential and pip-installs `requirements.txt`
  into a virtualenv at `/opt/venv`.
- **Runtime** stage copies the venv + `backend` + `alembic` + `alembic.ini` +
  entrypoint, creates a non-root system user `app`, sets `PYTHONUNBUFFERED=1`,
  `PYTHONDONTWRITEBYTECODE=1`, `STORAGE_PATH=/app/storage`, and
  `HF_HOME=/app/.cache/huggingface`; creates and `chown`s both writable
  directories, and runs as `USER app`.
- `EXPOSE 8000`; `HEALTHCHECK` hits `http://127.0.0.1:8000/readyz` every 30s
  (timeout 5s, start-period 60s, 3 retries).
- `ENTRYPOINT ["./docker-entrypoint.sh"]`,
  `CMD ["uvicorn","backend.main:app","--host","0.0.0.0","--port","8000"]`.

## API runtime hardening

The API container runs with a minimal privilege set: `no-new-privileges`,
all Linux capabilities dropped, and an init process for signal reaping.
Its Compose stop grace period is 300 seconds to match the document worker and
backup shutdown allowance. The image healthcheck uses `/readyz` (PostgreSQL
and Qdrant readiness), while `/health` remains a liveness-only endpoint.
Neither endpoint verifies that the external LLM provider is reachable or that
a model can generate successfully; perform a live inference smoke test after
deployment.

## Entrypoint behavior

`docker-entrypoint.sh` (`set -e`):

1. Waits for Postgres with an inline Python loop (30 attempts × 2s). On failure
   it logs **only the exception class**, never the connection URL (which may
   contain the password).
2. If `RUN_MIGRATIONS` (default `true`) is `true`, runs `alembic upgrade head`.
3. `exec "$@"` (the CMD).

## Production compose

`docker-compose.prod.yml` defines three services:

- **postgres** — `postgres:17`, healthcheck `pg_isready`, named volume
  `postgres_storage`. Not published to the host.
- **qdrant** — `qdrant/qdrant:v1.19.1`, named volume `qdrant_storage`,
  `/readyz` healthcheck using Bash TCP probing (the Qdrant image does not ship
  curl/wget). Not published to the host. The API waits for Qdrant readiness
  before startup recovery touches the vector store.
- **api** — `build: .`, image `nexora-api:latest`, `depends_on` postgres
  (`service_healthy`) and qdrant (`service_healthy`), `restart: unless-stopped`,
  `extra_hosts: host.docker.internal:host-gateway`, `init: true`,
  `no-new-privileges`, all Linux capabilities dropped, a 300-second stop grace
  period, ports `${API_BIND_ADDRESS:-127.0.0.1}:${API_PORT:-8000}:8000`, and
  named volume `api_storage`. The default loopback bind prevents direct public access; a host
  reverse proxy terminates TLS and forwards to `127.0.0.1:${API_PORT:-8000}`.

**Required variables** (compose uses `:?` so it refuses to start without them):
`POSTGRES_PASSWORD`, `JWT_SECRET_KEY`. Compose passes PostgreSQL host, port,
user, password and database to the API as separate `POSTGRES_*` variables.
`DATABASE_URL` intentionally contains no password; application startup and
Alembic construct the final SQLAlchemy URL with `URL.create()`, which safely
escapes reserved characters in passwords. `QDRANT_URL=http://qdrant:6333`;
`OLLAMA_BASE_URL` defaults to
`http://host.docker.internal:11434` (Ollama runs on the Docker host);
`OLLAMA_MODEL` defaults to `qwen3:8b`; `ENVIRONMENT` defaults to `production`.

Only the API port is published, bound to loopback by default; Postgres and
Qdrant are reachable **only** on the internal compose network. Do not override
`API_BIND_ADDRESS` to `0.0.0.0` unless a separately secured proxy/network design
requires it.

### WARNING: `docker compose` auto-loads the repo `.env` (dev-only)

`docker compose` **automatically reads a file named `.env` from the project
directory** and uses it to fill every `${VAR}` / `${VAR:-default}` in the
compose file. This repository ships a **development** `.env` (git-ignored) whose
values are unsafe for production but *silently pass* the startup guards:

- `JWT_SECRET_KEY` in the dev `.env` is a 43-character random string. It is
  **not** on the `WEAK_JWT_SECRETS` list and is `>= 32` chars, so the
  production safety check in `backend/core/config.py` **accepts it**. If prod
  boots with the dev secret, tokens are signed with a key that lives in a
  developer's working copy — a real credential-exposure risk, with no error.
- `OLLAMA_BASE_URL=http://localhost:11434` in the dev `.env` **overrides** the
  compose default of `http://host.docker.internal:11434`. Inside the API
  container `localhost` is the container itself, so generation calls fail at
  runtime even though the stack starts and `/health` returns `ok`.

**Therefore, for production you must supply an explicit env file and must not
let the dev `.env` be picked up.** Always deploy with `--env-file` pointing at a
production file (kept outside the repo, or a git-ignored `prod.env`), and
generate a **fresh** `JWT_SECRET_KEY` for each environment:

```bash
# Production env file (never commit; store in your secret manager)
POSTGRES_USER=nexora
POSTGRES_PASSWORD=<strong, unique>
POSTGRES_DB=nexora
JWT_SECRET_KEY=$(python -c "import secrets; print(secrets.token_urlsafe(48))")
OLLAMA_BASE_URL=http://host.docker.internal:11434   # or the GPU host address
ENVIRONMENT=production

docker compose --env-file /secure/path/prod.env \
  -f docker-compose.prod.yml up -d --build
```

`--env-file` **replaces** the implicit `.env` lookup, so the dev file is not
read. If you cannot use `--env-file`, export the variables in the shell instead
(shell environment takes precedence over `.env`), or remove/rename the dev
`.env` on the deploy host. Verify what compose actually resolved before
starting:

```bash
docker compose --env-file /secure/path/prod.env \
  -f docker-compose.prod.yml config -q
# Inspect non-secret routing configuration separately; never print resolved secrets.
grep '^OLLAMA_BASE_URL=' /secure/path/prod.env
```


## Zero-cost OpenRouter generation configuration

For the free-router demo, set these values in the private production env file (do not put the key in Git):

```dotenv
LLM_PROVIDER=openai
OPENAI_BASE_URL=https://openrouter.ai/api/v1
OPENAI_MODEL=openrouter/free
OPENAI_API_KEY=your-openrouter-key
OPENAI_TIMEOUT=120
OPENAI_MAX_TOKENS=512
```

The free router's available models, limits and availability can change. NEXORA must fail with a provider error when the selected route is unavailable; do not configure an automatic paid-provider fallback. OpenRouter receives the user question and retrieved document context. Use public or synthetic demo documents unless the provider's current data-handling terms are appropriate for the information being sent. This is not private, local-only inference.

## Caddy reverse proxy

The repository includes `deploy/Caddyfile` as a host-level reverse-proxy template. Point the domain's DNS A/AAAA records at the VM, install Caddy on the host, export `NEXORA_DOMAIN`, and run Caddy with that file. Caddy obtains and renews HTTPS certificates automatically when DNS and inbound TCP ports 80/443 are correctly configured.

The API remains bound to `127.0.0.1:8000`; only Caddy should accept public HTTP/HTTPS traffic. If `API_PORT` changes, update the upstream in the Caddyfile. Do not expose PostgreSQL or Qdrant ports.

## Start the production stack

Use an explicit production env file (see the **WARNING** above — a bare
`docker compose ... up` will silently pick up the dev `.env`):

```bash
docker compose --env-file /secure/path/prod.env \
  -f docker-compose.prod.yml up -d --build
```

If you pass secrets inline instead, you must also set `OLLAMA_BASE_URL`
explicitly, otherwise the dev `.env` value (`localhost:11434`) overrides the
compose default and generation fails inside the container:

```bash
POSTGRES_PASSWORD='...' \
JWT_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')" \
OLLAMA_BASE_URL='http://host.docker.internal:11434' \
  docker compose -f docker-compose.prod.yml up -d --build
```

Never commit these secrets. Generate a strong JWT secret, e.g.:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

To skip migrations on start: pass `RUN_MIGRATIONS=false` to the `api` service.

## Historical local verification status (2026-09-28 — superseded for CI image/Compose smoke only)

| Check | Command | Result |
|-------|---------|--------|
| Compose config valid + required-var guards | `docker compose -f docker-compose.prod.yml config -q` (with throwaway env) | **PASS** (validated offline) |
| Image build | `docker build -t nexora:deployment-check .` | **Not verified — Docker daemon unavailable** |
| Prod stack boot (Postgres→Qdrant→API→Alembic→health) | `docker compose ... up -d --build` then health check | **Not verified — Docker daemon unavailable** |

During that 2026-09-28 session, the Docker daemon would not come up
(`docker info` failed; only native Postgres/Qdrant/Ollama processes were
running). Per the project rule, missing verification was reported as **"Not
verified"** rather than assumed. The compose **configuration** was validated
offline and passed, and the required-variable guards (`POSTGRES_PASSWORD`,
`JWT_SECRET_KEY`) were confirmed to abort startup when unset.

### Follow-up status (2026-11-07)

Docker is now available for local development: the PostgreSQL 17 and Qdrant
1.19.1 development containers have been started and their health checks passed.
The production Docker image build and isolated `docker-compose.prod.yml` stack
had **not yet been verified at that historical checkpoint**. This was
superseded by the successful production Compose smoke and ARM64 image build in
CI run [#50501784944](https://github.com/Sujeet-Kona/NEXORA/actions/runs/50501784944).

### Exact commands to finish Docker verification

Run these once a Docker daemon is available. Use **safe local test
credentials** and an **isolated project name** so nothing shared is touched:

```bash
# 1. Build the image
docker build -t nexora:deployment-check .

# 2. Write throwaway creds to a git-ignored file (NEVER commit)
cat > .env.verify <<'EOF'
POSTGRES_USER=nexora
POSTGRES_PASSWORD=verify-only-local-pass
POSTGRES_DB=nexora
JWT_SECRET_KEY=verify-only-0123456789abcdefghijklmnopqrstuvwxyzABCDEF
API_PORT=8000
EOF

# 3. Boot an isolated stack
docker compose -p nexora_verify --env-file .env.verify \
  -f docker-compose.prod.yml up -d --build

# 4. Wait for health, then check
docker compose -p nexora_verify -f docker-compose.prod.yml ps
curl -fsS http://127.0.0.1:8000/health   # liveness: {"status":"ok"}
curl -fsS http://127.0.0.1:8000/readyz   # readiness: {"status":"ready"}

# 5. Inspect logs for secrets / leaks (should show none)
docker compose -p nexora_verify -f docker-compose.prod.yml logs api | grep -iE 'password|secret|token' || echo "no secrets in logs"

# 6. Authenticated smoke test
curl -fsS -X POST http://localhost:8000/api/v1/auth/register \
  -H 'content-type: application/json' \
  -d '{"email":"verify@example.com","full_name":"Verify","password":"verify-only-pass"}'

# 7. Tear down the isolated project only (removes its volumes)
docker compose -p nexora_verify --env-file .env.verify \
  -f docker-compose.prod.yml down -v
rm -f .env.verify
```

The `down -v` targets only the `nexora_verify` project, so no other volumes or
databases are affected.

## CI pipeline

`.github/workflows/ci.yml` runs on pushes to `main` and `nexora/final-hardening`,
and on pull requests:

- Service containers: **`postgres:17` and `qdrant/qdrant:v1.19.1`**. Qdrant
  readiness is checked before the test suite; Ollama is not required by CI.
- Env: `DATABASE_URL` and `TEST_DATABASE_URL` (name contains `test`), a
  CI-only insecure `JWT_SECRET_KEY`, `JWT_ALGORITHM=HS256`,
  `STORAGE_BACKEND=local`, `STORAGE_PATH=storage`. `ENVIRONMENT` is **not** set
  (so it defaults to development and prod fail-fast is not triggered).
- Steps: checkout → setup-python 3.12 → install deps and Chromium → wait for
  Qdrant → validate production Compose → build/start an isolated production
  Compose stack and check health/readiness/frontend assets/model-cache
  permissions → apply migrations → `pip-audit -r requirements.txt` →
  `python -m compileall -q backend` → Ruff → Playwright-enabled `pytest -q`
  with JUnit report upload. A separate native ARM64 runner builds the API image.

## Recommended production architecture

Keep NEXORA a **single-host modular monolith** for the current zero-cost demo:

- One API service/worker behind the host Caddy reverse proxy.
- PostgreSQL 17 and Qdrant 1.19.1 on the private Compose network with named persistent volumes.
- Local document storage on the persistent API storage volume.
- OpenRouter free-router inference or an explicitly configured local Ollama endpoint.
- Encrypted backups copied off the VM, with an isolated restore drill.

Do **not** scale this deployment to multiple API replicas yet. Login/upload/RAG throttles are process-local, document processing runs in the API process, and local document storage is not a shared object store. A multi-replica design requires a shared rate limiter, shared durable storage, and a separately operated worker/queue architecture with tested concurrency semantics.

The current Compose file publishes only the API port, loopback-bound by default. Caddy is configured on the host using `deploy/Caddyfile`; only TCP 80/443 should be public, with SSH restricted to the operator's source IP. PostgreSQL and Qdrant must remain unpublished.

Caveats before real production traffic: the backup/restore scripts are present but no isolated restore drill is claimed; target-VM model performance, external-provider quota behavior and public deployment are not verified. Browser E2E is now verified in GitHub Actions, not against a live OCI deployment. CI's `pip-audit` covers pinned Python requirements, not the base image, OS packages or the entire deployed runtime.
