"""Dynamic SQLite schema introspection without hardcoding tables or columns."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import Engine, text

_TEXT_TYPE_HINTS = ("TEXT", "CHAR", "CLOB", "VARCHAR", "NVARCHAR")
_SKIP_SAMPLE_COLUMN_SUFFIXES = ("_id", "_code", "_number", "_at", "_date")
_SKIP_SAMPLE_COLUMN_NAMES = {"email", "phone", "sku", "full_name", "product_name", "store_name", "promo_name"}


class ColumnInfo(BaseModel):
    """Metadata for a single database column."""

    name: str
    data_type: str
    nullable: bool = True
    primary_key: bool = False
    default_value: str | None = None
    sample_values: list[str] = Field(default_factory=list)


class ForeignKeyInfo(BaseModel):
    """Foreign key relationship from child table/column to parent table/column."""

    from_table: str
    from_column: str
    to_table: str
    to_column: str


class TableInfo(BaseModel):
    """Metadata for a single SQLite table."""

    name: str
    row_count: int = 0
    columns: list[ColumnInfo] = Field(default_factory=list)
    foreign_keys: list[ForeignKeyInfo] = Field(default_factory=list)

    @property
    def column_names(self) -> list[str]:
        return [col.name for col in self.columns]


class DatabaseSchema(BaseModel):
    """Complete introspected metadata for a SQLite database."""

    tables: dict[str, TableInfo] = Field(default_factory=dict)
    foreign_keys: list[ForeignKeyInfo] = Field(default_factory=list)

    @property
    def table_names(self) -> list[str]:
        return sorted(self.tables.keys())

    def to_lowercase_map(self) -> dict[str, set[str]]:
        """Map lowercase table name -> set of lowercase column names (for AST Guardrail)."""
        return {
            table_name.lower(): {col.name.lower() for col in table_info.columns}
            for table_name, table_info in self.tables.items()
        }

    def get_table(self, table_name: str) -> TableInfo | None:
        """Case-insensitive lookup for a table."""
        if table_name in self.tables:
            return self.tables[table_name]
        lower_target = table_name.lower()
        for name, info in self.tables.items():
            if name.lower() == lower_target:
                return info
        return None

    def format_for_prompt(
        self,
        selected_tables: list[str] | None = None,
        style: Literal["markdown", "ddl"] = "markdown",
    ) -> str:
        """Format schema cleanly for LLM prompt injection."""
        if selected_tables is not None:
            target_set = {t.lower() for t in selected_tables}
            table_list = [
                self.tables[name]
                for name in self.table_names
                if name.lower() in target_set
            ]
        else:
            table_list = [self.tables[name] for name in self.table_names]

        included_names = {t.name.lower() for t in table_list}
        relevant_fks = [
            fk
            for fk in self.foreign_keys
            if fk.from_table.lower() in included_names and fk.to_table.lower() in included_names
        ]

        if style == "ddl":
            return _format_schema_ddl(table_list, relevant_fks)
        return _format_schema_markdown(table_list, relevant_fks)


def _quote_ident(identifier: str) -> str:
    """Safely double-quote a SQLite identifier read from sqlite_master/PRAGMA."""
    return '"' + identifier.replace('"', '""') + '"'


def _should_sample_column(col_name: str, col_type: str, is_pk: bool, is_fk: bool) -> bool:
    """Decide dynamically whether a column is a good candidate for distinct sample values."""
    if is_pk or is_fk:
        return False
    lower_name = col_name.lower()
    if lower_name in _SKIP_SAMPLE_COLUMN_NAMES:
        return False
    if lower_name.endswith(_SKIP_SAMPLE_COLUMN_SUFFIXES) and lower_name not in {"region_code"}:
        return False
    upper_type = (col_type or "").upper()
    return any(hint in upper_type for hint in _TEXT_TYPE_HINTS)


def introspect_sqlite_schema(
    engine: Engine,
    *,
    max_distinct_samples: int = 12,
    max_sample_length: int = 40,
) -> DatabaseSchema:
    """Dynamically introspect tables, columns, FKs, row counts, and categorical samples from SQLite."""
    tables: dict[str, TableInfo] = {}
    all_fks: list[ForeignKeyInfo] = []

    with engine.connect() as conn:
        table_rows = conn.execute(
            text(
                """
                SELECT name
                FROM sqlite_master
                WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                ORDER BY name
                """
            )
        ).fetchall()

        for (table_name,) in table_rows:
            quoted_table = _quote_ident(table_name)

            # Row count
            row_count = int(
                conn.execute(text(f"SELECT COUNT(*) FROM {quoted_table}")).scalar_one()
            )

            # Foreign keys via PRAGMA foreign_key_list
            fk_rows = conn.execute(text(f"PRAGMA foreign_key_list({quoted_table})")).mappings().all()
            table_fks: list[ForeignKeyInfo] = []
            fk_columns: set[str] = set()
            for fk in fk_rows:
                fk_info = ForeignKeyInfo(
                    from_table=table_name,
                    from_column=str(fk["from"]),
                    to_table=str(fk["table"]),
                    to_column=str(fk["to"]),
                )
                table_fks.append(fk_info)
                all_fks.append(fk_info)
                fk_columns.add(fk_info.from_column.lower())

            # Columns via PRAGMA table_info
            col_rows = conn.execute(text(f"PRAGMA table_info({quoted_table})")).mappings().all()
            columns: list[ColumnInfo] = []
            for col in col_rows:
                col_name = str(col["name"])
                col_type = str(col["type"] or "TEXT")
                is_pk = bool(col["pk"])
                nullable = not bool(col["notnull"]) and not is_pk
                default_val = None if col["dflt_value"] is None else str(col["dflt_value"])

                sample_values: list[str] = []
                if _should_sample_column(col_name, col_type, is_pk, col_name.lower() in fk_columns):
                    quoted_col = _quote_ident(col_name)
                    distinct_rows = conn.execute(
                        text(
                            f"SELECT DISTINCT {quoted_col} "
                            f"FROM {quoted_table} "
                            f"WHERE {quoted_col} IS NOT NULL "
                            f"ORDER BY {quoted_col} "
                            f"LIMIT {max_distinct_samples + 1}"
                        )
                    ).fetchall()
                    if 1 <= len(distinct_rows) <= max_distinct_samples:
                        candidate_vals = [str(r[0]) for r in distinct_rows]
                        if all(len(v) <= max_sample_length for v in candidate_vals):
                            sample_values = candidate_vals

                columns.append(
                    ColumnInfo(
                        name=col_name,
                        data_type=col_type,
                        nullable=nullable,
                        primary_key=is_pk,
                        default_value=default_val,
                        sample_values=sample_values,
                    )
                )

            tables[table_name] = TableInfo(
                name=table_name,
                row_count=row_count,
                columns=columns,
                foreign_keys=table_fks,
            )

    return DatabaseSchema(tables=tables, foreign_keys=all_fks)


def _format_schema_markdown(
    tables: list[TableInfo],
    foreign_keys: list[ForeignKeyInfo],
) -> str:
    lines: list[str] = ["### Database Schema (SQLite)"]
    for tbl in tables:
        fk_lookup = {fk.from_column: f"{fk.to_table}.{fk.to_column}" for fk in tbl.foreign_keys}
        lines.append(f"\n#### Table `{tbl.name}` ({tbl.row_count:,} rows)")
        for col in tbl.columns:
            tags: list[str] = []
            if col.primary_key:
                tags.append("PK")
            if col.name in fk_lookup:
                tags.append(f"FK -> {fk_lookup[col.name]}")
            if col.nullable:
                tags.append("NULLABLE")
            else:
                tags.append("NOT NULL")
            tag_str = ", ".join(tags)
            sample_str = ""
            if col.sample_values:
                formatted_vals = ", ".join(f"'{v}'" for v in col.sample_values)
                sample_str = f" | values: [{formatted_vals}]"
            lines.append(f"- `{col.name}` ({col.data_type}; {tag_str}){sample_str}")

    if foreign_keys:
        lines.append("\n#### Foreign Key Join Paths")
        for fk in foreign_keys:
            lines.append(
                f"- `{fk.from_table}.{fk.from_column}` = `{fk.to_table}.{fk.to_column}`"
            )
    return "\n".join(lines)


def _format_schema_ddl(
    tables: list[TableInfo],
    foreign_keys: list[ForeignKeyInfo],
) -> str:
    blocks: list[str] = []
    for tbl in tables:
        col_lines: list[str] = []
        for col in tbl.columns:
            parts = [f"    {col.name} {col.data_type}"]
            if col.primary_key:
                parts.append("PRIMARY KEY")
            elif not col.nullable:
                parts.append("NOT NULL")
            comment = ""
            if col.sample_values:
                vals = ", ".join(f"'{v}'" for v in col.sample_values)
                comment = f" -- values: [{vals}]"
            col_lines.append(" ".join(parts) + "," + comment)

        for fk in tbl.foreign_keys:
            col_lines.append(
                f"    FOREIGN KEY ({fk.from_column}) REFERENCES {fk.to_table}({fk.to_column}),"
            )
        if col_lines:
            # Strip trailing comma from last DDL entry (before optional comment)
            last = col_lines[-1]
            if " -- " in last:
                body, comment = last.split(" -- ", 1)
                col_lines[-1] = body.rstrip(",") + " -- " + comment
            else:
                col_lines[-1] = last.rstrip(",")

        ddl = f"-- {tbl.row_count:,} rows\nCREATE TABLE {tbl.name} (\n" + "\n".join(col_lines) + "\n);"
        blocks.append(ddl)

    if foreign_keys:
        fk_summary = "\n".join(
            f"-- JOIN: {fk.from_table}.{fk.from_column} = {fk.to_table}.{fk.to_column}"
            for fk in foreign_keys
        )
        blocks.append(fk_summary)

    return "\n\n".join(blocks)
