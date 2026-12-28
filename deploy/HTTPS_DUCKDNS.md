# VidLearn AI — DuckDNS 子域 + Let's Encrypt HTTPS 部署

> 目的：给 VidLearn 一个可从手机（4G/公网）访问的 HTTPS 地址，PWA 安装、读剪贴板、Web Push 都依赖安全上下文（HTTPS）。

## 1. 建 DuckDNS 子域
1. 打开 https://www.duckdns.org/ ，用任意账号登录。
2. 新建一个子域，例如 `vidlearn-xxx`，得到 `vidlearn-xxx.duckdns.org`。
3. 在该子域的 `current ip` 填**服务器公网 IP**（或域名 A 记录指向公网 IP）。
4. 记下：`DOMAIN=vidlearn-xxx.duckdns.org`。

## 2. 准备 Nginx 站点
```bash
sudo cp deploy/nginx.conf.example /etc/nginx/sites-available/vidlearn
sudo ln -sf /etc/nginx/sites-available/vidlearn /etc/nginx/sites-enabled/vidlearn
# 把 server_name 改成你的 DuckDNS 域名
sudo nano /etc/nginx/sites-available/vidlearn
sudo nginx -t && sudo systemctl reload nginx
```

## 3. 申请证书（certbot 自动改写 Nginx）
```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d "$DOMAIN" --redirect -m you@example.com --agree-tos -n
# 验证自动续期
sudo systemctl list-timers | grep certbot
sudo certbot renew --dry-run
```

## 4. 放行端口
```bash
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
```

## 5. 验证（三项必须都对）
```bash
# 证书有效 + 200
curl -I "https://$DOMAIN"

# AI 问答 SSE 必须是流式（不是一次性吐完）
curl -N "https://$DOMAIN/api/videos/test/qa" -o /dev/null -w "%{http_code}\n"

# 视频 Range 必须支持 206（拖动）
curl -s -o /dev/null -w "%{http_code}\n" -H "Range: bytes=0-1023" "https://$DOMAIN/api/videos/test/media"
```

## 6. 手机安装为 App
安卓 Chrome 打开 `https://$DOMAIN` → 菜单「添加到主屏幕」→ 桌面出现 VidLearn 图标，以独立窗口全屏打开。

## 7. 环境变量（服务器 `.env.local` 或 systemd Environment）
```ini
VIDLEARN_AUTH_USER=<登录用户名>
VIDLEARN_AUTH_PASS=<强口令>
VIDLEARN_AUTH_SECRET=<随机串>
# Web Push（VAPID）
VIDLEARN_VAPID_PUBLIC_KEY=<公钥>
VIDLEARN_VAPID_PRIVATE_KEY=<私钥>
VIDLEARN_VAPID_SUBJECT=mailto:you@example.com
```

> **安全提示：本地未启用登录保护时的边界**
>
> 任何对外（公网或局域网，含 Docker 默认 `0.0.0.0` 监听）开放的部署都必须设置 `VIDLEARN_AUTH_USER`、`VIDLEARN_AUTH_PASS` 与随机 `VIDLEARN_AUTH_SECRET`。
> 未设置时 AuthGate 完全放行，任何访客都能访问整个工作台，并创建、列出、撤销视频分享链接（`/api/shares` 管理接口的匿名 401 限制只在启用登录保护后生效）。
> 仅本机离线调试时才可省略这些变量；一旦对外暴露，未启用登录保护会导致整个工作台与视频分享管理接口被匿名访问。

> 生成 VAPID 密钥（一次性）：
> `python -c "import base64;from cryptography.hazmat.primitives.asymmetric import ec;from cryptography.hazmat.primitives import serialization as s;k=ec.generate_private_key(ec.SECP256R1());print('PRIVATE',base64.urlsafe_b64encode(k.private_bytes(s.Encoding.PEM,s.PrivateFormat.PKCS8,s.NoEncryption())).decode());print('PUBLIC',base64.urlsafe_b64encode(k.public_key().public_bytes(s.Encoding.X962,s.PublicFormat.UncompressedPoint)).decode())"`
