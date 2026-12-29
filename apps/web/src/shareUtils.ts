/** 分享链接纯逻辑：完整 URL 构建、有效期状态与复制结果文案（供分享面板与单测使用）。 */

export interface ShareLike {
  url: string;
  expires_at: number;
  revoked_at?: number | null;
}

export const SHARE_TTL_LABEL = "有效期 1 小时";
export const COPY_OK_MESSAGE = "分享链接已复制";
export const COPY_FAILED_MESSAGE = "复制失败，请手动复制链接";

/** 将后端返回的相对分享路径拼成完整可打开的 URL。 */
export function buildShareUrl(shareUrl: string, origin: string): string {
  try {
    return new URL(shareUrl, origin).href;
  } catch {
    return shareUrl;
  }
}

export type ShareState = "active" | "expired" | "revoked";

export function shareState(share: ShareLike, nowMs: number = Date.now()): ShareState {
  if (share.revoked_at !== null && share.revoked_at !== undefined) return "revoked";
  if (nowMs >= share.expires_at * 1000) return "expired";
  return "active";
}

export function shareStateLabel(share: ShareLike, nowMs: number = Date.now()): string {
  const st = shareState(share, nowMs);
  return st === "active" ? "有效" : st === "expired" ? "已过期" : "已撤销";
}

export function formatShareTime(unixSeconds: number): string {
  const d = new Date(unixSeconds * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function formatShareExpiry(share: Pick<ShareLike, "expires_at">): string {
  return `${SHARE_TTL_LABEL} · 过期时间 ${formatShareTime(share.expires_at)}`;
}

export interface CopyOutcome {
  ok: boolean;
  message: string;
}

export interface ClipboardLike {
  writeText?: (text: string) => Promise<void> | void;
}

/**
 * 复制分享链接，同时处理两类失败：navigator.clipboard 不存在、writeText 被拒绝。
 * 失败时返回明确的可见提示文案，由界面同时给出可选中文本框兜底。
 */
export async function copyShareUrl(
  text: string,
  clipboard?: ClipboardLike | null
): Promise<CopyOutcome> {
  if (!clipboard || typeof clipboard.writeText !== "function") {
    return { ok: false, message: COPY_FAILED_MESSAGE };
  }
  try {
    await clipboard.writeText(text);
    return { ok: true, message: COPY_OK_MESSAGE };
  } catch {
    return { ok: false, message: COPY_FAILED_MESSAGE };
  }
}
