"""In-memory contract examples only. No network, disk storage, or real user data."""
from demo import Segment, Skill, guide


def focus(parts, question, match=None):
    candidates = {skill for part in parts for skill in part.skills}
    confirmed, goals = set(), set()
    if match:
        try:
            states = match(candidates)
        except (TimeoutError, ConnectionError, PermissionError):
            states = {}
        confirmed = {s for s in candidates if states.get(s) == "confirmed"}
        goals = {s for s in candidates if states.get(s) == "review"}
    if not match or not (confirmed or goals):
        if not question:
            return "请输入本次问题"
        return [p.start for p in parts if question in p.skills]
    return guide(parts, confirmed, goals | ({question} if question else set()), complete=True)[0]


def simulate(parts, *, panels, capabilities, grant=False, question=None):
    views = {}
    for name, render in panels.items():
        try:
            views[name] = render(parts, question, capabilities.get("match.v1") if grant else None)
        except (TimeoutError, ConnectionError):
            continue
    return views


if __name__ == "__main__":
    skill = Skill("导出", "本地文件", "实现")
    parts = [Segment(15, 25, (skill,))]
    calls = []

    def match(candidates):
        calls.append(candidates)
        return {skill: "confirmed"}

    def offline(*args):
        raise TimeoutError()

    kb = {"knowledge": lambda *_: "项目"}
    player = {"focus": focus}
    both = kb | player
    cap = {"match.v1": match}
    assert simulate(parts, panels={}, capabilities={}) == {}
    assert simulate(parts, panels=kb, capabilities=cap) == {"knowledge": "项目"}
    assert simulate(parts, panels=player, capabilities={}, question=skill) == {"focus": [15]}
    assert simulate(parts, panels=both, capabilities=cap)["focus"] == "请输入本次问题"
    assert not calls
    assert simulate(parts, panels=both, capabilities=cap, grant=True)["focus"] == "大多已会"
    assert simulate(parts, panels=both, capabilities=cap, grant=False, question=skill)["focus"] == [15]
    assert calls == [{skill}]
    assert simulate(parts, panels=both, capabilities={"match.v1": offline},
                    grant=True, question=skill)["focus"] == [15]
    assert simulate(parts, panels=kb | {"focus": offline}, capabilities=cap) == {"knowledge": "项目"}
    print("PASS: core only, knowledge only, focus only, denied, linked, revoked, match timeout, panel timeout")
