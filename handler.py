import csv
import io
import json
import logging
import os
import re
import secrets
import string
import tempfile
from dataclasses import dataclass
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import boto3
import pg8000.dbapi
import pyminizip

logger = logging.getLogger()
logger.setLevel(logging.INFO)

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


def to_csv(columns, rows) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(list(columns))
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


def gen_password(length: int = 20) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def make_zip(csv_bytes: bytes, filename: str, password: str) -> bytes:
    # pyminizip only operates on files on disk, so stage the CSV and the
    # resulting archive in a temp dir. The zip entry name is the basename of
    # the source file, so write the CSV under `filename`.
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, os.path.basename(filename))
        dst = os.path.join(tmp, "out.zip")
        with open(src, "wb") as f:
            f.write(csv_bytes)
        # prefix=None keeps the entry at the archive root; level 5 = balanced.
        pyminizip.compress(src, None, dst, password, 5)
        with open(dst, "rb") as f:
            return f.read()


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


# The default SQL lives in a bundled file rather than an env var: queries can
# be long and Lambda caps total environment size at 4 KB.
DEFAULT_SQL_PATH = os.path.join(os.path.dirname(__file__), "default_query.sql")

# Code-level defaults for the optional, environment-independent settings. The
# event and DEFAULT_*/AWS_REGION env vars still override these; they are just
# the final fallback, named here instead of inlined in load_config. Required
# settings (SES_SENDER, DB_SECRET_NAME) intentionally have no default — they
# must fail loudly if a deploy forgets them.
DEFAULT_SUBJECT = "SQL query results"
DEFAULT_BODY = (
    "Please find the attached results. The password follows in a separate email."
)
DEFAULT_REGION = "us-east-1"
DEFAULT_CSV_FILENAME = "report.csv"

# Body of the notice sent when a query returns zero rows (no zip, no password).
NO_DATA_BODY = "The query returned no rows; there is nothing to send.\n"


def _as_list(value):
    if value is None:
        return []
    if isinstance(value, str):
        return [p.strip() for p in value.split(",") if p.strip()]
    return list(value)


def _default_sql() -> str:
    try:
        with open(DEFAULT_SQL_PATH, "r", encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        return ""
    # Drop full-line `--` comments so the remaining statement passes the guard.
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith("--")]
    return "\n".join(lines).strip()


def load_config(event: dict) -> Config:
    # Every event field has a local default; the event overrides it. The SQL
    # default comes from default_query.sql; the rest from DEFAULT_* env vars.
    sql = event.get("sql") or _default_sql()
    if not sql or not str(sql).strip():
        raise ValueError("sql is required (event.sql or default_query.sql)")

    recipients = event.get("recipients")
    if recipients is not None and not isinstance(recipients, list):
        raise ValueError("event.recipients must be a list")
    if not recipients:
        recipients = _as_list(os.environ.get("DEFAULT_RECIPIENTS"))
    if not recipients:
        raise ValueError(
            "recipients are required (event.recipients or DEFAULT_RECIPIENTS)"
        )

    cc = _as_list(event["cc"]) if event.get("cc") else _as_list(os.environ.get("DEFAULT_CC"))
    return Config(
        sql=sql,
        recipients=recipients,
        cc=cc,
        subject=event.get("subject")
        or os.environ.get("DEFAULT_SUBJECT")
        or DEFAULT_SUBJECT,
        body=event.get("body")
        or os.environ.get("DEFAULT_BODY")
        or DEFAULT_BODY,
        sender=os.environ["SES_SENDER"],
        secret_name=os.environ["DB_SECRET_NAME"],
        region=os.environ.get("AWS_REGION") or DEFAULT_REGION,
        csv_filename=os.environ.get("CSV_FILENAME") or DEFAULT_CSV_FILENAME,
    )


def get_db_creds(secret_name: str, region: str) -> dict:
    client = boto3.client("secretsmanager", region_name=region)
    resp = client.get_secret_value(SecretId=secret_name)
    return json.loads(resp["SecretString"])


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


SES_MAX_BYTES = 10 * 1024 * 1024


def send_zip_email(client, config: Config, zip_bytes: bytes) -> None:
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


def send_password_email(client, config: Config, password: str) -> None:
    # Text-only message: a plain MIMEText (not multipart) so the body is the
    # message payload directly. Sent to recipients and cc, mirroring the zip
    # email audience so cc can open the attachment too.
    msg = MIMEText(f"The password for the attached zip is:\n\n{password}\n")
    msg["Subject"] = f"{config.subject} — password"
    msg["From"] = config.sender
    msg["To"] = ", ".join(config.recipients)
    if config.cc:
        msg["Cc"] = ", ".join(config.cc)
    client.send_raw_email(
        Source=config.sender,
        Destinations=list(config.recipients) + list(config.cc),
        RawMessage={"Data": msg.as_string()},
    )


def send_no_data_email(client, config: Config) -> None:
    # Plain-text notice sent to recipients and cc when the query returns no
    # rows. Subject is unchanged; only the body says there was nothing to send.
    msg = MIMEText(NO_DATA_BODY)
    msg["Subject"] = config.subject
    msg["From"] = config.sender
    msg["To"] = ", ".join(config.recipients)
    if config.cc:
        msg["Cc"] = ", ".join(config.cc)
    client.send_raw_email(
        Source=config.sender,
        Destinations=list(config.recipients) + list(config.cc),
        RawMessage={"Data": msg.as_string()},
    )


def lambda_handler(event: dict, context=None) -> dict:
    try:
        config = load_config(event)
        guard_select(config.sql)
        creds = get_db_creds(config.secret_name, config.region)
        columns, rows = run_query(creds, config.sql)
        ses = boto3.client("ses", region_name=config.region)
        if not rows:
            # Nothing to attach: send a plain notice instead of an empty,
            # password-protected zip plus a confusing password email.
            send_no_data_email(ses, config)
            logger.info("no rows; sent no-data notice recipients=%s", config.recipients)
            return {"status": "ok", "rows": 0}
        csv_bytes = to_csv(columns, rows)
        password = gen_password()
        zip_bytes = make_zip(csv_bytes, config.csv_filename, password)
        send_zip_email(ses, config, zip_bytes)
        send_password_email(ses, config, password)
        logger.info("sent report: rows=%d recipients=%s", len(rows), config.recipients)
        return {"status": "ok", "rows": len(rows)}
    except Exception:
        logger.exception("sql-mail-handler failed")
        raise
