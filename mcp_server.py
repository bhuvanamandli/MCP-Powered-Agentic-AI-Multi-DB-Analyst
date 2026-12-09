import os
import re
import json
import sqlite3
from pathlib import Path

import mysql.connector
import psycopg2
import psycopg2.extras
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

load_dotenv()

# Initialize the MCP Server
mcp = FastMCP("Multi-DB-Analytics-MCP-Server")


# ---------------------------------------------------------------
# 1. Connections (one function per database type)
# ---------------------------------------------------------------
def get_db_connection(db_type: str):
    if db_type == "postgresql":
        conn = psycopg2.connect(
            host=os.getenv("PG_HOST", "localhost"),
            port=int(os.getenv("PG_PORT", 5432)),
            user=os.getenv("PG_USER", "postgres"),
            password=os.getenv("PG_PASSWORD", ""),
            dbname=os.getenv("PG_NAME", "sales_analytics_db"),
        )
        conn.set_session(readonly=True)  # extra safety: database itself refuses writes
        return conn

    if db_type == "sqlite":
        db_path = Path(os.getenv("SQLITE_PATH", "sales_analytics.db")).resolve()
        # mode=ro -> opens the file in read-only mode
        return sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)

    # Default: MySQL
    conn = mysql.connector.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", 3306)),
        user=os.getenv("DB_USER", "root"),
        password=os.getenv("DB_PASSWORD", ""),
        database=os.getenv("DB_NAME", "sales_analytics_db"),
    )
    cur = conn.cursor()
    cur.execute("SET SESSION TRANSACTION READ ONLY")  # extra safety
    cur.close()
    return conn


def run_query(conn, db_type: str, sql: str, params=None) -> list:
    """Runs one query and always returns a list of dictionaries."""
    if db_type == "postgresql":
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    elif db_type == "sqlite":
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
    else:
        cursor = conn.cursor(dictionary=True)

    if params is not None:
        cursor.execute(sql, params)
    else:
        cursor.execute(sql)
        
    rows = cursor.fetchall()
    cursor.close()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------
# 2. Schema readers (each database stores schema info differently)
# ---------------------------------------------------------------
def read_mysql_schema(conn) -> dict:
    db_name = os.getenv("DB_NAME", "sales_analytics_db")
    rows = run_query(conn, "mysql", """
        SELECT TABLE_NAME, COLUMN_NAME, DATA_TYPE, COLUMN_KEY
        FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_SCHEMA = %s
        ORDER BY TABLE_NAME, ORDINAL_POSITION
    """, (db_name,))

    schema = {}
    for row in rows:
        table = row["TABLE_NAME"]
        schema.setdefault(table, [])
        col_info = f"{row['COLUMN_NAME']} ({row['DATA_TYPE']})"
        if row["COLUMN_KEY"] == "PRI":
            col_info += " [PRIMARY KEY]"
        elif row["COLUMN_KEY"] == "MUL":
            col_info += " [FOREIGN KEY]"
        schema[table].append(col_info)
    return schema


def read_postgres_schema(conn) -> dict:
    columns = run_query(conn, "postgresql", """
        SELECT table_name, column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = 'public'
        ORDER BY table_name, ordinal_position
    """)
    keys = run_query(conn, "postgresql", """
        SELECT tc.table_name, kcu.column_name, tc.constraint_type
        FROM information_schema.table_constraints tc
        JOIN information_schema.key_column_usage kcu
          ON tc.constraint_name = kcu.constraint_name
         AND tc.table_schema = kcu.table_schema
        WHERE tc.table_schema = 'public'
          AND tc.constraint_type IN ('PRIMARY KEY', 'FOREIGN KEY')
    """)
    key_lookup = {(k["table_name"], k["column_name"]): k["constraint_type"] for k in keys}

    schema = {}
    for col in columns:
        table = col["table_name"]
        schema.setdefault(table, [])
        col_info = f"{col['column_name']} ({col['data_type']})"
        key_type = key_lookup.get((table, col["column_name"]))
        if key_type:
            col_info += f" [{key_type}]"
        schema[table].append(col_info)
    return schema


def read_sqlite_schema(conn) -> dict:
    tables = run_query(conn, "sqlite",
                       "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
    schema = {}
    for t in tables:
        table = t["name"]
        columns = run_query(conn, "sqlite", f"PRAGMA table_info({table})")
        fks = run_query(conn, "sqlite", f"PRAGMA foreign_key_list({table})")
        fk_columns = [fk["from"] for fk in fks]

        schema[table] = []
        for col in columns:
            col_info = f"{col['name']} ({col['type']})"
            if col["pk"]:
                col_info += " [PRIMARY KEY]"
            elif col["name"] in fk_columns:
                col_info += " [FOREIGN KEY]"
            schema[table].append(col_info)
    return schema


# ---------------------------------------------------------------
# 3. MCP Tools
# ---------------------------------------------------------------
@mcp.tool()
def get_database_schema(db_type: str = "mysql") -> str:
    """Inspects the chosen database (mysql, postgresql or sqlite) and returns tables, columns and keys."""
    try:
        conn = get_db_connection(db_type)
        if db_type == "postgresql":
            schema = read_postgres_schema(conn)
        elif db_type == "sqlite":
            schema = read_sqlite_schema(conn)
        else:
            schema = read_mysql_schema(conn)
        conn.close()
        return json.dumps(schema, indent=2)
    except Exception as e:
        return json.dumps({"error": str(e)})


@mcp.tool()
def execute_readonly_sql(query: str, db_type: str = "mysql") -> str:
    """Executes an approved read-only SELECT SQL query on the chosen database and returns rows as JSON."""
    cleaned = query.strip().rstrip(";").strip().upper()

    # Only one statement allowed
    if ";" in cleaned:
        return json.dumps({"error": "Security Policy: Only one SQL statement is allowed."})

    if not (
        cleaned.startswith("SELECT")
        or cleaned.startswith("WITH")
        or cleaned.startswith("EXPLAIN SELECT")
        or cleaned.startswith("EXPLAIN WITH")
    ):
        return json.dumps({"error": "Security Policy: Only read-only SELECT, WITH, or EXPLAIN queries are permitted."})

    forbidden = ["INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE", "CREATE", "GRANT", "REVOKE"]
    words_in_query = set(re.findall(r"[A-Z_]+", cleaned))
    for word in forbidden:
        if word in words_in_query:
            return json.dumps({"error": f"Security Policy: Forbidden keyword '{word}' detected."})

    try:
        conn = get_db_connection(db_type)
        results = run_query(conn, db_type, query.strip().rstrip(";"))
        conn.close()
        return json.dumps({"rows": results, "row_count": len(results)}, default=str)
    except Exception as e:
        return json.dumps({"error": str(e)})


if __name__ == "__main__":
    # Runs over stdio when invoked by the MCP client
    mcp.run()
