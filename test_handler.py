import io

import pytest
import pyzipper

from handler import gen_password, guard_select, make_zip, to_csv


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
    with pyzipper.AESZipFile(io.BytesIO(blob)) as zf:
        zf.setpassword(pw.encode())
        assert zf.read("report.csv") == data


def test_make_zip_wrong_password_fails():
    blob = make_zip(b"x", "report.csv", "right")
    with pyzipper.AESZipFile(io.BytesIO(blob)) as zf:
        zf.setpassword(b"wrong")
        with pytest.raises(Exception):
            zf.read("report.csv")
