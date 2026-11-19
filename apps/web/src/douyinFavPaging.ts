/**
 * 抖音收藏夹「加载更多」的合并逻辑（纯函数，方便直接单测）。
 *
 * 背景：`GET /api/douyin/fav/items` 的 `cursor` 是后端的不透明页码游标，
 * 同一屏可能因为重试/重绘被重复返回，所以追加时一定要按 aweme_id 去重；
 * 空页或没有新条目时必须收口，否则「加载更多」会原地打转。
 */

export type DyItem = { aweme_id?: string } & Record<string, any>;

export type DyPageResult = {
  ok?: boolean;
  items?: DyItem[];
  cursor?: number;
  has_more?: boolean;
};

export type DyListState = {
  items: DyItem[];
  cursor: number;
  hasMore: boolean;
};

export const DY_INITIAL_STATE: DyListState = { items: [], cursor: 0, hasMore: false };

/**
 * 把一页接口响应合并进列表。
 *
 * - `cursor === 0` 表示首屏：清空列表重建，避免切换收藏夹后残留上一个夹的内容；
 * - 其余情况追加，并跳过已存在的 aweme_id；
 * - `hasMore` 只有「后端说还有」且「本次确实新增了条目」时才为真。
 */
export function mergeDyPage(state: DyListState, res: DyPageResult, cursor: number): DyListState {
  const base = cursor === 0 ? [] : state.items;
  const seen = new Set<string>();
  for (const it of base) {
    if (it && it.aweme_id) seen.add(String(it.aweme_id));
  }
  const merged: DyItem[] = [...base];
  let added = 0;
  for (const it of (Array.isArray(res.items) ? res.items : [])) {
    if (!it || !it.aweme_id) continue;
    const id = String(it.aweme_id);
    if (seen.has(id)) continue;
    seen.add(id);
    merged.push(it);
    added += 1;
  }
  // cursor 是后端的不透明页码游标，正常情况下原样前进一页
  const next = (typeof res.cursor === "number" && res.cursor > cursor) ? res.cursor : cursor + 1;
  return {
    items: merged,
    cursor: next,
    hasMore: !!res.has_more && added > 0,
  };
}
