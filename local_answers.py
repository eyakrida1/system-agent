"""Built-in read-only tools: answers the program can compute ITSELF, safely.

Date, time, OS, current directory and user name do not need a shell command, a model
or Docker: Python already knows them. Answering them in code is faster, always correct,
and works even when host execution is disabled (nothing is executed, nothing is changed).

To avoid hijacking real tasks ("update the date column in my csv"), a message only
matches when EVERY word is a known filler or keyword (a strict whitelist).
"""
import re
from datetime import datetime

FILLERS = {
    "what", "whats", "s", "is", "the", "a", "an", "it", "tell", "me", "please", "can", "you",
    "could", "give", "show", "do", "know", "now", "current", "today", "todays", "and", "of",
    "which", "my", "i", "am", "are", "on", "in", "using", "use", "have", "right",
    # French
    "quelle", "quel", "est", "la", "le", "sommes", "nous", "aujourd", "hui", "d", "l",
    "svp", "stp", "donne", "moi", "dis", "il", "donnez", "quels",
}
FRENCH = {"quelle", "quel", "aujourd", "hui", "heure", "jour", "sommes", "nous", "donne",
          "moi", "dis", "svp", "stp"}
DAYS_FR = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MONTHS_FR = ["janvier", "fevrier", "mars", "avril", "mai", "juin", "juillet", "aout",
             "septembre", "octobre", "novembre", "decembre"]


def _words(norm: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", norm)


def _only(words: list[str], keywords: set[str]) -> bool:
    return all(w in FILLERS or w in keywords for w in words)


def _friendly_os(osinfo) -> str:
    if osinfo.key == "windows":
        parts = osinfo.version.split(".")
        if len(parts) >= 3 and parts[2].isdigit():
            build = int(parts[2])
            name = "Windows 11" if build >= 22000 else "Windows 10"
            return f"{name} (build {build}, {osinfo.arch})"
    return f"{osinfo.name} {osinfo.version} ({osinfo.arch})"


def _offset(now: datetime) -> str:
    z = now.strftime("%z")                      # +0100
    return f"UTC{z[:3]}:{z[3:]}" if z else ""


def answer_local(norm: str, agent) -> str | None:
    """norm = normalize(user_text). Returns an answer, or None if this is not a local question."""
    w = _words(norm)
    if not w or len(w) > 12:
        return None
    ws = set(w)
    fr = bool(ws & FRENCH)

    # ---- date / time ----
    if _only(w, {"date", "time", "day", "heure", "jour", "clock", "on"}):
        # "what is today" / "on est quel jour aujourd'hui" ask for the date too
        want_date = bool(ws & {"date", "day", "jour"}) or \
            (bool(ws & {"today", "todays", "aujourd"}) and not ws & {"time", "heure", "clock"})
        want_time = bool(ws & {"time", "heure", "clock"})
        if want_date or want_time:
            now = datetime.now().astimezone()
            if fr:
                d = f"{DAYS_FR[now.weekday()]} {now.day} {MONTHS_FR[now.month - 1]} {now.year}"
                parts = []
                if want_date:
                    parts.append(f"Nous sommes le {d}.")
                if want_time:
                    parts.append(f"Il est {now.strftime('%H:%M:%S')} ({_offset(now)}).")
                return " ".join(parts) + "  [horloge de votre ordinateur]"
            parts = []
            if want_date:
                parts.append(f"Today is {now.strftime('%A')}, {now.day} {now.strftime('%B %Y')} "
                             f"({now.strftime('%Y-%m-%d')}).")
            if want_time:
                parts.append(f"The time is {now.strftime('%H:%M:%S')} ({_offset(now)}).")
            return " ".join(parts) + "  [from your computer's clock]"

    # ---- operating system ----
    if _only(w, {"os", "operating", "system", "version", "platform", "computer", "pc",
                 "machine", "laptop", "running", "wich"}) and \
            ("os" in ws or {"operating", "system"} <= ws or "platform" in ws):
        return f"You are on {_friendly_os(agent.osinfo)}. Shell: {agent.osinfo.shell}."

    # ---- current directory ----
    if _only(w, {"directory", "dir", "folder", "path", "working", "pwd", "cwd", "where",
                 "print", "location"}):
        if ("pwd" in ws or "cwd" in ws
                or (ws & {"current", "working"} and ws & {"directory", "dir", "folder", "path"})
                or {"where", "am", "i"} <= ws):
            return f"Current directory: {agent.cwd}"

    # ---- who am i ----
    if _only(w, {"who", "whoami", "user", "username", "name", "logged", "as"}):
        if "whoami" in ws or {"who", "am", "i"} <= ws or "username" in ws:
            return f"You are '{agent.osinfo.user}' on this computer."

    return None
