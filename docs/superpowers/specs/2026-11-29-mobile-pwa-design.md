# VidLearn AI 手机端 App 设计文档（移动自适应 PWA）

- 日期：2026-11-29
- 状态：已确认，待转实施计划
- 关联仓库：BeiFaXianLe/Vidlearn-AI（本工作区）
- 相关现状文档：`docs/v2/PRD_V2.0.md`、`docs/v2/V2_FEATURES.md`、`docs/v2/UI_NOTES.md`、`README.md`

## 1. 背景与目标

VidLearn AI 目前是「本地/服务器部署 + 桌面浏览器」的个人视频学习工作站：FastAPI + SQLite（单 worker）后端，React/TypeScript/Vite 前端由后端一起托管，生成链路为 `probe → intake → tasks → asr/analysis → videos/qa/media`，已支持 B站、抖音、本地视频适配器。

用户的真实使用场景是：**多数视频在手机上看（B站/抖音 App）**，希望「复制链接 → 打开 VidLearn → 直接生成学习内容」，而沉重计算仍放在服务器上。

目标：在**不重写后端、不重写整套前端**的前提下，把现有 Web 应用做成能在安卓手机上像 App 一样使用的移动端：

1. 手机上可安装（添加到主屏幕）、全屏使用；
2. 从其它 App 复制的 B站/抖音链接，打开 VidLearn 时能被一键识别并生成；
3. 手机端基本对齐网页能力：播放、字幕随播放高亮、问答、笔记、库与任务管理；
4. 服务器生成较慢，任务完成时手机能收到通知；
5. 后台服务继续跑在服务器，通过 HTTPS 公网访问。

### 已确认的产品决策（来自澄清问答）

| 维度 | 决策 |
|---|---|
| 入口方式 | 复制链接 → 打开 VidLearn → 自动读剪贴板/粘贴（**不做原生分享扩展**） |
| 手机平台 | **只用安卓**（Chrome / 可装 PWA） |
| 功能范围 | 基本对齐网页（播放、字幕同步高亮、笔记、问答 + 提交生成） |
| 服务器网络 | 有公网 IP，无域名/HTTPS → 用 **DuckDNS 免费子域 + Let's Encrypt** |
| 完成通知 | **需要**（Web Push） |
| 技术路线 | **A：移动自适应 PWA**（不重写；后续可平滑升级到 Capacitor 原生壳） |
| 平台登录态 | **B站 + 抖音 都支持手机端「扫码更新」登录态**（不做手机端粘贴 Cookie） |

## 2. 总体架构

```
[手机 Chrome / 添加到主屏幕的 PWA]
   │  HTTPS (xxx.duckdns.org, Let's Encrypt)
   ▼
[服务器 Nginx :443]  ← 反向代理；保留三项关键配置
   ▼
[FastAPI 单 worker + SQLite]  ← 复用现有 API；新增移动登录体验 + Web Push
   ├─ probe / intake / tasks / analysis / videos / qa / media  （全部复用）
   ├─ 新增 /api/push/*（订阅/退订/public-key）
   ├─ 任务完成/失败 → 触发 Web Push
   ├─ data/media（视频、字幕）
   └─ SQLite：新增 push_subscriptions 表
```

设计原则：**手机端是薄前端**。所有下载、ASR、AI 分析、媒体存储在服务器；手机只负责「发起 + 呈现 + 收通知」。前端复用现有 React 代码（`apps/web`），只做移动布局适配与 PWA 外壳。

## 3. 手机端体验（前端改造，`apps/web`）

### 3.1 导航与布局

- 桌面左侧栏（`.sidebar`，232px）→ 手机改为**底部 Tab 导航**：首页 / 任务 / 视频库 / 我的。
- 视频卡片列表 `.grid` 在窄屏改单列；工具栏 `.toolbar` 纵向堆叠。
- 断点策略：现有 `styles.css` 已有 `@media(max-width:720px)`，在此基础上重做移动布局（不是简单缩小桌面布局）。

### 3.2 详情页（`App.tsx` 详情视图）

- 桌面为「左栏播放器 + 右栏 Tab」双栏（见 `docs/v2/UI_NOTES.md`）。手机改为**单列：上播放器（吸顶）+ 下方 Tab 区**。
- Tab 保留：AI总结 / 章节与字幕 / 知识点 / 问答 / 笔记。
- 保留现有交互：章节 chip 跳转、字幕按章分组、当前章节高亮、字幕随播放高亮、笔记保存/导出 Markdown。

### 3.3 剪贴板入口（核心新交互）

- 打开 App（或回到前台）时，若 `navigator.clipboard.readText()` 得到的文本是受支持的视频链接（B站 / 抖音），顶部弹出提示条：「检测到链接：<标题/域名> → 一键生成」。
- 点击后走现有 `POST /api/probe` 校验，再 `POST /api/intake` 建后台任务。
- **必须由用户手势触发读取**（安卓 Chrome 权限要求），不做后台静默读取；用户拒绝剪贴板权限时，保留手动粘贴框作为兜底。

### 3.4 PWA 外壳

- `manifest.webmanifest`：应用名、图标（多尺寸 maskable）、主题色、`display: standalone`、`start_url`。
- `sw.js`（Service Worker）：
  - 缓存应用 shell（离线时能显示界面与离线提示）；
  - 监听 `push` 事件弹出通知；
  - `notificationclick` 打开/聚焦 PWA 并跳转到对应视频详情（如 `/?video=<id>`）。
- 通过 Chrome「添加到主屏幕」安装；`start_url` 与路由需支持深链 `?video=`。

### 3.5 完成通知（订阅）

- 「我的」页新增「开启完成通知」开关：点击 → 请求通知权限 → `pushManager.subscribe(VAPID publicKey)` → `POST /api/push/subscribe`。
- 关闭时 `DELETE /api/push/unsubscribe`。
- 权限被拒时降级为「打开 App 看任务进度」。

### 3.6 登录

- 复用现有 Cookie 登录门（`apps/core/auth_gate.py`）：同源 PWA 天然共享 Cookie，无需新 token 体系。
- 仅做：登录页移动适配 + Cookie 加 `Secure`、有效期拉长（约 30 天），减少重复登录。

## 4. 后端改动（尽量小，`apps/`）

### 4.1 认证（`apps/core/auth_gate.py`）

- 保留 `VIDLEARN_AUTH_USER/PASS/SECRET` 机制；
- Cookie 增加 `Secure`（HTTPS 下）、`SameSite=Lax`、`Max-Age≈30 天`；
- 登录页 HTML 做移动适配（现有 `LOGIN_PAGE` 已是响应式，微调即可）。

### 4.2 Web Push（新增）

- 依赖：`pywebpush`（及 `py-vapid`）。
- 环境变量：`VIDLEARN_VAPID_PUBLIC_KEY` / `VIDLEARN_VAPID_PRIVATE_KEY` / `VIDLEARN_VAPID_SUBJECT`（mailto:）。
- 新接口（建议放新文件 `apps/api_push.py` 并在 `apps/main.py` 注册 router）：
  - `GET /api/push/public-key` → `{publicKey}`
  - `POST /api/push/subscribe` body `{endpoint, keys:{p256dh, auth}, ua?}` → 落库（endpoint 唯一，重复则更新）
  - `DELETE /api/push/unsubscribe` body `{endpoint}` → 删除
  - `POST /api/push/test`（可选，调试用：给当前设备发一条测试通知）
- SQLite 新表 `push_subscriptions(id, endpoint UNIQUE, p256dh, auth, ua, created_at)`（在 `apps/storage/db.py` 的建表逻辑中加）。

### 4.3 任务完成触发推送

- 在任务状态流转到「完成 / 失败」处加一个轻量 hook：查询全部订阅，用 `pywebpush` 逐条发送（payload 含 `video_id`、标题、状态）。
- 推送失败（410/404，订阅失效）时删除对应订阅。
- 注意：后端 SQLite 为单连接 + `db_lock`，推送发送应放到轻量线程/事件循环中避免阻塞请求线程；发送异常不得影响任务本身状态。
- 触发点：`apps/core/jobs.py` / `apps/core/tasks.py` / `apps/api_s3.py` 中任务完成的收口处（实施时确认唯一收口位置，避免重复发）。

### 4.4 其余 API

- 零改动，全部复用。`/api/intake`、`/api/intake/batch`、`/api/probe`、`/api/tasks*`、`/api/videos*`、`/api/analysis/*`、`/api/videos/{id}/qa`(SSE)、`/api/videos/{id}/media`(Range) 等。

### 4.5 平台账号登录态（手机端「扫码更新」）

**现状**（`apps/api_s2.py` + `apps/core/credentials.py`）：
- B站：`POST /api/credentials` 粘贴 Cookie 保存；`POST /api/credentials/verify` 真实校验登录态；`GET /api/credentials/{platform}` 返回状态（valid/expired/missing）。
- 抖音：`POST /api/credentials/douyin/login` 在**服务器**开浏览器窗口扫码，`POST /api/credentials/douyin/cdp` 再从浏览器导出 Cookie；现在依赖"服务器屏幕上看到二维码"。

**手机端目标**：不要求用户接触服务器屏幕、也不在手机上折腾 Cookie，改为**手机显示二维码、用 B站/抖音 App 扫码即可刷新登录态**。

**方案**：
1. **B站（官方扫码接口，无浏览器，最稳）**
   - 后端新增 `GET /api/login/bilibili/qr` → 调 B站 passport 生成登录二维码，返回二维码图片（base64）与 `qrcode_key`。
   - 前端在「账号」页展示二维码图片，提示用 B站 App 扫码。
   - `GET /api/login/bilibili/qr/status?key=...` 轮询扫码状态（未扫/已扫待确认/成功/过期）；成功后 B站回调带 Cookie，后端取出 `SESSDATA` 等字段，走现有 `CredentialProvider.set("bilibili", ...)` 落库，返回 valid。
2. **抖音（复用现有服务器浏览器，二维码转发手机）**
   - 后端新增 `POST /api/login/douyin/qr` → 用现有 `apps/core/douyin_cdp.py` 启动/复用持久化 profile 的浏览器，导航到抖音登录页，截取登录二维码区域（元素截图）返回图片；同时记录该浏览器端口/profile。
   - `GET /api/login/douyin/qr/status` 轮询：检测浏览器里是否已登录；成功则 `douyin_cdp.export_cookies` 导出并 `set("douyin", ...)` 落库，返回 valid。
   - `POST /api/login/douyin/cancel` → 关闭本次登录浏览器，清理临时态。
3. **前端「账号」页（手机端）**
   - 展示两个平台卡片：B站 / 抖音，各自显示当前状态（valid / expired / missing）。
   - 点「更新登录」→ 打开二维码弹层 → 轮询状态 → 成功即变为 valid。
   - 该页同时提供「校验登录态」按钮，复用 `POST /api/credentials/verify`。

**注意**：
- 二维码有有效期（B站约 180s，抖音随平台），过期自动刷新并提供「换一张」。
- 抖音扫码依赖服务器端浏览器（Chromium/CDP），与现有 `douyin_cdp` 能力一致；若服务器无 GUI/无可用的 Chromium，则该项降级为「需在电脑端更新」并在手机端提示。
- 登录态轮询接口需鉴权（同 App Cookie），避免公网被随意调用。

## 5. 部署 / HTTPS

1. **DuckDNS**：注册子域（如 `vidlearn-xxx.duckdns.org`），A 记录指向服务器公网 IP。
2. **Nginx**：`server_name` 设为该子域；`certbot --nginx -d xxx.duckdns.org` 自动签发 + 续期（certbot timer）。
3. **保留现有反向代理三项关键配置**（沿用 `deploy/nginx.conf.example`）：
   - `client_max_body_size 8G`（大文件上传）
   - `/api/videos/*/qa` 关闭 `proxy_buffering`（SSE 流式）
   - `/api/videos/*/media` 透传 `Range` 且不缓冲（视频拖动）
4. 防火墙放行 80 / 443。
5. 环境变量：`VIDLEARN_AUTH_USER/PASS/SECRET`、`VIDLEARN_VAPID_*`。
6. 手机 Chrome 打开 `https://子域` →「添加到主屏幕」→ 得到 App 图标。

> 说明：PWA 的「可安装 + 读剪贴板 + Web Push」均要求在安全上下文（HTTPS）下，故 HTTPS 是 P0 硬前提。

## 6. 关键数据流（一次典型使用）

1. 手机在 B站/抖音 App 点分享 → 复制链接。
2. 打开 VidLearn PWA → 顶部提示「检测到链接」→ 点「生成」。
3. `POST /api/probe` 校验 → `POST /api/intake` 创建后台任务（返回 `task_id`）。
4. 服务器下载 → ASR → AI 分析；手机「任务」Tab 轮询 `GET /api/tasks` 看进度。
5. 任务完成 → 服务器 Web Push → 手机通知 → 点开直达 `/?video=<id>`。
6. 详情页播放（`/media` Range 流式）、看字幕高亮、问答（SSE）、记笔记。

## 7. 错误处理

| 场景 | 处理 |
|---|---|
| 服务器不可达 / 断网 | Service Worker 缓存界面壳 + 离线提示条 |
| 登录过期（401） | 跳转登录页；登录后返回原页面 |
| 平台登录态过期/缺失 | 在「账号」页扫码更新（见 4.5）；生成需登录的视频时提示先更新登录态 |
| 不支持的链接 | `probe` 返回错误 → 顶部条提示「暂不支持该来源」 |
| 剪贴板权限被拒 | 降级：显示手动粘贴框 |
| 推送权限被拒 | 降级：提示「打开 App 查看进度」 |
| 磁盘超阈值（409） | 复用现有「强制导入」确认流程 |
| 推送目标失效（410/404） | 后端删除该订阅，不报错给用户 |

## 8. 测试策略

- **后端单测**：push 订阅落库/去重、退订、任务完成触发（mock `pywebpush`，校验 payload 与失效订阅清理）。
- **部署验证**：`curl -I https://子域` 证书有效；`curl` 校验 Range/SSE 未被缓冲。
- **前端**：Chrome DevTools 设备模拟覆盖主要断点；真机（安卓）安装清单逐项验证。
- **端到端**：真实复制一条 B站链接和一条抖音链接 → 生成 → 收到通知 → 打开详情播放 → 问答/笔记。

## 9. 分期计划

- **P0（先能用）**：DuckDNS + Let's Encrypt HTTPS；移动自适应布局（底部 Tab、单列列表、详情单列）；PWA 可安装（manifest + SW）；剪贴板入口。
- **P1**：Web Push 完成通知（后端订阅/触发 + 前端开关）；App 登录移动化（Cookie Secure/长效）；**平台登录态「手机扫码更新」——先 B站（官方扫码接口，稳）**。
- **P2**：**抖音扫码更新**（依赖服务器浏览器，稳定性次之）；详情页播放/字幕/问答/笔记的移动端体验打磨。

## 10. 明确不做（保留在电脑端）

- 字幕校准、自定义收藏夹管理、系统设置高级项、本地上传大视频文件。
- **手机端粘贴 Cookie 的登录方式**（改为扫码更新登录态，见 4.5）。
- 原生分享扩展（当前走复制链接入口）；如后续需要，可平滑升级到 Capacitor 原生壳再补。

## 11. 风险与注意

- **SQLite 单 worker 约束**：推送发送不得引入多 worker 或破坏单连接假设；发送逻辑必须非阻塞、失败不影响任务。
- **iOS 不受支持**：本设计只针对安卓；若未来加 iOS，PWA 能力（推送/剪贴板）需重新评估。
- **公网暴露安全**：务必开 `VIDLEARN_AUTH_*` 强口令；HTTPS 必须；建议仅暴露 443（80 仅用于 ACME 跳转）。
- **视频回传带宽**：手机看视频会占用服务器上行带宽，属预期成本。

## 12. 现有代码落点（实施参考）

- 前端：`apps/web/src/App.tsx`（视图/详情）、`apps/web/src/api.ts`（API 客户端）、`apps/web/src/styles.css`（断点）、`apps/web/index.html`（manifest/SW 注册入口）。
- 后端入口：`apps/main.py`（注册 router）；认证：`apps/core/auth_gate.py`；任务：`apps/core/jobs.py`、`apps/core/tasks.py`、`apps/api_s3.py`；存储建表：`apps/storage/db.py`。
- 平台登录态：`apps/api_s2.py`（现有凭证接口）、`apps/core/credentials.py`（CredentialProvider）、`apps/core/douyin_cdp.py`（抖音浏览器/CDP，扫码复用）、新增 `apps/api_login_qr.py`（B站官方扫码 + 抖音服务器浏览器二维码转发）。
- 部署：`deploy/nginx.conf.example`、`deploy/` 下脚本与文档，新增 HTTPS/DuckDNS 步骤。
