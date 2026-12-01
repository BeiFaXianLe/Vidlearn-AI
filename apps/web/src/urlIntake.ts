// 从剪贴板/文本里识别 B站、抖音视频链接（仅识别，不联网）。
export type DetectedUrl = { platform: "bilibili" | "douyin"; url: string };

const RE_BILI =
  /https?:\/\/(?:[a-z0-9-]+\.)?(?:bilibili\.com\/video\/[Bb][Vv][0-9A-Za-z]+|b23\.tv\/[0-9A-Za-z]+|bili2233\.cn\/[0-9A-Za-z]+)/i;
const RE_DOUYIN =
  /https?:\/\/(?:v\.douyin\.com\/[0-9A-Za-z_-]+|www\.douyin\.com\/video\/[0-9]+|v\.iesdouyin\.com\/share\/video\/[0-9]+)/i;

export function detectVideoUrl(text: string): DetectedUrl | null {
  if (!text) return null;
  const t = text.trim();
  const b = t.match(RE_BILI);
  if (b) return { platform: "bilibili", url: b[0] };
  const d = t.match(RE_DOUYIN);
  if (d) return { platform: "douyin", url: d[0] };
  return null;
}
