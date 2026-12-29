"""Local, single-instance project notes and explicit learning decisions."""
import json
import sqlite3
import sys
import uuid
from contextlib import closing
from pathlib import Path


LABELS = {"project": "项目", "skill": "确认掌握", "goal": "想学或复习"}


def match(db, candidates):
    confirmed = set()
    goals = set()
    for kind, text in db.execute("SELECT kind, text FROM records WHERE kind IN ('skill','goal')"):
        if kind == "skill":
            confirmed.add(text)
        else:
            goals.add(text.casefold())
    matches = {}
    for candidate in candidates:
        if not candidate.strip():
            continue
        lower = candidate.casefold()
        if any(goal in lower for goal in goals):
            matches[candidate] = "review"
        elif candidate.strip() in confirmed:
            matches[candidate] = "confirmed"
    return {"matches": matches}


def records(db, values):
    query = values.get("filter", "").strip()
    items = {key: values.get(key, "").strip() for key in LABELS}
    project = items["project"]
    message = ""
    if "remove_id" in values:
        removed = db.execute(
            "DELETE FROM records WHERE id=? OR project IN "
            "(SELECT text FROM records WHERE id=? AND kind='project')",
            (values["remove_id"], values["remove_id"]),
        ).rowcount
        message = f"已移除 {removed} 条记录。" if removed else "记录已移除。"
    elif any(items.values()):
        if query:
            return {"message": "查询时请清空前三项。本次未写入。", "keep_input": True, "rows": []}
        if any(len(text) > 500 for text in items.values()):
            return {"message": "每一项请控制在 500 字以内。本次未写入。", "keep_input": True, "rows": []}
        for kind, text in items.items():
            if not text:
                continue
            db.execute(
                "INSERT INTO records(id, kind, text, project) VALUES(?,?,?,?) "
                "ON CONFLICT(kind, text, project) DO NOTHING",
                (uuid.uuid4().hex, kind, text, "" if kind == "project" else project),
            )
        message = "已保存，重复记录只保留一份。"

    rows = []
    for key, kind, text, context in db.execute(
        "SELECT id, kind, text, project FROM records ORDER BY rowid DESC"
    ):
        if query and query.casefold() not in (text + " " + context).casefold():
            continue
        if len(rows) == 100:
            message += "仅显示最近 100 条，可输入更具体的查询词。"
            break
        label = f"{LABELS[kind]} · {text}"
        if context:
            label += f"（项目 · {context}）"
        row = {"text": label, "remove_id": key}
        if kind == "project":
            row["confirm"] = "删除此项目及关联的全部做法和学习目标？其他项目不受影响。"
        rows.append(row)
    if not rows:
        message += "没有匹配记录。" if query else "可以先记录一个项目，只有明确确认的做法才标记为已掌握。"
    else:
        message += "移除项目将同时移除该项目下的做法和目标。"
    return {"message": message, "rows": rows}


def main(request):
    path = Path(request["data_dir"]) / "knowledge.sqlite3"
    if path.resolve() != path:
        raise ValueError("Unexpected storage path")
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1):
            raise ValueError("Unsupported data version")
        if not version:
            db.execute(
                "CREATE TABLE IF NOT EXISTS records ("
                "id TEXT PRIMARY KEY, kind TEXT NOT NULL, text TEXT NOT NULL, "
                "project TEXT NOT NULL, UNIQUE(kind,text,project))"
            )
            db.execute("PRAGMA user_version=1")
        if request["action"] == "_match":
            return match(db, request["candidates"])
        if request["action"] == "records":
            return records(db, request["values"])
        raise ValueError("Unknown action")


if __name__ == "__main__":
    result = main(json.load(sys.stdin.buffer))
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))
