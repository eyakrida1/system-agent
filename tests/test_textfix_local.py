import sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from datetime import datetime
from textfix import correct_typos, normalize
from local_answers import answer_local

agent = SimpleNamespace(
    cwd=Path("/home/eya/project"),
    osinfo=SimpleNamespace(key="windows", name="Windows", version="10.0.26200", arch="AMD64",
                           shell="PowerShell", user="LENOVO"))
fail = 0
def check(cond, label):
    global fail
    print(("OK  " if cond else "FAIL"), label)
    fail += not cond

# ---- typo repair ----
for raw, expected in [
    ("wat is the dat tody", "what is the date today"),
    ("waht tiem is it now", "what time is it now"),
    ("shwo me my curent directry", "show me my current directory"),
    ("creat a foler named zz", "create a folder named zz"),
    ("lst the fils in ths foldr", "list the files in ths folder"),
    ("wich operatng sistem am i usng", "which operating system am i using"),
]:
    got = normalize(raw)
    check(expected.split()[:3] == got.split()[:3] or got == expected, f"typo  {raw!r} -> {got!r}")
check(correct_typos('create a file named "datte.txt"') == 'create a file named "datte.txt"', "quoted text untouched")
check("report.txt" in correct_typos("open report.txt"), "file names untouched")
check(normalize("show the item list").split()[2] == "item", "'item' is NOT turned into 'time'")
check(normalize("my data folder") == "my data folder", "'data' is NOT turned into 'date'")

# ---- local answers ----
y = str(datetime.now().year)
for q in ["what is the date today", "wat is the dat tody", "what day is it", "date",
          "quelle est la date aujourd'hui", "tell me the date please"]:
    a = answer_local(normalize(q), agent)
    check(a is not None and y in a, f"date   {q!r} -> {a}")
for q in ["what time is it", "waht tiem is it now", "quelle heure est-il"]:
    a = answer_local(normalize(q), agent)
    check(a is not None and ":" in a, f"time   {q!r} -> {a}")
for q in ["what is my os", "wich operatng sistem am i usng", "which os am i using"]:
    a = answer_local(normalize(q), agent)
    check(a is not None and "Windows 11" in a and "26200" in a, f"os     {q!r} -> {a}")
for q in ["what is my current directory", "shwo me my curent directry", "pwd", "where am i"]:
    a = answer_local(normalize(q), agent)
    check(a is not None and "project" in a, f"cwd    {q!r} -> {a}")
for q in ["who am i", "whoami"]:
    a = answer_local(normalize(q), agent)
    check(a is not None and "LENOVO" in a, f"user   {q!r} -> {a}")

# ---- must NOT be hijacked: real tasks that contain the same words ----
for q in ["update the date column in my csv", "what should i eat today",
          "create a file named date.txt", "go into the folder sub then tell me the current directory",
          "delete the file named time.txt", "what is a docker container", "hello",
          "convert the date format in report.csv to iso"]:
    a = answer_local(normalize(q), agent)
    check(a is None, f"NOT local  {q!r}")
print("textfix/local:", "ALL PASSED" if not fail else f"{fail} FAILED")
sys.exit(1 if fail else 0)
