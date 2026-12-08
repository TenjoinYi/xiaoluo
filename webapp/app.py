"""小洛站 · 多用户应用（FastAPI + SQLite，无额外依赖）

功能：
- 注册（邀请码制）/ 登录 / 登出
- 大厅聊天 + 小洛频道（仅管理员可见）
- 文件上传 / 下载（登录后可访问）
- 管理员：查看用户、生成邀请码、封禁
- 小洛接口：POST /api/bot/send（X-Bot-Token），可发消息、可发服务器上的文件

运行：uvicorn app:app --host 127.0.0.1 --port 8100
"""
import os
import re
import secrets
import json
import queue
import sqlite3
import subprocess
import threading
import urllib.parse
import urllib.request
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import bcrypt
import uvicorn
from fastapi import (Depends, FastAPI, File, Form, Header, HTTPException,
                     Request, Response, UploadFile)
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response,
                               StreamingResponse)

BASE = Path("/root/xiaoluo/webapp")
DATA = BASE / "data"
UPLOADS = DATA / "uploads"
AVATARS = DATA / "avatars"
VIDEOS = DATA / "videos"
COVERS = DATA / "covers"
DATA.mkdir(parents=True, exist_ok=True)
UPLOADS.mkdir(parents=True, exist_ok=True)
AVATARS.mkdir(parents=True, exist_ok=True)
VIDEOS.mkdir(parents=True, exist_ok=True)
COVERS.mkdir(parents=True, exist_ok=True)

MAX_VIDEO = 100 * 1024 * 1024              # 单条 100MB
MAX_VIDEO_TOTAL = 5 * 1024 * 1024 * 1024   # 站点总量 5GB
VIDEO_EXTS = (".mp4", ".mov", ".m4v", ".webm", ".mkv")
CATS = {"short": "短视频", "tv": "电视剧", "movie": "电影",
        "anime": "动漫", "other": "其他"}

DB = DATA / "app.db"
BOT_TOKEN_FILE = DATA / "bot_token.txt"
ADMIN_PW_FILE = DATA / "ADMIN_PASSWORD.txt"
MAX_UPLOAD = 25 * 1024 * 1024          # 单文件 25MB
SESSION_DAYS = 30
MAX_UPLOADS_TOTAL = 1024 ** 3  # 全站上传总量上限 1GB

ROOMS = {"lobby": "大厅", "xiaoluo": "小洛"}

app = FastAPI(docs_url=None, redoc_url=None)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    h = resp.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Referrer-Policy", "no-referrer")
    h.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    h.setdefault("Strict-Transport-Security", "max-age=15552000; includeSubDomains")
    if not request.url.path.startswith("/api/"):
        h.setdefault("Content-Security-Policy", CSP)
    return resp



# ---------------------------------------------------------------- 数据库
def db():
    c = sqlite3.connect(DB, timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c


def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            uid TEXT UNIQUE,
            pw TEXT NOT NULL,
            avatar TEXT,
            gender INTEGER DEFAULT 0,
            tags TEXT DEFAULT '',
            perm_file INTEGER DEFAULT 1,
            perm_video INTEGER DEFAULT 1,
            perm_vv INTEGER DEFAULT 1,
            rate_dl INTEGER DEFAULT 0,
            rate_ul INTEGER DEFAULT 0,
            is_admin INTEGER DEFAULT 0,
            disabled INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS sessions(
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            expires INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS invites(
            code TEXT PRIMARY KEY,
            created_by INTEGER,
            used_by INTEGER,
            created_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS files(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            path TEXT NOT NULL,
            size INTEGER NOT NULL,
            created_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS messages(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room TEXT NOT NULL,
            user_id INTEGER,
            body TEXT,
            file_id INTEGER,
            created_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE INDEX IF NOT EXISTS idx_msg_room ON messages(room, id);
        CREATE TABLE IF NOT EXISTS progress(
            user_id INTEGER NOT NULL,
            video_id INTEGER NOT NULL,
            seconds REAL DEFAULT 0,
            updated_at TEXT DEFAULT (datetime('now','localtime')),
            PRIMARY KEY(user_id, video_id)
        );
        CREATE TABLE IF NOT EXISTS likes(
            video_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            created_at TEXT DEFAULT (datetime('now','localtime')),
            PRIMARY KEY(video_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS favorites(
            video_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            created_at TEXT DEFAULT (datetime('now','localtime')),
            PRIMARY KEY(video_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS comments(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            video_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE INDEX IF NOT EXISTS idx_cmt_video ON comments(video_id, id);        CREATE TABLE IF NOT EXISTS videos(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id INTEGER NOT NULL,
            title TEXT,
            path TEXT NOT NULL,
            cover TEXT,
            size INTEGER NOT NULL,
            duration REAL,
            hidden INTEGER DEFAULT 0,
            category TEXT DEFAULT 'short',
            description TEXT DEFAULT '',
            series TEXT DEFAULT '',
            episode INTEGER DEFAULT 1,
            created_at TEXT DEFAULT (datetime('now','localtime'))
        );
        """ )

    with db() as c:
        vcols = [r[1] for r in c.execute("PRAGMA table_info(videos)").fetchall()]
        if "shares" not in vcols:
            c.execute("ALTER TABLE videos ADD COLUMN shares INTEGER DEFAULT 0")
        if "hidden" not in vcols:
            c.execute("ALTER TABLE videos ADD COLUMN hidden INTEGER DEFAULT 0")
        if "category" not in vcols:
            c.execute("ALTER TABLE videos ADD COLUMN category TEXT DEFAULT 'short'")
        for col, ddl in (("description", "ALTER TABLE videos ADD COLUMN description TEXT DEFAULT ''"),
                         ("series", "ALTER TABLE videos ADD COLUMN series TEXT DEFAULT ''"),
                         ("episode", "ALTER TABLE videos ADD COLUMN episode INTEGER DEFAULT 1"),
                         ("series_id", "ALTER TABLE videos ADD COLUMN series_id INTEGER")):
            if col not in vcols:
                c.execute(ddl)

    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS share_tokens(
                token TEXT PRIMARY KEY,
                video_id INTEGER NOT NULL,
                owner_id INTEGER,
                uses INTEGER DEFAULT 0,
                expires_at TEXT,
                created_at TEXT DEFAULT (datetime('now','localtime'))
            )""")
        c.execute("""CREATE TABLE IF NOT EXISTS uploads(
                uid TEXT PRIMARY KEY,
                owner_id INTEGER NOT NULL,
                filename TEXT,
                size INTEGER,
                chunks INTEGER,
                received INTEGER DEFAULT 0,
                meta TEXT,
                created_at TEXT DEFAULT (datetime('now','localtime'))
            )""")

    # 迁移老库：补列
    with db() as c:
        cols = [r[1] for r in c.execute("PRAGMA table_info(users)").fetchall()]
        for col, ddl in (
            ("uid", "ALTER TABLE users ADD COLUMN uid TEXT"),
            ("avatar", "ALTER TABLE users ADD COLUMN avatar TEXT"),
            ("gender", "ALTER TABLE users ADD COLUMN gender INTEGER DEFAULT 0"),
            ("tags", "ALTER TABLE users ADD COLUMN tags TEXT DEFAULT ''"),
            ("perm_file", "ALTER TABLE users ADD COLUMN perm_file INTEGER DEFAULT 1"),
            ("perm_video", "ALTER TABLE users ADD COLUMN perm_video INTEGER DEFAULT 1"),
            ("perm_vv", "ALTER TABLE users ADD COLUMN perm_vv INTEGER DEFAULT 1"),
            ("rate_dl", "ALTER TABLE users ADD COLUMN rate_dl INTEGER DEFAULT 0"),
            ("rate_ul", "ALTER TABLE users ADD COLUMN rate_ul INTEGER DEFAULT 0"),
        ):
            if col not in cols:
                c.execute(ddl)
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_uid ON users(uid)")

    # 预置两个管理员账号（只建一次）
    with db() as c:
        names = [r[0] for r in c.execute("SELECT username FROM users").fetchall()]
        if "孤独长逸" not in names:
            # 清掉旧的占位 admin（它没有任何聊天内容）
            c.execute("DELETE FROM users WHERE username='admin'")
            c.execute("DELETE FROM sessions")
            # 密码优先取环境变量；没有就随机生成，写进 ADMIN_PW_FILE（0600）
            seed_pw = os.environ.get("XIAOLUO_SEED_PW") or secrets.token_urlsafe(9)
            xiaoluo_pw = os.environ.get("XIAOLUO_SEED_PW_XIAOLUO") or secrets.token_urlsafe(9)
            for name, pw, uid in (("孤独长逸", seed_pw, "00000000"),
                                  ("小洛", xiaoluo_pw, "00000001")):
                c.execute(
                    "INSERT OR IGNORE INTO users(username,uid,pw,is_admin) "
                    "VALUES(?,?,?,1)",
                    (name, uid, bcrypt.hashpw(pw.encode(),
                                              bcrypt.gensalt()).decode()))
            ADMIN_PW_FILE.write_text(
                "孤独长逸 / %s  (uid 00000000, 管理员)\n"
                "小洛     / %s  (uid 00000001, 管理员)\n" % (seed_pw, xiaoluo_pw),
                encoding="utf-8")
            ADMIN_PW_FILE.chmod(0o600)

    with db() as c:
        c.execute("DELETE FROM sessions WHERE expires < ?", (int(time.time()),))

    if not BOT_TOKEN_FILE.exists():
        BOT_TOKEN_FILE.write_text(secrets.token_urlsafe(32), encoding="utf-8")
        BOT_TOKEN_FILE.chmod(0o600)


def bot_token() -> str:
    return BOT_TOKEN_FILE.read_text(encoding="utf-8").strip()


# ---------------------------------------------------------------- 账号规则
# 用户名：2~16 位，中文 / 字母 / 数字 / 下划线，不能以数字开头
USERNAME_RE = re.compile(r"^[\u4e00-\u9fa5A-Za-z_][\u4e00-\u9fa5A-Za-z0-9_]{1,15}$")


def check_username(name: str):
    if not USERNAME_RE.match(name or ""):
        raise HTTPException(400, "用户名需 2~16 位，支持中文/字母/数字/下划线，不能以数字开头")
    return name


def check_password(pw: str):
    """微信/QQ 风格：8~20 位，必须同时包含字母和数字"""
    if not (8 <= len(pw) <= 20):
        raise HTTPException(400, "密码需 8~20 位")
    if not re.search(r"[A-Za-z]", pw) or not re.search(r"\d", pw):
        raise HTTPException(400, "密码必须同时包含字母和数字")
    if re.search(r"\s", pw):
        raise HTTPException(400, "密码不能包含空格")
    return pw


def _require(user, perm):
    if not (user[perm] if user[perm] is not None else 1):
        raise HTTPException(403, "没有该权限，请联系管理员")


def _stream(path, start, length, kbps=0):
    """按 KB/s 限速输出文件；kbps=0 不限速"""
    chunk = 64 * 1024
    delay = (chunk / (kbps * 1024.0)) if kbps else 0
    with open(path, "rb") as f:
        f.seek(start)
        left = length
        while left > 0:
            data = f.read(min(chunk, left))
            if not data:
                break
            left -= len(data)
            yield data
            if delay:
                time.sleep(delay)


def next_uid() -> str:
    with db() as c:
        rows = c.execute("SELECT uid FROM users WHERE uid IS NOT NULL").fetchall()
    n = max([int(r[0]) for r in rows if str(r[0]).isdigit()], default=-1) + 1
    return "%08d" % n


# ---------------------------------------------------------------- 鉴权
def current_user(request: Request) -> Optional[sqlite3.Row]:
    tok = request.cookies.get("sid")
    if not tok:
        return None
    with db() as c:
        row = c.execute(
            "SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id "
            "WHERE s.token=? AND s.expires>? AND u.disabled=0",
            (tok, int(time.time())),
        ).fetchone()
    return row


def need_user(request: Request) -> sqlite3.Row:
    u = current_user(request)
    if not u:
        raise HTTPException(401, "未登录")
    return u


def need_admin(request: Request) -> sqlite3.Row:
    u = need_user(request)
    if not u["is_admin"]:
        raise HTTPException(403, "需要管理员")
    return u


def guard(request: Request):
    """简单的 CSRF 防护：写操作必须带这个头（SameSite=Lax 再兜一层）"""
    if request.headers.get("x-requested-with") != "fetch":
        raise HTTPException(403, "bad request")


# ---------------------------------------------------------------- 页面
@app.get("/", response_class=HTMLResponse)
def index():
    return FileResponse(BASE / "index.html", media_type="text/html",
                        headers={"Cache-Control": "no-cache"})


ICON_SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" rx="24" fill="#0A84FF"/><text x="50" y="68" font-size="58" text-anchor="middle" fill="white" font-family="PingFang SC,Noto Sans CJK SC,Source Han Sans SC,sans-serif">洛</text></svg>'


@app.get("/app.js")
def app_js():
    f = BASE / "static" / "app.js"
    return FileResponse(f, media_type="application/javascript",
                        headers={"Cache-Control": "no-cache"})


@app.get("/vendor/{name}")
def vendor_js(name: str):
    f = BASE / "static" / "vendor" / os.path.basename(name)
    if not f.exists():
        raise HTTPException(404, "not found")
    return FileResponse(f, media_type="application/javascript",
                        headers={"Cache-Control": "public, max-age=86400"})


@app.get("/manifest.json")
def pwa_manifest():
    return JSONResponse({
        "name": "小洛站",
        "short_name": "小洛",
        "description": "一个安静的私人空间",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#fbfbfd",
        "theme_color": "#0a84ff",
        "icons": [
            {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
            {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "maskable"},
        ],
    })


@app.get("/icon.svg")
def icon_svg():
    return Response(ICON_SVG, media_type="image/svg+xml")


@app.get("/favicon.ico")
def favicon():
    # 浏览器默认会来要这一个，直接把同一枚图标给它，省掉一次 404
    return Response(ICON_SVG, media_type="image/svg+xml")


@app.get("/robots.txt")
def robots():
    # 邀请制私人站，对所有爬虫关上大门
    return PlainTextResponse("User-agent: *\nDisallow: /\n")


@app.get("/welcome", response_class=HTMLResponse)
def welcome():
    p = BASE / "static" / "welcome.html"
    if not p.exists():
        raise HTTPException(404, "welcome.html 未部署")
    return FileResponse(p, media_type="text/html")


# ---------------------------------------------------------------- 安全
# 安全响应头 + 登录限速 + 文件可见性白名单。
CSP = ("default-src 'self'; img-src 'self' data: blob: https:; "
       "media-src 'self' blob: https:; style-src 'self' 'unsafe-inline'; "
       "script-src 'self'; connect-src 'self' https:; worker-src 'self' blob:; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")

LOGIN_WINDOW = 600        # 10 分钟窗口
LOGIN_MAX_FAILS = 8       # 同一 IP+账号 的失败上限
LOGIN_IP_MAX_FAILS = 30   # 同一 IP 的失败上限
BLOCK_EXTS = {".html", ".htm", ".xhtml", ".svg", ".js", ".mjs",
              ".php", ".phtml", ".shtml"}
BOT_FILE_ROOTS = (Path("/root/xiaoluo"), Path("/root/backups"),
                  Path("/tmp"), Path("/var/tmp"))


def too_fast(c, table: str, uid: int, seconds: int, limit: int) -> bool:
    """table 只传入本文件内的常量表名，避免拼接注入。"""
    n = c.execute(
        "SELECT COUNT(*) FROM %s WHERE user_id=? AND created_at > "
        "datetime('now','localtime', ?)" % table,
        (uid, "-%d seconds" % seconds),
    ).fetchone()[0]
    return n >= limit


def client_ip(request: Request) -> str:
    """隧道里 uvicorn 看到的是 127.0.0.1，真实来源在 CF-Connecting-IP。"""
    return (request.headers.get("cf-connecting-ip")
            or (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
            or (request.client.host if request.client else ""))


def login_blocked(c, ip: str, username: str) -> bool:
    now = int(time.time())
    c.execute("DELETE FROM login_log WHERE created_at < ?", (now - 86400,))
    n = c.execute(
        "SELECT COUNT(*) FROM login_log WHERE ok=0 AND created_at>? "
        "AND ip=? AND username=?", (now - LOGIN_WINDOW, ip, username)
    ).fetchone()[0]
    m = c.execute(
        "SELECT COUNT(*) FROM login_log WHERE ok=0 AND created_at>? AND ip=?",
        (now - LOGIN_WINDOW, ip)).fetchone()[0]
    return n >= LOGIN_MAX_FAILS or m >= LOGIN_IP_MAX_FAILS


def log_login(ip: str, username: str, ok: int):
    with db() as c:
        c.execute("INSERT INTO login_log(ip,username,ok,created_at) "
                  "VALUES(?,?,?,?)", (ip, username, ok, int(time.time())))


def visible_rooms(u) -> list:
    return list(ROOMS.keys()) if u["is_admin"] else ["lobby"]


DM_PREFIX = "dm:"


def dm_room(a, b) -> str:
    x, y = sorted([int(a), int(b)])
    return "dm:%d:%d" % (x, y)


def dm_members(room: str) -> list:
    try:
        kind, a, b = room.split(":")
        if kind != "dm":
            return []
        return [int(a), int(b)]
    except Exception:
        return []


def dm_peer(room: str, me: int):
    ids = dm_members(room)
    if len(ids) != 2 or me not in ids:
        return None
    return ids[0] if ids[1] == me else ids[1]


def _bot_uid(c):
    r = c.execute("SELECT id FROM users WHERE username IN ('小洛','xiaoluo') ORDER BY id LIMIT 1").fetchone()
    return r["id"] if r else None


def _parse_mentions(c, body: str) -> list:
    import re as _re
    out = []
    for nm in _re.findall(r"@([^\s@，。！？,.!?:：]{1,24})", body or ""):
        r = c.execute("SELECT id FROM users WHERE username=? AND disabled=0", (nm,)).fetchone()
        if r and r["id"] not in out:
            out.append(r["id"])
    return out


def _enqueue_bot(c, room: str, mid: int, me_id: int, body: str, reply_to: int):
    bu = _bot_uid(c)
    if not bu or me_id == bu:
        return
    hit = False
    ids = dm_members(room)
    if bu in ids:
        hit = True
    if "@小洛" in (body or "") or "@xiaoluo" in (body or ""):
        hit = True
    if reply_to:
        pr = c.execute("SELECT user_id FROM messages WHERE id=?", (reply_to,)).fetchone()
        if pr and pr["user_id"] == bu:
            hit = True
    if hit:
        c.execute("INSERT INTO bot_jobs(room,trigger_id,reason) VALUES(?,?,?)",
                  (room, mid, "social"))


def safe_bot_path(src: str) -> Path:
    p = Path(src).resolve()
    for root in BOT_FILE_ROOTS:
        try:
            p.relative_to(root.resolve())
            return p
        except ValueError:
            continue
    raise HTTPException(403, "file_path 不在允许的目录内")


# ---------------------------------------------------------------- 账号
@app.get("/api/me")
def me(request: Request):
    u = current_user(request)
    if not u:
        return JSONResponse({"ok": False}, status_code=401)
    return {"ok": True, "id": u["id"], "username": u["username"],
            "uid": u["uid"], "avatar": u["avatar"],
            "gender": u["gender"] or 0, "tags": u["tags"] or "",
            "perms": {"file": bool(u["perm_file"]), "video": bool(u["perm_video"]),
                      "view_video": bool(u["perm_vv"]),
                      "rate_dl": u["rate_dl"] or 0, "rate_ul": u["rate_ul"] or 0},
            "admin": bool(u["is_admin"])}


@app.post("/api/login")
def login(request: Request, response: Response, username: str = Form(...),
          password: str = Form(...)):
    guard(request)
    ip = client_ip(request)
    username = (username or "").strip()
    with db() as c:
        if login_blocked(c, ip, username):
            raise HTTPException(429, "尝试次数过多，10 分钟后再试")
        u = c.execute("SELECT * FROM users WHERE username=?",
                      (username,)).fetchone()
    if not u or u["disabled"]:
        log_login(ip, username, 0)
        raise HTTPException(400, "用户名或密码错误")
    if not bcrypt.checkpw(password.encode(), u["pw"].encode()):
        log_login(ip, username, 0)
        raise HTTPException(400, "用户名或密码错误")
    log_login(ip, username, 1)
    tok = secrets.token_urlsafe(32)
    exp = int(time.time()) + SESSION_DAYS * 86400
    with db() as c:
        c.execute("DELETE FROM sessions WHERE expires < ?", (int(time.time()),))
        c.execute("INSERT INTO sessions(token,user_id,expires) VALUES(?,?,?)",
                  (tok, u["id"], exp))
    response.set_cookie("sid", tok, max_age=SESSION_DAYS * 86400,
                        httponly=True, samesite="lax", secure=True)
    return {"ok": True}


@app.post("/api/register")
def register(request: Request, username: str = Form(...),
             password: str = Form(...), invite: str = Form(...)):
    guard(request)
    username = (username or "").strip()
    check_username(username)
    check_password(password)
    with db() as c:
        inv = c.execute("SELECT * FROM invites WHERE code=?",
                        (invite.strip(),)).fetchone()
        if not inv or inv["used_by"]:
            raise HTTPException(400, "邀请码无效或已使用")
        uid = next_uid()
        try:
            c.execute("INSERT INTO users(username,uid,pw,perm_video) "
                      "VALUES(?,?,?,1)",
                      (username, uid,
                       bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()))
        except sqlite3.IntegrityError:
            raise HTTPException(400, "用户名或 UID 已存在")
        row = c.execute("SELECT id FROM users WHERE username=?",
                        (username,)).fetchone()[0]
        c.execute("UPDATE invites SET used_by=? WHERE code=?", (row, invite))
    return {"ok": True, "uid": uid}


@app.post("/api/logout")
def logout(request: Request, response: Response):
    tok = request.cookies.get("sid")
    if tok:
        with db() as c:
            c.execute("DELETE FROM sessions WHERE token=?", (tok,))
    response.delete_cookie("sid")
    return {"ok": True}


# ---------------------------------------------------------------- 聊天
# ---------------------------------------------------------------- SSE 推送
_SSE_LOCK = threading.Lock()
_SSE_CLIENTS = {}          # Queue -> user_id


def sse_publish(room: str, payload: dict, kind: str = "message"):
    """把新消息推给所有在线端；队列满了就丢这一条（前端还有兜底轮询）。"""
    with _SSE_LOCK:
        clients = list(_SSE_CLIENTS.keys())
    for q in clients:
        try:
            q.put_nowait({"room": room, "kind": kind, "msg": payload})
        except Exception:
            pass


MSG_SELECT = """
    SELECT m.id, m.user_id, m.body, m.file_id, m.created_at, m.room, m.reply_to,
           u.username, u.uid, u.avatar,
           f.name AS file_name, f.size AS file_size,
           r.body AS reply_body, ru.username AS reply_user, r.user_id AS reply_uid,
           (SELECT group_concat(u2.username, ',') FROM mentions mn
              JOIN users u2 ON u2.id=mn.user_id WHERE mn.message_id=m.id) AS mention_names
    FROM messages m
    LEFT JOIN users u ON u.id=m.user_id
    LEFT JOIN files f ON f.id=m.file_id
    LEFT JOIN messages r ON r.id=m.reply_to
    LEFT JOIN users ru ON ru.id=r.user_id
"""


def _msg_dict(r):
    d = dict(r)
    names = d.pop("mention_names", "") or ""
    d["mentions"] = [x for x in names.split(",") if x]
    if d.get("reply_body") is not None:
        d["reply_body"] = (d["reply_body"] or "")[:120]
    return d


def _msg_row(c, mid: int):
    r = c.execute(MSG_SELECT + " WHERE m.id=?", (mid,)).fetchone()
    return _msg_dict(r) if r else {}


@app.get("/api/events")
def sse_events(request: Request):
    """text/event-stream 长连接：有新消息推一行，20 秒没动静发个心跳。"""
    u = need_user(request)

    def gen():
        q = queue.Queue(maxsize=200)
        with _SSE_LOCK:
            _SSE_CLIENTS[q] = u["id"]
        try:
            yield "retry: 3000\n\n"
            while True:
                try:
                    item = q.get(timeout=20)
                except queue.Empty:
                    yield ": ping %d\n\n" % int(time.time())
                    continue
                if not _can_see(u, item["room"]):
                    continue
                yield "event: %s\ndata: %s\n\n" % (
                    item.get("kind") or "message",
                    json.dumps(item, ensure_ascii=False))
        finally:
            with _SSE_LOCK:
                _SSE_CLIENTS.pop(q, None)

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                 "Connection": "keep-alive"})


@app.get("/api/rooms")
def rooms(request: Request):
    u = need_user(request)
    out = [{"id": "lobby", "name": ROOMS["lobby"], "kind": "room"}]
    if u["is_admin"]:
        out.append({"id": "xiaoluo", "name": ROOMS["xiaoluo"], "kind": "room"})
    me = u["id"]
    with db() as c:
        mids = c.execute("SELECT id, username, uid, avatar FROM users").fetchall()
        people = {r["id"]: dict(r) for r in mids}
        dm_rows = c.execute(
            "SELECT room, MAX(id) AS last_id FROM messages WHERE room LIKE 'dm:%' "
            "GROUP BY room ORDER BY last_id DESC").fetchall()
        for r in dm_rows:
            peer_id = dm_peer(r["room"], me)
            if not peer_id:
                continue
            p = people.get(peer_id) or {}
            key = "dm:" + str(me)
            last = c.execute(MSG_SELECT + " WHERE m.id=?", (r["last_id"],)).fetchone()
            unread = c.execute(
                "SELECT COUNT(*) FROM messages m WHERE m.room=? AND m.id>"
                "(SELECT COALESCE(MAX(last_id),0) FROM read_state WHERE user_id=? AND room=?) "
                "AND m.user_id<>?", (r["room"], me, r["room"], me)).fetchone()[0]
            out.append({
                "id": r["room"], "name": p.get("username") or "私信", "kind": "dm",
                "uid": p.get("uid") or "", "avatar": p.get("avatar") or "",
                "peer_id": peer_id, "unread": unread,
                "last": ((last["body"] or "")[:40] if last else ""),
            })
    return out


def _can_see(user: sqlite3.Row, room: str) -> bool:
    if room in ROOMS:
        return True if room != "xiaoluo" else bool(user["is_admin"])
    return dm_peer(room, user["id"]) is not None


@app.get("/api/messages")
def get_messages(request: Request, room: str = "lobby", since: int = 0):
    u = need_user(request)
    if not _can_see(u, room):
        raise HTTPException(403, "无权访问该频道")
    with db() as c:
        rows = c.execute(MSG_SELECT + " WHERE m.room=? AND m.id>? ORDER BY m.id ASC LIMIT 200",
                         (room, since)).fetchall()
    out = [_msg_dict(r) for r in rows]
    if out:
        with db() as c:
            c.execute("INSERT INTO read_state(user_id,room,last_id) VALUES(?,?,?) "
                      "ON CONFLICT(user_id,room) DO UPDATE SET "
                      "last_id=MAX(last_id, excluded.last_id)",
                      (u["id"], room, out[-1]["id"]))
    return out


@app.post("/api/messages")
def post_message(request: Request, room: str = Form("lobby"),
                 body: str = Form(""), file_id: int = Form(0),
                 reply_to: int = Form(0)):
    guard(request)
    u = need_user(request)
    if not _can_see(u, room):
        raise HTTPException(403, "无权访问该频道")
    body = (body or "").strip()
    if not body and not file_id:
        raise HTTPException(400, "空消息")
    if len(body) > 4000:
        raise HTTPException(400, "消息过长")
    with db() as c:
        if too_fast(c, "messages", u["id"], 60, 20):
            raise HTTPException(429, "发得太快了，一分钟最多 20 条")
    with db() as c:
        if file_id:
            f = c.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
            if not f:
                raise HTTPException(404, "文件不存在")
        if reply_to:
            pr = c.execute("SELECT id, room FROM messages WHERE id=?", (reply_to,)).fetchone()
            if not pr or pr["room"] != room:
                reply_to = 0
        c.execute("INSERT INTO messages(room,user_id,body,file_id,reply_to) VALUES(?,?,?,?,?)",
                  (room, u["id"], body, file_id or None, reply_to or None))
        mid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        for uid_ in _parse_mentions(c, body):
            c.execute("INSERT INTO mentions(message_id,user_id,room) VALUES(?,?,?)",
                      (mid, uid_, room))
        _enqueue_bot(c, room, mid, u["id"], body, reply_to or 0)
        payload = _msg_row(c, mid)
    sse_publish(room, payload)
    return {"ok": True, "id": mid, "msg": payload}


# ---------------------------------------------------------------- 社交
@app.get("/api/members")
def members(request: Request):
    u = need_user(request)
    with db() as c:
        rows = c.execute(
            "SELECT id,username,uid,avatar,is_admin FROM users "
            "WHERE disabled=0 AND id<>? ORDER BY is_admin DESC, uid", (u["id"],)).fetchall()
    return [dict(r) for r in rows]


@app.post("/api/dm/open")
def dm_open(request: Request, uid: str = Form(""), username: str = Form("")):
    guard(request)
    u = need_user(request)
    with db() as c:
        if uid:
            r = c.execute("SELECT * FROM users WHERE uid=? AND disabled=0", (uid,)).fetchone()
        else:
            r = c.execute("SELECT * FROM users WHERE username=? AND disabled=0", (username,)).fetchone()
        if not r:
            raise HTTPException(404, "用户不存在")
        if r["id"] == u["id"]:
            raise HTTPException(400, "不能和自己私信")
        room = dm_room(u["id"], r["id"])
        c.execute("INSERT OR IGNORE INTO read_state(user_id,room,last_id) VALUES(?,?,0)", (u["id"], room))
        c.execute("INSERT OR IGNORE INTO read_state(user_id,room,last_id) VALUES(?,?,0)", (r["id"], room))
    return {"room": room,
            "peer": {"id": r["id"], "username": r["username"],
                     "uid": r["uid"], "avatar": r["avatar"]}}


@app.post("/api/poke")
def poke(request: Request, room: str = Form("lobby"), uid: str = Form("")):
    guard(request)
    u = need_user(request)
    if not _can_see(u, room):
        raise HTTPException(403, "无权访问该频道")
    with db() as c:
        t = c.execute("SELECT * FROM users WHERE uid=? AND disabled=0", (uid,)).fetchone()
        if not t:
            raise HTTPException(404, "用户不存在")
        if t["id"] == u["id"]:
            raise HTTPException(400, "不能拍自己")
        c.execute("INSERT INTO pokes(room,from_id,to_id) VALUES(?,?,?)",
                  (room, u["id"], t["id"]))
        pid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        bu = _bot_uid(c)
        if bu and t["id"] == bu:
            c.execute("INSERT INTO bot_jobs(room,trigger_id,reason) VALUES(?,?,?)",
                      (room, 0, "poke"))
        payload = {"id": pid, "room": room, "from_id": u["id"], "to_id": t["id"],
                   "from_name": u["username"], "to_name": t["username"],
                   "from_uid": u["uid"], "to_uid": t["uid"]}
    sse_publish(room, payload, kind="poke")
    return {"ok": True, "poke": payload}


@app.get("/api/pokes")
def get_pokes(request: Request, since: int = 0):
    u = need_user(request)
    with db() as c:
        rows = c.execute(
            "SELECT p.id, p.room, p.from_id, p.to_id, p.created_at, "
            "a.username AS from_name, a.uid AS from_uid, "
            "b.username AS to_name, b.uid AS to_uid "
            "FROM pokes p JOIN users a ON a.id=p.from_id JOIN users b ON b.id=p.to_id "
            "WHERE p.id>? AND (p.to_id=? OR p.from_id=?) ORDER BY p.id LIMIT 50",
            (since, u["id"], u["id"])).fetchall()
    return [dict(r) for r in rows]


@app.post("/api/read")
def mark_read(request: Request, room: str = Form("lobby"), last_id: int = Form(0)):
    u = need_user(request)
    if not _can_see(u, room):
        raise HTTPException(403, "无权访问该频道")
    with db() as c:
        c.execute("INSERT INTO read_state(user_id,room,last_id) VALUES(?,?,?) "
                  "ON CONFLICT(user_id,room) DO UPDATE SET "
                  "last_id=MAX(last_id, excluded.last_id)", (u["id"], room, last_id))
    return {"ok": True}


# ---------------------------------------------------------------- 文件
@app.post("/api/upload")
async def upload(request: Request, file: UploadFile = File(...)):
    guard(request)
    u = need_user(request)
    _require(u, "perm_file")
    with db() as c:
        _used = c.execute("SELECT COALESCE(SUM(size),0) FROM files").fetchone()[0]
    if _used >= MAX_UPLOADS_TOTAL:
        raise HTTPException(413, "文件空间已满，请联系管理员清理")
    _ul = (u["rate_ul"] or 0) * 1024.0
    name = os.path.basename(file.filename or "file")
    name = name.replace("\x00", "")[:120] or "file"
    ext = os.path.splitext(name)[1][:16]
    if ext.lower() in BLOCK_EXTS:
        raise HTTPException(400, "不允许上传这类文件")
    stored = "%d_%s%s" % (int(time.time()), secrets.token_hex(6), ext)
    dest = UPLOADS / stored
    size = 0
    with open(dest, "wb") as f:
        while True:
            chunk = await file.read(1 << 20)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_UPLOAD:
                f.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(413, "文件超过 25MB")
            f.write(chunk)
            if _ul:
                time.sleep(len(chunk) / _ul)
    with db() as c:
        c.execute("INSERT INTO files(owner_id,name,path,size) VALUES(?,?,?,?)",
                  (u["id"], name, stored, size))
        fid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
    return {"ok": True, "id": fid, "name": name, "size": size}


@app.get("/api/files/{fid}")
def download(request: Request, fid: int):
    u = need_user(request)
    _require(u, "perm_file")
    with db() as c:
        f = c.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
    if not f:
        raise HTTPException(404, "文件不存在")
    if f["owner_id"] not in (0, u["id"]) and not u["is_admin"]:
        rooms = visible_rooms(u)
        with db() as c:
            shared = c.execute(
                "SELECT 1 FROM messages WHERE file_id=? AND room IN (%s) LIMIT 1"
                % ",".join("?" * len(rooms)), (fid, *rooms)).fetchone()
        if not shared:
            raise HTTPException(403, "无权下载该文件")
    p = UPLOADS / f["path"]
    if not p.exists():
        raise HTTPException(404, "文件已丢失")
    from urllib.parse import quote
    size = p.stat().st_size
    disp = "attachment; filename*=UTF-8''" + quote(f["name"])
    return StreamingResponse(_stream(p, 0, size, u["rate_dl"] or 0),
                             media_type="application/octet-stream",
                             headers={"Content-Disposition": disp,
                                      "Content-Length": str(size)})


@app.get("/api/files")
def recent_files(request: Request, limit: int = 20):
    u = need_user(request)
    rooms = visible_rooms(u)
    with db() as c:
        rows = c.execute(
            "SELECT f.id, f.name, f.size, f.created_at, u2.username "
            "FROM files f LEFT JOIN users u2 ON u2.id=f.owner_id "
            "WHERE f.owner_id IN (0, ?) OR EXISTS ("
            "  SELECT 1 FROM messages m WHERE m.file_id=f.id "
            "  AND m.room IN (%s)) "
            "ORDER BY f.id DESC LIMIT ?" % ",".join("?" * len(rooms)),
            (u["id"], *rooms, min(limit, 100))).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- 管理员
@app.get("/api/admin/users")
def admin_users(request: Request):
    need_admin(request)
    with db() as c:
        rows = c.execute("""
            SELECT id, username, uid, avatar, gender, tags, is_admin, disabled,
                   perm_file, perm_video, perm_vv, rate_dl, rate_ul,
                   created_at FROM users ORDER BY uid
        """).fetchall()
    return [dict(r) for r in rows]


@app.post("/api/admin/invite")
def admin_invite(request: Request):
    guard(request)
    u = need_admin(request)
    code = secrets.token_urlsafe(6).replace("-", "").replace("_", "")[:8]
    with db() as c:
        c.execute("INSERT INTO invites(code,created_by) VALUES(?,?)",
                  (code, u["id"]))
    return {"ok": True, "code": code}


@app.get("/api/admin/invites")
def admin_invites(request: Request):
    need_admin(request)
    with db() as c:
        rows = c.execute("""
            SELECT i.code, i.created_at, i.used_by, u.username AS used_name
            FROM invites i LEFT JOIN users u ON u.id=i.used_by
            ORDER BY i.created_at DESC LIMIT 30
        """).fetchall()
    return [dict(r) for r in rows]


@app.post("/api/admin/toggle")
def admin_toggle(request: Request, user_id: int = Form(...)):
    guard(request)
    u = need_admin(request)
    if user_id == u["id"]:
        raise HTTPException(400, "不能封禁自己")
    with db() as c:
        c.execute("UPDATE users SET disabled = 1-disabled WHERE id=?", (user_id,))
    return {"ok": True}


@app.post("/api/admin/perms")
def admin_perms(request: Request, user_id: int = Form(...),
                perm_file: int = Form(1), perm_video: int = Form(1),
                perm_vv: int = Form(1), rate_dl: int = Form(0),
                rate_ul: int = Form(0)):
    guard(request)
    me = need_admin(request)
    if user_id == me["id"]:
        raise HTTPException(400, "不能修改自己的权限")
    rate_dl = max(0, min(int(rate_dl), 102400))
    rate_ul = max(0, min(int(rate_ul), 102400))
    with db() as c:
        c.execute("UPDATE users SET perm_file=?, perm_video=?, perm_vv=?, "
                  "rate_dl=?, rate_ul=? WHERE id=?",
                  (1 if perm_file else 0, 1 if perm_video else 0,
                   1 if perm_vv else 0, rate_dl, rate_ul, user_id))
    return {"ok": True}


@app.post("/api/admin/purge_user")
def admin_purge_user(request: Request, user_id: int = Form(...)):
    guard(request)
    me = need_admin(request)
    if user_id == me["id"]:
        raise HTTPException(400, "不能清除自己")
    with db() as c:
        row = c.execute("SELECT id,uid FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            raise HTTPException(404, "用户不存在")
        base = "已注销用户" + str(row["uid"] or "")
        name = base
        i = 1
        while c.execute("SELECT 1 FROM users WHERE username=? AND id<>?",
                        (name, user_id)).fetchone():
            i += 1
            name = base + "_" + str(i)
        c.execute("UPDATE users SET username=?, disabled=1, is_admin=0, "
                  "avatar=NULL, tags='' WHERE id=?", (name, user_id))
        c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        c.execute("DELETE FROM invites WHERE used_by=?", (user_id,))
    return {"ok": True, "username": name, "kept_content": True}


@app.get("/api/admin/stats")
def admin_stats(request: Request):
    need_admin(request)
    with db() as c:
        users = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        msgs = c.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        files = c.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM files").fetchone()
        sess = c.execute("SELECT COUNT(*) FROM sessions WHERE expires>?",
                         (int(time.time()),)).fetchone()[0]
    return {"users": users, "messages": msgs, "files": files[0],
            "storage": files[1], "sessions": sess}


# ---------------------------------------------------------------- 个人资料
@app.get("/api/profile")
def get_profile(request: Request):
    u = need_user(request)
    return {"username": u["username"], "uid": u["uid"],
            "gender": u["gender"] or 0, "tags": u["tags"] or "",
            "avatar": u["avatar"], "admin": bool(u["is_admin"])}


@app.post("/api/profile")
def update_profile(request: Request, username: str = Form(""),
                   gender: int = Form(0), tags: str = Form("")):
    guard(request)
    u = need_user(request)
    name = (username or "").strip() or u["username"]
    if name != u["username"]:
        check_username(name)
        with db() as c:
            if c.execute("SELECT 1 FROM users WHERE username=? AND id<>?",
                         (name, u["id"])).fetchone():
                raise HTTPException(400, "这个昵称已经有人用了")
    if gender not in (0, 1, 2):
        gender = 0
    parts = [p.strip()[:8] for p in re.split(r"[,，]", tags or "") if p.strip()]
    parts = parts[:5]
    with db() as c:
        c.execute("UPDATE users SET username=?, gender=?, tags=? WHERE id=?",
                  (name, gender, ",".join(parts), u["id"]))
    return {"ok": True, "username": name, "gender": gender,
            "tags": ",".join(parts)}


@app.post("/api/avatar")
async def upload_avatar(request: Request, file: UploadFile = File(...)):
    guard(request)
    u = need_user(request)
    data = await file.read()
    if len(data) > 2 * 1024 * 1024:
        raise HTTPException(413, "头像不能超过 2MB")
    if data[:3] == b"\xff\xd8\xff":
        ext = "jpg"
    elif data[:8] == b"\x89PNG\r\n\x1a\n":
        ext = "png"
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        ext = "webp"
    else:
        raise HTTPException(400, "只支持 JPG / PNG / WebP")
    name = "%s_%d.%s" % (u["uid"], int(time.time()), ext)
    (AVATARS / name).write_bytes(data)
    with db() as c:
        old = c.execute("SELECT avatar FROM users WHERE id=?",
                        (u["id"],)).fetchone()[0]
        c.execute("UPDATE users SET avatar=? WHERE id=?", (name, u["id"]))
    if old:
        try:
            (AVATARS / old).unlink(missing_ok=True)
        except Exception:
            pass
    return {"ok": True, "avatar": name, "url": "/api/avatar/" + u["uid"]}


@app.get("/api/avatar/{uid}")
def get_avatar(request: Request, uid: str):
    need_user(request)
    with db() as c:
        row = c.execute("SELECT avatar FROM users WHERE uid=?", (uid,)).fetchone()
    if not row or not row["avatar"]:
        raise HTTPException(404, "无头像")
    p = AVATARS / row["avatar"]
    if not p.exists():
        raise HTTPException(404, "头像文件丢失")
    return FileResponse(p)


# ---------------------------------------------------------------- 视频
def _range_file(request: Request, path: Path, media: str, kbps: int = 0):
    """支持 HTTP Range，视频才能拖动进度条。"""
    size = path.stat().st_size
    rng = request.headers.get("range")
    if not rng:
        return FileResponse(path, media_type=media,
                            headers={"Accept-Ranges": "bytes"})
    m = re.match(r"bytes=(\d*)-(\d*)", rng)
    if not m:
        raise HTTPException(416, "bad range")
    start = int(m.group(1) or 0)
    end = int(m.group(2) or (size - 1))
    end = min(end, size - 1)
    if start > end:
        raise HTTPException(416, "bad range")
    length = end - start + 1

    def it():
        chunk = 64 * 1024
        delay = (chunk / (kbps * 1024.0)) if kbps else 0
        with open(path, "rb") as f:
            f.seek(start)
            left = length
            while left > 0:
                data = f.read(min(chunk, left))
                if not data:
                    break
                left -= len(data)
                yield data
                if delay:
                    time.sleep(delay)

    return StreamingResponse(
        it(), status_code=206, media_type=media,
        headers={"Content-Range": "bytes %d-%d/%d" % (start, end, size),
                 "Accept-Ranges": "bytes",
                 "Content-Length": str(length)})


@app.post("/api/video/upload")
async def upload_video(request: Request, title: str = Form(""),
                       category: str = Form("short"),
                       series: str = Form(""), episode: int = Form(1),
                       description: str = Form(""),
                       file: UploadFile = File(...)):
    if category not in CATS:
        category = "short"
    guard(request)
    u = need_user(request)
    _require(u, "perm_video")
    _ul = (u["rate_ul"] or 0) * 1024.0
    with db() as c:
        used = c.execute("SELECT COALESCE(SUM(size),0) FROM videos").fetchone()[0]
    if used >= MAX_VIDEO_TOTAL:
        raise HTTPException(413, "站点视频空间已满")

    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in VIDEO_EXTS:
        raise HTTPException(400, "只支持 mp4 / mov / m4v / webm / mkv")

    stored = "%d_%s%s" % (int(time.time()), secrets.token_hex(6), ext)
    dest = VIDEOS / stored
    size = 0
    with open(dest, "wb") as f:
        while True:
            chunk = await file.read(1 << 20)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_VIDEO:
                f.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(413, "单个视频不能超过 100MB")
            f.write(chunk)
            if _ul:
                time.sleep(len(chunk) / _ul)

    return _finalize_video(u, dest, stored, size, title, category, series,
                           episode, description)


def _finalize_video(u, dest, stored, size, title, category, series, episode, description):
    """落库 + 抽封面 + 读时长。整传和分片传共用。"""
    duration = None
    cover_name = stored.rsplit(".", 1)[0] + ".jpg"
    cover_path = COVERS / cover_name
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(dest)],
            capture_output=True, text=True, timeout=25)
        duration = float((r.stdout or "0").strip() or 0) or None
    except Exception:
        pass
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-ss", "0.5", "-i", str(dest), "-frames:v", "1",
             "-vf", "scale=360:-2", str(cover_path)],
            capture_output=True, timeout=60)
    except Exception:
        pass

    s_title = (series or "").strip()[:60]
    with db() as c:
        series_id = None
        if s_title:
            c.execute("INSERT OR IGNORE INTO series(title,category) VALUES(?,?)",
                      (s_title, category))
            row = c.execute("SELECT id FROM series WHERE title=? AND category=?",
                            (s_title, category)).fetchone()
            series_id = row["id"] if row else None
        c.execute("INSERT INTO videos(owner_id,title,path,cover,size,duration,"
                  "category,series,series_id,episode,description) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  (u["id"], (title or "").strip()[:60], stored,
                   cover_name if cover_path.exists() else None, size, duration,
                   category, s_title, series_id, max(1, int(episode)),
                   (description or "").strip()[:500]))
        vid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
    return {"ok": True, "id": vid, "size": size, "duration": duration}


UPLOAD_DIR = DATA / "tmp_uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_CHUNK = 4 << 20       # 4MB 一片
UPLOAD_TTL_HOURS = 6


@app.post("/api/upload/init")
def upload_init(request: Request, filename: str = Form(""), size: int = Form(0),
                chunks: int = Form(0), title: str = Form(""),
                category: str = Form("short"), series: str = Form(""),
                episode: int = Form(1), description: str = Form("")):
    guard(request)
    u = need_user(request)
    _require(u, "perm_video")
    if category not in CATS:
        category = "short"
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in VIDEO_EXTS:
        raise HTTPException(400, "只支持 mp4 / mov / m4v / webm / mkv")
    if not (0 < size <= MAX_VIDEO):
        raise HTTPException(413, "单个视频不能超过 100MB")
    if not (0 < chunks <= 2000):
        raise HTTPException(400, "分片数不对")
    with db() as c:
        used = c.execute("SELECT COALESCE(SUM(size),0) FROM videos").fetchone()[0]
        if used >= MAX_VIDEO_TOTAL:
            raise HTTPException(413, "站点视频空间已满")
        # 顺手清理过期会话
        for old in c.execute("SELECT uid FROM uploads WHERE created_at < "
                             "datetime('now','localtime',?)",
                             ("-%d hours" % UPLOAD_TTL_HOURS,)).fetchall():
            (UPLOAD_DIR / (old["uid"] + ".part")).unlink(missing_ok=True)
        c.execute("DELETE FROM uploads WHERE created_at < datetime('now','localtime',?)",
                  ("-%d hours" % UPLOAD_TTL_HOURS,))
        uid = secrets.token_hex(12)
        c.execute("INSERT INTO uploads(uid,owner_id,filename,size,chunks,meta) "
                  "VALUES(?,?,?,?,?,?)",
                  (uid, u["id"], os.path.basename(filename)[:120], size, chunks,
                   json.dumps({"title": title, "category": category,
                               "series": series, "episode": int(episode),
                               "description": description}, ensure_ascii=False)))
    return {"ok": True, "uid": uid, "chunk": UPLOAD_CHUNK}


@app.post("/api/upload/chunk")
async def upload_chunk(request: Request, uid: str = Form(...), index: int = Form(...),
                       file: UploadFile = File(...)):
    guard(request)
    u = need_user(request)
    with db() as c:
        row = c.execute("SELECT * FROM uploads WHERE uid=?", (uid,)).fetchone()
    if row is None or row["owner_id"] != u["id"]:
        raise HTTPException(404, "上传会话不存在")
    if not (0 <= index < row["chunks"]):
        raise HTTPException(400, "分片序号越界")
    data = await file.read(UPLOAD_CHUNK + 65536)
    if not data:
        raise HTTPException(400, "空分片")
    if len(data) > UPLOAD_CHUNK:
        raise HTTPException(413, "分片过大")
    part = UPLOAD_DIR / (uid + ".part")
    with open(part, "r+b" if part.exists() else "wb") as f:
        f.seek(index * UPLOAD_CHUNK)
        f.write(data)
    with db() as c:
        c.execute("UPDATE uploads SET received=MAX(received,?) WHERE uid=?",
                  (index + 1, uid))
    return {"ok": True, "index": index}


@app.post("/api/upload/finish")
def upload_finish(request: Request, uid: str = Form(...)):
    guard(request)
    u = need_user(request)
    with db() as c:
        row = c.execute("SELECT * FROM uploads WHERE uid=?", (uid,)).fetchone()
    if row is None or row["owner_id"] != u["id"]:
        raise HTTPException(404, "上传会话不存在")
    part = UPLOAD_DIR / (uid + ".part")
    if not part.exists() or part.stat().st_size < row["size"]:
        raise HTTPException(400, "还没传完")
    meta = json.loads(row["meta"] or "{}")
    ext = os.path.splitext(row["filename"])[1].lower()
    stored = "%d_%s%s" % (int(time.time()), secrets.token_hex(6), ext)
    dest = VIDEOS / stored
    size = part.stat().st_size
    os.replace(part, dest)
    with db() as c:
        c.execute("DELETE FROM uploads WHERE uid=?", (uid,))
    return _finalize_video(u, dest, stored, size, meta.get("title", ""),
                           meta.get("category", "short"), meta.get("series", ""),
                           meta.get("episode", 1), meta.get("description", ""))


@app.get("/api/upload/status/{uid}")
def upload_status(request: Request, uid: str):
    u = need_user(request)
    with db() as c:
        row = c.execute("SELECT * FROM uploads WHERE uid=?", (uid,)).fetchone()
    if row is None or row["owner_id"] != u["id"]:
        raise HTTPException(404, "上传会话不存在")
    part = UPLOAD_DIR / (uid + ".part")
    return {"ok": True, "received": row["received"], "chunks": row["chunks"],
            "size": row["size"],
            "have": part.stat().st_size if part.exists() else 0,
            "chunk": UPLOAD_CHUNK}


@app.get("/api/shelf")
def shelf(request: Request, cat: str = "tv"):
    u = need_user(request)
    _require(u, "perm_vv")
    with db() as c:
        rows = c.execute(
            "SELECT v.id, v.title, v.series, v.series_id, v.episode, v.duration, v.category, "
            "       (v.cover IS NOT NULL) AS has_cover, u.username "
            "FROM videos v LEFT JOIN users u ON u.id=v.owner_id "
            "WHERE v.hidden=0 AND v.category=? ORDER BY v.series DESC, v.episode, v.id",
            (cat,)).fetchall()
    groups = {}
    out = []
    for r in rows:
        key = ("s%d" % r["series_id"]) if r["series_id"] else ((r["series"] or "") or ("#%d" % r["id"]))
        g = groups.get(key)
        if g is None:
            g = dict(r)
            g["count"] = 1
            g["latest"] = r["id"]
            groups[key] = g
            out.append(g)
        else:
            g["count"] += 1
            if r["episode"] and g["episode"] and r["episode"] < g["episode"]:
                g["id"] = r["id"]
                g["episode"] = r["episode"]
    return out


@app.get("/api/video_info/{vid}")
def video_info(request: Request, vid: int):
    u = need_user(request)
    _require(u, "perm_vv")
    with db() as c:
        v = c.execute("SELECT * FROM videos WHERE id=? AND hidden=0", (vid,)).fetchone()
        if not v:
            raise HTTPException(404, "视频不存在")
        eps = []
        if v["series_id"]:
            eps = [dict(e) for e in c.execute(
                "SELECT id,title,episode,duration FROM videos WHERE hidden=0 AND series_id=? "
                "ORDER BY episode, id", (v["series_id"],)).fetchall()]
        elif v["series"]:
            eps = [dict(e) for e in c.execute(
                "SELECT id,title,episode,duration FROM videos WHERE hidden=0 AND series=? "
                "ORDER BY episode, id", (v["series"],)).fetchall()]
        p = c.execute("SELECT seconds FROM progress WHERE user_id=? AND video_id=?",
                      (u["id"], vid)).fetchone()
    return {"id": v["id"], "title": v["title"], "desc": v["description"] or "",
            "series": v["series"] or "", "episode": v["episode"] or 1,
            "duration": v["duration"], "category": v["category"],
            "progress": (p["seconds"] if p else 0), "episodes": eps}


@app.post("/api/progress")
def save_progress(request: Request, video_id: int = Form(...), seconds: float = Form(0)):
    guard(request)
    u = need_user(request)
    with db() as c:
        c.execute("INSERT INTO progress(user_id,video_id,seconds,updated_at) "
                  "VALUES(?,?,?,datetime('now','localtime')) "
                  "ON CONFLICT(user_id,video_id) DO UPDATE SET "
                  "seconds=excluded.seconds, updated_at=excluded.updated_at",
                  (u["id"], video_id, max(0.0, float(seconds))))
    return {"ok": True}

@app.get("/api/feed")
def feed(request: Request, limit: int = 20, before: int = 0, cat: str = ""):
    u = need_user(request)
    _require(u, "perm_vv")
    q = ("SELECT v.id, v.title, v.category, v.size, v.duration, v.created_at, "
         "       (v.cover IS NOT NULL) AS has_cover, "
         "       u.username, u.uid, u.avatar "
         "FROM videos v LEFT JOIN users u ON u.id=v.owner_id ")
    where = "WHERE v.hidden=0"
    args = []
    if cat in CATS:
        where += " AND v.category=?"
        args.append(cat)
    with db() as c:
        if before:
            rows = c.execute(q + where + " AND v.id<? ORDER BY v.id DESC LIMIT ?",
                             (*args, before, min(limit, 50))).fetchall()
        else:
            rows = c.execute(q + where + " ORDER BY v.id DESC LIMIT ?",
                             (*args, min(limit, 50))).fetchall()
    out = [dict(r) for r in rows]
    with db() as c:
        for r in out:
            r.update(_vcounts(c, r["id"], u["id"]))
    return out


@app.get("/api/video/{vid}")
def get_video(request: Request, vid: int):
    u = need_user(request)
    _require(u, "perm_vv")
    with db() as c:
        row = c.execute("SELECT path FROM videos WHERE id=?", (vid,)).fetchone()
    if not row:
        raise HTTPException(404, "视频不存在")
    p = VIDEOS / row["path"]
    if not p.exists():
        raise HTTPException(404, "视频文件丢失")
    return _range_file(request, p, "video/mp4", u["rate_dl"] or 0)


@app.get("/api/cover/{vid}")
def get_cover(request: Request, vid: int):
    u = need_user(request)
    _require(u, "perm_vv")
    with db() as c:
        row = c.execute("SELECT cover FROM videos WHERE id=?", (vid,)).fetchone()
    if not row or not row["cover"]:
        raise HTTPException(404, "无封面")
    p = COVERS / row["cover"]
    if not p.exists():
        raise HTTPException(404, "封面丢失")
    return FileResponse(p, media_type="image/jpeg")


def _vcounts(c, vid, uid):
    return {
        "like_count": c.execute("SELECT COUNT(*) FROM likes WHERE video_id=?", (vid,)).fetchone()[0],
        "fav_count": c.execute("SELECT COUNT(*) FROM favorites WHERE video_id=?", (vid,)).fetchone()[0],
        "comment_count": c.execute("SELECT COUNT(*) FROM comments WHERE video_id=?", (vid,)).fetchone()[0],
        "shares": c.execute("SELECT COALESCE(shares,0) FROM videos WHERE id=?", (vid,)).fetchone()[0],
        "liked": bool(c.execute("SELECT 1 FROM likes WHERE video_id=? AND user_id=?",
                                (vid, uid)).fetchone()),
        "favorited": bool(c.execute("SELECT 1 FROM favorites WHERE video_id=? AND user_id=?",
                                    (vid, uid)).fetchone()),
    }


@app.post("/api/video/{vid}/like")
def like_video(request: Request, vid: int):
    guard(request)
    u = need_user(request)
    with db() as c:
        if c.execute("SELECT 1 FROM videos WHERE id=?", (vid,)).fetchone() is None:
            raise HTTPException(404, "视频不存在")
        if c.execute("SELECT 1 FROM likes WHERE video_id=? AND user_id=?",
                     (vid, u["id"])).fetchone():
            c.execute("DELETE FROM likes WHERE video_id=? AND user_id=?", (vid, u["id"]))
        else:
            c.execute("INSERT INTO likes(video_id,user_id) VALUES(?,?)", (vid, u["id"]))
        return _vcounts(c, vid, u["id"])


@app.post("/api/video/{vid}/favorite")
def fav_video(request: Request, vid: int):
    guard(request)
    u = need_user(request)
    with db() as c:
        if c.execute("SELECT 1 FROM videos WHERE id=?", (vid,)).fetchone() is None:
            raise HTTPException(404, "视频不存在")
        if c.execute("SELECT 1 FROM favorites WHERE video_id=? AND user_id=?",
                     (vid, u["id"])).fetchone():
            c.execute("DELETE FROM favorites WHERE video_id=? AND user_id=?", (vid, u["id"]))
        else:
            c.execute("INSERT INTO favorites(video_id,user_id) VALUES(?,?)", (vid, u["id"]))
        return _vcounts(c, vid, u["id"])


@app.post("/api/video/{vid}/share")
def share_video(request: Request, vid: int):
    guard(request)
    u = need_user(request)
    with db() as c:
        if c.execute("SELECT 1 FROM videos WHERE id=? AND hidden=0", (vid,)).fetchone() is None:
            raise HTTPException(404, "视频不存在")
        c.execute("UPDATE videos SET shares=COALESCE(shares,0)+1 WHERE id=?", (vid,))
        token = secrets.token_urlsafe(12)
        c.execute("INSERT INTO share_tokens(token,video_id,owner_id,expires_at) "
                  "VALUES(?,?,?,datetime('now','localtime','+7 days'))",
                  (token, vid, u["id"]))
        out = _vcounts(c, vid, u["id"])
    base = str(request.base_url).rstrip("/")
    out["token"] = token
    out["url"] = base + "/s/" + token
    out["expires"] = "7 天，打开一次即失效"
    return out


@app.get("/s/{token}", response_class=HTMLResponse)
def share_page(request: Request, token: str):
    with db() as c:
        row = c.execute("SELECT * FROM share_tokens WHERE token=?", (token,)).fetchone()
        if row is None:
            raise HTTPException(404, "链接不存在")
        if c.execute("SELECT 1 FROM share_tokens WHERE token=? AND expires_at > "
                     "datetime('now','localtime')", (token,)).fetchone() is None:
            return HTMLResponse(_share_msg("链接已过期", "这个分享链接的有效期是 7 天。"), 410)
        if row["uses"] >= 1:
            return HTMLResponse(_share_msg("链接已被打开过",
                                           "一次性分享链接，第一次打开后就作废了。"), 410)
        v = c.execute("SELECT title,description,duration,category FROM videos "
                      "WHERE id=? AND hidden=0", (row["video_id"],)).fetchone()
        c.execute("UPDATE share_tokens SET uses=uses+1 WHERE token=?", (token,))
    if v is None:
        raise HTTPException(404, "视频不存在")
    title = v["title"] or "分享的视频"
    desc = v["description"] or ""
    dur = int(v["duration"] or 0)
    return HTMLResponse(_share_html(token, title, desc, dur))


def _share_msg(title, body):
    return ("<!doctype html><meta charset=utf-8><title>%s</title>"
            "<style>body{font:16px/1.6 -apple-system,'PingFang SC',sans-serif;"
            "display:flex;align-items:center;justify-content:center;height:100vh;margin:0;"
            "background:#f5f5f7;color:#1d1d1f}div{text-align:center}p{color:#86868b}</style>"
            "<div><h2>%s</h2><p>%s</p></div>") % (title, title, body)


def _share_html(token, title, desc, dur):
    import html as _h
    t, d = _h.escape(title), _h.escape(desc)
    m = "%d:%02d" % (dur // 60, dur % 60)
    return """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>%s · 小洛站</title>
<style>
:root{color-scheme:light}
body{margin:0;font:16px/1.6 -apple-system,'PingFang SC','Helvetica Neue',sans-serif;
 background:linear-gradient(160deg,#eef3ff,#f7f0ff 45%%,#eaf6ff);color:#1d1d1f;min-height:100vh}
.wrap{max-width:820px;margin:0 auto;padding:20px}
video{width:100%%;border-radius:18px;background:#000;box-shadow:0 18px 48px rgba(20,30,60,.18)}
h1{font-size:21px;margin:18px 0 6px;letter-spacing:-.01em}
.meta{color:#86868b;font-size:13px;margin-bottom:14px}
.desc{color:#3a3a3c;white-space:pre-wrap;margin-bottom:26px}
.badge{display:inline-block;padding:3px 10px;border-radius:999px;background:rgba(0,122,255,.1);
 color:#007aff;font-size:12px;margin-right:8px}
.foot{color:#a1a1a6;font-size:12px;text-align:center;padding:20px 0 40px}
</style>
<div class="wrap">
  <video controls playsinline preload="metadata" poster="/api/s/%s/cover" src="/api/s/%s/video"></video>
  <h1>%s</h1>
  <div class="meta"><span class="badge">一次性链接</span>时长 %s · 小洛站</div>
  <div class="desc">%s</div>
  <div class="foot">该链接只能打开一次，7 天后自动失效</div>
</div></html>""" % (t, token, token, t, m, d)


def _share_token_ok(c, token):
    return c.execute("SELECT 1 FROM share_tokens WHERE token=? AND uses>=1 AND "
                     "expires_at > datetime('now','localtime')", (token,)).fetchone()


@app.get("/api/s/{token}/video")
def share_video_stream(request: Request, token: str):
    with db() as c:
        if _share_token_ok(c, token) is None:
            raise HTTPException(403, "链接无效")
        row = c.execute("SELECT v.path FROM share_tokens t JOIN videos v ON v.id=t.video_id "
                        "WHERE t.token=?", (token,)).fetchone()
    if not row:
        raise HTTPException(404, "视频不存在")
    p = VIDEOS / row["path"]
    if not p.exists():
        raise HTTPException(404, "视频文件丢失")
    return _range_file(request, p, "video/mp4")


@app.get("/api/s/{token}/cover")
def share_video_cover(request: Request, token: str):
    with db() as c:
        if _share_token_ok(c, token) is None:
            raise HTTPException(403, "链接无效")
        row = c.execute("SELECT v.cover FROM share_tokens t JOIN videos v ON v.id=t.video_id "
                        "WHERE t.token=?", (token,)).fetchone()
    if not row or not row["cover"]:
        raise HTTPException(404, "无封面")
    p = COVERS / row["cover"]
    if not p.exists():
        raise HTTPException(404, "封面丢失")
    return FileResponse(p, media_type="image/jpeg")


@app.get("/api/video/{vid}/comments")
def list_comments(request: Request, vid: int):
    need_user(request)
    with db() as c:
        rows = c.execute(
            "SELECT c.id, c.body, c.created_at, u.username, u.uid, u.avatar "
            "FROM comments c LEFT JOIN users u ON u.id=c.user_id "
            "WHERE c.video_id=? ORDER BY c.id DESC LIMIT 200", (vid,)).fetchall()
    return [dict(r) for r in rows]


@app.post("/api/video/{vid}/comments")
def add_comment(request: Request, vid: int, body: str = Form(...)):
    guard(request)
    u = need_user(request)
    body = (body or "").strip()
    if not body:
        raise HTTPException(400, "评论不能为空")
    if len(body) > 300:
        raise HTTPException(400, "评论最多 300 字")
    with db() as c:
        if too_fast(c, "comments", u["id"], 60, 10):
            raise HTTPException(429, "评论太快了，一分钟最多 10 条")
    with db() as c:
        if c.execute("SELECT 1 FROM videos WHERE id=?", (vid,)).fetchone() is None:
            raise HTTPException(404, "视频不存在")
        c.execute("INSERT INTO comments(video_id,user_id,body) VALUES(?,?,?)",
                  (vid, u["id"], body))
        return _vcounts(c, vid, u["id"])

@app.delete("/api/video/{vid}")
def del_video(request: Request, vid: int, purge: int = 0):
    guard(request)
    u = need_user(request)
    with db() as c:
        row = c.execute("SELECT * FROM videos WHERE id=?", (vid,)).fetchone()
    if not row:
        raise HTTPException(404, "视频不存在")
    if row["owner_id"] != u["id"] and not u["is_admin"]:
        raise HTTPException(403, "只能删自己的视频")
    if not purge:
        # 默认只下架：评论、点赞、收藏、文件全部保留
        with db() as c:
            c.execute("UPDATE videos SET hidden=1 WHERE id=?", (vid,))
        return {"ok": True, "hidden": True}
    if not u["is_admin"]:
        raise HTTPException(403, "彻底删除仅限管理员")
    try:
        (VIDEOS / row["path"]).unlink(missing_ok=True)
    except Exception:
        pass
    if row["cover"]:
        try:
            (COVERS / row["cover"]).unlink(missing_ok=True)
        except Exception:
            pass
    with db() as c:
        for t in ("comments", "likes", "favorites"):
            c.execute("DELETE FROM " + t + " WHERE video_id=?", (vid,))
        c.execute("DELETE FROM videos WHERE id=?", (vid,))
    return {"ok": True, "purged": True}


# ---------------------------------------------------------------- 小洛接口
@app.post("/api/bot/send")
async def bot_send(request: Request, x_bot_token: str = Header("")):
    if x_bot_token != bot_token():
        raise HTTPException(403, "bad token")
    data = await request.json()
    room = data.get("room", "xiaoluo")
    text = (data.get("text") or "").strip()
    src = data.get("file_path")
    fid = None

    if src:
        p = safe_bot_path(src)
        if not p.is_file():
            raise HTTPException(400, "file_path 不存在")
        size = p.stat().st_size
        if size > MAX_UPLOAD:
            raise HTTPException(413, "文件超过 25MB")
        stored = "%d_%s%s" % (int(time.time()), secrets.token_hex(6), p.suffix[:16])
        (UPLOADS / stored).write_bytes(p.read_bytes())
        with db() as c:
            c.execute("INSERT INTO files(owner_id,name,path,size) VALUES(0,?,?,?)",
                      (p.name, stored, size))
            fid = c.execute("SELECT last_insert_rowid()").fetchone()[0]

    if not text and not fid:
        raise HTTPException(400, "空消息")
    with db() as c:
        c.execute("INSERT INTO messages(room,user_id,body,file_id) VALUES(?,0,?,?)",
                  (room, text, fid))
        mid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        payload = _msg_row(c, mid)
    sse_publish(room, payload)
    return {"ok": True, "id": mid, "file_id": fid}


# ---------------------------------------------------------------- 密码修改
@app.post("/api/password")
def change_password(request: Request, old: str = Form(...), new: str = Form(...)):
    guard(request)
    u = need_user(request)
    if not bcrypt.checkpw(old.encode(), u["pw"].encode()):
        raise HTTPException(400, "原密码错误")
    check_password(new)
    with db() as c:
        c.execute("UPDATE users SET pw=? WHERE id=?",
                  (bcrypt.hashpw(new.encode(), bcrypt.gensalt()).decode(), u["id"]))
    return {"ok": True}


# ---------------------------------------------------------------- 全局搜索
# 思路来自 build-your-own-x 的 Search Engine 分类：倒排索引 + 权重，
# 这里直接用 SQLite FTS5 承载（trigram 分词器对中文友好）。
# 少于 3 个字时 trigram 无法命中，自动退回 LIKE。
SEARCH_TABLES = [
    ("msg_fts", "messages", "body"),
    ("vid_fts", "videos", "title, description, series"),
    ("cmt_fts", "comments", "body"),
]
_triggers = []


def init_search():
    with db() as c:
        for name, table, cols in SEARCH_TABLES:
            created = False
            for tok in ("trigram", "unicode61"):
                try:
                    c.execute(
                        "CREATE VIRTUAL TABLE IF NOT EXISTS %s USING fts5(%s, content='%s', content_rowid='id', tokenize='%s')"
                        % (name, cols, table, tok)
                    )
                    created = True
                    break
                except Exception:
                    continue
            if not created:
                continue
            col_list = [x.strip() for x in cols.split(",")]
            col_sql = ", ".join(col_list)
            new_vals = ", ".join("new." + x for x in col_list)
            old_vals = ", ".join("old." + x for x in col_list)
            # 外部内容表的标准触发器写法：
            #   删除/更新必须先往索引里写一条 ('delete', old.id, old列值)，
            #   再插入新行。否则 FTS 记不住被删的原文，会留下幽灵条目。
            c.execute("DROP TRIGGER IF EXISTS %s_ai" % name)
            c.execute("DROP TRIGGER IF EXISTS %s_ad" % name)
            c.execute("DROP TRIGGER IF EXISTS %s_au" % name)
            c.execute(
                "CREATE TRIGGER %s_ai AFTER INSERT ON %s BEGIN "
                "INSERT INTO %s(rowid, %s) VALUES (new.id, %s); END"
                % (name, table, name, col_sql, new_vals)
            )
            c.execute(
                "CREATE TRIGGER %s_ad AFTER DELETE ON %s BEGIN "
                "INSERT INTO %s(%s, rowid, %s) VALUES ('delete', old.id, %s); END"
                % (name, table, name, name, col_sql, old_vals)
            )
            c.execute(
                "CREATE TRIGGER %s_au AFTER UPDATE ON %s BEGIN "
                "INSERT INTO %s(%s, rowid, %s) VALUES ('delete', old.id, %s); "
                "INSERT INTO %s(rowid, %s) VALUES (new.id, %s); END"
                % (name, table, name, name, col_sql, old_vals, name, col_sql, new_vals)
            )
            try:
                c.execute("INSERT INTO %s(%s) VALUES('rebuild')" % (name, name))
            except Exception:
                pass


def _like(q):
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


# ---------------------------------------------------------------- 全局搜索
# 思路来自 build-your-own-x 的 Search Engine 分类：
# ① 倒排索引（SQLite FTS5）② 字段权重（标题 > 剧名 > 简介 > 评论）
# ③ 查询扩展（同义词）④ 命中类型加权。
SYNONYMS = {
    "视频": ["短片", "影片", "片子", "录像"],
    "电影": ["影片", "片子"],
    "歌": ["音乐", "歌曲"],
    "图片": ["照片", "相片"],
    "好看": ["漂亮"],
    "帅": ["帅的", "帅帅"],
}
KIND_BASE = {"video": 100, "msg": 55, "comment": 25}
SYNONYM_PENALTY = 0.6


def _term_rows(c, term):
    """返回该词在 消息/视频/评论 三处的原始命中。"""
    rows = {"msg": [], "video": [], "comment": []}
    if len(term) >= 3:
        match = '"' + term.replace('"', '""') + '"'
        try:
            rows["msg"] = c.execute(
                "SELECT m.id, m.room, m.body, m.created_at, u.username, u.uid "
                "FROM msg_fts f JOIN messages m ON m.id=f.rowid "
                "LEFT JOIN users u ON u.id=m.user_id "
                "WHERE msg_fts MATCH ? ORDER BY m.id DESC LIMIT 120", (match,)).fetchall()
        except Exception:
            pass
        try:
            rows["video"] = c.execute(
                "SELECT v.id, v.title, v.description, v.series, v.episode, v.category, "
                "v.duration, u.username FROM vid_fts f JOIN videos v ON v.id=f.rowid "
                "LEFT JOIN users u ON u.id=v.owner_id "
                "WHERE vid_fts MATCH ? AND v.hidden=0 ORDER BY v.id DESC LIMIT 60",
                (match,)).fetchall()
        except Exception:
            pass
        try:
            rows["comment"] = c.execute(
                "SELECT cm.id, cm.body, cm.created_at, cm.video_id, v.title, u.username "
                "FROM cmt_fts f JOIN comments cm ON cm.id=f.rowid "
                "JOIN videos v ON v.id=cm.video_id LEFT JOIN users u ON u.id=cm.user_id "
                "WHERE cmt_fts MATCH ? ORDER BY cm.id DESC LIMIT 60", (match,)).fetchall()
        except Exception:
            pass
    else:
        like = "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        rows["msg"] = c.execute(
            "SELECT m.id, m.room, m.body, m.created_at, u.username, u.uid "
            "FROM messages m LEFT JOIN users u ON u.id=m.user_id "
            "WHERE m.body LIKE ? ESCAPE '\\' ORDER BY m.id DESC LIMIT 120",
            (like,)).fetchall()
        rows["video"] = c.execute(
            "SELECT v.id, v.title, v.description, v.series, v.episode, v.category, "
            "v.duration, u.username FROM videos v LEFT JOIN users u ON u.id=v.owner_id "
            "WHERE v.hidden=0 AND (v.title LIKE ? ESCAPE '\\' OR v.description LIKE ? ESCAPE '\\' "
            "OR v.series LIKE ? ESCAPE '\\') ORDER BY v.id DESC LIMIT 60",
            (like, like, like)).fetchall()
        rows["comment"] = c.execute(
            "SELECT cm.id, cm.body, cm.created_at, cm.video_id, v.title, u.username "
            "FROM comments cm JOIN videos v ON v.id=cm.video_id "
            "LEFT JOIN users u ON u.id=cm.user_id WHERE cm.body LIKE ? ESCAPE '\\' "
            "ORDER BY cm.id DESC LIMIT 60", (like,)).fetchall()
    return rows


@app.get("/api/search")
def api_search(request: Request, q: str = "", limit: int = 30):
    u = need_user(request)
    q = (q or "").strip()[:50]
    if not q:
        return {"q": "", "count": 0, "results": []}
    limit = max(1, min(limit, 100))

    terms = [(q, 1.0)]
    for w in SYNONYMS.get(q, []):
        if w and w != q:
            terms.append((w, SYNONYM_PENALTY))

    seen = {}
    with db() as c:
        for term, factor in terms:
            rows = _term_rows(c, term)
            for r in rows["msg"]:
                if not _can_see(u, r["room"]):
                    continue
                key = ("msg", r["id"])
                if key in seen:
                    continue
                seen[key] = {
                    "type": "msg", "id": r["id"], "room": r["room"],
                    "title": r["username"] or "?", "who": r["username"] or "?",
                    "text": (r["body"] or "")[:160],
                    "at": r["created_at"],
                    "score": KIND_BASE["msg"] * factor,
                }
            for r in rows["video"]:
                if not (_can_see(u, "xiaoluo") or u["perm_vv"] == 1):
                    continue
                key = ("video", r["id"])
                if key in seen:
                    continue
                title, series, desc = r["title"] or "", r["series"] or "", r["description"] or ""
                if term in title:
                    pos = KIND_BASE["video"]
                elif series and term in series:
                    pos = KIND_BASE["video"] * 0.85
                else:
                    pos = KIND_BASE["video"] * 0.45
                seen[key] = {
                    "type": "video", "id": r["id"], "title": title or "无标题",
                    "series": series, "episode": r["episode"] or 1,
                    "category": r["category"] or "short", "who": r["username"] or "?",
                    "text": desc[:160], "at": "",
                    "score": pos * factor,
                }
            for r in rows["comment"]:
                key = ("comment", r["id"])
                if key in seen:
                    continue
                seen[key] = {
                    "type": "comment", "id": r["id"], "vid": r["video_id"],
                    "title": r["title"] or "无标题", "who": r["username"] or "?",
                    "text": (r["body"] or "")[:160], "at": r["created_at"],
                    "score": KIND_BASE["comment"] * factor,
                }
        try:
            c.execute("INSERT INTO search_log(user_id,q,hits) VALUES(?,?,?)",
                      (u["id"], q, len(seen)))
        except Exception:
            pass

    out = sorted(seen.values(), key=lambda x: (-x["score"], x["type"], -x["id"]))
    out = out[:limit]
    for x in out:
        x.pop("score", None)
    return {"q": q, "count": len(out), "expanded": [w for w, _ in terms], "results": out}


# ---------------- 片库（影视聚合）：适配层 + mock ----------------
# 接真机时 export MEDIA_API_BASE=https://xxx 即可，其余代码不动。
MEDIA_API_BASE = os.environ.get("MEDIA_API_BASE", "").rstrip("/")
MEDIA_TIMEOUT = float(os.environ.get("MEDIA_TIMEOUT", "8"))

_MEDIA_CATS = [("movie", "电影"), ("tv", "电视剧"), ("anime", "动漫"),
               ("variety", "综艺"), ("short", "短剧"), ("doc", "纪录片")]


def _mk(mid, cat, title, year, tag, eps, desc, rating):
    return {"id": mid, "cat": cat, "title": title, "year": year, "tag": tag,
            "episodes": eps, "desc": desc, "rating": rating,
            "poster": "", "source": mid.split(":")[0]}


# mock 片库：等影音库接上以后，这里整段会被 adapter 的远程结果替换
_MEDIA_MOCK = [
    _mk("mock:1", "movie", "沙丘 2", 2024, "HD", 1, "保罗·厄崔迪与弗雷曼人联手，向阴谋家复仇。", 8.2),
    _mk("mock:2", "movie", "奥本海默", 2023, "HD", 1, "原子弹之父的传记，诺兰用三小时的两条时间线拍了出来。", 8.8),
    _mk("mock:3", "movie", "流浪地球 3", 2026, "预告", 1, "太阳危机倒计时，人类再次选择带着地球流浪。", 0),
    _mk("mock:4", "movie", "疾速追杀 4", 2023, "HD", 1, "约翰·威克一路杀到巴黎，为了一个能拿回自由的决斗。", 7.8),
    _mk("mock:5", "tv", "繁花", 2023, "全 30 集", 30, "九十年代上海滩，阿宝在股票和外贸里起落。", 8.4),
    _mk("mock:6", "tv", "漫长的季节", 2023, "全 12 集", 12, "一桩悬了二十年的案子，三个老头用东北的秋天来讲。", 9.4),
    _mk("mock:7", "tv", "三体", 2023, "全 30 集", 30, "物理学不存在了，人类第一次知道黑暗森林。", 8.7),
    _mk("mock:8", "tv", "庆余年 第二季", 2024, "更新至 24 集", 36, "范闲假死回京，朝堂与北齐的棋越下越大。", 8.0),
    _mk("mock:9", "anime", "葬送的芙莉莲", 2023, "全 28 集", 28, "千年精灵在勇者死后，重新走了一遍当年的路。", 9.3),
    _mk("mock:10", "anime", "中国奇谭", 2023, "全 8 集", 8, "八个独立短片，把志怪和市井揉在一起。", 8.6),
    _mk("mock:11", "anime", "蓝色巨星", 2023, "HD", 1, "三个少年用萨克斯把东京的夜空吹开。", 8.9),
    _mk("mock:12", "anime", "赛博朋克：边缘行者", 2022, "全 10 集", 10, "夜之城的少年装上一身义体，代价是活不过二十五。", 9.2),
    _mk("mock:13", "variety", "圆桌派 第七季", 2024, "更新至 12 期", 24, "一桌人，一壶茶，聊些不太着急的事。", 9.0),
    _mk("mock:14", "variety", "一年一度喜剧大赛", 2024, "全 12 期", 12, "小体量喜剧的擂台，笑点密集到缺氧。", 8.5),
    _mk("mock:15", "variety", "歌手 2026", 2026, "更新至 5 期", 12, "直播不修音，谁的嗓子在裸奔。", 7.2),
    _mk("mock:16", "short", "开端", 2022, "全 15 集", 15, "公交车爆炸前一分钟，她第十三次醒来。", 7.9),
    _mk("mock:17", "short", "夜宵摊的老板娘", 2026, "更新至 20 集", 40, "凌晨两点的城市，一碗面能接住多少故事。", 0),
    _mk("mock:18", "doc", "蓝色星球 第三季", 2026, "更新至 06 集", 8, "BBC 把镜头再往深海里推了两千米。", 9.6),
    _mk("mock:19", "doc", "河西走廊", 2015, "全 10 集", 10, "一条走廊，把中原和西域缝了两千年。", 9.7),
    _mk("mock:20", "doc", "地球脉动 第三季", 2023, "全 8 集", 8, "从海岸到极地，镜头比我们更能吃苦。", 9.5),
]

_CAT_NAME = dict(_MEDIA_CATS)


MEDIA_KIND = {"movie": "movie", "tv": "series", "anime": "anime",
              "variety": "variety", "short": "short_drama", "doc": "doc"}

_MEDIA_CACHE = {}


def _media_api(path, timeout=12):
    """请求影音库（本机反代）。30 秒内存缓存，避免一刷新就打一堆请求。"""
    now = time.time()
    hit = _MEDIA_CACHE.get(path)
    if hit and now - hit[0] < 30:
        return hit[1]
    req = urllib.request.Request(MEDIA_API_BASE.rstrip("/") + path,
                                 headers={"User-Agent": "xiaoluo-web/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8"))
    _MEDIA_CACHE[path] = (now, data)
    if len(_MEDIA_CACHE) > 200:
        _MEDIA_CACHE.clear()
    return data


def _media_map(it, cat):
    pic = it.get("pic") or ""
    return {
        "id": it.get("key") or "",
        "cat": cat,
        "title": it.get("title") or "未命名",
        "year": it.get("year") or "",
        "tag": it.get("remarks") or "",
        "rating": float(it.get("score") or 0) or 0,
        "desc": it.get("intro") or "",
        "poster": ("/api/media/img?u=" + urllib.parse.quote(pic, safe="")) if pic else "",
        "posterRaw": pic,
        "source": it.get("sourceName") or it.get("sourceId") or "",
        "episodes": 0,
    }


def _media_all():
    if not MEDIA_API_BASE:
        return _MEDIA_MOCK
    out, lock = [], threading.Lock()

    def pull(cat):
        kind = MEDIA_KIND.get(cat)
        if not kind:
            return
        try:
            d = _media_api("/v1/browse/catalog?kind=%s&page=1" % kind, timeout=15)
        except Exception:
            return
        rows = [_media_map(it, cat) for it in (d.get("items") or [])]
        with lock:
            out.extend(rows)

    ths = [threading.Thread(target=pull, args=(c,)) for c in MEDIA_KIND]
    for t in ths:
        t.start()
    for t in ths:
        t.join(timeout=20)
    return out or _MEDIA_MOCK


def _dedupe_items(items):
    seen, out = set(), []
    for it in items:
        key = ((it.get("title") or "").strip().replace(" ", ""), str(it.get("year") or ""))
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out


def media_page(cat="", q="", page=1, size=24):
    items = list(_media_all())
    if q:
        items = [i for i in items
                 if q in i["title"] or q in (i.get("desc") or "")]
    elif cat:
        items = [i for i in items if i["cat"] == cat]
    items.sort(key=lambda i: (i.get("rating") or 0), reverse=True)
    items = _dedupe_items(items)
    total = len(items)
    start = max(0, (page - 1) * size)
    out = []
    for it in items[start:start + size]:
        out.append(dict(it, cat_name=_CAT_NAME.get(it["cat"], "其他")))
    return out, total


def media_get(mid):
    if MEDIA_API_BASE:
        try:
            d = _media_api("/v1/catalog/" + urllib.parse.quote(mid, safe=""), timeout=15)
        except Exception:
            d = None
        if d and d.get("item"):
            it = dict(d["item"])
            cat = next((c for c, k in MEDIA_KIND.items()
                        if k == (it.get("kind") or "")), "movie")
            out = _media_map(it, cat)
            out["desc"] = d.get("intro") or ""
            lines = []
            for i, ln in enumerate(d.get("lines") or []):
                lines.append({
                    "index": i,
                    "name": ln.get("sourceName") or ln.get("from") or ("线路 %d" % (i + 1)),
                    "from": ln.get("from") or "",
                    "episodes": ln.get("episodes") or [],
                })
            out["lines"] = lines
            if lines:
                out["episodes"] = len(lines[0]["episodes"]) or 1
            return out
    return next((i for i in _media_all() if i["id"] == mid), None)


@app.get("/api/media/play/{mid:path}")
def media_play(request: Request, mid: str, line: int = 0, ep: int = 0):
    need_user(request)
    if not MEDIA_API_BASE:
        raise HTTPException(501, "影音库还没接上")
    try:
        d = _media_api("/v1/playback/%s?line=%d&ep=%d" %
                       (urllib.parse.quote(mid, safe=":%"), line, ep), timeout=25)
    except Exception as e:
        raise HTTPException(502, "影音库解析失败：%s" % e)
    if not d.get("proxy"):
        raise HTTPException(502, "影音库没给播放地址")
    proxied = (d.get("proxy") or "").replace("/api/hls?", "/api/media/hls?")
    direct = d.get("raw") or ""
    if direct and not direct.lower().split("?")[0].endswith((".m3u8", ".mp4")):
        direct = direct.rstrip("/") + "/index.m3u8"
    return {"url": proxied, "direct": direct, "raw": d.get("raw") or "",
            "line": line, "ep": ep,
            "episode": d.get("episode") or "", "total": d.get("total") or 0}



# ---- 分片缓存（LRU，60MB 上限）----
import collections as _collections

_SEG_CACHE = _collections.OrderedDict()
_SEG_CACHE_BYTES = 0
_SEG_CACHE_MAX = 60 * 1024 * 1024


def _seg_get(k):
    item = _SEG_CACHE.get(k)
    if item:
        _SEG_CACHE.move_to_end(k)
    return item


def _seg_put(k, ctype, body):
    global _SEG_CACHE_BYTES
    if len(body) > 8 * 1024 * 1024:
        return
    old = _SEG_CACHE.get(k)
    if old:
        _SEG_CACHE_BYTES -= len(old[1])
    _SEG_CACHE[k] = (ctype, body)
    _SEG_CACHE_BYTES += len(body)
    while _SEG_CACHE_BYTES > _SEG_CACHE_MAX and _SEG_CACHE:
        _, (_, b) = _SEG_CACHE.popitem(last=False)
        _SEG_CACHE_BYTES -= len(b)

@app.get("/api/media/hls")
def media_hls(request: Request, u: str = "", r: str = ""):
    need_user(request)
    if not MEDIA_API_BASE or not u:
        raise HTTPException(400, "缺少参数")
    q = "u=" + urllib.parse.quote(u, safe="") + ("&r=" + urllib.parse.quote(r, safe="") if r else "")
    url = MEDIA_API_BASE.rstrip("/") + "/api/hls?" + q
    cache_key = urllib.parse.quote(u, safe="")
    hit = _seg_get(cache_key)
    if hit:
        ctype, body = hit
    else:
        req = urllib.request.Request(url, headers={"User-Agent": "xiaoluo-web/1.0"})
        try:
            resp = urllib.request.urlopen(req, timeout=30)
            body = resp.read()
            ctype = resp.headers.get("Content-Type", "application/octet-stream")
        except Exception as e:
            raise HTTPException(502, "上游拉流失败：%s" % e)
        if "mpegurl" not in ctype and body[:7] != b"#EXTM3U":
            _seg_put(cache_key, ctype, body)
    if "mpegurl" in ctype or body[:7] == b"#EXTM3U":
        text = body.decode("utf-8", "replace")
        text = text.replace("/api/hls?", "/api/media/hls?")
        text = text.replace("/api/img?", "/api/media/img?")
        return Response(text, media_type="application/vnd.apple.mpegurl",
                        headers={"Cache-Control": "no-store"})
    return Response(body, media_type=ctype,
                    headers={"Cache-Control": "public, max-age=3600"})


@app.get("/api/media/img")
def media_img(request: Request, u: str = ""):
    need_user(request)
    if not MEDIA_API_BASE or not u:
        raise HTTPException(400, "缺少参数")
    url = MEDIA_API_BASE.rstrip("/") + "/api/img?u=" + urllib.parse.quote(u, safe="")
    req = urllib.request.Request(url, headers={"User-Agent": "xiaoluo-web/1.0"})
    try:
        resp = urllib.request.urlopen(req, timeout=20)
        body = resp.read()
        ctype = resp.headers.get("Content-Type", "image/jpeg")
    except Exception:
        return RedirectResponse(u, status_code=302)
    if "svg" in ctype and len(body) < 4096:
        return RedirectResponse(u, status_code=302)
    return Response(body, media_type=ctype,
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/api/media/categories")
def media_categories(request: Request):
    need_user(request)
    return [{"key": k, "name": n} for k, n in _MEDIA_CATS]


@app.get("/api/media/list")
def media_list_api(request: Request, cat: str = "", q: str = "", page: int = 1, size: int = 24):
    need_user(request)
    cat = cat.strip()
    if cat == "all":          # 前端默认「全部」= 不筛选
        cat = ""
    items, total = media_page(cat=cat, q=q.strip(), page=page, size=min(size, 60))
    return {"items": items, "total": total, "page": page, "has_more": page * size < total}


@app.get("/api/media/detail/{mid:path}")
def media_detail_api(request: Request, mid: str):
    u = need_user(request)
    it = media_get(mid)
    if it is None:
        raise HTTPException(404, "片目不存在")
    with db() as c:
        row = c.execute("SELECT last_ep FROM media_follows WHERE user_id=? AND media_id=?",
                        (u["id"], mid)).fetchone()
    item = dict(it, cat_name=_CAT_NAME.get(it["cat"], "其他"))
    item["following"] = bool(row)
    item["last_ep"] = (row["last_ep"] or 0) if row else 0
    item["playing"] = bool(MEDIA_API_BASE)
    return item


@app.post("/api/media/follow")
def media_follow(request: Request, mid: str = Form(...), title: str = Form(""),
                 poster: str = Form(""), last_ep: int = Form(0)):
    guard(request)
    u = need_user(request)
    with db() as c:
        row = c.execute("SELECT 1 FROM media_follows WHERE user_id=? AND media_id=?",
                        (u["id"], mid)).fetchone()
        if row:
            c.execute("DELETE FROM media_follows WHERE user_id=? AND media_id=?", (u["id"], mid))
            return {"following": False}
        c.execute("INSERT INTO media_follows(user_id,media_id,title,poster,last_ep) "
                  "VALUES(?,?,?,?,?)", (u["id"], mid, title[:120], poster[:300], last_ep))
        return {"following": True}


@app.get("/api/media/follows")
def media_follows(request: Request):
    u = need_user(request)
    with db() as c:
        rows = c.execute("SELECT media_id,title,poster,last_ep,created_at FROM media_follows "
                         "WHERE user_id=? ORDER BY created_at DESC", (u["id"],)).fetchall()
    return [dict(r) for r in rows]



import migrations

init_db()
migrations.up()
init_search()

@app.post("/api/internal/say")
def internal_say(request: Request, room: str = Form(...), body: str = Form(...),
                 reply_to: int = Form(0)):
    """小洛 bot 专用：仅允许本机调用，落库后走 SSE 推给在线用户。"""
    ip = client_ip(request)
    if ip not in ("127.0.0.1", "::1"):
        raise HTTPException(403, "仅限本机")
    body = (body or "").strip()
    if not body:
        raise HTTPException(400, "内容为空")
    with db() as c:
        bu = _bot_uid(c)
        if not bu:
            raise HTTPException(500, "没有小洛账号")
        if reply_to:
            pr = c.execute("SELECT id, room FROM messages WHERE id=?", (reply_to,)).fetchone()
            if not pr or pr["room"] != room:
                reply_to = 0
        c.execute("INSERT INTO messages(room,user_id,body,reply_to) VALUES(?,?,?,?)",
                  (room, bu, body[:4000], reply_to or None))
        mid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        row = _msg_row(c, mid)
    sse_publish(room, row, kind="message")
    return row


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8100)
