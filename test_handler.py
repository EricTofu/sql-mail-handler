import io
import json
import zipfile
from email import message_from_string

import boto3
import pytest
from moto import mock_aws
from unittest.mock import MagicMock, patch

import handler as H

from handler import (
    Config,
    SES_MAX_BYTES,
    gen_password,
    get_db_creds,
    guard_select,
    load_config,
    make_zip,
    run_query,
    send_no_data_email,
    send_password_email,
    send_zip_email,
    to_csv,
)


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


def test_to_csv_header_and_rows():
    out = to_csv(["id", "name"], [(1, "alice"), (2, "bob, jr")])
    text = out.decode("utf-8")
    lines = text.splitlines()
    assert lines[0] == "id,name"
    assert lines[1] == "1,alice"
    assert lines[2] == '2,"bob, jr"'  # comma in value is quoted
    assert isinstance(out, bytes)


def test_gen_password_length_and_charset():
    pw = gen_password(24)
    assert len(pw) == 24
    assert pw.isalnum()
    assert gen_password() != gen_password()  # effectively never equal


def test_make_zip_opens_with_password():
    data = b"id,name\n1,alice\n"
    pw = "s3cret-PW"
    blob = make_zip(data, "report.csv", pw)
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        assert zf.read("report.csv", pwd=pw.encode()) == data


def test_make_zip_wrong_password_fails():
    blob = make_zip(b"x", "report.csv", "right")
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        with pytest.raises(Exception):
            zf.read("report.csv", pwd=b"wrong")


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


def test_load_config_requires_sql_and_recipients(monkeypatch, tmp_path):
    _base_env(monkeypatch)
    # No event sql and no default file -> sql is unavailable.
    monkeypatch.setattr(H, "DEFAULT_SQL_PATH", str(tmp_path / "missing.sql"))
    with pytest.raises(ValueError):
        load_config({"recipients": ["a@x.com"]})
    with pytest.raises(ValueError):
        load_config({"sql": "SELECT 1", "recipients": []})


def test_load_config_sql_from_file_default(monkeypatch, tmp_path):
    _base_env(monkeypatch)
    monkeypatch.setenv("DEFAULT_RECIPIENTS", "a@x.com, b@x.com")
    sql_file = tmp_path / "q.sql"
    # Leading comment lines must be stripped so the result passes guard_select.
    sql_file.write_text("-- the nightly report\nSELECT * FROM daily_report\n")
    monkeypatch.setattr(H, "DEFAULT_SQL_PATH", str(sql_file))
    cfg = load_config({})
    assert cfg.sql == "SELECT * FROM daily_report"
    assert cfg.recipients == ["a@x.com", "b@x.com"]
    guard_select(cfg.sql)  # the file default must satisfy the guard


def test_bundled_default_query_passes_guard():
    # The query shipped in the repo must be a valid SELECT.
    sql = H._default_sql()
    assert sql  # not empty
    guard_select(sql)


def test_load_config_missing_sql_file_raises(monkeypatch, tmp_path):
    _base_env(monkeypatch)
    monkeypatch.setenv("DEFAULT_RECIPIENTS", "a@x.com")
    monkeypatch.setattr(H, "DEFAULT_SQL_PATH", str(tmp_path / "nope.sql"))
    with pytest.raises(ValueError):
        load_config({})


def test_load_config_subject_and_body_from_env_defaults(monkeypatch):
    _base_env(monkeypatch)
    monkeypatch.setenv("DEFAULT_SUBJECT", "Nightly export")
    monkeypatch.setenv("DEFAULT_BODY", "Attached is the nightly run.")
    cfg = load_config({"sql": "SELECT 1", "recipients": ["a@x.com"]})
    assert cfg.subject == "Nightly export"
    assert cfg.body == "Attached is the nightly run."


def test_load_config_event_overrides_defaults(monkeypatch, tmp_path):
    _base_env(monkeypatch)
    sql_file = tmp_path / "q.sql"
    sql_file.write_text("SELECT * FROM daily_report")
    monkeypatch.setattr(H, "DEFAULT_SQL_PATH", str(sql_file))
    monkeypatch.setenv("DEFAULT_RECIPIENTS", "default@x.com")
    monkeypatch.setenv("DEFAULT_SUBJECT", "Default subject")
    cfg = load_config({
        "sql": "SELECT 2",
        "recipients": ["override@x.com"],
        "subject": "Override subject",
    })
    assert cfg.sql == "SELECT 2"
    assert cfg.recipients == ["override@x.com"]
    assert cfg.subject == "Override subject"


def test_load_config_requires_env(monkeypatch):
    monkeypatch.delenv("SES_SENDER", raising=False)
    monkeypatch.setenv("DB_SECRET_NAME", "db/creds")
    with pytest.raises(KeyError):
        load_config({"sql": "SELECT 1", "recipients": ["a@x.com"]})


@mock_aws
def test_get_db_creds():
    client = boto3.client("secretsmanager", region_name="us-east-1")
    secret = {"host": "h", "port": 5432, "dbname": "d", "user": "u", "password": "p"}
    client.create_secret(Name="db/creds", SecretString=json.dumps(secret))
    assert get_db_creds("db/creds", "us-east-1") == secret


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


def test_send_password_email_includes_cc():
    client = MagicMock()
    send_password_email(client, _cfg(), "pw123")
    kwargs = client.send_raw_email.call_args.kwargs
    assert set(kwargs["Destinations"]) == {"a@x.com", "c@x.com"}
    msg = message_from_string(kwargs["RawMessage"]["Data"])
    assert msg["Cc"] == "c@x.com"
    assert "pw123" in msg.get_payload(decode=True).decode()


def test_send_password_email_no_cc_when_empty():
    client = MagicMock()
    send_password_email(client, _cfg(cc=[]), "pw123")
    kwargs = client.send_raw_email.call_args.kwargs
    assert kwargs["Destinations"] == ["a@x.com"]
    msg = message_from_string(kwargs["RawMessage"]["Data"])
    assert msg["Cc"] is None


def test_send_no_data_email_to_recipients_and_cc():
    client = MagicMock()
    send_no_data_email(client, _cfg())
    kwargs = client.send_raw_email.call_args.kwargs
    assert set(kwargs["Destinations"]) == {"a@x.com", "c@x.com"}
    msg = message_from_string(kwargs["RawMessage"]["Data"])
    assert msg["Subject"] == "Report"  # subject unchanged
    assert msg["Cc"] == "c@x.com"
    body = msg.get_payload(decode=True).decode()
    assert "no rows" in body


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


def test_lambda_handler_no_rows_sends_notice_only(monkeypatch):
    monkeypatch.setenv("DB_SECRET_NAME", "db/creds")
    monkeypatch.setenv("SES_SENDER", "from@x.com")
    monkeypatch.setenv("AWS_REGION", "us-east-1")

    monkeypatch.setattr(H, "get_db_creds", lambda *a, **k: {"host": "h"})
    monkeypatch.setattr(H, "run_query", lambda *a, **k: (["id"], []))

    sent = []
    fake_ses = MagicMock()
    fake_ses.send_raw_email.side_effect = lambda **kw: sent.append(kw)
    monkeypatch.setattr(H.boto3, "client", lambda *a, **k: fake_ses)

    out = H.lambda_handler({"sql": "SELECT id FROM t", "recipients": ["a@x.com"]})
    assert out == {"status": "ok", "rows": 0}
    assert len(sent) == 1  # single no-data notice, no zip or password email
    body = message_from_string(sent[0]["RawMessage"]["Data"]).get_payload(decode=True)
    assert "no rows" in body.decode()


def test_lambda_handler_reraises_on_bad_sql(monkeypatch):
    monkeypatch.setenv("DB_SECRET_NAME", "db/creds")
    monkeypatch.setenv("SES_SENDER", "from@x.com")
    with pytest.raises(ValueError):
        H.lambda_handler({"sql": "DROP TABLE t", "recipients": ["a@x.com"]})
