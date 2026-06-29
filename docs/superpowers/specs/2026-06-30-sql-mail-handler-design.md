# SQL Mail Handler — Design

## Purpose

An AWS Lambda (Python) that runs a read-only SQL query against PostgreSQL,
exports the results to a password-protected CSV zip, and emails the zip and
its password as two separate emails via SES.

## Workflow

```
event {sql, recipients, cc?, subject?, body?}
  → validate event + load env config
  → SELECT-only guard on sql
  → get DB creds from Secrets Manager (by name in env)
  → pg8000 connect, read-only transaction, run SELECT
  → rows + column names → CSV bytes (with header row)
  → generate random password → pyzipper AES-256 zip of the CSV
  → size check (zip < 10 MB SES limit)
  → SES raw email #1: zip attachment → recipients (+cc)
  → SES raw email #2: password text → recipients (same, no cc)
  → return {status: "ok", rows: N}
```

## Architecture

Single flat module, small functions, one test file. No package nesting.

```
sql-mail-handler/
├── handler.py          # config, secrets, db query, csv, zip, email, lambda_handler
├── test_handler.py     # pytest tests
├── Containerfile       # uv image for build/test
├── infra/main.tf       # terraform (run via container)
├── pyproject.toml      # deps: boto3, pg8000, pyzipper
└── Makefile            # podman command wrappers
```

Functions inside `handler.py`:

- `load_config(event)` — merge/validate env vars + event payload into a config object.
- `guard_select(sql)` — enforce SELECT-only.
- `get_db_creds(secret_name, region)` — fetch + parse secret JSON.
- `run_query(creds, sql)` — pg8000 connect, read-only transaction, return `(columns, rows)`.
- `to_csv(columns, rows)` — bytes with header row.
- `make_zip(csv_bytes, filename, password)` — pyzipper AES-256 zip bytes.
- `gen_password()` — cryptographically random password.
- `send_zip_email(config, zip_bytes)` — SES raw email with attachment.
- `send_password_email(config, password)` — SES raw email, text only.
- `lambda_handler(event, context)` — orchestrates the above, top-level error handling.

## Inputs / Configuration

**Inputs come from event + env (hybrid).** Event carries the request; env carries
deployment defaults; Secrets Manager carries DB credentials.

| Source | Keys |
|---|---|
| Env vars | `DB_SECRET_NAME`, `AWS_REGION`, `SES_SENDER`, `DEFAULT_CC` (optional), `CSV_FILENAME` (optional, default `report.csv`) |
| Secret JSON | `host`, `port`, `dbname`, `user`, `password` |
| Event payload | `sql` (required), `recipients` (required, list), `cc`/`subject`/`body` (optional) |

Effective CC = event `cc` if present else `DEFAULT_CC`. The password email goes
to `recipients` only (no cc).

## SQL safety (defense in depth)

- **Guard**: normalize/strip the SQL; require it to start with `SELECT` or
  `WITH` (CTE that resolves to a SELECT); reject `;`-separated multiple
  statements; reject obvious DML/DDL keywords (INSERT/UPDATE/DELETE/DROP/
  ALTER/CREATE/TRUNCATE/GRANT/etc.) as standalone tokens.
- **Read-only posture**: run inside a read-only transaction
  (`SET TRANSACTION READ ONLY` / `default_transaction_read_only`) so the DB
  itself rejects any write that slips past the guard.

## Zip encryption

`pyzipper` with **AES-256**. Password generated locally with `secrets` module.
Standard library `zipfile` cannot create encrypted archives, hence the dependency.

## Error handling

**Fail fast + structured log + raise.** On any failure (validation, bad SQL,
DB unreachable, oversized zip, SES rejection) log a structured error and let the
invocation fail so it surfaces in CloudWatch / to the caller. Includes an
explicit pre-send check that the zip is under the SES 10 MB raw-message limit,
raising a clear error otherwise.

## Tooling — containers only (no local installs)

- `Containerfile`: `python:3.x` base + `uv` for dependency management.
- `Makefile` targets wrap podman:
  - `make test` — run pytest inside the container.
  - `make build` — produce the Lambda deployment zip inside the container.
  - terraform targets run via the `hashicorp/terraform` container image.
- `uv`, `terraform`, and the test runner are **never** installed on the host.

## Testing

pytest, no real AWS. `moto` mocks Secrets Manager + SES; the DB cursor is
mocked. Cases:

- `guard_select`: accepts SELECT/WITH; rejects DML/DDL, multi-statement, empty.
- `to_csv`: header + rows, escaping.
- `make_zip` / `gen_password`: archive opens with the password, fails without.
- `send_zip_email` / `send_password_email`: correct SES raw calls, recipients/cc.
- size limit: oversized zip raises.
- `lambda_handler`: happy path returns `{status: "ok", rows: N}` and sends two emails.

## Deploy

- `make build` bundles deps (pg8000 + pyzipper are pure-Python — no native
  binaries needed) into a Lambda zip.
- `infra/main.tf`: Lambda function, IAM role (Secrets Manager read + SES send),
  env vars.

## Out of scope (YAGNI)

- Pagination / streaming of very large result sets (rely on the 10 MB guard).
- Multiple attachments / formats other than CSV.
- Retry/backoff orchestration (left to the caller or Lambda config).
- Per-recipient password separation (both emails go to the same recipients).
