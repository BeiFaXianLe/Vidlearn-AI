"""Offline decision examples. Inputs are simulated, already extracted facts."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Skill:
    action: str
    condition: str
    level: str


@dataclass(frozen=True)
class Segment:
    start: int
    end: int
    skills: tuple[Skill, ...]


def guide(segments, confirmed, goals, *, complete):
    picks = []
    for part in segments:
        if not part.skills or not 0 <= part.start < part.end:
            complete = False
            continue
        if any(not all((s.action, s.condition, s.level)) for s in part.skills):
            complete = False
            continue
        targets = [s for s in part.skills if s in goals]
        unseen = [s for s in part.skills if s not in confirmed]
        if targets or unseen:
            picks.append((0 if targets else 1, part.start, part.end, targets or unseen))
    picks.sort(key=lambda row: row[:3])
    if not segments or not complete:
        return "分析不完整，保留全文", picks
    return ("先看这些片段" if picks else "大多已会"), picks


def duration(picks):
    total = last = 0
    for _, start, end, _ in sorted(picks, key=lambda row: row[1]):
        total += max(0, end - max(last, start))
        last = max(last, end)
    return total


def stamp(seconds):
    return f"{seconds // 60:02}:{seconds % 60:02}"


if __name__ == "__main__":
    basic = Skill("复制分享链接", "HTTPS", "实现")
    denied = Skill("复制分享链接", "权限拒绝", "排错")
    fallback = Skill("复制分享链接", "HTTP 下缺少剪贴板接口", "排错")
    intro = [Segment(0, 420, (basic,)), Segment(420, 730, (denied,))]
    mixed = intro + [Segment(730, 772, (denied, fallback)), Segment(772, 1080, (basic,))]
    known = {basic, denied}
    examples = [
        ("只有项目名", intro, set(), set(), True, 730),
        ("确认基础经验", intro, known, set(), True, 0),
        ("综合课", mixed, known, {fallback}, True, 42),
        ("确认回退做法", mixed, known | {fallback}, set(), True, 0),
        ("撤销确认", mixed, known, set(), True, 42),
        ("主动复习", mixed, known | {fallback}, {fallback}, True, 42),
        ("末尾未分析", intro, known, set(), False, 0),
        ("无字幕", [], known, set(), False, 0),
        ("重叠片段", mixed + [Segment(750, 790, (fallback,))], known, set(), True, 60),
    ]
    for label, parts, confirmed, goals, complete, expected in examples:
        status, picks = guide(parts, confirmed, goals, complete=complete)
        assert duration(picks) == expected, label
        assert (status == "大多已会") == (complete and expected == 0), label
        print(label, status, f"{expected} 秒" if picks else "")
        for priority, start, end, skills in picks:
            print(" ", stamp(start), "-", stamp(end), "目标" if priority == 0 else "待看",
                  "、".join(s.condition for s in skills))
