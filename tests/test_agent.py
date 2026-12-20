"""Offline tests: no model, no Docker, no network.   Run:  python -m unittest -v tests.test_agent

A fake LLM returns ready-made plans, so we test what the CODE does with them:
check-then-act tools, approvals, conflicts, policy, typo repair, clarification flow.
"""
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Stub the heavy optional dependencies if they are not installed.
for name in ("openai", "docker"):
    try:
        __import__(name)
    except ImportError:
        mod = types.ModuleType(name)
        if name == "openai":
            mod.OpenAI = lambda **kw: None
        else:
            mod.errors = types.SimpleNamespace(ImageNotFound=Exception)
            mod.from_env = lambda: (_ for _ in ()).throw(RuntimeError("no docker in tests"))
        sys.modules[name] = mod

import agent as A          # noqa: E402
import policy              # noqa: E402
import tools as T          # noqa: E402
from textfix import correct_typos  # noqa: E402


def tool_step(desc, tool, **args):
    return f"STEP: {desc}\nMODE: tool\n```json\n{json.dumps({'tool': tool, 'args': args})}\n```\n"


class FakeLLM:
    def __init__(self, *plans):
        self.plans = list(plans)
        self.calls = []

    def __call__(self, system, messages, max_tokens=3000):
        self.calls.append((system, messages))
        if "Classify the user's message" in system:
            return "TASK"
        if system.startswith("You answer the user's request using ONLY"):
            return "ANSWER-FROM-FACTS"
        if system.startswith("You are a helpful, concise assistant"):
            return "CHAT-REPLY"
        return self.plans.pop(0) if self.plans else "ASK: ?"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.approvals = []
        A.HOST_EXEC = True                       # tools act on the "real" (temp) folder
        A.KNOWLEDGE_FILE = self.tmp / "none.json"
        A.log_event = lambda **kw: None          # keep the real audit.log.jsonl clean
        A.DIRECT_ANSWER = False                  # most tests check the step report itself

    def make(self, *plans, approve=True):
        def approver(desc, cmd, decision):
            self.approvals.append((cmd, decision.level))
            return approve
        llm = FakeLLM(*plans)
        self.events = []
        ag = A.Agent(approver=approver, llm_fn=llm, emit=lambda k, t: self.events.append((k, t)))
        ag.cwd = self.tmp
        return ag, llm


class TestEnsureDirectory(Base):
    def test_creates_then_reports_existing(self):
        plan = tool_step("Create reports", "ensure_directory", path="reports")
        ag, _ = self.make(plan, plan)
        out1 = ag.handle("create a folder named reports")
        self.assertTrue((self.tmp / "reports").is_dir())
        self.assertIn("DONE", out1)
        self.assertIn("Created folder", out1)
        n_approvals = len(self.approvals)
        out2 = ag.handle("create a folder named reports")
        self.assertIn("NOTHING TO DO", out2)
        self.assertIn("already exists", out2)
        self.assertEqual(len(self.approvals), n_approvals, "no approval when there is nothing to do")

    def test_file_with_same_name_is_a_conflict_and_stops_plan(self):
        (self.tmp / "reports").write_text("x")
        plan = (tool_step("Create reports", "ensure_directory", path="reports")
                + tool_step("Create file inside", "ensure_file", path="reports/a.txt"))
        ag, _ = self.make(plan)
        out = ag.handle("create a folder reports with a.txt inside")
        self.assertIn("STOPPED (conflict)", out)
        self.assertIn("Not run", out)
        self.assertTrue((self.tmp / "reports").is_file())

    def test_declined_creates_nothing(self):
        ag, _ = self.make(tool_step("Create x", "ensure_directory", path="x"), approve=False)
        out = ag.handle("create a folder named x")
        self.assertIn("DECLINED", out)
        self.assertFalse((self.tmp / "x").exists())


class TestFiles(Base):
    def test_copy_identical_conflict_and_overwrite(self):
        (self.tmp / "a.txt").write_text("hello")
        ag, _ = self.make(tool_step("copy", "copy_file", source="a.txt", destination="b.txt"),
                          tool_step("copy", "copy_file", source="a.txt", destination="b.txt"))
        self.assertIn("DONE", ag.handle("copy a.txt to b.txt"))
        self.assertIn("identical", ag.handle("copy a.txt to b.txt"))
        (self.tmp / "a.txt").write_text("changed")
        ag2, _ = self.make(tool_step("copy", "copy_file", source="a.txt", destination="b.txt"),
                           tool_step("copy", "copy_file", source="a.txt", destination="b.txt", overwrite=True))
        self.assertIn("NOT overwritten", ag2.handle("copy a.txt to b.txt"))
        self.assertEqual((self.tmp / "b.txt").read_text(), "hello")
        self.approvals.clear()
        ag2.handle("copy a.txt to b.txt and overwrite")
        self.assertEqual(self.approvals[-1][1], "danger", "overwriting needs the YES approval")
        self.assertEqual((self.tmp / "b.txt").read_text(), "changed")

    def test_copy_into_existing_folder(self):
        (self.tmp / "a.txt").write_text("x")
        (self.tmp / "backup").mkdir()
        ag, _ = self.make(tool_step("copy", "copy_file", source="a.txt", destination="backup"))
        ag.handle("copy a.txt to backup")
        self.assertTrue((self.tmp / "backup" / "a.txt").is_file())

    def test_ensure_file_never_touches_existing(self):
        (self.tmp / "n.txt").write_text("keep me")
        ag, _ = self.make(tool_step("create", "ensure_file", path="n.txt", content="new"))
        self.assertIn("left unchanged", ag.handle("create n.txt"))
        self.assertEqual((self.tmp / "n.txt").read_text(), "keep me")

    def test_delete_non_empty_folder_needs_recursive(self):
        (self.tmp / "d").mkdir()
        (self.tmp / "d" / "f").write_text("1")
        ag, _ = self.make(tool_step("del", "delete_path", path="d"))
        self.assertIn("NOT deleted", ag.handle("delete folder d"))
        self.assertTrue((self.tmp / "d").exists())

    def test_cannot_delete_current_directory_or_parent(self):
        ag, _ = self.make(tool_step("del", "delete_path", path="..", recursive=True))
        self.assertIn("BLOCKED", ag.handle("delete the parent folder"))
        self.assertTrue(self.tmp.exists())

    def test_cd_then_tool_uses_new_directory(self):
        (self.tmp / "sub").mkdir()
        plan = ("STEP: go\nMODE: host\n```bash\ncd sub\n```\n"
                + tool_step("mk", "ensure_directory", path="inner"))
        ag, _ = self.make(plan)
        ag.handle("go into sub and create inner")
        self.assertTrue((self.tmp / "sub" / "inner").is_dir())


def host_step(desc, cmd):
    return f"STEP: {desc}\nMODE: host\n```powershell\n{cmd}\n```\n"


class TestYourScenario(Base):
    """The model ignores the tools and writes New-Item / Move-Item itself."""

    def test_new_item_is_converted_and_checked(self):
        plan = host_step("Create the directory Hiiii", 'New-Item -ItemType Directory -Force -Path "Hiiii"')
        ag, _ = self.make(plan, plan)
        out1 = ag.handle("create a dir named Hiiii")
        self.assertTrue((self.tmp / "Hiiii").is_dir(), "the folder must REALLY exist")
        self.assertIn("Created folder", out1)
        out2 = ag.handle("create a dir named Hiiii")
        self.assertIn("already exists", out2)

    def test_move_folder_into_itself_fails(self):
        (self.tmp / "Hiiii").mkdir()
        ag, _ = self.make(host_step("Move", 'Move-Item -Path "Hiiii" -Destination "Hiiii"'))
        out = ag.handle("put Hiiii inside Hiiii")
        self.assertNotIn("DONE", out)
        self.assertTrue((self.tmp / "Hiiii").is_dir())

    def test_exit_0_with_powershell_error_is_a_failure(self):
        r = A.Agent._judge(A.ExecResult(True, "", "Move-Item : Cannot find path\n"
                                        "    + FullyQualifiedErrorId : PathNotFound", 0))
        self.assertFalse(r.success)
        ok = A.Agent._judge(A.ExecResult(True, "listing...", "Access denied on one subfolder", 0))
        self.assertTrue(ok.success, "partial warnings with real output stay a success")

    def test_where_is_goes_to_the_disk_not_to_chat(self):
        import router
        self.assertEqual(router.route("where is Hiiii", lambda *a, **k: "CHAT"), "task")


class TestAnswerFormatAndContext(Base):
    """Your session: 'is there a folder named Hello_test answer with yes or no', then a follow-up."""

    def setUp(self):
        super().setUp()
        A.DIRECT_ANSWER = True
        (self.tmp / "Hello_test").mkdir()

    def test_yes_no_answered_by_code(self):
        ag, _ = self.make(host_step("Check", 'Test-Path -Path "Hello_test"'))
        out = ag.handle("is there a folder named Hello_test answer with yes or no")
        self.assertEqual(out, "Yes.")
        self.assertTrue(any(k == "report" for k, _ in self.events), "the facts are still shown")

    def test_yes_no_missing_and_french(self):
        ag, _ = self.make(tool_step("Check", "path_exists", path="Nope"))
        self.assertEqual(ag.handle("y a-t-il un dossier Nope ? reponds par oui ou non"), "Non.")

    def test_follow_up_uses_previous_facts(self):
        ag, llm = self.make(tool_step("Check", "path_exists", path="Hello_test"))
        first = ag.handle("is there a folder named Hello_test")
        self.assertEqual(first, "ANSWER-FROM-FACTS")
        second = ag.handle("answer with yes or no")
        self.assertEqual(second, "CHAT-REPLY")
        system, messages = llm.calls[-1]
        self.assertIn("helpful, concise assistant", system, "a follow-up must not start a new task")
        history = "\n".join(m["content"] for m in messages)
        self.assertIn("Facts:", history)
        self.assertIn("Exists (folder", history, "the chat model sees the real result")

    def test_failures_still_return_the_report(self):
        ag, _ = self.make(tool_step("Copy", "copy_file", source="missing.txt", destination="x.txt"))
        out = ag.handle("copy missing.txt to x.txt")
        self.assertIn("FAILED", out)
        self.assertIn("Source not found", out)


class TestPlanValidation(Base):
    def test_bad_tool_call_is_repaired_once_then_refused(self):
        bad = tool_step("x", "make_folder", path="x")
        ag, llm = self.make(bad, bad)
        out = ag.handle("create a folder x")
        self.assertIn("did not run anything", out)
        self.assertIn("unknown tool", out)
        self.assertFalse((self.tmp / "x").exists())

    def test_bad_tool_call_repaired(self):
        bad = tool_step("x", "make_folder", path="x")
        good = tool_step("x", "ensure_directory", path="x")
        ag, _ = self.make(bad, good)
        self.assertIn("DONE", ag.handle("create a folder x"))

    def test_placeholder_rejected(self):
        ag, _ = self.make(tool_step("x", "ensure_directory", path="<FOLDER>"),
                          tool_step("x", "ensure_directory", path="<FOLDER>"))
        self.assertIn("placeholder", ag.handle("create a folder"))

    def test_clarification_keeps_original_request(self):
        ag, llm = self.make("ASK: Which name?", tool_step("x", "ensure_directory", path="proj"))
        self.assertEqual(ag.handle("create a folder"), "Which name?")
        ag.handle("proj")
        planner_input = llm.calls[-1][1][0]["content"]
        self.assertIn("create a folder", planner_input)
        self.assertIn("User clarification: proj", planner_input)


class TestSandboxScope(Base):
    def test_tools_confined_to_workspace(self):
        A.HOST_EXEC = False
        ws = self.tmp / "ws"
        ws.mkdir()
        old = T.WORKSPACE_DIR
        T.WORKSPACE_DIR = ws
        try:
            ctx = T.ToolContext("sandbox", self.tmp)
            self.assertEqual(ctx.resolve("/app/workspace/a/b"), (ws / "a" / "b").resolve())
            with self.assertRaises(T.ToolError):
                ctx.resolve("../../etc/passwd")
            with self.assertRaises(T.ToolError):
                ctx.resolve("/etc/passwd")
            r = T.run_tool(T.TOOLS["ensure_directory"], {"path": "r"}, ctx, dry_run=False)
            self.assertEqual(r.status, "ok")
            self.assertIn("/app/workspace/r", r.message)
        finally:
            T.WORKSPACE_DIR = old


class TestPolicy(unittest.TestCase):
    def test_command_classifier_fixes(self):
        self.assertEqual(policy.classify("cat README.md").level, "read")     # was 'write' (md)
        self.assertEqual(policy.classify("docker cp a b").level, "write")    # was 'read'
        self.assertEqual(policy.classify("git status").level, "read")
        self.assertEqual(policy.classify("git branch -D main").level, "write")
        self.assertEqual(policy.classify("crontab jobs.txt").level, "write")
        self.assertEqual(policy.classify("crontab -l").level, "read")
        self.assertEqual(policy.classify("rm -rf ~").level, "deny")

    def test_tool_paths(self):
        d = policy.classify_tool("write", [Path("/etc/hosts")], "host")
        self.assertEqual(d.level, "deny")
        d = policy.classify_tool("read", [Path.home() / ".ssh" / "id_rsa"], "host")
        self.assertEqual(d.level, "danger")
        d = policy.classify_tool("write", [A.BASE_DIR / "agent.py"], "host", keep_out_of=(A.BASE_DIR,))
        self.assertEqual(d.level, "deny")
        d = policy.classify_tool("danger", [Path.home()], "host", protected_dirs=(Path.home(),),
                                 removed=(Path.home(),))
        self.assertEqual(d.level, "deny")


class TestTypos(unittest.TestCase):
    def test_names_are_protected(self):
        self.assertEqual(correct_typos("create a folder named fils"), "create a folder named fils")
        self.assertEqual(correct_typos("make folder fils2"), "make folder fils2")
        self.assertEqual(correct_typos("lsit the fils here"), "list the files here")
        self.assertEqual(correct_typos("wat is the dat tody"), "what is the date today")


if __name__ == "__main__":
    unittest.main()
