/**
 * 抖音收藏夹「加载更多」合并逻辑的直接单测（Node 内置 node:test，无第三方依赖）。
 *
 * 运行：cd apps/web && pnpm test（等价于 node --test tests/）
 */
import test from "node:test";
import assert from "node:assert/strict";

import { DY_INITIAL_STATE, mergeDyPage } from "../src/douyinFavPaging.ts";

function page(ids: string[], cursor: number, hasMore: boolean) {
  return {
    ok: true,
    items: ids.map((id) => ({ aweme_id: id, title: `视频${id}` })),
    cursor,
    has_more: hasMore,
  };
}

test("首屏（cursor=0）重置列表并前进游标", () => {
  const st = mergeDyPage(
    { items: [{ aweme_id: "old" }], cursor: 7, hasMore: true },
    page(["1", "2"], 1, true),
    0,
  );
  assert.deepEqual(st.items.map((x) => x.aweme_id), ["1", "2"]);
  assert.equal(st.cursor, 1);
  assert.equal(st.hasMore, true);
});

test("加载更多：与已有条目重叠时按 aweme_id 去重", () => {
  const first = mergeDyPage(DY_INITIAL_STATE, page(["1", "2"], 1, true), 0);
  const second = mergeDyPage(first, page(["2", "3"], 2, true), 1);
  assert.deepEqual(second.items.map((x) => x.aweme_id), ["1", "2", "3"]);
  assert.equal(second.cursor, 2);
  assert.equal(second.hasMore, true);
});

test("空页：不再有更多，避免原地打转", () => {
  const first = mergeDyPage(DY_INITIAL_STATE, page(["1"], 1, true), 0);
  const second = mergeDyPage(first, page([], 2, true), 1);
  assert.deepEqual(second.items.map((x) => x.aweme_id), ["1"]);
  assert.equal(second.hasMore, false);
});

test("整页都是重复条目：同样收口", () => {
  const first = mergeDyPage(DY_INITIAL_STATE, page(["1", "2"], 1, true), 0);
  const second = mergeDyPage(first, page(["1", "2"], 2, true), 1);
  assert.equal(second.items.length, 2);
  assert.equal(second.hasMore, false);
});

test("后端没给可推进的 cursor 时按 cursor+1 前进", () => {
  const st = mergeDyPage(DY_INITIAL_STATE, { items: [{ aweme_id: "1" }] }, 3);
  assert.equal(st.cursor, 4);
});

test("无效条目（缺少 aweme_id）不入列", () => {
  const st = mergeDyPage(
    DY_INITIAL_STATE,
    { items: [{ aweme_id: "1" }, {}, { title: "无 id" } as any], cursor: 1, has_more: true },
    0,
  );
  assert.deepEqual(st.items.map((x) => x.aweme_id), ["1"]);
});

test("连续点击到底：不重复追加首屏，也不会无限翻页", () => {
  const pages: Record<number, ReturnType<typeof page>> = {
    0: page(["1", "2"], 1, true),
    1: page(["2", "3"], 2, true),
    2: page(["3"], 3, true), // 后端仍说 has_more，但整页重复 => 收口
  };
  let st = DY_INITIAL_STATE;
  let cursor = 0;
  let clicks = 0;
  while (clicks < 10) {
    const res = pages[cursor] ?? { items: [], cursor, has_more: false };
    st = mergeDyPage(st, res, cursor);
    clicks += 1;
    if (!st.hasMore) break;
    cursor = st.cursor;
  }
  assert.deepEqual(st.items.map((x) => x.aweme_id), ["1", "2", "3"]);
  assert.equal(clicks, 3);
  assert.equal(st.hasMore, false);
});
