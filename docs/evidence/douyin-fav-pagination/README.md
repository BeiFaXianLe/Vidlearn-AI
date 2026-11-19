# 抖音收藏夹「加载更多」分页修复（issue #3）验证记录

> 工作树：`feat-douyin-fav-pagination`（子工作树）
> 参考实现：未合并 PR #4（`origin/agent/fix-douyin-fav-pagination-73ca6f538b15`，commit e0dfcb6）
> 本文是**证据记录**：命令、输出、边界说明。截图类证据见同目录（本次未生成：本机无登录态、未安装 playwright）。

## 1. 问题与根因

`GET /api/douyin/fav/items?collects_id=..&cursor=..` 的 `cursor` 此前被原样忽略：
`fetch_collect_videos` 只打开收藏夹页面、拦截**首屏**那一条 `collects/video/list` 响应，
于是无论前端传什么 cursor，返回的都是第一屏，前端再把它追加到列表尾部 ——
「加载更多」表现为「只读首屏 + 重复追加首屏」。

根因在抖音侧：`collects/video/list` 需要 a_bogus 运行时签名，裸 HTTP 既无法指定
cursor，也会被 403。所以分页只能由页面自己在滚动到底部时发起，再截获对应 JSON。

## 2. 修复方案

### 后端 `apps/core/douyin_browser.py`

- `fetch_collect_videos(collects_id, cursor=0, ...)`：`cursor` 改为**页码游标**（0 起，对外仍是 int），
  打开收藏夹页后逐屏滚动，由页面自己触发 `collects/video/list`，按出现顺序截获各页 JSON，
  返回第 `cursor` 页；返回的 `cursor` 指向下一页。
- 新增 `_open_collect_videos_pages()`：滚动 + 拦截多页。为判定 `has_more`，拿到目标页后会
  **多滚一屏**；页面自报 `has_more=false` 或滚动不再产生新响应即停止。
- 越界/到底：`page_index >= len(pages)` → `{"items": [], "has_more": False, "cursor": page_index}`，
  **绝不重复返回首屏**。
- 本页没有任何有效条目时 `has_more` 强制为 False，避免「没有新数据却继续翻页」的空转。
- `count` 的语义在 docstring 中写清：**不生效**（页大小由抖音服务端决定），仅保留参数兼容既有调用。
- 新增小工具：`_cursor_page_index()`（cursor 归一化，历史 `max_cursor` 时间戳/负数/非法值回退第 0 页）、
  `_page_signature()`（同一页被重复拦截时按指纹去重）、`_scroll_to_bottom()`（同时处理 window 与内部滚动容器，补 wheel 兜底）。
- 滚动阶段有总时长预算（`max(20s, timeout_ms*2)`），异常大页码不会长时间占用浏览器。

### 前端 `apps/web/src/App.tsx`（`openDyFolder`）

- 「加载更多」追加时按 `aweme_id` 去重（`Set` + 已并入条目计数），抖音重复返回同一屏也不会重复入列。
- `has_more = 后端 has_more && 本次确有新增条目`：空页或全重复时收口，按钮消失，不再原地打转。
- `cursor` 视为后端的不透明页码原样前进（`r.cursor` 非前进时回退 `cursor + 1`）。

### 与 PR #4 的取舍

采纳：页码游标 + 滚动触发分页 + 前端 `aweme_id` 去重（方向正确）。

修正（不盲抄）：

1. 旧版 `_append` 对「前三个 aweme_id 为空」的页**不去重**，末尾空页会被记成多页，虚增页数；
   现在指纹去重对所有页生效。
2. 旧版 `has_more = len(pages) > page_index+1 or 本页 has_more`：当本页解析不出任何有效条目
   （视频全失效）时仍报 True，前端会拿不到新数据却继续翻页；现在空页直接收口。
3. 旧版只 `window.scrollTo` + 派发 window scroll，抖音收藏页用内部滚动容器时可能不触发下一页；
   现在遍历可滚动容器并补一次 `mouse.wheel`。
4. 旧版 cursor 归一化写在一行表达式里（`isinstance(cursor, int)`，字符串游标会误判），
   抽成 `_cursor_page_index()` 并加下界/上界校验。
5. 旧版说 `count` 是「接口分页提示」，实际不生效；docstring 改为如实说明。
6. 旧版没有滚动时长上限，异常 cursor 最多滚 1000+ 屏；现在有总预算兜底。

## 3. 契约（未变）

- `GET /api/douyin/fav/folders`、`GET /api/douyin/fav/items` 的路径/参数/返回结构
  `{ok, collects_id, cursor, has_more, items}` 不变，`cursor` 仍是 int。
- 错误码 `need_login / blocked / internal` 不变（`fetch_collect_videos` 一页都没截到时仍抛 `need_login`）。
- `apps/api_s2.py`、`apps/adapters/douyin.py`、依赖清单、数据库 schema 均未改动。

## 4. 验证记录

### 4.1 分页单测（全绿）

```
> python -m pytest tests/test_douyin_fav.py -q
........................  [100%]
24 passed, 1 warning in 1.00s
```

覆盖点（`tests/test_douyin_fav.py`）：

| 用例 | 覆盖 |
| --- | --- |
| `test_fetch_collect_videos_page0` | 第 0 页内容 + cursor→1 + has_more=True |
| `test_fetch_collect_videos_page1` | 第 1 页返回第二屏（不是首屏）、末页 has_more=False |
| `test_fetch_collect_videos_out_of_range_returns_empty` | 越界页：空 items + has_more=False，cursor 仍为 int |
| `test_load_more_loop_never_repeats_first_screen` | 模拟连续点「加载更多」：ids 不重复、两轮到底 |
| `test_fetch_collect_videos_has_more_via_next_page` | 本页缺 has_more 但已截到后续页 → True |
| `test_fetch_collect_videos_empty_page_no_spin` | 空页即使 has_more=True 也收口 |
| `test_fetch_collect_videos_trusts_payload_has_more` | 只截到本页、本页自报 True → 允许继续 |
| `test_fetch_collect_videos_need_login` | 一页都没截到 → `need_login` |
| `test_cursor_page_index_normalizes` | 时间戳/负数/字符串/None 归一 |
| `test_page_signature_dedupes_same_page` | 重复页指纹一致 |
| `test_fetch_collect_videos_legacy_timestamp_cursor` | 旧 max_cursor 时间戳回退第 0 页 |
| `test_douyin_fav_items_endpoint_pagination_contract` | 接口透传 cursor/count + 返回结构不变 |
| `test_douyin_fav_items_endpoint_blocked_passthrough` | blocked 错误码透传 |

解析层既有用例（folders/videos 解析、适配器错误映射、folders 接口）全部保留且未改动。

### 4.2 前端合并逻辑等价验证

把 `openDyFolder` 的合并算法原样复刻成脚本跑一遍（不是单元测试，是行为佐证）：
服务端 3 页，第 2 页故意与首屏重叠 `[2,3]`，第 3 页全重复 `[3]`：

```
click#1 cursor=0 -> ids=[1,2] added=2 hasMore=true next=1
click#2 cursor=1 -> ids=[1,2,3] added=1 hasMore=true next=2
click#3 cursor=2 -> ids=[1,2,3] added=0 hasMore=false next=3
RESULT ids=["1","2","3"] clicks=3 dupes=0
```

即：重叠条目不会重复入列，全重复页会立即收口。

### 4.3 全量回归

```
> python -m pytest tests/ -q
6 failed, 325 passed, 1 warning in 30.73s
```

6 个失败与本改动无关，且**在未改动的基线上同样失败**（改动前跑同一命令：`6 failed, 312 passed in 600.62s`，
失败集合完全一致，325-312=13 即本次新增用例数）：

| 用例 | 原因 |
| --- | --- |
| `test_calibration.py::test_fuzzy_pinyin_fixes_jinzhou_and_jingzhou` | 本机拼音/校准依赖缺失 |
| `test_calibration.py::test_calibrate_endpoint_creates_corrected_track` | 同上 |
| `test_s1.py::test_check_environment_runs` | 环境要求 python>=3.12,<3.13，本机 3.14.3 |
| `test_s4_captions.py::test_asr_status_reports_model_readiness` | faster-whisper 模型/依赖不可用 |
| `test_textnorm.py::test_to_simplified_converts_traditional` | opencc/控制台编码（乱码） |
| `test_textnorm.py::test_simplify_cues_keeps_timestamps` | 同上 |

### 4.4 前端构建

```
> cd apps/web && pnpm install --ignore-scripts   # 首次安装（见下方说明）
Done in 462ms using pnpm v11.10.0               # EXIT=0
> pnpm build
vite v5.4.2 building for production...
✓ 33 modules transformed.
dist/index.html                   0.41 kB │ gzip:  0.32 kB
dist/assets/index-B4nVu5hh.css   32.55 kB │ gzip:  7.44 kB
dist/assets/index-B1dlCwi2.js   218.11 kB │ gzip: 69.39 kB
✓ built in 585ms                                # EXIT=0
```

`pnpm install` 的环境说明（**仓库既有问题，与本改动无关**）：本机 pnpm 为 11.10，
仓库里 `apps/web/pnpm-workspace.yaml` 是 pnpm 生成的占位符：

```yaml
allowBuilds:
  esbuild: set this to true or false
```

pnpm 11 不再读 `package.json` 的 `pnpm.onlyBuiltDependencies`，因此**全新安装**会以
`ERR_PNPM_IGNORED_BUILDS`（esbuild@0.21.3 构建脚本未批准）退出 1；用
`pnpm install --ignore-scripts` 安装即可（esbuild 的可执行文件来自平台包
`@esbuild/win32-x64`，构建本身不需要其 postinstall），随后 `pnpm install` / `pnpm build`
均退出 0。未改动该配置文件（不在本任务允许范围内）。

## 5. 如何验证「加载更多」真的翻页且不重复追加

### 有登录态的真实环境

1. 启动服务，打开「导入 → 抖音收藏」，选一个收藏数 > 20 的收藏夹；
2. 首屏（第 0 页）出现后点「加载更多」：
   - 列表长度增加、内容与原首屏**不重叠**（第 1 页）；
   - 再点一次，继续增长到第 2 页；
   - 到收藏夹末尾时「加载更多」按钮消失（`has_more=false`），不会再出现重复条目。
3. 浏览器开发者工具 Network 里可见每次点击会由页面自己发出新的
   `collects/video/list` 请求（cursor 递增），说明是**真的翻页**而非复用首屏。

### 无登录态的离线验证（本机即此情况）

本机 Python 环境未安装 playwright，也没有抖音登录态，无法跑真实浏览器链路；
因此用单测在 `_open_collect_videos_pages` 这一层打桩（返回构造好的多页 JSON），
覆盖「第 0 页 / 第 1 页 / 越界页 / 重复页 / 空页 / need_login / 旧时间戳游标 / 接口契约」
与「连续点击循环不重复首屏」，并单独复刻前端合并算法验证去重与收口（见 4.2）。

未覆盖的部分（需要真实登录态才能验证）：滚动是否能在抖音当前页面结构下稳定触发下一页、
每页实际条数。若真实环境出现「点一次加载更多仍返回首屏」，应检查 `_scroll_to_bottom`
是否需要适应该页面的滚动容器（当前已覆盖 window、内部滚动容器与 wheel 三种触发方式）。
