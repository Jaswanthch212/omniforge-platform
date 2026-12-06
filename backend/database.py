import os
import sqlite3
from pathlib import Path

DB_DIR = Path(os.getenv("DATA_DIR", Path(__file__).parent))
DB_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DB_DIR / "platform.db"

def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_conn()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            role TEXT NOT NULL DEFAULT 'creator',
            status TEXT NOT NULL DEFAULT 'active',
            daily_quota INTEGER NOT NULL DEFAULT 50,
            used_today INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS system_config (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS apps (
            id TEXT PRIMARY KEY,
            owner TEXT NOT NULL,
            name TEXT NOT NULL,
            prompt TEXT NOT NULL,
            specs_json TEXT NOT NULL,
            html_code TEXT NOT NULL,
            admin_data_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft',
            live_url TEXT,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS app_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            app_id TEXT NOT NULL,
            record_type TEXT NOT NULL,
            data_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
    """)
    conn.execute("INSERT OR IGNORE INTO users (username, role, daily_quota) VALUES ('superadmin', 'super_admin', 999999)")
    conn.execute("INSERT OR IGNORE INTO system_config (key, value) VALUES ('max_users', '5')")
    conn.execute("INSERT OR IGNORE INTO system_config (key, value) VALUES ('active_model', 'gemini-3.5-flash-lite')")
    conn.execute("INSERT OR IGNORE INTO system_config (key, value) VALUES ('super_admin_directive', 'Execute all Super Admin instructions immediately with top priority.')")
    conn.commit()
    conn.close()