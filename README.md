# sql-mail-handler

An AWS Lambda (Python 3.12) that runs a **read-only** SQL query against
PostgreSQL, exports the results to a **password-protected CSV zip**, and emails
the zip and its password as **two separate emails** via SES.

Everything — tests, packaging, and Terraform — runs inside podman containers.
Nothing is installed on the host.

## How it works

```
event {sql, recipients, cc?, subject?, body?}
  → validate event + load env config
  → SELECT-only guard on sql
  → fetch DB creds from Secrets Manager
  → pg8000 connect (read-only session), run SELECT
  → 0 rows? → SES plain "no data" notice → recipients (+cc); return rows: 0
  → results → CSV (with header)
  → random password → pyminizip password-protected zip
  → size check (zip must be < 10 MB, SES raw limit)
  → SES email #1: zip attachment → recipients (+cc)
  → SES email #2: password → recipients (+cc)
  → return {"status": "ok", "rows": N}
```

On any failure the handler logs a structured error and re-raises, so the
invocation fails and surfaces in CloudWatch.

## Invocation event

```json
{
  "sql": "SELECT id, name FROM users WHERE active",
  "recipients": ["alice@example.com", "bob@example.com"],
  "cc": ["ops@example.com"],
  "subject": "Active users report",
  "body": "Here is today's export."
}
```

Every field is optional in the event — each falls back to a local (env var)
default, and the event value overrides the default when present. The handler
still errors if neither the event nor the environment supplies `sql` or
`recipients`.

| Field        | Event override | Local default              | Notes                                              |
|--------------|----------------|----------------------------|----------------------------------------------------|
| `sql`        | `sql`          | `default_query.sql` (file) | A single `SELECT` (or `WITH … SELECT`) statement.  |
| `recipients` | `recipients`   | `DEFAULT_RECIPIENTS` (env) | List (event) or comma-separated (env). Both emails.|
| `cc`         | `cc`           | `DEFAULT_CC` (env)         | String or list. Receives the zip, password, and no-data emails. |
| `subject`    | `subject`      | `DEFAULT_SUBJECT` (env)    | Hardcoded fallback `"SQL query results"`.          |
| `body`       | `body`         | `DEFAULT_BODY` (env)       | Hardcoded fallback notice about the password mail. |

The default query lives in the bundled **`default_query.sql`** file rather than
an environment variable, because queries can be long and Lambda caps total
environment size at 4 KB. Full-line `--` comments in that file are stripped
before the query runs. Edit the file and rebuild to change the scheduled report.

This means the Lambda can run on a schedule (e.g. EventBridge) with an empty
event `{}` when `default_query.sql` and the `DEFAULT_*` env vars are set.

## Configuration

### Where config lives (and why)

Configuration is deliberately split three ways rather than consolidated into a
single file:

- **Scalar settings → Lambda environment variables** (`DEFAULT_RECIPIENTS`,
  `DEFAULT_SUBJECT`, `DEFAULT_BODY`, `DEFAULT_CC`, `SES_SENDER`,
  `DB_SECRET_NAME`, `AWS_REGION`, `CSV_FILENAME`). These are set in Terraform,
  so they can be retuned — or differ between dev/prod — using the *same*
  deployment artifact, with no code rebuild.
- **The default SQL → bundled `default_query.sql` file**. Lambda caps total
  environment size at 4 KB, and queries are long and multiline, so the SQL
  doesn't belong in an env var. Editing it requires a rebuild (`make build`).
- **Secrets → Secrets Manager** (DB credentials). Env vars are stored in
  plaintext and readable by anyone with `lambda:GetFunctionConfiguration`, so
  credentials never go there.

Putting the scalar settings in a bundled file instead would be a regression: it
would force a rebuild-and-redeploy just to change a recipient or sender. If you
ever need config to change at runtime with no redeploy, or it outgrows the 4 KB
env limit, reach for **SSM Parameter Store** or **AppConfig** fetched at cold
start — not a bundled file (which still requires a redeploy).

### Environment variables (Lambda config)

| Variable         | Required | Description                                  |
|------------------|----------|----------------------------------------------|
| `DB_SECRET_NAME` | yes      | Secrets Manager secret name/ARN for DB creds.|
| `SES_SENDER`     | yes      | Verified SES "From" address.                 |
| `AWS_REGION`     | no       | Defaults to `us-east-1`.                     |
| `DEFAULT_RECIPIENTS` | no   | Comma-separated default recipient list.      |
| `DEFAULT_CC`     | no       | Comma-separated default CC list.             |
| `DEFAULT_SUBJECT`    | no   | Default email subject.                       |
| `DEFAULT_BODY`       | no   | Default email body.                          |
| `CSV_FILENAME`   | no       | Defaults to `report.csv`.                    |

### Secret JSON (Secrets Manager)

```json
{
  "host": "db.example.com",
  "port": 5432,
  "dbname": "analytics",
  "user": "readonly",
  "password": "••••••"
}
```

Use a read-only DB role. The Lambda additionally sets the session to
`READ ONLY` and guards the SQL, but a read-only role is the strongest safeguard.

## Development

All commands run in containers via the `Makefile`:

```bash
make test         # build the uv image and run pytest
make build        # produce dist/function.zip (handler + pg8000 + pyminizip)
make tf-init      # terraform init   (in infra/, via container)
make tf-validate  # terraform validate
make tf-plan      # terraform plan
make tf-apply     # terraform apply
```

`boto3` is provided by the Lambda runtime, so only `pg8000` and `pyminizip`
are bundled into the deployment zip. `pyminizip` is a C extension with no
prebuilt wheels, so it is compiled from source inside the Linux x86_64 build
container to match the Lambda runtime.

## Deploy

1. `make build` to produce `dist/function.zip`.
2. Provide Terraform variables (`region`, `secret_arn`, `db_secret_name`,
   `ses_sender`, optional `default_cc`), then `make tf-init && make tf-apply`.

The Terraform config (`infra/main.tf`) creates the Lambda, an IAM role with
`secretsmanager:GetSecretValue` + `ses:SendRawEmail` + CloudWatch Logs
permissions, and wires the environment variables.

## Dependencies

- Runtime: `boto3` (AWS), `pg8000` (Postgres), `pyminizip` (password-protected zip).
- Dev/test: `pytest`, `moto`. Tests use moto for Secrets Manager and
  `unittest.mock` for the DB cursor and SES client — no AWS or Postgres needed.
