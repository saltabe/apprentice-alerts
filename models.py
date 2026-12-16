# Database schema and access helpers, shared by app.py and daily_alert.py.

import os
import sqlite3


def get_connection():
    conn = sqlite3.connect(os.environ.get("DB_PATH", "users.db"))
    conn.row_factory = sqlite3.Row

    return conn


def init_db(conn):
    _create_users_table(conn)
    _create_ads_table(conn)
    _create_runs_table(conn)


# ---------------------------------------------------------------------------
# Users table
# ---------------------------------------------------------------------------

def _create_users_table(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            email TEXT
            , city TEXT
            , keyword TEXT
            , keyword_type TEXT
            )
    """)

    # migrate rows from before keyword_type existed - they were all
    # "include" keywords under the old single-field model
    columns = [row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "keyword_type" not in columns:
        conn.execute("ALTER TABLE users ADD COLUMN keyword_type TEXT")
        conn.execute("UPDATE users SET keyword_type = 'include' WHERE keyword_type IS NULL")
        conn.commit()


def insert_user(conn, email, city, keyword, keyword_type):
    conn.execute(
        "INSERT INTO users (email, city, keyword, keyword_type) VALUES (?, ?, ?, ?)",
        (email, city, keyword, keyword_type)
    )


def select_user(conn, email):
    return conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchall()


def select_all_users(conn):
    return conn.execute("SELECT * FROM users").fetchall()


def delete_user(conn, email):
    conn.execute("DELETE FROM users WHERE email = ?", (email,))


# ---------------------------------------------------------------------------
# Ads table
# ---------------------------------------------------------------------------

def _create_ads_table(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ads (
            edit_id INTEGER PRIMARY KEY
            , city TEXT
            , title TEXT
            , service_type TEXT
            , fee TEXT
            , salon TEXT
            , neighborhood TEXT
            , next_service_date TEXT
            )
    """)

    # migrate rows from before city was tracked - unknown for these older
    # rows, but harmless since the daily job only ever dedupes by edit_id
    columns = [row[1] for row in conn.execute("PRAGMA table_info(ads)").fetchall()]
    if "city" not in columns:
        conn.execute("ALTER TABLE ads ADD COLUMN city TEXT")
        conn.commit()


def insert_ad(conn, edit_id, city, title, service_type, fee, salon, neighborhood, next_service_date):
    conn.execute("""
        INSERT INTO ads (
            edit_id
            , city
            , title
            , service_type
            , fee
            , salon
            , neighborhood
            , next_service_date
            )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (edit_id, city, title, service_type, fee, salon, neighborhood, next_service_date))


def update_ad(conn, edit_id, city, title, service_type, fee, salon, neighborhood, next_service_date):
    conn.execute("""
        UPDATE ads
        SET city = ?
            , title = ?
            , service_type = ?
            , fee = ?
            , salon = ?
            , neighborhood = ?
            , next_service_date = ?
        WHERE edit_id = ?
    """, (city, title, service_type, fee, salon, neighborhood, next_service_date, edit_id))


def select_ad(conn, edit_id):
    return conn.execute("SELECT * FROM ads WHERE edit_id = ?", (edit_id,)).fetchone()


# ---------------------------------------------------------------------------
# Runs table - one row per daily alert run, so what each run actually did
# can be read back from outside (see app.py's /status)
# ---------------------------------------------------------------------------

def _create_runs_table(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT
            , started_at TEXT
            , finished_at TEXT
            , status TEXT
            , details TEXT
            , error TEXT
            )
    """)
    conn.commit()


def start_run(conn):
    cur = conn.execute(
        "INSERT INTO runs (started_at, status) VALUES (datetime('now'), 'running')"
    )
    conn.commit()

    return cur.lastrowid


def finish_run(conn, run_id, status, details=None, error=None):
    conn.execute("""
        UPDATE runs
        SET finished_at = datetime('now')
            , status = ?
            , details = ?
            , error = ?
        WHERE id = ?
    """, (status, details, error, run_id))
    conn.commit()


def select_runs(conn, limit):
    return conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
