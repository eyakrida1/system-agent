import json
import threading
import time
from config import AUDIT_LOG

# The TUI and the Telegram bot can run in the same program, in different threads.
# The lock makes sure two log lines are never written into each other.
_lock = threading.Lock()


def log_event(**fields) -> None:
    fields["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    line = json.dumps(fields, ensure_ascii=False) + "\n"
    with _lock:
        with open(AUDIT_LOG, "a", encoding="utf-8") as f:
            f.write(line)
