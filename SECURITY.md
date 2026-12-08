# 安全加固说明（小洛站 daxiaoluo.top）

面向公网邀请制站点，默认假设有人会扫描、爆破、尝试越权。以下措施已全部在线上生效（2026-12-08）。

## 一、应用层（webapp/app.py）

| 措施 | 说明 |
| --- | --- |
| 安全响应头 | `X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`、`Permissions-Policy`、`Cross-Origin-Opener-Policy: same-origin`、`Strict-Transport-Security: max-age=15552000` |
| CSP | `default-src 'self'`，图片/媒体允许 `data:` `blob:`，禁用 `frame-ancestors`、`base-uri`、`form-action` 外域；会拦掉 Cloudflare 自动注入的统计脚本（隐私加分，控制台会有提示） |
| 登录限速 | 同一 IP+用户名 10 分钟内 8 次失败、同一 IP 30 次失败即锁 10 分钟，返回 429；`login_log` 表记录每次尝试 |
| 会话 | Cookie `HttpOnly; SameSite=Lax; Secure; Max-Age=30天`，退出即删；启动时清理过期会话 |
| CSRF | 所有写接口校验 `X-Requested-With: fetch` |
| 下载鉴权 | 文件下载校验归属：自己的、机器人的、或发布在本人可见频道的才放行，否则 403 |
| 上传限制 | 单文件 25MB、全站总量 1GB；禁止 `.html/.htm/.svg/.js/.php` 等可执行扩展名 |
| 行为限速 | 消息 20 条/分钟、评论 10 条/分钟，超出 429；登录/注册接口有全局 guard |
| 机器人文件 | `/api/bot/send` 的 `file_path` 只允许 `/root/xiaoluo`、`/root/backups`、`/tmp`、`/var/tmp` |
| 口令 | bcrypt 存储；用户名/密码强度校验；注册必须邀请码 |

## 二、主机层

- `ufw` 启用：默认拒绝入站，只放行 22/tcp；1883(mosquitto)、631(cups) 等一律不对外（mosquitto 本身也要求密码，且只听 127.0.0.1）。
- `fail2ban` 启用 sshd jail：10 分钟内 5 次失败封 1 小时（`/etc/fail2ban/jail.local`）。
- SSH 只允许密钥：`PasswordAuthentication no`、`PermitRootLogin prohibit-password`、`MaxAuthTries 4`（`/etc/ssh/sshd_config.d/99-hardening.conf`）。控制台 VNC 仍可用于应急。
- uvicorn 只监听 `127.0.0.1:8100`，外网只能经 Cloudflare 隧道（cloudflared），不从安全组直接暴露。
- 备份：每天 02:00 全站 tar、02:10 `app.db`（sqlite3 `.backup`）+ 头像 + 上传文件；保留 7 / 14 天。

## 三、建议在 Cloudflare 侧补齐

1. **WAF 速率限制**：对 `/api/login`、`/api/register` 设 20 次/分钟/IP。
2. **Bot Fight Mode** 或托管质询，只对登录页生效。
3. 开 **Always Use HTTPS** 与 HSTS 预加载（站点已由隧道提供 HTTPS）。
4. 关闭「Email Address Obfuscation」之外的自动注入脚本可减少 CSP 噪音。

## 四、升级前检查清单

```bash
# 备份
bash /root/xiaoluo/backup_webapp.sh
# 校验库完整性
sqlite3 /root/xiaoluo/webapp/data/app.db "PRAGMA integrity_check;"
# 迁移（幂等）
python3 migrations.py            # 期望输出 当前版本 v5
# 语法 + 启动
python3 -c "import ast; ast.parse(open('app.py').read())"
pm2 restart xiaoluo-web && curl -sI http://127.0.0.1:8100/ | head -3
```

回滚：`cp app.py.bak-* app.py && pm2 restart xiaoluo-web`。
