import sqlite3
from datetime import datetime, timezone

DB_PATH = "data/jobs.db"

def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS seen_jobs (
                job_key TEXT PRIMARY KEY,
                company TEXT NOT NULL,
                title TEXT NOT NULL,
                location TEXT,
                url TEXT NOT NULL,
                posted_at TEXT,
                first_seen_at TEXT NOT NULL,
                ollama_score INTEGER,
                fit_reason TEXT
            )
        """)
        conn.commit()

def is_new_job(job_key: str) -> bool:
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute("SELECT 1 FROM seen_jobs WHERE job_key = ?", (job_key,)).fetchone()
        return row is None

def save_job(job: dict):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            INSERT OR IGNORE INTO seen_jobs
            (job_key, company, title, location, url, posted_at, first_seen_at, ollama_score, fit_reason)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            job["job_key"], job["company"], job["title"], job.get("location", ""),
            job["url"], job.get("posted_at"), datetime.now(timezone.utc).isoformat(),
            job.get("ollama_score"), job.get("fit_reason")
        ))
        conn.commit()
