import csv
import io
import re
import secrets
import string

import pyzipper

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
    buf = io.BytesIO()
    with pyzipper.AESZipFile(
        buf, "w", compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES
    ) as zf:
        zf.setpassword(password.encode("utf-8"))
        zf.writestr(filename, csv_bytes)
    return buf.getvalue()
