"""SQLite AST Guardrail powered by sqlglot (dialect='sqlite').

Validates every generated SQL query at the AST level before read-only execution:
- Enforces single read-only SELECT/CTE/UNION statement (blocks DDL/DML/PRAGMA/ATTACH/VACUUM).
- Blocks access to SQLite system tables and dangerous functions (e.g. load_extension).
- Validates all referenced tables and columns against introspected schema (supporting aliases,
  CTEs, subqueries, correlated subqueries, UNIONs, and SQLite SELECT aliases in GROUP/ORDER/HAVING).
- Automatically injects or caps LIMIT to prevent unbounded result sets.
"""

from __future__ import annotations

import re
from typing import Literal

import sqlglot
from pydantic import BaseModel, Field
from sqlglot import exp
from sqlglot.errors import ParseError
from sqlglot.optimizer.scope import Scope, build_scope

from backend.app.core.config import get_settings
from backend.app.db.introspection import DatabaseSchema

ViolationType = Literal["NONE", "SECURITY_VIOLATION", "SCHEMA_OR_SYNTAX_ERROR"]

FORBIDDEN_SYSTEM_TABLES: frozenset[str] = frozenset(
    {
        "sqlite_master",
        "sqlite_schema",
        "sqlite_temp_master",
        "sqlite_temp_schema",
        "sqlite_sequence",
    }
)

FORBIDDEN_FUNCTIONS: frozenset[str] = frozenset({"load_extension"})

FORBIDDEN_LEADING_KEYWORDS_RE = re.compile(
    r"^\s*(?:DROP|DELETE|UPDATE|INSERT|ALTER|CREATE|REPLACE|TRUNCATE|ATTACH|DETACH|PRAGMA|VACUUM|REINDEX|BEGIN|COMMIT|ROLLBACK)\b",
    re.IGNORECASE,
)

# Build tuple of forbidden AST node classes safely across sqlglot versions
_FORBIDDEN_NODE_NAMES = (
    "Insert",
    "Update",
    "Delete",
    "Drop",
    "Alter",
    "Create",
    "Command",
    "Pragma",
    "Attach",
    "Detach",
    "TruncateTable",
    "Transaction",
    "Commit",
    "Rollback",
    "Set",
    "Merge",
    "Grant",
    "Revoke",
    "LoadData",
)
FORBIDDEN_AST_NODES: tuple[type[exp.Expression], ...] = tuple(
    cls for name in _FORBIDDEN_NODE_NAMES if (cls := getattr(exp, name, None)) is not None
)

ALLOWED_ROOT_NODES: tuple[type[exp.Expression], ...] = (
    exp.Select,
    exp.Union,
    exp.Intersect,
    exp.Except,
)


class GuardrailResult(BaseModel):
    """Structured AST validation outcome returned by SQLGuardrail."""

    is_valid: bool
    sanitized_sql: str | None = None
    violations: list[str] = Field(default_factory=list)
    violation_type: ViolationType = "NONE"
    referenced_tables: list[str] = Field(default_factory=list)
    limit_injected: bool = False
    limit_capped: bool = False


def _strip_sql_comments(sql: str) -> str:
    """Remove leading SQL comments for keyword inspection when parsing fails."""
    cleaned = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    cleaned = re.sub(r"--[^\n]*", " ", cleaned)
    return cleaned.strip()


def _extract_exposed_columns(
    source_scope: Scope,
    schema_map: dict[str, set[str]],
    memo: dict[int, set[str] | None],
) -> set[str] | None:
    """Resolve output column names exposed by a CTE or subquery Scope.

    Returns ``None`` if column set cannot be statically bounded (fallback wildcard).
    """
    scope_id = id(source_scope)
    if scope_id in memo:
        return memo[scope_id]

    expr = source_scope.expression
    # For UNION / INTERSECT / EXCEPT, output column names come from the leftmost branch
    if isinstance(expr, exp.SetOperation):
        if source_scope.union_scopes:
            cols = _extract_exposed_columns(source_scope.union_scopes[0], schema_map, memo)
            memo[scope_id] = cols
            return cols
        memo[scope_id] = None
        return None

    if not isinstance(expr, exp.Select):
        memo[scope_id] = None
        return None

    exposed: set[str] = set()
    for projection in expr.selects:
        if isinstance(projection, exp.Star):
            # SELECT * expands all sources in this scope
            for src_val in source_scope.sources.values():
                if isinstance(src_val, exp.Table):
                    tbl_cols = schema_map.get(src_val.name.lower())
                    if tbl_cols:
                        exposed.update(tbl_cols)
                elif isinstance(src_val, Scope):
                    sub_cols = _extract_exposed_columns(src_val, schema_map, memo)
                    if sub_cols is None:
                        memo[scope_id] = None
                        return None
                    exposed.update(sub_cols)
        elif isinstance(projection, exp.Column) and isinstance(projection.this, exp.Star):
            # SELECT alias.* expands the qualified source
            qualifier = projection.table.lower()
            src_val = source_scope.sources.get(qualifier)
            if src_val is None:
                # Case-insensitive lookup in sources
                for k, v in source_scope.sources.items():
                    if k.lower() == qualifier:
                        src_val = v
                        break
            if isinstance(src_val, exp.Table):
                tbl_cols = schema_map.get(src_val.name.lower())
                if tbl_cols:
                    exposed.update(tbl_cols)
            elif isinstance(src_val, Scope):
                sub_cols = _extract_exposed_columns(src_val, schema_map, memo)
                if sub_cols is None:
                    memo[scope_id] = None
                    return None
                exposed.update(sub_cols)
            else:
                memo[scope_id] = None
                return None
        else:
            alias_or_name = projection.alias_or_name
            if alias_or_name:
                exposed.add(alias_or_name.lower())

    memo[scope_id] = exposed
    return exposed


def _lookup_source_in_ancestors(scope: Scope, qualifier_lower: str) -> exp.Table | Scope | None:
    """Resolve a table alias / name in current scope or any enclosing parent scope."""
    curr: Scope | None = scope
    while curr is not None:
        for src_alias, src_obj in curr.sources.items():
            if src_alias.lower() == qualifier_lower:
                return src_obj
        curr = curr.parent
    return None


def _collect_visible_sources(scope: Scope) -> list[exp.Table | Scope]:
    """Collect all sources visible to unqualified column references (current + parent scopes)."""
    visible: list[exp.Table | Scope] = []
    curr: Scope | None = scope
    while curr is not None:
        visible.extend(curr.sources.values())
        curr = curr.parent
    return visible


def _is_in_alias_allowed_clause(col: exp.Column, select_expr: exp.Select) -> bool:
    """Return True if column sits inside GROUP BY, HAVING, or ORDER BY of the given SELECT."""
    node = col.parent
    while node is not None and node is not select_expr:
        if isinstance(node, (exp.Group, exp.Having, exp.Order)):
            return True
        node = node.parent
    return False


def _has_bare_column_outside_agg(node: exp.Expression) -> bool:
    """Check if an expression contains a Column reference outside any AggFunc."""
    if isinstance(node, exp.AggFunc):
        return False
    if isinstance(node, exp.Window):
        # Window functions return 1 row per input row, NOT a single aggregated row
        return True
    if isinstance(node, exp.Column):
        return True
    if isinstance(node, exp.Star):
        return True
    for child in node.iter_expressions():
        if _has_bare_column_outside_agg(child):
            return True
    return False


def _is_single_row_aggregate(stmt: exp.Expression) -> bool:
    """Return True if top-level query is guaranteed to return at most 1 aggregated row."""
    if not isinstance(stmt, exp.Select):
        return False
    if stmt.args.get("group") is not None:
        return False
    if not stmt.selects:
        return False

    has_any_agg = False
    for projection in stmt.selects:
        if isinstance(projection, exp.Star):
            return False
        if projection.find(exp.Window) is not None:
            return False
        if projection.find(exp.AggFunc) is not None:
            has_any_agg = True
        if _has_bare_column_outside_agg(projection):
            return False
    return has_any_agg


def _enforce_limit(stmt: exp.Expression, max_limit: int) -> tuple[exp.Expression, bool, bool]:
    """Inject or cap LIMIT on top-level query. Returns (modified_stmt, injected, capped)."""
    existing_limit = stmt.args.get("limit")
    if existing_limit is not None:
        limit_expr = existing_limit.expression
        limit_val: int | None = None
        if isinstance(limit_expr, exp.Literal) and limit_expr.is_int:
            limit_val = int(limit_expr.this)
        elif (
            isinstance(limit_expr, exp.Neg)
            and isinstance(limit_expr.this, exp.Literal)
            and limit_expr.this.is_int
        ):
            limit_val = -int(limit_expr.this.this)

        if limit_val is None or limit_val < 0 or limit_val > max_limit:
            stmt.set("limit", exp.Limit(expression=exp.Literal.number(max_limit)))
            return stmt, False, True
        return stmt, False, False

    if _is_single_row_aggregate(stmt):
        return stmt, False, False

    stmt.set("limit", exp.Limit(expression=exp.Literal.number(max_limit)))
    return stmt, True, False


class SQLGuardrail:
    """AST-based SQLite guardrail validating security, schema validity, and row limits."""

    def __init__(
        self,
        schema: DatabaseSchema | dict[str, set[str]],
        *,
        max_limit: int | None = None,
    ) -> None:
        if isinstance(schema, DatabaseSchema):
            self._schema_map = schema.to_lowercase_map()
        else:
            self._schema_map = {
                tbl.lower(): {c.lower() for c in cols} for tbl, cols in schema.items()
            }
        self._max_limit = (
            max_limit if max_limit is not None else get_settings().SQL_DEFAULT_LIMIT
        )

    @property
    def max_limit(self) -> int:
        return self._max_limit

    def validate(self, sql: str) -> GuardrailResult:
        """Parse and validate SQL against read-only security rules, schema, and LIMIT policy."""
        if not sql or not sql.strip():
            return GuardrailResult(
                is_valid=False,
                violations=["SQL query is empty."],
                violation_type="SCHEMA_OR_SYNTAX_ERROR",
            )

        # 1. Parse SQL via sqlglot (sqlite dialect)
        try:
            parsed_statements = sqlglot.parse(sql, read="sqlite")
        except ParseError as exc:
            cleaned = _strip_sql_comments(sql)
            if FORBIDDEN_LEADING_KEYWORDS_RE.match(cleaned):
                return GuardrailResult(
                    is_valid=False,
                    violations=[f"Forbidden non-SELECT statement detected: {exc}"],
                    violation_type="SECURITY_VIOLATION",
                )
            return GuardrailResult(
                is_valid=False,
                violations=[f"SQL syntax error: {exc}"],
                violation_type="SCHEMA_OR_SYNTAX_ERROR",
            )

        non_empty = [stmt for stmt in parsed_statements if stmt is not None]
        if len(non_empty) == 0:
            return GuardrailResult(
                is_valid=False,
                violations=["SQL query is empty."],
                violation_type="SCHEMA_OR_SYNTAX_ERROR",
            )

        if len(non_empty) > 1:
            return GuardrailResult(
                is_valid=False,
                violations=[
                    f"Multiple SQL statements are forbidden (detected {len(non_empty)} statements)."
                ],
                violation_type="SECURITY_VIOLATION",
            )

        stmt = non_empty[0]

        # 2. Enforce read-only root node & AST-wide forbidden node/function checks
        security_violations: list[str] = []
        if not isinstance(stmt, ALLOWED_ROOT_NODES):
            security_violations.append(
                f"Only read-only SELECT queries are allowed; got '{type(stmt).__name__}'."
            )

        for node in stmt.walk():
            if isinstance(node, FORBIDDEN_AST_NODES):
                security_violations.append(
                    f"Forbidden SQL operation detected in AST: '{type(node).__name__}'."
                )
            elif isinstance(node, exp.Anonymous) and node.name.lower() in FORBIDDEN_FUNCTIONS:
                security_violations.append(
                    f"Forbidden SQLite function detected: '{node.name}'."
                )
            elif isinstance(node, exp.Table):
                tbl_lower = node.name.lower()
                if tbl_lower in FORBIDDEN_SYSTEM_TABLES or tbl_lower.startswith("sqlite_"):
                    security_violations.append(
                        f"Access to SQLite system table '{node.name}' is forbidden."
                    )

        if security_violations:
            return GuardrailResult(
                is_valid=False,
                violations=list(dict.fromkeys(security_violations)),
                violation_type="SECURITY_VIOLATION",
            )

        # 3. Validate tables and columns across all AST scopes (CTEs, subqueries, aliases, UNIONs)
        schema_violations: list[str] = []
        referenced_tables: set[str] = set()
        root_scope = build_scope(stmt)
        if root_scope is None:
            return GuardrailResult(
                is_valid=False,
                violations=["Unable to analyze SQL scope structure."],
                violation_type="SCHEMA_OR_SYNTAX_ERROR",
            )

        exposed_memo: dict[int, set[str] | None] = {}

        for scope in root_scope.traverse():
            # 3a. Validate table sources
            for _alias, source in scope.sources.items():
                if isinstance(source, exp.Table):
                    tbl_lower = source.name.lower()
                    if tbl_lower in FORBIDDEN_SYSTEM_TABLES or tbl_lower.startswith("sqlite_"):
                        return GuardrailResult(
                            is_valid=False,
                            violations=[
                                f"Access to SQLite system table '{source.name}' is forbidden."
                            ],
                            violation_type="SECURITY_VIOLATION",
                        )
                    if tbl_lower not in self._schema_map:
                        schema_violations.append(f"Unknown table: '{source.name}'.")
                    else:
                        referenced_tables.add(tbl_lower)

            # Collect SELECT aliases for GROUP BY / HAVING / ORDER BY allowance
            select_aliases: set[str] = set()
            if isinstance(scope.expression, exp.Select):
                for proj in scope.expression.selects:
                    if isinstance(proj, exp.Alias) and proj.alias:
                        select_aliases.add(proj.alias.lower())

            # 3b. Validate every column reference in this scope
            for col in scope.columns:
                if isinstance(col.this, exp.Star):
                    continue
                col_lower = col.name.lower()
                if not col_lower:
                    continue

                qualifier_lower = col.table.lower() if col.table else ""
                if qualifier_lower:
                    src = _lookup_source_in_ancestors(scope, qualifier_lower)
                    if src is None:
                        schema_violations.append(
                            f"Unknown table or alias '{col.table}' referenced by column '{col.table}.{col.name}'."
                        )
                    elif isinstance(src, exp.Table):
                        tbl_lower = src.name.lower()
                        if tbl_lower in self._schema_map and col_lower not in self._schema_map[tbl_lower]:
                            schema_violations.append(
                                f"Column '{col.name}' does not exist in table '{src.name}'."
                            )
                    elif isinstance(src, Scope):
                        exposed = _extract_exposed_columns(src, self._schema_map, exposed_memo)
                        if exposed is not None and col_lower not in exposed:
                            schema_violations.append(
                                f"Column '{col.name}' does not exist in CTE/subquery '{col.table}'."
                            )
                else:
                    # Unqualified column reference
                    if (
                        isinstance(scope.expression, exp.Select)
                        and col_lower in select_aliases
                        and _is_in_alias_allowed_clause(col, scope.expression)
                    ):
                        continue

                    visible_sources = _collect_visible_sources(scope)
                    found = False
                    has_unbounded_source = False
                    for src in visible_sources:
                        if isinstance(src, exp.Table):
                            tbl_lower = src.name.lower()
                            if tbl_lower not in self._schema_map:
                                # Already reported as unknown table
                                has_unbounded_source = True
                            elif col_lower in self._schema_map[tbl_lower]:
                                found = True
                                break
                        elif isinstance(src, Scope):
                            exposed = _extract_exposed_columns(src, self._schema_map, exposed_memo)
                            if exposed is None:
                                has_unbounded_source = True
                            elif col_lower in exposed:
                                found = True
                                break

                    if not found and not has_unbounded_source:
                        schema_violations.append(
                            f"Column '{col.name}' does not exist in any referenced table."
                        )

        if schema_violations:
            return GuardrailResult(
                is_valid=False,
                violations=list(dict.fromkeys(schema_violations)),
                violation_type="SCHEMA_OR_SYNTAX_ERROR",
                referenced_tables=sorted(referenced_tables),
            )

        # 4. Enforce LIMIT policy on a cloned AST so original expression is untouched
        sanitized_ast, limit_injected, limit_capped = _enforce_limit(stmt.copy(), self._max_limit)
        sanitized_sql = sanitized_ast.sql(dialect="sqlite")

        return GuardrailResult(
            is_valid=True,
            sanitized_sql=sanitized_sql,
            violations=[],
            violation_type="NONE",
            referenced_tables=sorted(referenced_tables),
            limit_injected=limit_injected,
            limit_capped=limit_capped,
        )
