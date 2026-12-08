#!/usr/bin/env python3
"""schema 版本管理 —— 抄的是 build-your-own-x → Database 分类的思路：
存储引擎必须有「当前版本」和「按顺序重放的操作日志」，
否则改一次表就赌一次运气。

用法：
    python3 migrations.py status   # 看当前版本
    python3 migrations.py up       # 升到最新
"""
import sqlite3
import sys
import time
from pathlib import Path

DB = Path("/root/xiaoluo/webapp/data/app.db")

# 每条迁移必须是幂等的（IF NOT EXISTS / 先探测再改），
# 这样无论从哪个旧库进来都能安全重放。
def _has_col(c, table, col):
    return any(r[1] == col for r in c.execute("PRAGMA table_info(%s)" % table))


def _add_reply_col(c):
    if not _has_col(c, "messages", "reply_to"):
        c.execute("ALTER TABLE messages ADD COLUMN reply_to INTEGER")


MIGRATIONS = [
    (1, "baseline", [
        # 建表逻辑在 app.py:init_db()，这里只登记基线版本
    ]),
    (2, "查询索引", [
        "CREATE INDEX IF NOT EXISTS idx_msg_room ON messages(room, id)",
        "CREATE INDEX IF NOT EXISTS idx_msg_user ON messages(user_id)",
        "CREATE INDEX IF NOT EXISTS idx_sess_user ON sessions(user_id)",
        "CREATE INDEX IF NOT EXISTS idx_video_owner ON videos(owner_id)",
        "CREATE INDEX IF NOT EXISTS idx_video_cat ON videos(category, hidden, id)",
        "CREATE INDEX IF NOT EXISTS idx_cmt_video ON comments(video_id, id)",
        "CREATE INDEX IF NOT EXISTS idx_like_video ON likes(video_id)",
        "CREATE INDEX IF NOT EXISTS idx_fav_video ON favorites(video_id)",
        "CREATE INDEX IF NOT EXISTS idx_prog_video ON progress(video_id)",
    ]),
    (3, "搜索日志表", [
        """CREATE TABLE IF NOT EXISTS search_log(
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               user_id INTEGER, q TEXT NOT NULL,
               hits INTEGER DEFAULT 0,
               created_at TEXT DEFAULT (datetime('now','localtime'))
           )""",
        "CREATE INDEX IF NOT EXISTS idx_search_q ON search_log(q)",
    ]),
    (4, "登录审计", [
        "CREATE TABLE IF NOT EXISTS login_log("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, ip TEXT, username TEXT, "
        "ok INTEGER, created_at INTEGER)",
        "CREATE INDEX IF NOT EXISTS idx_login_ip ON login_log(ip, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_login_user ON login_log(username, created_at)",
    ]),
    (5, "片库追剧", [
        "CREATE TABLE IF NOT EXISTS media_follows("
        "user_id INTEGER NOT NULL, media_id TEXT NOT NULL, title TEXT, poster TEXT, "
        "last_ep INTEGER DEFAULT 0, "
        "created_at TEXT DEFAULT (datetime('now','localtime')), "
        "PRIMARY KEY(user_id, media_id))",
        "CREATE INDEX IF NOT EXISTS idx_follow_user ON media_follows(user_id)",
    ]),
    (7, "剧集独立成表", [
        """CREATE TABLE IF NOT EXISTS series(
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               title TEXT NOT NULL,
               category TEXT NOT NULL DEFAULT 'short',
               created_at TEXT DEFAULT (datetime('now','localtime')),
               UNIQUE(title, category)
           )""",
        """INSERT OR IGNORE INTO series(title, category)
           SELECT DISTINCT series, category FROM videos
           WHERE COALESCE(series,'') <> ''""",
        """UPDATE videos SET series_id=(
               SELECT s.id FROM series s
               WHERE s.title=videos.series AND s.category=videos.category)
           WHERE COALESCE(series,'') <> '' AND series_id IS NULL""",
        "CREATE INDEX IF NOT EXISTS idx_videos_series ON videos(series_id)",
    ]),
    (8, "站内社交", [
        _add_reply_col,
        """CREATE TABLE IF NOT EXISTS mentions(
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               message_id INTEGER NOT NULL,
               user_id INTEGER NOT NULL,
               room TEXT NOT NULL,
               created_at TEXT DEFAULT (datetime('now','localtime'))
           )""",
        "CREATE INDEX IF NOT EXISTS idx_mention_user ON mentions(user_id, id)",
        """CREATE TABLE IF NOT EXISTS pokes(
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               room TEXT NOT NULL,
               from_id INTEGER NOT NULL,
               to_id INTEGER NOT NULL,
               created_at TEXT DEFAULT (datetime('now','localtime'))
           )""",
        "CREATE INDEX IF NOT EXISTS idx_poke_to ON pokes(to_id, id)",
        """CREATE TABLE IF NOT EXISTS read_state(
               user_id INTEGER NOT NULL,
               room TEXT NOT NULL,
               last_id INTEGER DEFAULT 0,
               PRIMARY KEY(user_id, room)
           )""",
        """CREATE TABLE IF NOT EXISTS bot_jobs(
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               room TEXT NOT NULL,
               trigger_id INTEGER NOT NULL DEFAULT 0,
               reason TEXT,
               status TEXT DEFAULT 'new',
               created_at TEXT DEFAULT (datetime('now','localtime'))
           )""",
        "CREATE INDEX IF NOT EXISTS idx_botjob_status ON bot_jobs(status, id)",
    ]),
]


def conn():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c


def current(c):
    c.execute("""CREATE TABLE IF NOT EXISTS schema_version(
                     version INTEGER PRIMARY KEY,
                     name TEXT,
                     applied_at TEXT
                 )""")
    row = c.execute("SELECT MAX(version) v FROM schema_version").fetchone()
    return row["v"] or 0


def up(verbose=False):
    applied = []
    with conn() as c:
        ver = current(c)
        for num, name, stmts in MIGRATIONS:
            if num <= ver:
                continue
            for sql in stmts:
                if callable(sql):
                    sql(c)
                else:
                    c.execute(sql)
            c.execute("INSERT OR REPLACE INTO schema_version(version,name,applied_at) VALUES(?,?,?)",
                      (num, name, time.strftime("%Y-%m-%d %H:%M:%S")))
            applied.append((num, name))
            if verbose:
                print("  应用 v%-2d %s (%d 条语句)" % (num, name, len(stmts)))
        c.commit()
    return applied


def status():
    with conn() as c:
        ver = current(c)
        rows = c.execute("SELECT version,name,applied_at FROM schema_version ORDER BY version").fetchall()
    print("当前版本 v%d" % ver)
    for r in rows:
        print("  v%-2d %-12s %s" % (r["version"], r["name"], r["applied_at"]))
    pending = [m for m in MIGRATIONS if m[0] > ver]
    print("待应用 %d 条" % len(pending))
    for num, name, _ in pending:
        print("  v%-2d %s" % (num, name))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "up":
        got = up(verbose=True)
        print("已应用 %d 条" % len(got))
    else:
        status()
