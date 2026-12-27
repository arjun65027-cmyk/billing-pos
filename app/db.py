"""PostgreSQL access: one connection per request, parameterised queries only."""
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row
from flask import g


def now():
    """Local wall-clock time, matching the desktop app's 'localtime' stamps."""
    tz = ZoneInfo(os.environ.get("APP_TIMEZONE", "Asia/Kolkata"))
    return datetime.now(tz).replace(tzinfo=None, microsecond=0)


def connect():
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, row_factory=dict_row)


def db():
    if "db" not in g:
        g.db = connect()
    return g.db


def close(_exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def one(sql, *args):
    return db().execute(sql, args).fetchone()


def rows(sql, *args):
    return db().execute(sql, args).fetchall()


def run(sql, *args):
    return db().execute(sql, args)


def init_schema(conn):
    with conn.transaction():
        # Serialise start-up when several workers boot together.
        conn.execute("SELECT pg_advisory_xact_lock(727001)")
        for stmt in Path(__file__).with_name("schema.sql").read_text().split(";"):
            if stmt.strip():
                conn.execute(stmt)
