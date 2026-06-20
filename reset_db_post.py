import sqlite3
import os

DB_PATH = os.path.join(os.path.dirname(__file__), "voronka_db.sqlite")
conn = sqlite3.connect(DB_PATH)

past_time = "2026-06-14 10:00:00"

conn.execute("UPDATE funnel_messages SET status = 'active', next_send_at = ? WHERE id = 1", (past_time,))
conn.commit()
print("Post 1 status updated to 'active' and next_send_at updated to past time!")
conn.close()
