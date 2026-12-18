# Zero-cost portfolio demo deployment

**Target:** one OCI Always Free Ampere A1 VM, the existing production Docker
Compose stack, and OpenRouter's free inference router.

**Scope:** a low-traffic portfolio/demo deployment. This is not a production
SaaS, an availability guarantee, or a promise that third-party free quotas will
never change.

## Why this path

The current production Compose stack already runs FastAPI, PostgreSQL, Qdrant,
and local document storage together. A single VM with persistent block storage
preserves that architecture and avoids introducing a new storage backend.

OCI's Always Free allocation currently includes up to **2 OCPUs and 12 GB RAM**
for Ampere A1, plus **200 GB total Block Volume storage**. The A1 shape is
ARM64, so the API image must be built and verified for ARM64 before deploying.
Always Free compute is available only in the tenancy's home region. Capacity
can be unavailable, and Oracle may reclaim instances that remain below its
published CPU, network, and (for A1) memory utilization thresholds for seven
days. Check the current OCI console and terms before provisioning.

Official references:
- [OCI Always Free resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)
- [OCI Free Tier FAQ](https://www.oracle.com/cloud/free/faq/)

## Architecture

```text
Browser
  |
  | HTTPS :443
  v
Caddy on the OCI VM
  |
  | reverse proxy to 127.0.0.1:8000
  v
NEXORA API container
  |                 |                 |
  |                 |                 +--> OpenRouter free inference API
  |                 |
  |                 +--> Qdrant container + named persistent volume
  |
  +--> PostgreSQL container + named persistent volume
  |
  +--> /app/storage + named persistent volume
```

The API, PostgreSQL, Qdrant, and uploaded source files remain on the same VM.
For each answer, the user's question and retrieved document passages are sent
to OpenRouter as the LLM request context. This is external data processing,
not private/local inference; use only public or synthetic demo documents unless
the provider's data-handling terms are suitable. BGE-M3 embeddings and the
cross-encoder reranker continue to run locally. Their Hugging Face cache is
persisted in a dedicated Docker volume so container recreation does not force
repeated model downloads. Allocate the full free A1 memory budget to this one
host and expect CPU-bound inference latency.

## Free-tier guardrails

1. Create only resources explicitly labelled **Always Free**. Do not provision
   trial-only compute, paid load balancers, paid block volumes, or upgraded
   shapes.
2. Use one A1 VM with no more than 2 OCPUs and 12 GB RAM, and keep total block
   volumes within the 200 GB Always Free allowance.
3. Select an India home region if one is available and suitable. The home
   region is a durable account choice for Always Free resources.
4. Oracle account verification may request a payment card. A temporary
   verification authorization is not the same as a service charge; read the
   signup terms and monitor the billing page.
5. OCI documents idle-instance reclamation and limited A1 capacity. Treat this
   as a hobby/demo host, not guaranteed permanent compute.
6. OpenRouter's free router currently allows 50 requests/day for accounts
   below its paid-credit threshold. It selects an available free model
   dynamically and has no SLA. Keep prompts short and use only demo documents.
7. Free-tier quotas and provider terms can change. Re-check the official pages
   before deployment and periodically afterwards.

OpenRouter references:
- [Free Models Router](https://openrouter.ai/openrouter/free)
- [Free model collection and current limits](https://openrouter.ai/collections/free-models)

## OCI VM setup

1. Create an OCI Free Tier account and choose the home region carefully.
2. Create a VM.Standard.A1.Flex instance using an Ubuntu ARM64 image.
3. Allocate at most 2 OCPUs and 12 GB RAM. Keep the boot volume and any
   additional volumes within the 200 GB total Always Free block-volume limit.
4. Assign a public IP only if needed for the public demo. Configure the VCN
   security list/NSG to allow:
   - TCP 22 only from your own current IP address.
   - TCP 80 and 443 from the public internet.
   - Do **not** open 8000, 5432, 6333, or 11434 to the internet.
5. SSH using an SSH key. Install Docker Engine and the Docker Compose plugin
   using Docker's official Ubuntu instructions. Keep the OS and Docker patched.
6. Point a domain (or a free dynamic-DNS hostname) to the VM's public IP.

## Configure NEXORA

Clone the exact reviewed deployment branch/commit after its latest CI run has
passed. A PR does not need to be merged to test a reviewed branch; never merge
PRs or change their base without explicit approval. Keep secrets outside the repository:

```bash
sudo install -d -m 700 /opt/nexora-secrets
sudo install -m 600 /dev/null /opt/nexora-secrets/prod.env
sudo nano /opt/nexora-secrets/prod.env
```

Use values like the following; generate unique secrets on the VM and never
paste them into GitHub:

```dotenv
ENVIRONMENT=production
POSTGRES_USER=nexora
POSTGRES_PASSWORD=<long-hex-password>
POSTGRES_DB=nexora
JWT_SECRET_KEY=<at-least-32-random-characters>
API_BIND_ADDRESS=127.0.0.1
API_PORT=8000

# OpenRouter through the existing OpenAI-compatible client
LLM_PROVIDER=openai
OPENAI_API_KEY=<OpenRouter API key>
OPENAI_BASE_URL=https://openrouter.ai/api/v1
OPENAI_MODEL=openrouter/free
OPENAI_TIMEOUT=120
OPENAI_MAX_TOKENS=512

# Set this only if the browser frontend is hosted on a different origin.
# For a same-origin frontend, leave it empty.
CORS_ORIGINS=
```

Generate URL-safe hexadecimal secrets, for example:

```bash
openssl rand -hex 32
```

Use a separate generated value for the database password and JWT secret.
Ensure the production env file is readable only by the deployment administrator.
Do not commit it, copy it into the Docker image, or paste its values into logs.

The OpenAI-compatible client already supports a custom `OPENAI_BASE_URL`.
No new LLM SDK or provider-specific code is required. The production settings
validator accepts `LLM_PROVIDER=openai` when both the key and model are set.
The existing Compose file already forwards these variables.

## Start the existing production stack

From the repository root on the VM:

```bash
docker compose --env-file /opt/nexora-secrets/prod.env \
  -f docker-compose.prod.yml config -q

docker compose --env-file /opt/nexora-secrets/prod.env \
  -f docker-compose.prod.yml up -d --build

docker compose --env-file /opt/nexora-secrets/prod.env \
  -f docker-compose.prod.yml ps
```

The explicit `--env-file` is mandatory. Do not allow Compose to silently load
a development `.env` from the project directory. The API port remains bound
to loopback by default; PostgreSQL and Qdrant are not published to the host.

## HTTPS reverse proxy

Install Caddy on the VM host and create a Caddyfile for the domain:

```text
nexora.example.com {
    encode zstd gzip
    reverse_proxy 127.0.0.1:8000
}
```

Replace the example hostname with the real DNS name. Caddy obtains and renews
a TLS certificate when DNS points to the VM and ports 80/443 are reachable.
Do not expose the API, PostgreSQL, or Qdrant ports directly.

## Verification gates

A successful container start is not the deployment sign-off. On the actual VM:

1. Confirm all three containers are healthy/running.
2. Confirm `GET /health` (liveness) and `GET /readyz` (PostgreSQL/Qdrant readiness) succeed through HTTPS.
3. Register/login and verify refresh-token rotation/logout.
4. Upload a small PDF and DOCX; wait for processing to reach READY.
5. Ask questions with evidence and verify returned citations/sources.
6. Ask an unanswerable question and verify the refusal path.
7. Replace a document version and verify the active generation is used.
8. Delete a document and verify Qdrant cleanup completes; inspect retry state if
   cleanup is temporarily unavailable.
9. Restart the stack and confirm PostgreSQL data, Qdrant vectors, and uploaded
   files still exist.
10. Verify that no database, vector-store, model, or secret endpoint is exposed
    publicly.

## Known limits

- One VM, one API replica, one PostgreSQL instance, and one Qdrant node.
- The Hugging Face model cache is persistent but is a redownloadable cache,
  not a backup of source data.
- Local document storage is persistent only because the Compose named volume
  lives on the VM's block volume. Losing the VM/volume without a backup loses
  uploaded documents.
- Upload requests use FastAPI BackgroundTasks for immediate execution, while
  persisted PENDING rows are recovered and redispatched by a bounded
  database-polling worker in the API process. This is restart-recoverable but
  not a separate worker service or high-availability queue.
- Login throttling and BM25 cache are process-local.
- The application throttles each user's RAG requests and uploads to 5/minute
  per organization. When OpenRouter is configured, it also applies a
  process-local 50/day guard; OpenRouter currently enforces 20/minute and
  50/day for accounts without credit purchases. Model selection, response
  quality, latency, and availability can vary. Recheck provider limits.
- The local BGE-M3 and cross-encoder models are CPU-bound on a 2-OCPU A1 VM.
- Backups, restore drills, monitoring, and load testing remain operator tasks.
- Do not advertise this as a production SaaS or claim an SLA.

## Rollback

To stop the stack without deleting its persistent volumes:

```bash
docker compose --env-file /opt/nexora-secrets/prod.env \
  -f docker-compose.prod.yml down
```

Do not add `-v` unless you intentionally want to delete the PostgreSQL,
Qdrant, and API-storage volumes.
