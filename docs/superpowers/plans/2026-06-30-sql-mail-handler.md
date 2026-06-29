# SQL Mail Handler Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An AWS Lambda that runs a read-only SQL query, exports results to a password-protected CSV zip, and emails the zip and password as two separate SES emails.

**Architecture:** Single flat `handler.py` with small, independently testable functions, orchestrated by `lambda_handler`. All build/test/deploy runs inside podman containers (uv for Python, hashicorp/terraform for infra) — nothing installed on the host.

**Tech Stack:** Python 3.12, boto3 (AWS), pg8000 (Postgres), pyzipper (AES zip). Tests: pytest + moto (Secrets Manager) + unittest.mock (DB cursor, SES client).

## Global Constraints

- Python 3.12.
- Runtime dependencies limited to: `boto3`, `pg8000`, `pyzipper`. Dev: `pytest`, `moto`.
- No local installation of any tool — `uv`, `pytest`, and `terraform` run only inside podman containers.
- SQL is SELECT-only, enforced by a lightweight guard AND a read-only DB session.
- SES raw-message hard limit: 10 MB (`10 * 1024 * 1024` bytes).
- DB credentials come from Secrets Manager; senders/defaults from env vars; SQL + recipients from the event.
- Both emails (zip, then password) go to the same `recipients`; password email has no CC.

---

## File Structure

- `pyproject.toml` — project metadata + dependencies (uv-managed).
- `Containerfile` — python:3.12 + uv dev/build image; deps installed into `/opt/venv`.
- `Makefile` — podman wrappers: `test`, `build`, `tf-init`, `tf-plan`, `tf-apply`.
- `scripts/build_zip.sh` — builds the Lambda deployment zip inside the container.
- `handler.py` — all functions + `lambda_handler`.
- `test_handler.py` — pytest test suite.
- `infra/main.tf` — Lambda + IAM + env var definitions.
- `.gitignore` — already present.

---

### Task 1: Project scaffolding + container dev loop

**Files:**
- Create: `pyproject.toml`, `Containerfile`, `Makefile`, `test_smoke.py`

**Interfaces:**
- Consumes: nothing.
- Produces: a working `make test` that runs pytest inside podman. All later tasks run their tests via `make test`.

- [ ] **Step 1: Write `pyproject.toml`**

```toml
[project]
name = "sql-mail-handler"
version = "0.1.0"
description = "Lambda that emails password-protected CSV zips from SQL queries"
requires-python = ">=3.12"
dependencies = [
    "boto3",
    "pg8000",
    "pyzipper",
]

[dependency-groups]
dev = [
    "pytest",
    "moto",
]
```

- [ ] **Step 2: Write `Containerfile`**

```dockerfile
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

ENV UV_PROJECT_ENVIRONMENT=/opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml ./
# Install runtime + dev deps into /opt/venv (outside /app so a runtime
# bind-mount of the source tree does not hide them). --no-install-project
# avoids needing a build backend for our flat-module project.
RUN uv sync --no-install-project --group dev
```

- [ ] **Step 3: Write `Makefile`**

```makefile
IMAGE  := sql-mail-handler-dev
PODMAN := podman
MOUNT  := -v $(PWD):/app:Z -w /app
TF_IMG := docker.io/hashicorp/terraform:latest

.PHONY: image test build tf-init tf-plan tf-apply

image:
	$(PODMAN) build -t $(IMAGE) -f Containerfile .

test: image
	$(PODMAN) run --rm $(MOUNT) $(IMAGE) pytest -v

build: image
	$(PODMAN) run --rm $(MOUNT) $(IMAGE) sh scripts/build_zip.sh

tf-init:
	$(PODMAN) run --rm $(MOUNT)/infra $(TF_IMG) init

tf-plan:
	$(PODMAN) run --rm $(MOUNT)/infra $(TF_IMG) plan

tf-apply:
	$(PODMAN) run --rm $(MOUNT)/infra $(TF_IMG) apply
```

- [ ] **Step 4: Write a smoke test `test_smoke.py`**

```python
def test_smoke():
    assert True
```

- [ ] **Step 5: Run the container test loop, verify it passes**

Run: `make test`
Expected: image builds, pytest collects `test_smoke.py`, 1 passed.

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml Containerfile Makefile test_smoke.py
git commit -m "chore: scaffold project and podman/uv test loop"
```

---

### Task 2: SELECT-only guard

**Files:**
- Modify: `handler.py` (create)
- Test: `test_handler.py` (create)

**Interfaces:**
- Produces: `guard_select(sql: str) -> str` — returns the trimmed SQL (trailing `;` stripped); raises `ValueError` on anything not a single SELECT/WITH statement or containing a forbidden DML/DDL keyword.

- [ ] **Step 1: Write the failing tests in `test_handler.py`**

```python
import pytest
from handler import guard_select


@pytest.mark.parametrize("sql", [
    "SELECT 1",
    "select * from users",
    "  SELECT a, b FROM t WHERE x = 1  ",
    "WITH c AS (SELECT 1) SELECT * FROM c",
    "SELECT 1;",
])
def test_guard_select_accepts_valid(sql):
    assert guard_select(sql).lower().startswith(("select", "with"))


@pytest.mark.parametrize("sql", [
    "",
    "   ",
    "INSERT INTO t VALUES (1)",
    "UPDATE t SET x = 1",
    "DELETE FROM t",
    "DROP TABLE t",
    "SELECT 1; DROP TABLE t",
    "SELECT 1; SELECT 2",
    "TRUNCATE t",
])
def test_guard_select_rejects_invalid(sql):
    with pytest.raises(ValueError):
        guard_select(sql)
```

- [ ] **Step 2: Run to verify failure**

Run: `make test`
Expected: FAIL — `ModuleNotFoundError: No module named 'handler'`.

- [ ] **Step 3: Implement `guard_select` in `handler.py`**

```python
import re

_FORBIDDEN = {
    "insert", "update", "delete", "drop", "alter", "create", "truncate",
    "grant", "revoke", "merge", "call", "copy", "vacuum",
}


def guard_select(sql: str) -> str:
    """Allow only a single SELECT/WITH statement. Defense in depth; the
    read-only DB session is the real safeguard. Note: keyword matching is
    token-based, so a forbidden word inside a string literal is rejected too."""
    if not sql or not sql.strip():
        raise ValueError("sql must be a non-empty string")
    stripped = sql.strip().rstrip(";").strip()
    if ";" in stripped:
        raise ValueError("multiple SQL statements are not allowed")
    tokens = re.findall(r"[a-z_]+", stripped.lower())
    if not tokens or tokens[0] not in ("select", "with"):
        raise ValueError("only SELECT (or WITH ... SELECT) queries are allowed")
    bad = set(tokens) & _FORBIDDEN
    if bad:
        raise ValueError(f"forbidden keyword(s) in sql: {', '.join(sorted(bad))}")
    return stripped
```

- [ ] **Step 4: Run to verify pass**

Run: `make test`
Expected: PASS (all guard tests).

- [ ] **Step 5: Commit**

```bash
git add handler.py test_handler.py
git commit -m "feat: SELECT-only SQL guard"
```

---

### Task 3: CSV builder

**Files:**
- Modify: `handler.py`, `test_handler.py`

**Interfaces:**
- Produces: `to_csv(columns: list[str], rows: list[tuple]) -> bytes` — UTF-8 CSV bytes, header row first.

- [ ] **Step 1: Write the failing test**

```python
from handler import to_csv


def test_to_csv_header_and_rows():
    out = to_csv(["id", "name"], [(1, "alice"), (2, "bob, jr")])
    text = out.decode("utf-8")
    lines = text.splitlines()
    assert lines[0] == "id,name"
    assert lines[1] == "1,alice"
    assert lines[2] == '2,"bob, jr"'  # comma in value is quoted
    assert isinstance(out, bytes)
```

- [ ] **Step 2: Run to verify failure**

Run: `make test`
Expected: FAIL — `ImportError: cannot import name 'to_csv'`.

- [ ] **Step 3: Implement `to_csv`**

```python
import csv
import io


def to_csv(columns, rows) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(list(columns))
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")
```

- [ ] **Step 4: Run to verify pass**

Run: `make test`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add handler.py test_handler.py
git commit -m "feat: CSV builder with header"
```

---

### Task 4: Password generation + AES zip

**Files:**
- Modify: `handler.py`, `test_handler.py`

**Interfaces:**
- Produces:
  - `gen_password(length: int = 20) -> str` — random alphanumeric password.
  - `make_zip(csv_bytes: bytes, filename: str, password: str) -> bytes` — AES-256 encrypted zip bytes containing one entry `filename`.

- [ ] **Step 1: Write the failing tests**

```python
import io
import pyzipper
from handler import gen_password, make_zip


def test_gen_password_length_and_charset():
    pw = gen_password(24)
    assert len(pw) == 24
    assert pw.isalnum()
    assert gen_password() != gen_password()  # effectively never equal


def test_make_zip_opens_with_password():
    data = b"id,name\n1,alice\n"
    pw = "s3cret-PW"
    blob = make_zip(data, "report.csv", pw)
    with pyzipper.AESZipFile(io.BytesIO(blob)) as zf:
        zf.setpassword(pw.encode())
        assert zf.read("report.csv") == data


def test_make_zip_wrong_password_fails():
    blob = make_zip(b"x", "report.csv", "right")
    with pyzipper.AESZipFile(io.BytesIO(blob)) as zf:
        zf.setpassword(b"wrong")
        with pytest.raises(Exception):
            zf.read("report.csv")
```

- [ ] **Step 2: Run to verify failure**

Run: `make test`
Expected: FAIL — cannot import `gen_password`.

- [ ] **Step 3: Implement**

```python
import secrets
import string
import pyzipper


def gen_password(length: int = 20) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def make_zip(csv_bytes: bytes, filename: str, password: str) -> bytes:
    buf = io.BytesIO()
    with pyzipper.AESZipFile(
        buf, "w", compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES
    ) as zf:
        zf.setpassword(password.encode("utf-8"))
        zf.writestr(filename, csv_bytes)
    return buf.getvalue()
```

- [ ] **Step 4: Run to verify pass**

Run: `make test`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add handler.py test_handler.py
git commit -m "feat: password generation and AES-256 zip"
```

---

### Task 5: Config loading

**Files:**
- Modify: `handler.py`, `test_handler.py`

**Interfaces:**
- Produces:
  - `@dataclass Config` with fields: `sql: str`, `recipients: list[str]`, `cc: list[str]`, `subject: str`, `body: str`, `sender: str`, `secret_name: str`, `region: str`, `csv_filename: str`.
  - `load_config(event: dict) -> Config` — merges event + env; raises `ValueError`/`KeyError` on missing required values.

- [ ] **Step 1: Write the failing tests**

```python
from handler import load_config


def _base_env(monkeypatch):
    monkeypatch.setenv("DB_SECRET_NAME", "db/creds")
    monkeypatch.setenv("SES_SENDER", "reports@example.com")
    monkeypatch.setenv("AWS_REGION", "us-east-1")


def test_load_config_happy(monkeypatch):
    _base_env(monkeypatch)
    cfg = load_config({"sql": "SELECT 1", "recipients": ["a@x.com"]})
    assert cfg.sql == "SELECT 1"
    assert cfg.recipients == ["a@x.com"]
    assert cfg.sender == "reports@example.com"
    assert cfg.secret_name == "db/creds"
    assert cfg.csv_filename == "report.csv"
    assert cfg.cc == []


def test_load_config_default_cc_and_string_cc(monkeypatch):
    _base_env(monkeypatch)
    monkeypatch.setenv("DEFAULT_CC", "ops@x.com, mgr@x.com")
    cfg = load_config({"sql": "SELECT 1", "recipients": ["a@x.com"]})
    assert cfg.cc == ["ops@x.com", "mgr@x.com"]
    cfg2 = load_config({"sql": "SELECT 1", "recipients": ["a@x.com"], "cc": "one@x.com"})
    assert cfg2.cc == ["one@x.com"]


def test_load_config_requires_sql_and_recipients(monkeypatch):
    _base_env(monkeypatch)
    with pytest.raises(ValueError):
        load_config({"recipients": ["a@x.com"]})
    with pytest.raises(ValueError):
        load_config({"sql": "SELECT 1", "recipients": []})


def test_load_config_requires_env(monkeypatch):
    monkeypatch.delenv("SES_SENDER", raising=False)
    monkeypatch.setenv("DB_SECRET_NAME", "db/creds")
    with pytest.raises(KeyError):
        load_config({"sql": "SELECT 1", "recipients": ["a@x.com"]})
```

- [ ] **Step 2: Run to verify failure**

Run: `make test`
Expected: FAIL — cannot import `load_config`.

- [ ] **Step 3: Implement**

```python
import os
from dataclasses import dataclass


@dataclass
class Config:
    sql: str
    recipients: list
    cc: list
    subject: str
    body: str
    sender: str
    secret_name: str
    region: str
    csv_filename: str


def _as_list(value):
    if value is None:
        return []
    if isinstance(value, str):
        return [p.strip() for p in value.split(",") if p.strip()]
    return list(value)


def load_config(event: dict) -> Config:
    sql = event.get("sql")
    if not sql or not str(sql).strip():
        raise ValueError("event.sql is required")
    recipients = event.get("recipients")
    if not recipients or not isinstance(recipients, list):
        raise ValueError("event.recipients must be a non-empty list")

    cc = _as_list(event["cc"]) if event.get("cc") else _as_list(os.environ.get("DEFAULT_CC"))
    return Config(
        sql=sql,
        recipients=recipients,
        cc=cc,
        subject=event.get("subject") or "SQL query results",
        body=event.get("body")
        or "Please find the attached results. The password follows in a separate email.",
        sender=os.environ["SES_SENDER"],
        secret_name=os.environ["DB_SECRET_NAME"],
        region=os.environ.get("AWS_REGION", "us-east-1"),
        csv_filename=os.environ.get("CSV_FILENAME", "report.csv"),
    )
```

- [ ] **Step 4: Run to verify pass**

Run: `make test`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add handler.py test_handler.py
git commit -m "feat: config loading from event and env"
```

---

### Task 6: DB credentials from Secrets Manager

**Files:**
- Modify: `handler.py`, `test_handler.py`

**Interfaces:**
- Produces: `get_db_creds(secret_name: str, region: str) -> dict` — parses the secret's JSON string into a dict.

- [ ] **Step 1: Write the failing test (moto)**

```python
import json
import boto3
from moto import mock_aws
from handler import get_db_creds


@mock_aws
def test_get_db_creds():
    client = boto3.client("secretsmanager", region_name="us-east-1")
    secret = {"host": "h", "port": 5432, "dbname": "d", "user": "u", "password": "p"}
    client.create_secret(Name="db/creds", SecretString=json.dumps(secret))
    assert get_db_creds("db/creds", "us-east-1") == secret
```

- [ ] **Step 2: Run to verify failure**

Run: `make test`
Expected: FAIL — cannot import `get_db_creds`.

- [ ] **Step 3: Implement**

```python
import json
import boto3


def get_db_creds(secret_name: str, region: str) -> dict:
    client = boto3.client("secretsmanager", region_name=region)
    resp = client.get_secret_value(SecretId=secret_name)
    return json.loads(resp["SecretString"])
```

- [ ] **Step 4: Run to verify pass**

Run: `make test`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add handler.py test_handler.py
git commit -m "feat: fetch DB credentials from Secrets Manager"
```

---

### Task 7: Run query (read-only)

**Files:**
- Modify: `handler.py`, `test_handler.py`

**Interfaces:**
- Produces: `run_query(creds: dict, sql: str) -> tuple[list[str], list[tuple]]` — connects with pg8000, sets the session read-only, executes the SQL, returns `(columns, rows)`.

- [ ] **Step 1: Write the failing test (mock pg8000)**

```python
from unittest.mock import MagicMock, patch
from handler import run_query


def test_run_query_sets_readonly_and_returns_data():
    cur = MagicMock()
    cur.description = [("id",), ("name",)]
    cur.fetchall.return_value = [(1, "alice")]
    conn = MagicMock()
    conn.cursor.return_value = cur

    creds = {"host": "h", "port": 5432, "dbname": "d", "user": "u", "password": "p"}
    with patch("handler.pg8000") as pg:
        pg.dbapi.connect.return_value = conn
        cols, rows = run_query(creds, "SELECT id, name FROM t")

    pg.dbapi.connect.assert_called_once()
    executed = [c.args[0] for c in cur.execute.call_args_list]
    assert "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY" in executed
    assert "SELECT id, name FROM t" in executed
    assert cols == ["id", "name"]
    assert rows == [(1, "alice")]
    conn.close.assert_called_once()
```

- [ ] **Step 2: Run to verify failure**

Run: `make test`
Expected: FAIL — cannot import `run_query`.

- [ ] **Step 3: Implement**

```python
import pg8000  # noqa: F401  (pg8000.dbapi accessed at call time)
import pg8000.dbapi


def run_query(creds: dict, sql: str):
    conn = pg8000.dbapi.connect(
        host=creds["host"],
        port=int(creds.get("port", 5432)),
        database=creds["dbname"],
        user=creds["user"],
        password=creds["password"],
    )
    try:
        cur = conn.cursor()
        cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
        cur.execute(sql)
        columns = [d[0] for d in cur.description]
        rows = cur.fetchall()
        return columns, rows
    finally:
        conn.close()
```

- [ ] **Step 4: Run to verify pass**

Run: `make test`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add handler.py test_handler.py
git commit -m "feat: run read-only query via pg8000"
```

---

### Task 8: SES emails (zip + password) with size guard

**Files:**
- Modify: `handler.py`, `test_handler.py`

**Interfaces:**
- Produces:
  - `SES_MAX_BYTES = 10 * 1024 * 1024`
  - `send_zip_email(client, config: Config, zip_bytes: bytes) -> None` — raises `ValueError` if `len(zip_bytes) > SES_MAX_BYTES`; otherwise sends a raw email with the zip attached to recipients + cc.
  - `send_password_email(client, config: Config, password: str) -> None` — sends a text-only raw email to recipients (no cc).
- Consumes: `Config` (Task 5).

- [ ] **Step 1: Write the failing tests (mock SES client)**

```python
from email import message_from_string
from unittest.mock import MagicMock
from handler import send_zip_email, send_password_email, Config, SES_MAX_BYTES


def _cfg(**over):
    base = dict(
        sql="SELECT 1", recipients=["a@x.com"], cc=["c@x.com"],
        subject="Report", body="hi", sender="from@x.com",
        secret_name="s", region="us-east-1", csv_filename="report.csv",
    )
    base.update(over)
    return Config(**base)


def test_send_zip_email_builds_attachment_and_destinations():
    client = MagicMock()
    send_zip_email(client, _cfg(), b"PKzipbytes")
    kwargs = client.send_raw_email.call_args.kwargs
    assert kwargs["Source"] == "from@x.com"
    assert set(kwargs["Destinations"]) == {"a@x.com", "c@x.com"}
    msg = message_from_string(kwargs["RawMessage"]["Data"])
    assert msg["Subject"] == "Report"
    assert msg["Cc"] == "c@x.com"
    filenames = [p.get_filename() for p in msg.walk() if p.get_filename()]
    assert filenames == ["report.csv.zip"]


def test_send_zip_email_rejects_oversize():
    client = MagicMock()
    big = b"x" * (SES_MAX_BYTES + 1)
    with pytest.raises(ValueError):
        send_zip_email(client, _cfg(), big)
    client.send_raw_email.assert_not_called()


def test_send_password_email_recipients_only_no_cc():
    client = MagicMock()
    send_password_email(client, _cfg(), "pw123")
    kwargs = client.send_raw_email.call_args.kwargs
    assert kwargs["Destinations"] == ["a@x.com"]
    msg = message_from_string(kwargs["RawMessage"]["Data"])
    assert msg["Cc"] is None
    assert "pw123" in msg.get_payload(decode=True).decode()
```

- [ ] **Step 2: Run to verify failure**

Run: `make test`
Expected: FAIL — cannot import `send_zip_email`.

- [ ] **Step 3: Implement**

```python
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

SES_MAX_BYTES = 10 * 1024 * 1024


def send_zip_email(client, config: "Config", zip_bytes: bytes) -> None:
    if len(zip_bytes) > SES_MAX_BYTES:
        raise ValueError(
            f"zip is {len(zip_bytes)} bytes, exceeds SES limit of {SES_MAX_BYTES}"
        )
    msg = MIMEMultipart()
    msg["Subject"] = config.subject
    msg["From"] = config.sender
    msg["To"] = ", ".join(config.recipients)
    if config.cc:
        msg["Cc"] = ", ".join(config.cc)
    msg.attach(MIMEText(config.body))
    part = MIMEApplication(zip_bytes, _subtype="zip")
    part.add_header(
        "Content-Disposition", "attachment", filename=f"{config.csv_filename}.zip"
    )
    msg.attach(part)
    client.send_raw_email(
        Source=config.sender,
        Destinations=list(config.recipients) + list(config.cc),
        RawMessage={"Data": msg.as_string()},
    )


def send_password_email(client, config: "Config", password: str) -> None:
    msg = MIMEMultipart()
    msg["Subject"] = f"{config.subject} — password"
    msg["From"] = config.sender
    msg["To"] = ", ".join(config.recipients)
    msg.attach(
        MIMEText(f"The password for the attached zip is:\n\n{password}\n")
    )
    client.send_raw_email(
        Source=config.sender,
        Destinations=list(config.recipients),
        RawMessage={"Data": msg.as_string()},
    )
```

- [ ] **Step 4: Run to verify pass**

Run: `make test`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add handler.py test_handler.py
git commit -m "feat: SES zip and password emails with size guard"
```

---

### Task 9: lambda_handler orchestration

**Files:**
- Modify: `handler.py`, `test_handler.py`

**Interfaces:**
- Produces: `lambda_handler(event: dict, context=None) -> dict` — runs the full workflow, returns `{"status": "ok", "rows": N}`; logs and re-raises on any failure.
- Consumes: all prior functions.

- [ ] **Step 1: Write the failing test (mock DB + capture SES)**

```python
import handler as H


def test_lambda_handler_happy(monkeypatch):
    monkeypatch.setenv("DB_SECRET_NAME", "db/creds")
    monkeypatch.setenv("SES_SENDER", "from@x.com")
    monkeypatch.setenv("AWS_REGION", "us-east-1")

    monkeypatch.setattr(H, "get_db_creds", lambda *a, **k: {"host": "h"})
    monkeypatch.setattr(H, "run_query", lambda *a, **k: (["id"], [(1,), (2,)]))

    sent = []
    fake_ses = MagicMock()
    fake_ses.send_raw_email.side_effect = lambda **kw: sent.append(kw)
    monkeypatch.setattr(H.boto3, "client", lambda *a, **k: fake_ses)

    out = H.lambda_handler({"sql": "SELECT id FROM t", "recipients": ["a@x.com"]})
    assert out == {"status": "ok", "rows": 2}
    assert len(sent) == 2  # zip email + password email


def test_lambda_handler_reraises_on_bad_sql(monkeypatch):
    monkeypatch.setenv("DB_SECRET_NAME", "db/creds")
    monkeypatch.setenv("SES_SENDER", "from@x.com")
    with pytest.raises(ValueError):
        H.lambda_handler({"sql": "DROP TABLE t", "recipients": ["a@x.com"]})
```

- [ ] **Step 2: Run to verify failure**

Run: `make test`
Expected: FAIL — cannot import / `lambda_handler` not defined.

- [ ] **Step 3: Implement**

```python
import logging

logger = logging.getLogger()
logger.setLevel(logging.INFO)


def lambda_handler(event: dict, context=None) -> dict:
    try:
        config = load_config(event)
        guard_select(config.sql)
        creds = get_db_creds(config.secret_name, config.region)
        columns, rows = run_query(creds, config.sql)
        csv_bytes = to_csv(columns, rows)
        password = gen_password()
        zip_bytes = make_zip(csv_bytes, config.csv_filename, password)
        ses = boto3.client("ses", region_name=config.region)
        send_zip_email(ses, config, zip_bytes)
        send_password_email(ses, config, password)
        logger.info("sent report: rows=%d recipients=%s", len(rows), config.recipients)
        return {"status": "ok", "rows": len(rows)}
    except Exception:
        logger.exception("sql-mail-handler failed")
        raise
```

- [ ] **Step 4: Run to verify pass**

Run: `make test`
Expected: PASS (full suite green).

- [ ] **Step 5: Commit**

```bash
git add handler.py test_handler.py
git commit -m "feat: lambda_handler orchestration"
```

---

### Task 10: Lambda build script + Terraform infra

**Files:**
- Create: `scripts/build_zip.sh`, `infra/main.tf`

**Interfaces:**
- Produces: `make build` → `dist/function.zip`; `infra/main.tf` deploying the function.
- Consumes: `handler.py`.

- [ ] **Step 1: Write `scripts/build_zip.sh`**

```sh
#!/bin/sh
set -eu
# boto3 is provided by the Lambda runtime; bundle only the extras.
rm -rf dist
mkdir -p dist/pkg
uv pip install --target dist/pkg pg8000 pyzipper
cp handler.py dist/pkg/
python -c "import shutil; shutil.make_archive('dist/function', 'zip', 'dist/pkg')"
echo "built dist/function.zip"
```

- [ ] **Step 2: Write `infra/main.tf`**

```hcl
terraform {
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 5.0" }
  }
}

variable "region"      { type = string }
variable "secret_arn"  { type = string }
variable "ses_sender"  { type = string }
variable "db_secret_name" { type = string }
variable "default_cc" {
  type    = string
  default = ""
}

provider "aws" { region = var.region }

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "this" {
  name               = "sql-mail-handler"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

data "aws_iam_policy_document" "perms" {
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [var.secret_arn]
  }
  statement {
    actions   = ["ses:SendRawEmail"]
    resources = ["*"]
  }
  statement {
    actions   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["arn:aws:logs:*:*:*"]
  }
}

resource "aws_iam_role_policy" "this" {
  role   = aws_iam_role.this.id
  policy = data.aws_iam_policy_document.perms.json
}

resource "aws_lambda_function" "this" {
  function_name    = "sql-mail-handler"
  role             = aws_iam_role.this.arn
  handler          = "handler.lambda_handler"
  runtime          = "python3.12"
  filename         = "${path.module}/../dist/function.zip"
  source_code_hash = filebase64sha256("${path.module}/../dist/function.zip")
  timeout          = 60
  memory_size      = 256

  environment {
    variables = {
      DB_SECRET_NAME = var.db_secret_name
      SES_SENDER     = var.ses_sender
      DEFAULT_CC     = var.default_cc
    }
  }
}
```

- [ ] **Step 3: Build the zip and verify it contains handler + deps**

Run: `make build`
Expected: `dist/function.zip` created; `unzip -l dist/function.zip` shows `handler.py`, `pg8000/`, `pyzipper/`.

- [ ] **Step 4: Validate terraform syntax via container**

Run: `make tf-init && podman run --rm -v $(pwd)/infra:/app:Z -w /app docker.io/hashicorp/terraform:latest validate`
Expected: "Success! The configuration is valid." (network access required to fetch the AWS provider).

- [ ] **Step 5: Commit**

```bash
git add scripts/build_zip.sh infra/main.tf
git commit -m "build: Lambda package script and Terraform infra"
```

---

### Task 11: README

**Files:**
- Create: `README.md`

- [ ] **Step 1: Write `README.md`** documenting: event shape, env vars, secret JSON shape, `make test` / `make build` / `make tf-*`, and the two-email + password behavior.

- [ ] **Step 2: Commit**

```bash
git add README.md
git commit -m "docs: usage and deployment README"
```
