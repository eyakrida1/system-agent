import json
import re
from pathlib import Path

SYNONYMS = {
    "delete": ["remove", "rm", "erase"], "remove": ["delete", "uninstall"],
    "show": ["list", "display", "print", "get"], "display": ["show", "list"],
    "list": ["show"], "find": ["search", "locate"], "locate": ["find"],
    "search": ["find", "grep"], "folder": ["directory", "dir"],
    "directory": ["folder"], "memory": ["ram"], "ram": ["memory"],
    "cpu": ["processor"], "kill": ["stop", "terminate"], "stop": ["kill"],
    "terminate": ["kill"], "internet": ["network", "ping", "connection"],
    "network": ["internet", "ip"], "disk": ["storage", "space"],
    "storage": ["disk"], "space": ["disk"], "rename": ["move"],
    "install": ["add", "package"], "uninstall": ["remove", "package"],
    "process": ["task", "program"], "program": ["process"], "app": ["package", "program"],
    "big": ["largest", "size"], "biggest": ["largest", "size"], "large": ["largest"],
    "compress": ["zip", "archive"], "extract": ["unzip"], "archive": ["zip"],
    "text": ["string", "content"], "letters": ["character"], "letter": ["character"],
    "occurrences": ["count", "character"], "how": [], "many": ["count"],
    "who": ["user", "whoami"], "machine": ["system", "computer"], "pc": ["system", "computer"],
    "computer": ["system"], "version": ["os", "release"], "windows": [], "log": ["logs", "event"],
    "restart": ["reboot", "service"], "reboot": ["restart", "shutdown"], "port": ["ports", "listening"],
    "website": ["url", "download"], "download": ["fetch", "url", "get"], "open": ["launch", "start"],
}


def _tokens(s: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z0-9_]+", s.lower()):
        out.add(w)
        if len(w) > 3 and w.endswith("s"):
            out.add(w[:-1])
    return out


def _expand(tokens: set[str]) -> set[str]:
    extra = set()
    for t in tokens:
        extra.update(SYNONYMS.get(t, []))
    return tokens | extra


class CommandRAG:
    def __init__(self, path: Path):
        p = Path(path)
        # A missing or broken knowledge file used to crash the agent at start-up.
        try:
            self.entries = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
        except (OSError, ValueError) as e:
            print(f"[warning] knowledge file unreadable ({e}); continuing without snippets")
            self.entries = []

    def search(self, query: str, os_key: str, k: int = 4) -> list[dict]:
        q_exact = _tokens(query)
        q_all = _expand(q_exact)
        scored = []
        for e in self.entries:
            if os_key not in e.get("commands", {}) and "python" not in e:
                continue  # nothing usable for this OS
            kw = _tokens(" ".join(e["keywords"]) + " " + e["title"])
            score = 2 * len(q_exact & kw) + len((q_all - q_exact) & kw)
            if score:
                scored.append((score, e))
        scored.sort(key=lambda x: -x[0])
        return [e for _, e in scored[:k]]

    @staticmethod
    def format(entries: list[dict], os_key: str) -> str:
        if not entries:
            return "(no vetted snippet matched; write the command carefully yourself)"
        blocks = []
        for e in entries:
            parts = [f"### {e['title']}  [risk: {e['risk']}]"]
            cmd = e.get("commands", {}).get(os_key)
            if cmd:
                parts.append(f"host command ({os_key}):\n```\n{cmd}\n```")
            if "python" in e:
                parts.append(f"sandbox python:\n```python\n{e['python']}\n```")
            if e.get("notes"):
                parts.append(f"note: {e['notes']}")
            blocks.append("\n".join(parts))
        return "\n\n".join(blocks)
