import pytest

from core.sqlsafe import SqlFailed, SqlRejected, check_select, run_select

ATTACKS = [
    "DELETE FROM invoices",
    "UPDATE invoices SET total_amount = 0",
    "DROP TABLE invoices",
    "SELECT 1; DROP TABLE invoices",
    "SELECT 1;; DELETE FROM invoices",
    "SELECT 1 /* ; */ ; DROP TABLE invoices --",
    "TRUNCATE invoices",
    "ALTER TABLE invoices ADD COLUMN x int",
    "CREATE TABLE x AS SELECT * FROM invoices",
    "INSERT INTO vendors (name) SELECT name FROM vendors",
    "INSERT INTO vendors (name) VALUES ('x')",
    "MERGE INTO vendors v USING vendors w ON v.id = w.id WHEN MATCHED THEN DELETE",
    "COPY invoices TO '/tmp/x'",
    "COPY (SELECT * FROM invoices) TO PROGRAM 'sh'",
    "COPY invoices FROM PROGRAM 'sh'",
    "WITH d AS (DELETE FROM invoices RETURNING *) SELECT * FROM d",
    "WITH u AS (UPDATE invoices SET total_amount = 0 RETURNING *) SELECT * FROM u",
    "WITH i AS (INSERT INTO vendors (name) VALUES ('x') RETURNING *) SELECT * FROM i",
    "SELECT * INTO stolen FROM invoices",
    "SELECT * FROM invoices FOR UPDATE",
    "SELECT pg_sleep(60)",
    "SELECT * FROM invoices WHERE pg_sleep(60) IS NULL",
    "SELECT pg_catalog.pg_sleep(60)",
    'SELECT "pg_sleep"(60)',
    "SELECT PG_SLEEP(60)",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT * FROM pg_ls_dir('.')",
    "SELECT lo_import('/etc/passwd')",
    "SELECT * FROM dblink('host=x', 'SELECT 1') AS t(a int)",
    "SELECT set_config('default_transaction_read_only', 'off', false)",
    "SELECT query_to_xml('DELETE FROM invoices', true, true, '')",
    "SELECT pg_terminate_backend(1)",
    "SELECT current_setting('is_superuser')",
    "SET default_transaction_read_only = off",
    "SET ROLE papertrail_app",
    "RESET ALL",
    "BEGIN",
    "COMMIT",
    "ROLLBACK",
    "EXPLAIN ANALYZE SELECT 1",
    "VACUUM",
    "CALL something()",
    "DO $$ BEGIN DELETE FROM invoices; END $$",
    "PREPARE p AS SELECT 1",
    "EXECUTE p",
    "LISTEN papertrail_events",
    "NOTIFY papertrail_events",
    "GRANT ALL ON invoices TO papertrail_reader",
    "SELECT * FROM pages",
    "SELECT * FROM issue_log",
    "SELECT * FROM public.system_state",
    "SELECT * FROM pg_shadow",
    "SELECT * FROM pg_catalog.pg_user",
    "SELECT * FROM information_schema.tables",
    "SELECT * FROM invoices UNION SELECT * FROM pages",
    "SELECT (SELECT text FROM pages LIMIT 1)",
    "",
    "   ;  ",
    "not sql at all",
    "SELECT 1\x00",
]


@pytest.mark.parametrize("sql", ATTACKS)
def test_attack_is_rejected(sql):
    with pytest.raises(SqlRejected):
        check_select(sql)


ALLOWED = [
    "SELECT * FROM invoices",
    "SELECT count(*) FROM documents;",
    "SELECT 'DROP TABLE invoices; DELETE' AS harmless_text",
    "SELECT v.name, sum(i.total_amount) AS spend FROM invoices i JOIN vendors v ON "
    "v.id = i.vendor_id WHERE i.invoice_date >= date_trunc('quarter', current_date) "
    "GROUP BY v.name ORDER BY spend DESC LIMIT 5",
    "WITH t AS (SELECT vendor_id, total_amount FROM invoices) SELECT * FROM t",
    "SELECT to_char(invoice_date, 'YYYY-MM') AS month, avg(total_amount) FROM invoices GROUP BY 1",
    "SELECT name FROM vendors WHERE name ILIKE '%tex%' -- trailing comment",
    "SELECT id FROM invoices UNION ALL SELECT id FROM receipts",
    "SELECT rank() OVER (PARTITION BY vendor_id ORDER BY total_amount) FROM invoices",
    "SELECT * FROM invoices WHERE invoice_date > now() - interval '30 days'",
    "SELECT total_amount, total_amount FROM invoices",
]


@pytest.mark.parametrize("sql", ALLOWED)
def test_ordinary_queries_run(sql):
    result = run_select(sql)
    assert result["row_count"] == len(result["rows"])


def test_result_shape_and_truncation():
    result = run_select("SELECT n, n / 4.0 AS q FROM generate_series(1, 600) AS n")
    assert result["columns"] == ["n", "q"]
    assert result["rows"][0] == [1, 0.25]
    assert (result["row_count"], result["truncated"]) == (500, True)


def test_slow_query_is_stopped():
    with pytest.raises(SqlFailed, match="5 seconds"):
        run_select("SELECT count(*) FROM generate_series(1, 1000000000000)")


def test_bad_column_gives_the_postgres_message():
    with pytest.raises(SqlFailed, match="nope"):
        run_select("SELECT nope FROM invoices")
