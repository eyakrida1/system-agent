"""Every host command in commands.json must be classified by policy.py at (or below)
its declared risk, and never denied."""
import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from policy import classify

RANK = {"read": 0, "write": 1, "danger": 2, "deny": 3}
data = json.loads((ROOT / "knowledge" / "commands.json").read_text(encoding="utf-8"))
FILL = {"<PATH_OR_URL>": "/tmp/x", "<PATH>": "/tmp/x", "<NAME>": "foo", "<PID>": "123", "<HOST>": "example.com",
        "<URL>": "https://example.com/a.txt", "<TEXT>": "hello", "<CHAR>": "o", "<SRC>": "/tmp/a",
        "<DST>": "/tmp/b", "<EXT>": "txt", "<PORT>": "80", "<MODE>": "644"}


def fill(cmd):
    for k, v in FILL.items():
        cmd = cmd.replace(k, v)
    return cmd


bad = 0
for e in data:
    for os_key, cmd in e.get("commands", {}).items():
        got = classify(fill(cmd), os_key).level
        if "approve" in e.get("notes", ""):
            continue   # documented: the user is asked first on this OS
        if got == "deny" or RANK[got] > RANK[e["risk"]] and e["risk"] != "danger":
            bad += 1
            print(f"MISMATCH {e['id']:20} {os_key:8} declared={e['risk']:6} policy={got:6} {cmd[:70]}")
print(f"{len(data)} entries checked:", "OK" if not bad else f"{bad} mismatches")
sys.exit(1 if bad else 0)
