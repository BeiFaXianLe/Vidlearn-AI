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

- `fetch_collect_videos(collects_id, cursor=0, ...)`：`cursor` 是**页码游标**（0 起，对外仍是 int），
  打开收藏夹页后逐屏滚动，由页面自己触发 `collects/video/list`，返回第 `cursor` 页；
  返回的 `cursor` 指向下一页。
- **页映射按响应游标链建立**（P0）：每个拦截到的响应记录「请求本页时用的 cursor」
  （从 `response.request.url` 的 `cursor` / `max_cursor` 参数解析），再从首屏（cursor=0）
  出发用响应里的 `cursor`/`max_cursor` 逐页串成 `page_index -> 页响应`。**不依赖响应到达顺序**，
  乱序、重试重复返回都不会打乱页序；同一 key 的重复响应按指纹去重，只保留内容更全的一条。
  仅当响应完全给不出可推进的 cursor（字段缺失或指回已用过的页）时，才退化为按到达顺序补齐。
- **`has_more` 必须被证实**（P0）：只有「确实截获到下一页、且下一页有可解析条目」才为真；
  页面自报的 `has_more` 只当作"继续滚动"的提示，不再直接透传给前端。
- **认不出的游标不回退首屏**（P2）：`_cursor_page_index()` 对负数/越界/历史 max_cursor
  时间戳/非数字返回 `None`，此时直接返回 `{"items": [], "has_more": False, "cursor": 0}`
  且 **不打开浏览器**；只有合法页码才继续分页。
- **资源释放放进 finally**（P1）：`_open_collect_videos_pages` 与 `_open_collect_page`
  在 `ctx`/`browser` 创建成功后就进入 `try ... finally`，正常返回、异常退出、关闭自身报错
  都会分别 `close()` 并吞掉关闭异常；预期外异常收敛成 `DouyinResolveError("internal")`，
  不再泄成 500。
- **指纹加强**（P2）：`_page_signature()` 现在包含页游标、`has_more`、**整页 aweme_id 列表**
  与响应体 sha256，避免"前 3 条相同"式碰撞；无 cursor 的响应也有 body 哈希兜底。
- `count` 的语义：**不生效**（页大小由抖音服务端决定），在 `fetch_collect_videos`、
  适配器 `fetch_fav_items` 的 docstring 中写明（P3，仅文档，签名不变）。
- 滚动阶段仍有总时长预算（`max(20s, timeout_ms*2)`），异常大页码不会长时间占用浏览器。

### 前端 `apps/web/src/App.tsx` + 新增 `apps/web/src/douyinFavPaging.ts`

- 合并逻辑抽成纯函数 `mergeDyPage()`（无第三方依赖），`openDyFolder` 只负责调用：
  首屏（cursor=0）重置列表，追加时按 `aweme_id` 去重；
  `hasMore = 后端 has_more && 本次确有新增条目`，空页/全重复页立即收口。
- 新增 Node 内置 `node:test` 单测直接覆盖该纯函数（`apps/web/tests/douyinFavPaging.test.ts`），
  `package.json` 增加 `"test": "node --test tests/douyinFavPaging.test.ts"`（不新增依赖）。

### 与 PR #4 的取舍

采纳：页码游标 + 滚动触发分页 + 前端 `aweme_id` 去重（方向正确）。

修正：空页不再误报 `has_more`；重复页去重改为按「页游标 + 全量指纹」；滚动同时覆盖
window、内部滚动容器与 mouse wheel；cursor 归一化抽成函数（认不出则收口而非回退首屏）；
滚动有总时长预算；`count` 说明改为如实描述。

## 3. 契约（未变）

- `GET /api/douyin/fav/folders`、`GET /api/douyin/fav/items` 的路径/参数/返回结构
  `{ok, collects_id, cursor, has_more, items}` 不变，`cursor` 仍是 int。
- 错误码 `need_login / blocked / internal` 不变（一页都没截到仍是 `need_login`，
  启动失败/预期外异常是 `internal`）。
- `apps/api_s2.py`、依赖清单、数据库 schema 均未改动；`apps/adapters/douyin.py` 仅改
  `fetch_fav_items` 的 docstring（补充 cursor/count 语义），方法签名未变。

## 4. 验证记录

### 4.1 后端单测（全绿）

```
> python -m pytest tests/test_douyin_fav.py -q
...................................  [100%]
35 passed, 1 warning in 3.45s
```

覆盖点（`tests/test_douyin_fav.py`）：

| 用例 | 覆盖 |
| --- | --- |
| `test_fetch_collect_videos_page0` | 第 0 页内容 + cursor→1 + has_more=True |
| `test_fetch_collect_videos_page1` | 第 1 页返回第二屏（不是首屏）、末页 has_more=False |
| `test_fetch_collect_videos_deep_page_maps_correctly` | 深层页（cursor=2）取第三屏，不退回首屏 |
| `test_fetch_collect_videos_out_of_range_returns_empty` | 越界页：空 items + has_more=False |
| `test_load_more_loop_never_repeats_first_screen` | 连续点「加载更多」ids 不重复、两轮到底 |
| `test_fetch_collect_videos_requires_confirmed_next_page` | 只截到本页时 has_more 必须 False（P0） |
| `test_fetch_collect_videos_empty_page_no_spin` | 空页即使自报 has_more=True 也收口 |
| `test_fetch_collect_videos_has_more_via_next_page` | 已截到下一页且其有内容 → True |
| `test_fetch_collect_videos_need_login` | 一页都没截到 → `need_login` |
| `test_fetch_collect_videos_legacy_timestamp_cursor` | 时间戳游标 → 空页且不打开浏览器（P2） |
| `test_cursor_page_index_normalizes` | 负数/越界/None/非数字/bool → None（P2） |
| `test_page_signature_includes_all_ids_and_body_hash` | 全量 id + body 哈希，无 cursor 也稳定（P2） |
| `test_pages_from_entries_orders_by_cursor_not_arrival` | 响应乱序仍按游标排页（P0） |
| `test_pages_from_entries_dedupes_duplicate_response` | 同页重复返回只算一页（P0） |
| `test_pages_from_entries_ignores_unlinked_response` | 孤立响应不插进页序（P0） |
| `test_pages_from_entries_fallback_when_cursor_stalls` | cursor 不推进时按到达顺序兜底 |
| `test_pages_from_entries_waits_for_cursor_page_not_out_of_order` | cursor"还没到"时不用乱序响应占位（P0） |
| `test_request_cursor_parsing` | 从请求 URL 解析 cursor / max_cursor / 缺省 0 |
| `test_replay_out_of_order_and_duplicate_responses` | 假 Playwright 回放乱序+重复，页序正确且资源释放（P0/P1） |
| `test_replay_releases_resources_on_unexpected_error` | 页面处理异常 → internal 且 ctx/browser 都关闭（P1） |
| `test_replay_scroll_failure_still_releases` | 滚动异常后仍收口并释放（P1） |
| `test_replay_close_error_is_swallowed` | close 自身报错被吞掉，不影响结果（P1） |
| `test_douyin_fav_items_endpoint_pagination_contract` | 接口透传 cursor/count + 返回结构不变 |
| `test_douyin_fav_items_endpoint_blocked_passthrough` | blocked 错误码透传 |

解析层既有用例（folders/videos 解析、适配器错误映射、folders 接口）全部保留且未改动。

### 4.2 前端单测（node:test，无新增依赖）

```
> cd apps/web && pnpm test
$ node --test tests/douyinFavPaging.test.ts
✔ 首屏（cursor=0）重置列表并前进游标
✔ 加载更多：与已有条目重叠时按 aweme_id 去重
✔ 空页：不再有更多，避免原地打转
✔ 整页都是重复条目：同样收口
✔ 后端没给可推进的 cursor 时按 cursor+1 前进
✔ 无效条目（缺少 aweme_id）不入列
✔ 连续点击到底：不重复追加首屏，也不会无限翻页
ℹ tests 7   ℹ pass 7   ℹ fail 0
```

### 4.3 全量回归

```
> python -m pytest tests/ -q
6 failed, 336 passed, 1 warning in 31.18s
```

6 个失败与本改动无关，且**在未改动基线上同样失败**（同一分支上一个提交 feb8ac2 跑同一命令：
`6 failed, 325 passed in 30.73s`，失败集合完全一致；336-325=11 即本次新增用例数）：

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
> cd apps/web && pnpm build
vite v5.4.2 building for production...
✓ 34 modules transformed.
dist/index.html                   0.41 kB │ gzip:  0.32 kB
dist/assets/index-B4nVu5hh.css   32.55 kB │ gzip:  7.44 kB
dist/assets/index-Dl4dRqNI.js   218.30 kB │ gzip: 69.48 kB
✓ built in 566ms                                # EXIT=0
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
3. 开发者工具 Network 里可见每次点击都由页面自己发出新的 `collects/video/list`
   请求（携带递增的 cursor），说明是**真的翻页**而非复用首屏。

### 无登录态的离线验证（本机即此情况）

本机 Python 环境未安装 playwright，也没有抖音登录态，无法跑真实浏览器链路。覆盖方式：

1. 纯函数层：`_pages_from_entries` / `_request_cursor` / `_page_signature` 直接喂合成响应，
   覆盖乱序、重试重复、孤立响应、cursor 不推进等 P0 场景；
2. 回放层：用假 Playwright（`sys.modules` 注入）跑完整 `_open_collect_videos_pages`，
   覆盖乱序+重复回放、异常路径资源释放（断言 `ctx.close`/`browser.close` 被调用）、
   滚动异常、close 报错；
3. 前端：`mergeDyPage` 纯函数单测覆盖首屏重置、重叠去重、空页/全重复收口、连续点击到底。

未覆盖的部分（需要真实登录态）：抖音当前页面结构下滚动能否稳定触发下一页、每页实际条数，
以及真实响应里 `cursor` 字段是否就是"下一页请求游标"（若不是，会命中 `_pages_from_entries`
的兜底分支：按到达顺序补齐）。若线上出现「点一次加载更多仍返回首屏」，先看
`_scroll_to_bottom` 是否需要适应该页面的滚动容器，再看响应 cursor 链是否建立。
