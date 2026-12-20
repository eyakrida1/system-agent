"""Offline tests: RAG retrieval + full agent flow with a FAKE llm (no model, no Docker needed)."""
import os, sys
from pathlib import Path
os.environ["HOST_EXEC"] = "1"
os.environ["SHOW_CODE"] = "0"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent import Agent, parse_steps
from rag import CommandRAG
from config import KNOWLEDGE_FILE

# ---- RAG ----
rag = CommandRAG(KNOWLEDGE_FILE)
def top(q, os_key):
    return [e["id"] for e in rag.search(q, os_key)]

checks = [
    ("how much free disk space do I have", "linux", "disk_space"),
    ("show my IP address", "windows", "ip_address"),
    ("kill the process using port 8080", "linux", "process_by_port"),
    ("what is using most memory", "macos", "list_processes"),
    ("delete the folder old_stuff", "windows", "delete"),
    ("count how many o characters are in all txt files", "linux", "count_char_txt"),
    ("is the internet working", "windows", "ping_host"),
    ("install htop", "linux", "install_package"),
]
fail = 0
for q, os_key, expected in checks:
    got = top(q, os_key)
    ok = expected in got
    fail += not ok
    print(("OK  " if ok else "FAIL"), q, "->", got)

# ---- agent flow with fake LLM ----
calls = []

def fake_llm(system, messages, max_tokens=3000):
    calls.append(system[:25])

    if "Classify the user" in system:
        return "TASK"

    if "planning and command-generation" in system:
        return (
            "STEP: Show the OS\n"
            "MODE: host\n"
            "```powershell\n"
            "Get-CimInstance Win32_OperatingSystem | Select-Object Caption, Version\n"
            "```\n"
            "STEP: Remove everything\n"
            "MODE: host\n"
            "```powershell\n"
            "rm -rf /\n"
            "```"
        )

    if "You write the final answer" in system:
        return "SYNTH:" + messages[0]["content"]

    return "GIVEUP"
agent = Agent(approver=lambda d, c, dec: True, llm_fn=fake_llm)
out = agent.handle("show OS then wipe disk")
print("\n--- synthesized record ---\n", out[:700])
assert "-> OK" in out and "-> BLOCKED" in out, "expected one ok and one blocked step"
print("agent flow: OK (read step ran, `rm -rf /` was blocked)")

# declined step
agent2 = Agent(approver=lambda d, c, dec: False, llm_fn=lambda s, m, max_tokens=3000:
               "TASK" if "Classify the user" in s else
               ("STEP: Make a dir\nMODE: host\n```bash\nmkdir /tmp/zz_test_dir\n```" if "planning" in s
                else "SYNTH:" + m[0]["content"]))
out2 = agent2.handle("make a folder")
assert "-> DECLINED" in out2
print("decline flow: OK")

# sandbox step without Docker must fail gracefully (not crash)
# ---- sandbox without Docker must fail gracefully ----
from unittest.mock import patch

agent3 = Agent(
    approver=lambda d, c, dec: True,
    llm_fn=lambda s, m, max_tokens=3000:
        "TASK" if "Classify the user" in s else
        ("STEP: py\nMODE: sandbox\n```python\nprint(1)\n```"
         if "planning" in s
         else ("GIVEUP" if "fix failing" in s
               else "SYNTH:" + m[0]["content"]))
)

with patch("executor_sandbox.docker.from_env",
           side_effect=Exception("Docker unavailable (simulated)")):
    out3 = agent3.handle("run something")

print("\n--- SANDBOX WITHOUT DOCKER ---")
print(out3)

assert "-> FAILED" in out3, out3
assert "Docker is not available" in out3, out3

print("sandbox without Docker: graceful failure OK")

# ASK flow
agent4 = Agent(llm_fn=lambda s, m, max_tokens=3000:
               "TASK" if "Classify the user" in s else
               ("ASK: Which folder?" if "planning" in s and "User clarification" not in m[0]["content"]
                else "STEP: ls\nMODE: host\n```bash\nls\n```" if "planning" in s
                else "SYNTH:done"), approver=lambda d, c, dec: True)
assert agent4.handle("list the files") == "Which folder?"
assert agent4.pending is not None
agent4.handle("Downloads")
assert agent4.pending is None
print("clarification flow: OK")
# ---- host disabled: must answer by code, run nothing, and not wait for a clarification ----
import agent as agent_module
from router import route
agent_module.HOST_EXEC = False
calls5 = []
def fake5(s, m, max_tokens=3000):
    calls5.append(s[:20])
    if "planning" in s:
        return "STEP: Show OS\nMODE: host\n```powershell\nGet-ComputerInfo\n```"
    return "TASK" if "Classify" in s else "should-not-be-called"
agent5 = Agent(approver=lambda d, c, dec: (_ for _ in ()).throw(AssertionError("must not ask")),
               llm_fn=fake5)
out5 = agent5.handle("what is my ip address")
assert "HOST_EXEC=1" in out5 and "did not run anything" in out5, out5
assert agent5.pending is None
assert "should-not-be-called" not in out5
print("host-disabled flow: OK")
agent_module.HOST_EXEC = True

# ---- router: rules decide system questions without any model ----
def boom(*a, **k):
    raise AssertionError("model must not be called")
for q in ["what is my os", "what is my current folder", "ls", "create a folder named kkkk",
          "show my free disk space", "Get-Process", "delete the file notes.txt",
          "how much memory is used", "list the files in Documents",
          "copy hello.txt to hello_copy.txt", "show me the content of hello.txt",
          "rename old.txt to new.txt", "supprime le fichier rapport.docx"]:
    try:
        r = route(q, boom)
    except AssertionError:
        r = "needs-model"
    print(f"  route({q!r}) -> {r}")
    if r == "needs-model" and q not in ("how much memory is used",):  # only this one may need the model
        fail += 1
for q in ["hello", "explain recursion"]:
    assert route(q, lambda s, m, max_tokens=0: "CHAT") == "chat"

# ---- host disabled + a task the sandbox CAN do: planned for the sandbox, host never offered ----
agent_module.HOST_EXEC = False
seen = {}
def fake6(s, m, max_tokens=3000):
    if "planning" in s:
        seen["system"] = s
        seen["user"] = m[0]["content"]
        return "STEP: Create folder\nMODE: sandbox\n```python\nprint('x')\n```"
    return "GIVEUP" if "fix failing" in s else "SYNTH:"
agent6 = Agent(approver=lambda d, c, dec: True, llm_fn=fake6)
out6 = agent6.handle('create a folder named "test"')
assert "HOST EXECUTION IS DISABLED" in seen["system"], "planner must be told host is disabled"
assert "Host working directory" not in seen["user"], "host info must be hidden"
assert "New-Item" not in seen["user"] and "mkdir -p" not in seen["user"], "host snippets must be hidden"
assert "[the sandbox" in out6, out6
print("sandbox-only planning when host disabled: OK")
agent_module.HOST_EXEC = True

# ---- state: cd must persist between steps (each command is a new process) ----
import tempfile, agent as _am
_am.HOST_EXEC = True
from agent import Step
agent7 = Agent(approver=lambda d, c, dec: True, llm_fn=lambda *a, **k: "")
d = tempfile.mkdtemp()
r1 = agent7._run_step("t", Step("cd", "host", f"cd {d}"))
assert r1.status == "ok" and str(agent7.cwd) == os.path.realpath(d), (r1, agent7.cwd)
r2 = agent7._run_step(
    "t",
    Step("where", "host", "(Get-Location).Path")
)
assert os.path.realpath(r2.result.stdout.strip()) == os.path.realpath(d), r2.result.stdout
r3 = agent7._run_step("t", Step("bad", "host", "cd /does/not/exist"))
assert r3.status == "failed" and str(agent7.cwd) == os.path.realpath(d)
r4 = agent7._run_step("t", Step("up", "host", "cd .."))
assert str(agent7.cwd) == os.path.realpath(os.path.dirname(d))
print("cd state persistence: OK")

# ---- a half-readable plan must NOT be executed (the "only step 1 ran" bug) ----
ran = []
def fake8(s, m, max_tokens=3000):
    if "Classify the user" in s:
        return "TASK"
    # 3 STEP headings, but steps 2 and 3 have no MODE line -> only 1 parses
    return ("STEP: go to desktop\nMODE: host\n```powershell\ncd /tmp\n```\n"
            "STEP: make folder\n```powershell\nmkdir xx\n```\n"
            "STEP: make files\n```powershell\ntouch 1.txt\n```")
agent8 = Agent(approver=lambda d, c, dec: ran.append(c) or True, llm_fn=fake8)
out8 = agent8.handle("go to desktop, create folder xx and 10 files inside")
assert not ran, "nothing may run when the plan is only partly readable"
assert "did not run anything" in out8 and "1 of 3" in out8, out8
print("partial plan refused: OK")

# ---- with LLM_SUMMARY off the final answer is exactly the code report (no model text) ----
import agent as _am2
assert _am2.LLM_SUMMARY is False
a9 = Agent(approver=lambda d, c, dec: True, llm_fn=lambda s, m, max_tokens=3000:
           "TASK" if "Classify the user" in s else
           "STEP: show\nMODE: host\n```bash\necho hello\n```" if "planning" in s
           else "INVENTED STEP 2 tool_output")
out9 = a9.handle("show something on my system")
assert "INVENTED" not in out9 and "-> OK" in out9 and "hello" in out9, out9
print("code-built final answer: OK")

print("RAG:", "ALL PASSED" if not fail else f"{fail} FAILED")
sys.exit(1 if fail else 0)
