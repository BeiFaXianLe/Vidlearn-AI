"""push_subscriptions 表与迁移测试。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from apps.storage import SCHEMA_VERSION, init_db


def test_push_subscriptions_table_created(tmp_path):
    db = init_db(tmp_path / "t.db")
    db.execute(
        "INSERT INTO push_subscriptions(id, endpoint, p256dh, auth, ua) VALUES(?,?,?,?,?)",
        ("1", "https://example.com/ep", "pkey", "asecret", "UA"),
    )
    db.commit()
    row = db.execute("SELECT endpoint, p256dh FROM push_subscriptions").fetchone()
    assert row["endpoint"] == "https://example.com/ep"
    assert row["p256dh"] == "pkey"


def test_migration_idempotent(tmp_path):
    p = tmp_path / "t.db"
    db = init_db(p)
    # schema 版本随功能演进（分享表新增 V10），断言跟着实现走，别写死数字
    assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    # 再次 init 不报错，且表存在
    db2 = init_db(p)
    assert db2.execute("SELECT COUNT(*) c FROM push_subscriptions").fetchone()["c"] == 0
