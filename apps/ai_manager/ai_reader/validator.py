"""Static validation of model-written SQL. Default-deny: anything not explicitly allowed is
rejected with a short reason that is safe to show the model. The query is parsed into an AST with
sqlglot (not matched with regexes) and must be exactly ONE read-only SELECT (optionally with
non-recursive CTEs or set operations) over allowlisted views and allowlisted functions.
Validation never rewrites the query; `limit_sql` only adds an outer row cap."""

from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

MAX_SQL_CHARS = 4000

DIALECTS = {"sqlite": "sqlite", "postgresql": "postgres"}

# sqlglot expression classes that are plain, side-effect free SQL functions/operators.
ALLOWED_FUNC_CLASSES = frozenset(
    """Count Sum Avg Min Max Round Coalesce Nullif Abs Lower Upper Length Substring Trim Concat
    And Or Xor Cast TryCast Case If Exists Date TimeToStr TsOrDsToTimestamp TsOrDsToDate
    TsOrDsToTime DateTrunc Extract DateDiff DateAdd DateSub TsOrDsAdd TsOrDsDiff CurrentDate
    CurrentTimestamp CurrentTime Floor Ceil Greatest Least RowNumber Rank DenseRank Lag Lead Ntile
    FirstValue
    LastValue Sign Replace StrPosition Year Month Day Quarter Week DayOfWeek DayOfMonth DayOfYear
    Left Right Pad Initcap Mod Pow Sqrt Ln Log Exp Stddev StddevPop Variance VariancePop
    Anonymous""".split()
)
# Function names accepted when sqlglot leaves them as Anonymous (no typed class).
ALLOWED_ANON_FUNCS = frozenset(
    "strftime julianday ifnull iif total datetime date time instr to_char date_part age".split()
)
# SQLite function names (lower case) the read-only connection's authorizer lets through.
SQLITE_FUNCS = frozenset(
    """count sum avg min max total round coalesce nullif ifnull iif abs lower upper length substr
    substring trim ltrim rtrim replace instr date time datetime julianday strftime floor ceil
    ceiling sign sqrt ln log exp pow power mod row_number rank dense_rank lag lead ntile
    first_value last_value like glob concat concat_ws unixepoch typeof""".split()
)

_FORBIDDEN_NODES = (
    exp.DML,
    exp.DDL,
    exp.Command,
    exp.Pragma,
    exp.Attach,
    exp.Detach,
    exp.Into,
    exp.Lock,
    exp.Placeholder,
    exp.Parameter,
    exp.SessionParameter,
    exp.Unnest,
    exp.Lateral,
    exp.Set,
    exp.Transaction,
    exp.Use,
)
_RESERVED_CTE_PREFIXES = ("sqlite_", "pg_", "information_schema")


class SqlRejected(ValueError):
    """The SQL failed validation; the message is shown to the model (so no internals in it)."""


@dataclass(frozen=True)
class Validated:
    sql: str  # the single statement exactly as proposed (minus one trailing semicolon)
    tables: frozenset[str]  # allowlisted views the query reads
    ctes: frozenset[str]  # CTE names it defines (never real table names)


def _first_func_error(tree: exp.Expression) -> str | None:
    for node in tree.find_all(exp.Func):
        kind = type(node).__name__
        if kind not in ALLOWED_FUNC_CLASSES:
            return f"function {node.sql_name().lower()!r} is not allowed"
        if isinstance(node, exp.Anonymous) and str(node.this).lower() not in ALLOWED_ANON_FUNCS:
            return f"function {str(node.this).lower()!r} is not allowed"
    return None


def validate(sql: str, dialect: str, allowed_views, reserved_names=frozenset()) -> Validated:
    """Raise SqlRejected unless `sql` is one safe SELECT over `allowed_views` (lower-case names).
    `reserved_names` are real table/view names that a CTE may not shadow."""
    if not isinstance(sql, str) or not sql.strip():
        raise SqlRejected("empty query")
    if len(sql) > MAX_SQL_CHARS:
        raise SqlRejected(f"query longer than {MAX_SQL_CHARS} characters")
    if any(ord(ch) < 9 or ord(ch) == 11 or ord(ch) == 12 or 13 < ord(ch) < 32 for ch in sql):
        raise SqlRejected("control characters are not allowed")
    text = sql.strip()
    if text.endswith(";"):
        text = text[:-1].rstrip()
    if ";" in text:
        raise SqlRejected("only one statement is allowed, without semicolons")
    if "--" in text or "/*" in text or "*/" in text or "#" in text:
        raise SqlRejected("comments are not allowed")
    try:
        statements = sqlglot.parse(text, read=DIALECTS[dialect])
    except SqlglotError:
        raise SqlRejected("could not parse the query as a single SQL SELECT") from None
    if len(statements) != 1 or statements[0] is None:
        raise SqlRejected("exactly one statement is allowed")
    tree = statements[0]
    if not isinstance(tree, (exp.Select, exp.SetOperation)):
        raise SqlRejected("only SELECT queries are allowed")
    for node in tree.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise SqlRejected(f"{type(node).__name__} is not allowed; only plain SELECT")
    if any(w.args.get("recursive") for w in tree.find_all(exp.With)):
        raise SqlRejected("recursive queries are not allowed")
    ctes = {}
    for cte in tree.find_all(exp.CTE):
        name = cte.alias.lower()
        if (
            name in allowed_views
            or name in reserved_names
            or name.startswith(_RESERVED_CTE_PREFIXES)
        ):
            raise SqlRejected(f"CTE name {name!r} is reserved; choose another name")
        for ref in cte.this.find_all(exp.Table):
            if ref.name.lower() == name:
                raise SqlRejected("a CTE may not reference itself")
        ctes[name] = cte
    used = set()
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            raise SqlRejected("table-valued functions are not allowed")
        if table.args.get("db") or table.args.get("catalog"):
            raise SqlRejected("schema-qualified table names are not allowed")
        name = table.name.lower()
        if name in ctes:
            continue
        if name not in allowed_views:
            raise SqlRejected(f"table or view {table.name!r} is not available")
        used.add(name)
    problem = _first_func_error(tree)
    if problem:
        raise SqlRejected(problem)
    return Validated(text, frozenset(used), frozenset(ctes))


def limit_sql(validated: Validated, dialect: str, max_rows: int) -> str:
    """The validated query with an outer row cap of `max_rows`+1 (the extra row tells the caller
    the result was truncated). A smaller LIMIT written by the model is kept."""
    tree = sqlglot.parse_one(validated.sql, read=DIALECTS[dialect])
    cap = max_rows + 1
    existing = tree.args.get("limit")
    if isinstance(tree, exp.Select):
        value = existing.expression if existing is not None else None
        if isinstance(value, exp.Literal) and value.is_int and int(value.this) <= cap:
            return tree.sql(dialect=DIALECTS[dialect])
        return tree.limit(cap).sql(dialect=DIALECTS[dialect])
    wrapped = exp.select("*").from_(tree.subquery("q")).limit(cap)
    return wrapped.sql(dialect=DIALECTS[dialect])
