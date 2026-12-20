"""SQLite history tests (no model, no Docker).   Run:  python -m unittest -v tests.test_history"""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import history_store as hs  # noqa: E402


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._old = (hs.HISTORY_DB, hs.HISTORY_DIR)
        hs.HISTORY_DB = self.tmp / "history.db"
        hs.HISTORY_DIR = self.tmp / "history"
        hs.HISTORY_DIR.mkdir()
        hs._initialized = False

    def tearDown(self):
        hs.HISTORY_DB, hs.HISTORY_DIR = self._old
        hs._initialized = False

    def test_round_trip(self):
        c = hs.new_conversation("C:/Users/x")
        hs.add_message(c, "chat", "user", "create a dir named Hiiii")
        hs.add_message(c, "event", "system", "Plan (1 step)", "plan")
        hs.add_message(c, "chat", "assistant", "Created folder Hiiii")
        hs.save(c)
        back = hs.load(c["id"])
        self.assertEqual(back["title"], "create a dir named Hiiii")
        self.assertEqual(back["cwd"], "C:/Users/x")
        self.assertEqual([m["content"] for m in back["messages"]],
                         ["create a dir named Hiiii", "Plan (1 step)", "Created folder Hiiii"])
        self.assertEqual(back["messages"][1]["label"], "plan")
        self.assertNotIn("label", back["messages"][0])
        self.assertEqual(hs.chat_messages(back), [
            {"role": "user", "content": "create a dir named Hiiii"},
            {"role": "assistant", "content": "Created folder Hiiii"}])

    def test_saving_twice_never_duplicates(self):
        c = hs.new_conversation()
        for i in range(3):
            hs.add_message(c, "chat", "user", f"msg {i}")
            hs.save(c)                                    # the TUI saves after every message
            hs.save(c)
        self.assertEqual(len(hs.load(c["id"])["messages"]), 3)

    def test_list_newest_first_and_counts_chat_only(self):
        a = hs.new_conversation()
        hs.add_message(a, "chat", "user", "first")
        hs.add_message(a, "event", "system", "x", "plan")
        hs.save(a)
        b = hs.new_conversation()
        hs.add_message(b, "chat", "user", "second")
        hs.save(b)
        b["updated"] = "9999"                             # force order
        with sqlite3.connect(hs.HISTORY_DB) as db:
            db.execute("UPDATE conversations SET updated='9999' WHERE id=?", (b["id"],))
        lst = hs.list_conversations()
        self.assertEqual([c["id"] for c in lst], [b["id"], a["id"]])
        self.assertEqual(lst[1]["count"], 1)

    def test_delete_removes_messages(self):
        c = hs.new_conversation()
        hs.add_message(c, "chat", "user", "bye")
        hs.save(c)
        hs.delete(c["id"])
        self.assertEqual(hs.list_conversations(), [])
        with sqlite3.connect(hs.HISTORY_DB) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0)

    def test_search(self):
        c = hs.new_conversation()
        hs.add_message(c, "chat", "user", "is there a folder named Hello_test")
        hs.add_message(c, "chat", "assistant", "Yes.")
        hs.save(c)
        self.assertEqual(len(hs.search("hello_TEST")), 1)
        self.assertEqual(hs.search("100%"), [])           # % is matched literally

    def test_bad_ids_rejected(self):
        with self.assertRaises(ValueError):
            hs.load("../../etc")
        with self.assertRaises(KeyError):
            hs.load("0123456789ab")

    def test_old_json_history_is_imported_once(self):
        old = {"id": "a1b2c3d4e5f6", "title": "old chat", "created": "2026-11-01T10:00:00",
               "updated": "2026-11-01T10:05:00", "cwd": "",
               "messages": [{"kind": "chat", "role": "user", "content": "hello", "ts": "t"},
                            {"kind": "event", "role": "system", "label": "plan", "content": "p", "ts": "t"}]}
        (hs.HISTORY_DIR / "a1b2c3d4e5f6.json").write_text(json.dumps(old), encoding="utf-8")
        (hs.HISTORY_DIR / "broken.json").write_text("{not json", encoding="utf-8")
        lst = hs.list_conversations()
        self.assertEqual([c["title"] for c in lst], ["old chat"])
        self.assertEqual(hs.load("a1b2c3d4e5f6")["messages"][1]["label"], "plan")
        self.assertTrue((hs.HISTORY_DIR / "imported" / "a1b2c3d4e5f6.json").exists(), "backup kept")
        self.assertTrue((hs.HISTORY_DIR / "broken.json").exists(), "broken file left in place")
        hs._initialized = False                           # next start: nothing imported twice
        self.assertEqual(len(hs.list_conversations()), 1)


if __name__ == "__main__":
    unittest.main()
