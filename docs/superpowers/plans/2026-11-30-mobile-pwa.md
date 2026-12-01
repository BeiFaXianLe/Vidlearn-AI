# VidLearn AI 手机端 PWA 实施计划

> 本计划实现设计文档 `docs/superpowers/specs/2026-11-29-mobile-pwa-design.md`（下称「spec」）。执行者需同时读 spec。

**Goal:** 把现有 VidLearn AI 做成可在安卓手机安装使用的 PWA——复制视频链接进 App 即可生成学习内容，支持播放/字幕/问答/笔记、任务完成推送，以及手机端扫码更新 B站/抖音登录态；重计算仍在服务器。

**Architecture:** 复用现有 FastAPI(单 worker)+SQLite 后端与 React(Vite) 前端。手机端只是「薄前端」：前端做移动布局 + PWA 外壳（manifest/service worker/剪贴板/推送），后端新增 PWA 静态托管、Web Push、登录二维码转发两组轻量接口；不改动现有生成链路。公网经 DuckDNS 子域 + Let's Encrypt 提供 HTTPS。

**Tech Stack:** Python 3.12 / FastAPI / SQLite；React 18 + TypeScript + Vite；Web Push（pywebpush + py-vapid）；Nginx + certbot；DuckDNS。

**Spec:** `docs/superpowers/specs/2026-11-29-mobile-pwa-design.md`

## Global Constraints
- Python `>=3.12,<3.13`；**后端单 worker**；SQLite **单连接 + `db_lock`**，新增后台动作必须非阻塞且失败不影响主流程。
- 仅面向**安卓 Chrome PWA**；一切依赖 HTTPS（manifest/SW/剪贴板/Web Push 均需安全上下文）。
- 现有测试必须保持通过：`python -m pytest -q`；ruff `line-length=100`。
- 前端无单测框架：前端交付以 `pnpm --dir apps/web build` 通过 + 真机/DevTools 移动清单验收（见各任务步骤），不新增测试框架。
- 改动落在 `apps/`、`deploy/`；不新增进程、不改单 worker 部署模型。

## Review Focus（spec 隐含、最易踩的 5 类，已在下述任务补测试）
1. **二维码过期/轮询异常**不得卡死页面（B站约 180s、抖音随平台）：超时要能「换一张」——Task 10/11/12/13。
2. **推送发送失败/订阅失效（410/404）**不得影响任务状态：hook 异常吞掉、失效订阅清理——Task 7/8。
3. **未登录时 PWA 静态资源仍可取**（manifest/sw/icons 免鉴权），否则装不上——Task 2。
4. **单 worker + SQLite 下**，推送/扫码轮询不得破坏单连接或阻塞请求——Task 7/8/12。
5. **深链 `?video=<id>`**：通知点击/刷新后要落到详情而非首页——Task 3/9。

## 文件结构总览
- 前端：`apps/web/public/`（manifest、sw.js、icons）、`apps/web/index.html`、`apps/web/src/{main.tsx,App.tsx,api.ts,styles.css,urlIntake.ts,push.ts,AccountPage.tsx}`
- 后端新增：`apps/api_push.py`、`apps/core/push.py`、`apps/api_login_qr.py`、`apps/core/douyin_qr.py`
- 后端修改：`apps/main.py`、`apps/core/auth_gate.py`、`apps/core/config.py`、`apps/core/jobs.py`、`apps/storage/db.py`、`pyproject.toml`
- 部署：`deploy/nginx.conf.example`、新增 `deploy/HTTPS_DUCKDNS.md`
- 测试：`tests/test_pwa_static.py`、`test_auth_gate.py`、`test_push_store.py`、`test_push_api.py`、`test_jobs_terminal_hook.py`、`test_login_qr_bili.py`、`test_douyin_qr.py`

---

## 阶段 P0：先能用（HTTPS + 移动布局 + PWA 可安装 + 剪贴板入口）

### Task 1: HTTPS 公网访问（DuckDNS + Nginx + certbot）
**Files:** Modify `deploy/nginx.conf.example`；Create `deploy/HTTPS_DUCKDNS.md`
**Interfaces:** 无应用代码改动；`server_name` = `<sub>.duckdns.org`，监听 443 + 80 跳转。
- [ ] 在 DuckDNS 建子域，A 记录指向服务器公网 IP（记入 `deploy/HTTPS_DUCKDNS.md`）。
- [ ] 改 `nginx.conf.example`：加 443 server 块与 80→443 跳转，`server_name` 用子域；**保留现有三项**（`client_max_body_size 8G`、`/api/videos/*/qa` 与 `/media` 关闭 buffering + Range 透传）。
- [ ] 服务器执行 `certbot --nginx -d <sub>.duckdns.org` 并确认续期 timer。
- [ ] 验证：`curl -I https://<sub>.duckdns.org` → 200 且证书有效；`curl -N https://<sub>/api/videos/x/qa` 为流式（非一次性）；带 `Range` 请求 `/api/videos/x/media` 返回 206。
- [ ] Commit（仅 `deploy/` 文档与示例）。

### Task 2: PWA 静态资源与免鉴权托管 + 离线壳
**Files:** Create `apps/web/public/manifest.webmanifest`、`apps/web/public/sw.js`、`apps/web/public/icons/{icon-192.png,icon-512.png,icon-maskable-512.png}`；Modify `apps/web/index.html`（`<link rel=manifest>`、`theme-color`）、`apps/web/src/main.tsx`（注册 SW）、`apps/main.py`（托管路由+`VIDLEARN_WEB_DIST` 覆盖）、`apps/core/auth_gate.py`（豁免静态 PWA 路径）
**Interfaces:**
- `GET /manifest.webmanifest` → `application/manifest+json`；`GET /sw.js` → `text/javascript` + 头 `Service-Worker-Allowed: /`；`GET /icons/*` 静态。
- Web dist 目录支持 `VIDLEARN_WEB_DIST` 环境变量覆盖（供测试）。
- `manifest` 含：`name/short_name/start_url:"/"`、`display:"standalone"`、`theme_color/background_color`、192/512/maskable 图标。
- `sw.js`（本任务仅做缓存壳）：预缓存 `/` 与构建资源；`fetch` 网络优先、离线回退壳；占位 `push`/`notificationclick` 留待 Task 9。
**Steps:**
- [ ] 写失败测试 `tests/test_pwa_static.py`：`test_manifest_served`（200 且 content-type 含 `manifest+json`，body 含 `start_url`）；`test_sw_served_with_scope_header`（`Service-Worker-Allowed=="/"`）；`test_auth_gate_allows_pwa_assets`（设 `VIDLEARN_AUTH_USER/PASS`，无 cookie 时 `/manifest.webmanifest`、`/sw.js` 返回 200，而 `/api/videos` 返回 401）。用 tmp 目录作 `VIDLEARN_WEB_DIST` 放入 fixture 文件。
- [ ] 运行 `python -m pytest tests/test_pwa_static.py -q` 确认失败。
- [ ] 实现 `apps/main.py` 三条路由（从 `VIDLEARN_WEB_DIST or apps/web/dist` 读取）、`apps/core/auth_gate.py` 豁免 `/manifest.webmanifest`、`/sw.js`、`/icons`；写 `public/` 资源、`index.html`、`main.tsx` 注册 SW。
- [ ] `python -m pytest tests/test_pwa_static.py -q` 通过；`pnpm --dir apps/web build` 成功且 `apps/web/dist/manifest.webmanifest`、`sw.js` 存在。
- [ ] Commit。

### Task 3: 移动自适应布局 + `?video=` 深链
**Files:** Modify `apps/web/src/App.tsx`（窄屏底部 Tab 导航、详情单列、`?video=` 首屏解析）、`apps/web/src/styles.css`（`@media(max-width:720px)` 重做：底部导航、单列 `.grid`、详情上播放器下单栏 Tab）
**Interfaces:** 保留现有 `view` 状态与 `Detail` 组件；挂载时读 `new URLSearchParams(location.search).get("video")` → `setView({name:"detail", id})`。
**Steps:**
- [ ] 在 `App.tsx` 增加移动底部导航（首页/任务/库/我的），桌面侧栏 ≥720px 仍生效；详情页在窄屏改为「上播放器 + 下 Tab」，保留章节 chip/字幕高亮。
- [ ] 挂载解析 `?video=` 打开对应详情。
- [ ] 验证：`pnpm --dir apps/web build` 通过；Chrome DevTools iPhone/安卓视口截图确认底部导航、单列列表、详情单列；带 `?video=<id>` 刷新落在详情。
- [ ] Commit。

### Task 4: 剪贴板入口（检测链接 → 生成）
**Files:** Create `apps/web/src/urlIntake.ts`；Modify `apps/web/src/App.tsx`（顶部检测条 + 手动粘贴兜底）、`apps/web/src/api.ts`（如需补 probe/intake 封装）
**Interfaces:** `export function detectVideoUrl(text: string): { platform: "bilibili"|"douyin"; url: string } | null`（正则识别 b23.tv/bilibili.com、v.douyin.com/iesdouyin）；点击后 `POST /api/probe` → `POST /api/intake`，失败给出提示。
**Steps:**
- [ ] 实现 `detectVideoUrl`（纯函数，覆盖 b23.tv、www.bilibili.com/video/BV*、v.douyin.com/*、www.douyin.com/video/*，无链接返回 null）。
- [ ] 在 App 挂载/回到前台时，用户点「读取剪贴板」按钮触发 `navigator.clipboard.readText()`（必由手势触发）；识别到链接显示「检测到链接 → 一键生成」条；提供手动粘贴框兜底；权限被拒降级为手动粘贴。
- [ ] 验证：`pnpm --dir apps/web build` 通过；真机/DevTools 清单：复制一条 b23 链接 → 进入显示检测条 → 点击生成出现任务；复制非视频文本 → 不误报；拒绝剪贴板权限 → 出现手动粘贴框。
- [ ] Commit。

---

## 阶段 P1：完成通知 + 登录移动化 + B站扫码登录

### Task 5: App 登录 Cookie 加固（Secure + 30 天）
**Files:** Modify `apps/core/auth_gate.py`（`login_submit` 的 `set_cookie`：加 `secure=True`、`max_age=30*24*3600`，保留 `httponly/samesite=lax`）
**Interfaces:** 无接口变化；Cookie 仍为 `vl_session`。
**Steps:**
- [ ] 写失败测试 `tests/test_auth_gate.py::test_cookie_secure_and_long_lived`：设 `VIDLEARN_AUTH_USER/PASS`，`POST /login` 正确口令 → `Set-Cookie` 含 `Secure`、`Max-Age=2592000`、`SameSite=lax`；`test_login_wrong_password_redirects_error`。
- [ ] 运行确认失败 → 实现 → 通过。
- [ ] Commit。

### Task 6: `push_subscriptions` 表与迁移
**Files:** Modify `apps/storage/db.py`（新增 `SCHEMA_V9_SQL`、`SCHEMA_VERSION=9`、`migrate` 增 `if ver<9` 分支）
**Interfaces:** 表 `push_subscriptions(id TEXT PK, endpoint TEXT UNIQUE NOT NULL, p256dh TEXT NOT NULL, auth TEXT NOT NULL, ua TEXT, created_at TEXT NOT NULL DEFAULT (datetime('now')))`。
**Steps:**
- [ ] 写失败测试 `tests/test_push_store.py::test_push_subscriptions_table_created`（`init_db(tmp)` 后插入/查询一条）；`test_migration_idempotent`（对同一库重复 `init_db` 不报错、版本=9）。
- [ ] 失败 → 实现 `SCHEMA_V9_SQL`+迁移 → 通过（`python -m pytest tests/test_push_store.py -q`）。
- [ ] Commit。

### Task 7: Push 服务与 API（public-key / subscribe / unsubscribe）
**Files:** Create `apps/core/push.py`、`apps/api_push.py`；Modify `apps/main.py`（include router）、`apps/core/config.py`（`vapid_public_key/vapid_private_key/vapid_subject` 读 `VIDLEARN_VAPID_*`）、`pyproject.toml`（加 `pywebpush>=2.0`）
**Interfaces:**
- `class PushService(db, db_lock, public_key, private_key, subject)`：`public_key` 属性；`subscribe(endpoint,p256dh,auth,ua)`（endpoint 冲突则更新）；`unsubscribe(endpoint)`；`notify_task(job: dict) -> int`（对全部订阅 `pywebpush.webpush`，410/404 删除该订阅，其余异常记录并跳过）。
- 路由：`GET /api/push/public-key -> {ok, publicKey}`；`POST /api/push/subscribe {endpoint, keys:{p256dh,auth}, ua?} -> {ok}`；`DELETE /api/push/unsubscribe {endpoint} -> {ok}`。
**Steps:**
- [ ] 写失败测试 `tests/test_push_api.py`：`test_public_key_endpoint`；`test_subscribe_then_count`；`test_subscribe_idempotent_no_duplicate`；`test_unsubscribe`；`test_notify_task_prunes_410`（monkeypatch `pywebpush.webpush` 抛 410，断言订阅被删且函数返回计数、不抛异常）。
- [ ] 失败 → 实现（`pywebpush` 调用放 try/except；订阅读写用 `db_lock`）→ 通过。
- [ ] Commit。

### Task 8: 任务终态触发推送（JobStore hook）
**Files:** Modify `apps/core/jobs.py`（新增 `set_terminal_hook(fn)`；`update()` 与 `fail()` 在状态首次变为 `done`/`error` 时、**锁外**调用 hook，异常吞掉）、`apps/main.py`（lifespan 里注册 hook：把 job 交给 `PushService.notify_task`，用 `threading.Thread(daemon=True)` 发送，避免阻塞）
**Interfaces:** `JobStore.set_terminal_hook(fn: Callable[[dict], None])`；同一 job 只触发一次。
**Steps:**
- [ ] 写失败测试 `tests/test_jobs_terminal_hook.py`：`test_hook_called_on_done`、`test_hook_called_on_fail`、`test_hook_not_called_on_progress_only`、`test_hook_exception_does_not_break_update`。
- [ ] 失败 → 实现 → 通过。注意 `_persist` 后、释放 `self._lock` 之后再调用 hook。
- [ ] Commit。

### Task 9: 前端推送订阅 + SW 推送处理 + 通知深链
**Files:** Modify `apps/web/public/sw.js`（`push` 事件 `showNotification`；`notificationclick` 打开/聚焦 `/?video=<id>`）、Create `apps/web/src/push.ts`、Modify `apps/web/src/AccountPage.tsx` 或 `App.tsx`（「开通完成通知」开关）、`apps/web/src/api.ts`（push 三个接口方法）
**Interfaces:** `export async function enablePush(): Promise<"granted"|"denied"|"unsupported">`（请求权限→`pushManager.subscribe`→POST `/api/push/subscribe`）；`disablePush()` 退订。
**Steps:**
- [ ] 实现 `push.ts`（含 `urlBase64ToUint8Array`）、SW 的 push/notificationclick、设置页开关（权限拒绝显示「已降级：打开 App 看进度」）。
- [ ] 验证：`pnpm --dir apps/web build` 通过；真机清单：开通知→订阅成功；后端触发（Task 8）收到通知；点击通知落到对应视频详情。
- [ ] Commit。

### Task 10: B站扫码登录（后端）
**Files:** Create `apps/api_login_qr.py`；Modify `apps/main.py`（include router）；复用 `apps/core/credentials.py` 的 `FileCredentialProvider`
**Interfaces:**
- `GET /api/login/bilibili/qr -> {ok, key, image_data_url}`（调 B站 passport `qrcode/generate`）。
- `GET /api/login/bilibili/qr/status?key= -> {status:"pending"|"scanned"|"success"|"expired", message}`；`success` 时解析回传 Cookie 的 `SESSDATA` 等，`CredentialProvider.set("bilibili", cookie_str)` 落库。
**Steps:**
- [ ] 写失败测试 `tests/test_login_qr_bili.py`：monkeypatch httpx 的 generate/poll 响应 → `qr` 返回 key+image；`status` 在成功分支落库（断言 `status("bilibili")=="valid"`）；过期分支返回 `expired`。
- [ ] 失败 → 实现（超时/异常返回结构化 `ok:false`）→ 通过。
- [ ] Commit。

### Task 11: B站扫码登录（前端「账号」页）
**Files:** Create `apps/web/src/AccountPage.tsx`；Modify `apps/web/src/App.tsx`（底部导航加「我的/账号」）、`apps/web/src/api.ts`（qr/status 方法）
**Interfaces:** 卡片显示 B站 状态（valid/expired/missing，取 `GET /api/credentials/bilibili`）；点「更新登录」展示二维码弹层并轮询 status，成功刷新为 valid；提供「校验登录态」（`POST /api/credentials/verify`）与「换一张」。
**Steps:**
- [ ] 实现页面与轮询（过期自动停并提示「换一张」）。
- [ ] 验证：`pnpm --dir apps/web build` 通过；真机清单：手机显示二维码 → B站 App 扫码 → 状态变 valid。
- [ ] Commit。

---

## 阶段 P2：抖音扫码登录 + 体验打磨

### Task 12: 抖音扫码登录（后端）
**Files:** Create `apps/core/douyin_qr.py`（复用 `apps/core/douyin_cdp.py` 的持久化 profile 与 export_cookies）；Modify `apps/api_login_qr.py`（加抖音三接口）、`apps/main.py`
**Interfaces:**
- `POST /api/login/douyin/qr -> {ok, session, image_data_url}`（启动/复用服务器浏览器打开抖音登录页，截图二维码）。
- `GET /api/login/douyin/qr/status?session= -> {status:"pending"|"success"|"expired", message}`（检测已登录→`export_cookies`→`set("douyin", ...)`）。
- `POST /api/login/douyin/cancel {session}`（关闭本次浏览器、清理态）。
- 服务器无可用 Chromium 时返回 `{ok:false, code:"no_browser"}`，前端提示「去电脑更新」。
**Steps:**
- [ ] 写失败测试 `tests/test_douyin_qr.py`：monkeypatch 浏览器层，验证 pending→success 落库、cancel 清理、无浏览器分支 `no_browser`（无 browser 环境自动 skip）。
- [ ] 失败 → 实现 → 通过。
- [ ] Commit。

### Task 13: 抖音扫码登录（前端）
**Files:** Modify `apps/web/src/AccountPage.tsx`、`apps/web/src/api.ts`
**Interfaces:** 抖音卡片「更新登录」→ POST qr → 显示二维码 → 轮询 status → valid；`no_browser` 显示「请在电脑端更新」。
**Steps:**
- [ ] 实现并接轮询/取消。
- [ ] 验证：`pnpm --dir apps/web build` 通过；有浏览器环境时真机扫码清单通过；无浏览器时降级提示正确。
- [ ] Commit。

### Task 14: 移动端详情体验打磨 + 端到端验收
**Files:** Modify `apps/web/src/styles.css`、`apps/web/src/App.tsx`（播放器吸顶、Tab 切换手感、问答输入区适配软键盘）；Create `docs/superpowers/plans/manual-test-mobile.md`（真机验收清单）
**Steps:**
- [ ] 打磨窄屏播放/字幕/问答/笔记交互；写出真机验收清单（安装、剪贴板生成、进度、推送、播放、问答、笔记、扫码登录）。
- [ ] 端到端：真实复制一条 B站链接和一条抖音链接 → 生成 → 收通知 → 打开详情播放 → 问答/笔记；`pnpm --dir apps/web build` 与 `python -m pytest -q` 全绿。
- [ ] Commit。

---

## 假设
- 服务器具备公网 IP；采用 DuckDNS 子域（用户已选）。
- 抖音扫码依赖服务器有可控 Chromium；无则该项降级（已在 Task 12 明确）。
- 前端不引入单测框架，前端验收 = `pnpm build` + 真机/DevTools 清单。
- `pywebpush`/`py-vapid` 可安装（需 `cryptography`，仓库已含）。
- VAPID 密钥由部署时一次性生成并写入 `VIDLEARN_VAPID_*`。

## 明确不做（本计划范围外）
- 字幕校准、收藏夹管理、系统设置高级项、本地大文件上传（保留桌面端）。
- 原生分享扩展、iOS 支持、多用户账号体系。

## 交付顺序与验收
- 按 P0→P1→P2 顺序；每个 Task 以「测试/验证通过 + commit」为完成标志。
- 整体验收：`python -m pytest -q` 全绿；`pnpm --dir apps/web build` 成功；手机 Chrome 打开 `https://<sub>.duckdns.org` 可「添加到主屏幕」，跑通 `manual-test-mobile.md` 全清单。
- 回滚：PWA/前端为增量改动，可 `git revert` 对应提交；HTTPS 与推送密钥为部署侧配置，可回退 Nginx/停用推送环境变量，不影响原桌面 Web。
