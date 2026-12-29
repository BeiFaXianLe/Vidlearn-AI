"""Offline, literal subtitle search. No persistent profile or media access."""
import json
import re
import sys


def searchable(cues):
    seen = set()
    for cue in cues:
        text = cue["text"].strip()
        start = cue["start_ms"]
        if text and 0 <= start < cue["end_ms"] and (start, text) not in seen:
            seen.add((start, text))
            yield start, text


def search(request):
    cues = list(searchable(request["cues"]))
    if not cues:
        return {"message": "没有可定位的字幕。请先导入或转写字幕。", "rows": []}
    linked = "matches" in request
    matches = request.get("matches", {})
    terms = set(re.findall(r"[^\s,，、]+", request["values"].get("query", "").casefold()))
    if len(terms) > 20:
        return {"message": "请将关键词缩减至 20 个以内。", "rows": []}
    if not terms and not linked:
        return {"message": "请输入关键词。连接已授权的知识库后，也可以按学习目标查找。", "rows": []}

    results = []
    for start, text in cues:
        state = matches.get(text)
        lower = text.casefold()
        hits = sum(term in lower for term in terms)
        if terms and not hits:
            continue
        if not terms and state != "review":
            continue
        rank = {"review": 0, "confirmed": 2}.get(state, 1)
        label = {"review": "学习目标", "confirmed": "已确认原句"}.get(state, "关键词")
        sample = text if len(text) <= 500 else text[:499] + "…"
        results.append((rank, -hits, start, f"{label} · {sample}"))
    results.sort()
    rows = [{"start_ms": start, "text": label} for _, _, start, label in results[:100]]
    if not rows:
        message = "未找到匹配字幕，可尝试更短的关键词。" if terms else "未命中学习目标，可输入关键词查找。"
    else:
        message = f"找到 {len(results)} 处字幕。"
        if len(results) > 100:
            message += "仅显示前 100 处，请缩小搜索范围。"
    if linked and (len({text for _, text in cues}) > 5000 or any(len(t) > 500 for _, t in cues)):
        message += "部分字幕未与知识库匹配。"
    message += "仅按字幕字面查找，建议保留完整视频。"
    return {"message": message, "rows": rows}


def main(request):
    if request["action"] == "_candidates":
        unique = dict.fromkeys(text for _, text in searchable(request["cues"]) if len(text) <= 500)
        return {"candidates": list(unique)[:5000]}
    if request["action"] == "search":
        return search(request)
    raise ValueError("Unknown action")


if __name__ == "__main__":
    result = main(json.load(sys.stdin.buffer))
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))
