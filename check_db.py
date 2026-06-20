import sqlite3
import os
import json

DB_PATH = os.path.join(os.path.dirname(__file__), "voronka_db.sqlite")
conn = sqlite3.connect(DB_PATH)
conn.row_factory = sqlite3.Row

rows = conn.execute("SELECT * FROM funnel_messages").fetchall()
posts = [dict(r) for r in rows]

settings_rows = conn.execute("SELECT * FROM settings").fetchall()
settings = [dict(r) for r in settings_rows]

users_rows = conn.execute("SELECT * FROM users").fetchall()
users = [dict(r) for r in users_rows]

output_data = {
    "posts": posts,
    "settings": settings,
    "users": users
}

with open("db_output.json", "w", encoding="utf-8") as f:
    json.dump(output_data, f, ensure_ascii=False, indent=4)

print("Saved database output to db_output.json")
