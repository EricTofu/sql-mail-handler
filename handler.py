import csv
import io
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


def to_csv(columns, rows) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(list(columns))
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")
