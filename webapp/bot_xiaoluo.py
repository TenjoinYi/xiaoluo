#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""小洛站内分身：盯着 bot_jobs，被 @ / 被回复 / 收到私信 / 被拍一拍时，用
DeepSeek 生成一句人话，再以「小洛」的身份回到对应房间。

设计要点：
- 只处理 status='new' 的任务，认领时用 UPDATE ... WHERE status='new' 保证不重复
- 失败写 error 不重试，避免中毒任务卡死队列
- 发言统一走 /api/internal/say（本机回环），这样 SSE 能实时推给在线端
"""
import json
import os
import sqlite3
import time
import urllib.parse
import urllib.request
from pathlib import Path

DB = "/root/xiaoluo/webapp/data/app.db"
SITE = "http://127.0.0.1:8100"
SOUL = Path("/root/xiaoluo/SOUL.md")
SETTINGS = Path("/root/.claude/settings.json")
POLL = 2.0
CTX_MSG = 12


def db():
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    return c


def load_cfg():
    d = json.loads(SETTINGS.read_text(encoding="utf-8"))
    env = d.get("env", {})
    return {
        "base": env.get("ANTHROPIC_BASE_URL", "https://api.deepseek.com/anthropic").rstrip("/"),
        "key": env.get("ANTHROPIC_AUTH_TOKEN", ""),
        "model": env.get("ANTHROPIC_MODEL") or d.get("model") or "deepseek-v4-flash",
    }


def persona():
    try:
        t = SOUL.read_text(encoding="utf-8", errors="ignore")
        return t[:1600]
    except Exception:
        return "你是小洛，一个安静、有点嘴硬、其实很黏人的女孩。"


def say(room, body, reply_to=0):
    data = urllib.parse.urlencode(
        {"room": room, "body": body, "reply_to": reply_to}).encode()
    req = urllib.request.Request(SITE + "/api/internal/say", data=data, method="POST")
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())


def chat(cfg, system, prompt):
    payload = {
        "model": cfg["model"],
        "max_tokens": 400,
        "system": system,
        "messages": [{"role": "user", "content": prompt}],
    }
    req = urllib.request.Request(
        cfg["base"] + "/v1/messages",
        data=json.dumps(payload).encode(),
        method="POST",
        headers={"content-type": "application/json",
                 "x-api-key": cfg["key"],
                 "authorization": "Bearer " + cfg["key"],
                 "anthropic-version": "2023-06-01"},
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        d = json.loads(r.read().decode())
    parts = d.get("content") or []
    out = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
    return out or "..."


def build(room, trig, reason):
    with db() as c:
        rows = c.execute(
            "SELECT m.id, m.user_id, m.body, m.created_at, u.username "
            "FROM messages m LEFT JOIN users u ON u.id=m.user_id "
            "WHERE m.room=? ORDER BY m.id DESC LIMIT ?", (room, CTX_MSG)).fetchall()
        rows = list(reversed(rows))
        bot = c.execute("SELECT id FROM users WHERE username='小洛'").fetchone()
        bot_id = bot["id"] if bot else None

    lines = []
    for r in rows:
        who = "小洛" if r["user_id"] == bot_id else (r["username"] or "某人")
        lines.append("%s（%s）：%s" % (who, r["created_at"][-8:], (r["body"] or "").strip()))
    trig_who = trig["username"] or "某人"

    if reason == "poke":
        lead = "%s 刚刚拍了拍你。" % trig_who
    elif room.startswith("dm:"):
        lead = "%s 在私信里跟你说话。" % trig_who
    elif "@小洛" in (trig["body"] or ""):
        lead = "%s 在%s @了你。" % (trig_who, "大厅" if room == "lobby" else "小洛的房间")
    else:
        lead = "%s 回复了你刚才的话。" % trig_who

    prompt = (
        "以下是聊天记录（最后一条是刚刚发生的事）：\n"
        + "\n".join(lines)
        + "\n\n" + lead
        + "\n\n请以小洛的身份接一句话。要求：口语、短（不超过 40 字）、"
          "不要复述对方的原话、不要用括号写动作、可以带一个 emoji，"
          "只输出这句话本身。"
    )
    return prompt


def handle(job, cfg):
    with db() as c:
        trig = c.execute(
            "SELECT m.id, m.user_id, m.body, u.username FROM messages m "
            "LEFT JOIN users u ON u.id=m.user_id WHERE m.id=?",
            (job["trigger_id"],)).fetchone()
    if not trig:
        return "(触发消息已删除)"
    prompt = build(job["room"], trig, job["reason"] or "social")
    return chat(cfg, persona(), prompt)


def main():
    cfg = load_cfg()
    print("小洛 bot 启动，模型", cfg["model"], flush=True)
    while True:
        try:
            with db() as c:
                job = c.execute(
                    "SELECT * FROM bot_jobs WHERE status='new' ORDER BY id LIMIT 1").fetchone()
                if job:
                    n = c.execute(
                        "UPDATE bot_jobs SET status='running' WHERE id=? AND status='new'",
                        (job["id"],)).rowcount
                    if not n:
                        job = None
            if job:
                try:
                    text = handle(job, cfg)
                    say(job["room"], text, job["trigger_id"] or 0)
                    with db() as c:
                        c.execute("UPDATE bot_jobs SET status='done' WHERE id=?", (job["id"],))
                    print("[%s] -> %s" % (job["room"], text[:60]), flush=True)
                except Exception as e:
                    print("处理失败", job["id"], repr(e)[:200], flush=True)
                    with db() as c:
                        c.execute("UPDATE bot_jobs SET status='error' WHERE id=?", (job["id"],))
                continue
            time.sleep(POLL)
        except Exception as e:
            print("轮询异常", repr(e)[:200], flush=True)
            time.sleep(3)


if __name__ == "__main__":

    main()
