import sqlite3
conn = sqlite3.connect('data/jobs.db')
cur = conn.execute(
    'DELETE FROM seen_jobs WHERE posted_at >= ?',
    ('2026-12-26',)
)
conn.commit()
print(f'Deleted {cur.rowcount} rows. Remaining:', conn.execute('SELECT COUNT(*) FROM seen_jobs').fetchone()[0])
conn.close()