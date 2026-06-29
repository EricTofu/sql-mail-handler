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
