"""Run model-written SQL safely.

Three independent layers: this parser check, the `papertrail_reader` role (SELECT on an
explicit list of tables, read-only transactions) and a 5 second statement timeout.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

import psycopg
import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from core.db import get_readonly_engine
from core.models import READABLE_TABLES

MAX_ROWS = 500
MAX_SQL_CHARS = 10_000

_FORBIDDEN = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.TruncateTable,
    exp.Copy,
    exp.Command,
    exp.Set,
    exp.Into,
    exp.Lock,
)

# Functions sqlglot has no class for. Anything not listed is refused, which covers
# pg_sleep, pg_read_file, dblink, set_config, lo_import, query_to_xml and future ones.
_ALLOWED_FUNCTIONS = frozenset(
    """
    age array_length array_to_string bool_and bool_or btrim char_length cume_dist date_part
    format_type initcap isfinite justify_days left make_date make_interval mode ntile
    num_nonnulls num_nulls overlay percent_rank regexp_count regexp_match regexp_matches
    regexp_split_to_array right similarity split_part strict_word_similarity
    string_to_array to_char to_date to_number to_timestamp translate trunc unaccent unnest
    width_bucket word_similarity
    """.split()
)


class SqlRejected(Exception):
    """Not a single read-only SELECT over the allowed tables."""


class SqlFailed(Exception):
    """Passed the check, but Postgres could not run it."""


def check_select(sql: str) -> str:
    """Return the statement without a trailing semicolon, or raise SqlRejected."""
    if len(sql) > MAX_SQL_CHARS:
        raise SqlRejected("The query is too long")
    if "\x00" in sql:
        raise SqlRejected("The query contains a NUL byte")
    sql = sql.strip().rstrip(";").strip()
    try:
        statements = sqlglot.parse(sql, read="postgres")
    except (SqlglotError, RecursionError) as exc:
        raise SqlRejected("The query could not be parsed as PostgreSQL") from exc
    if len(statements) != 1 or statements[0] is None:
        raise SqlRejected("Send exactly one SELECT statement")
    tree = statements[0]
    if not isinstance(tree, exp.Select | exp.SetOperation | exp.Subquery):
        raise SqlRejected("Only SELECT statements are allowed")

    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    for node in tree.walk():
        if isinstance(node, _FORBIDDEN):
            raise SqlRejected(f"{node.key.upper()} is not allowed in a read-only query")
        if isinstance(node, exp.Anonymous) and node.name.lower() not in _ALLOWED_FUNCTIONS:
            raise SqlRejected(f"The function {node.name}() is not allowed")
        if isinstance(node, exp.Dot) and isinstance(node.expression, exp.Func | exp.Anonymous):
            raise SqlRejected("Schema-qualified functions are not allowed")
        if isinstance(node, exp.Table) and isinstance(node.this, exp.Identifier):
            name = node.name.lower()
            if name in cte_names and not node.db:
                continue
            if name not in READABLE_TABLES or node.db.lower() not in ("", "public"):
                raise SqlRejected(f"The table {node.sql(dialect='postgres')} is not available")
    return sql


def plain(value: Any) -> Any:
    """JSON-friendly form of a database value, with amounts as numbers."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, list):
        return [plain(v) for v in value]
    return str(value)


def run_select(sql: str, max_rows: int = MAX_ROWS) -> dict[str, Any]:
    """Check and run a query as the read-only role."""
    checked = check_select(sql)
    # The newline keeps a trailing "-- comment" from swallowing the closing bracket.
    # One extra row tells whether the result was cut off.
    wrapped = f"SELECT * FROM (\n{checked}\n) q LIMIT {max_rows + 1}"
    with get_readonly_engine().connect() as connection:
        cursor = connection.connection.cursor()
        try:
            # prepare=True selects the extended protocol, which refuses several statements
            # in one string, whatever the parser above made of it.
            cursor.execute(wrapped, prepare=True)  # type: ignore[call-arg]
            columns = [column[0] for column in cursor.description or ()]
            rows = [[plain(value) for value in row] for row in cursor.fetchall()]
        except psycopg.errors.QueryCanceled as exc:
            raise SqlFailed("The query took longer than 5 seconds and was stopped") from exc
        except psycopg.Error as exc:
            raise SqlFailed(exc.diag.message_primary or "The query failed") from exc
        finally:
            connection.rollback()
    return {
        "columns": columns,
        "rows": rows[:max_rows],
        "row_count": min(len(rows), max_rows),
        "truncated": len(rows) > max_rows,
    }
