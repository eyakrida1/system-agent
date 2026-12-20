"""Terminal UI (Textual) for the System Agent, with the Telegram bot in the same program.

Run:  python tui.py                 TUI + Telegram bot (if TELEGRAM_BOT_TOKEN is in .env)
      python tui.py --no-telegram   TUI only

Threads when both run (one program, one process):
   UI thread ............ Textual: draws the screen, keys, your approvals on the PC
   TUI agent worker ..... your PC requests (agent.handle), started per request
   telegram-bot ......... asks Telegram for new phone messages (long polling), forever
   phone agent workers .. one per phone request; approvals happen on the phone (buttons)
Each side has its OWN Agent (own memory, own current folder). Shared: history.db and the
audit log (both protected by locks) and Ollama (requests are simply queued by Ollama).

Architecture in one picture
---------------------------
   UI thread (Textual event loop)            Worker thread
   ──────────────────────────────            ─────────────────────────────
   draws widgets, handles keys/clicks        agent.handle(text)   <- slow, BLOCKING
   shows ApprovalScreen  <──────────────────  approver(...) waits on a Queue
   adds "event cards" (plan, commands) <────  emit(kind, text)

The agent was written as ordinary blocking code. We must NOT run it on the UI thread
(the screen would freeze while the model thinks), so it runs in a worker thread.
Everything the worker wants to show goes through `call_from_thread`, because only the
UI thread may touch widgets.
"""
from __future__ import annotations

import argparse
import queue
import threading
from pathlib import Path

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Footer, Header, Input, Label, ListItem, ListView, Static

import history_store as hs
from agent import Agent
from config import AUTO_RUN_READONLY, HOST_EXEC, HOST_WORKDIR, MODEL
from sanitizer import InputRejected

HELP = (
    "Type a request and press Enter.  Examples: 'what is the date', 'create a folder named xx',\n"
    "'create notes.txt inside xx', 'copy notes.txt to backup', 'list the files here',\n"
    "'how much free disk space do I have'.\n"
    "File/folder actions use built-in tools: they check first, say 'already exists' instead of\n"
    "redoing work, and never overwrite or delete without asking.\n\n"
    "Keys:  Ctrl+N new chat   Ctrl+L history list   Ctrl+B hide/show history   "
    "Delete = delete selected chat   Esc = back to the input   Ctrl+Q quit\n"
    "History: pick a conversation on the left (Up/Down + Enter, or click) and just keep typing.\n"
    "Commands: /new  /help  /search <question> (web search with Firecrawl, answer with sources)\n"
    "Telegram: if a bot token is set in .env, your phone works at the same time (see the status "
    "bar). Phone approvals happen on the phone; phone chats appear here as [Telegram] ..."
)


# ----------------------------------------------------------------------------- dialogs
class ApprovalScreen(ModalScreen[bool]):
    """Asks the human to approve ONE command. 'danger' commands need the word YES."""

    BINDINGS = [Binding("escape", "deny", "Deny")]

    def __init__(self, description: str, command: str, level: str, reasons: list[str]):
        super().__init__()
        self.description_, self.command, self.level, self.reasons = description, command, level, reasons

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(f"{self.level.upper()} command: approval needed", id="dlg-title",
                        classes=self.level)
            yield Static(Text(self.description_), id="dlg-desc")
            yield Static(Text("$ " + self.command), id="dlg-cmd")
            for r in self.reasons:
                yield Static(Text("• " + r), classes="dlg-reason")
            if self.level == "danger":
                yield Label("This can be destructive. Type YES to allow it:")
                yield Input(placeholder="YES", id="confirm")
            with Horizontal(id="dlg-buttons"):
                yield Button("Run", variant="success", id="run", disabled=self.level == "danger")
                yield Button("Deny", variant="error", id="deny")

    def on_mount(self) -> None:
        self.query_one("#confirm" if self.level == "danger" else "#deny").focus()

    @on(Input.Changed, "#confirm")
    def _typed(self, event: Input.Changed) -> None:
        self.query_one("#run", Button).disabled = event.value.strip() != "YES"

    @on(Input.Submitted, "#confirm")
    def _enter(self, event: Input.Submitted) -> None:
        if event.value.strip() == "YES":
            self.dismiss(True)

    @on(Button.Pressed, "#run")
    def _run(self) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#deny")
    def _deny(self) -> None:
        self.dismiss(False)

    def action_deny(self) -> None:
        self.dismiss(False)


class ConfirmScreen(ModalScreen[bool]):
    BINDINGS = [Binding("escape", "no", "Cancel")]

    def __init__(self, question: str):
        super().__init__()
        self.question = question

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self.question)
            with Horizontal(id="dlg-buttons"):
                yield Button("Yes", variant="error", id="yes")
                yield Button("No", variant="primary", id="no")

    @on(Button.Pressed, "#yes")
    def _yes(self) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#no")
    def _no(self) -> None:
        self.dismiss(False)

    def action_no(self) -> None:
        self.dismiss(False)


# ----------------------------------------------------------------------------- the app
class AgentTUI(App):
    TITLE = "System Agent"
    CSS = """
    #sidebar { width: 34; border-right: solid $primary; padding: 0 1; }
    #hist-title { margin: 1 0 0 0; text-style: bold; }
    #history { height: 1fr; margin: 1 0; }
    #status { height: 1; padding: 0 1; background: $boost; }
    #chat { height: 1fr; padding: 0 1; }
    #prompt { dock: bottom; margin: 0 1 1 1; }
    .msg { height: auto; padding: 0 1; margin: 0 0 1 0; }
    .user { border: round $primary; margin-left: 12; }
    .agent { border: round $success; margin-right: 12; }
    .event { border: round #777777; color: #999999; margin-right: 12; }
    .event-approval { border: round $warning; }
    .busy { color: $warning; }
    ApprovalScreen, ConfirmScreen { align: center middle; }
    #dialog { width: 80%; max-width: 100; height: auto; padding: 1 2; border: thick $warning;
              background: $surface; }
    #dlg-title { text-style: bold; margin-bottom: 1; }
    #dlg-title.danger { color: $error; }
    #dlg-title.write { color: $warning; }
    #dlg-cmd { margin: 1 0; padding: 0 1; background: $boost; }
    #dlg-buttons { height: auto; margin-top: 1; }
    #dlg-buttons Button { margin-right: 2; }
    """
    BINDINGS = [
        Binding("ctrl+n", "new_chat", "New chat"),
        Binding("ctrl+l", "focus_history", "History"),
        Binding("ctrl+b", "toggle_sidebar", "Hide/show history"),
        Binding("delete", "delete_chat", "Delete chat"),
        Binding("escape", "focus_prompt", "Input", show=False),
        Binding("ctrl+q", "quit", "Quit"),
    ]

    def __init__(self, agent_factory=None, telegram: bool = True):
        super().__init__()
        self._agent_factory = agent_factory
        self.agent: Agent | None = None
        self.conv: dict = hs.new_conversation(str(HOST_WORKDIR))
        self.busy = False
        self._telegram_wanted = telegram
        self.tg_bot = None                      # the TelegramBot running in its own thread
        self.tg_status = "starting…" if telegram else "off (--no-telegram)"

    # ------------------------------------------------------------------ layout
    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal():
            with Vertical(id="sidebar"):
                yield Button("+ New chat", id="new", variant="primary")
                yield Label("History", id="hist-title")
                yield ListView(id="history")
                yield Button("Delete selected", id="delete", variant="error")
            with Vertical(id="main"):
                yield Static(id="status")
                yield VerticalScroll(id="chat")
                yield Input(placeholder="Type a request and press Enter…", id="prompt")
        yield Footer()

    def on_mount(self) -> None:
        factory = self._agent_factory or (lambda approver, emit: Agent(approver=approver, emit=emit))
        self.agent = factory(self._approver, self._emit)
        self.refresh_history()
        self._show_welcome()
        self.update_status()
        self.query_one("#prompt", Input).focus()
        if self._telegram_wanted:
            self.start_telegram()               # in a thread: the network must not freeze the UI

    def on_unmount(self) -> None:
        if self.tg_bot:
            self.tg_bot.stop()

    # ------------------------------------------------------------------ Telegram (other threads)
    @work(thread=True, exclusive=True, group="telegram")
    def start_telegram(self) -> None:
        import telegram_bot as tb               # loaded only when wanted
        bot, status = tb.start_in_background(log=self._tg_log, on_activity=self._tg_activity)
        self._ui(self._tg_started, bot, status)

    def _tg_started(self, bot, status: str) -> None:
        self.tg_bot, self.tg_status = bot, status
        self.update_status()
        if bot is None and not status.startswith("off"):
            self.notify(f"Telegram not started: {status}", severity="warning", timeout=10)

    def _ui(self, fn, *args, **kwargs) -> None:
        """Run fn on the UI thread, whichever thread we are in (and ignore it while closing)."""
        if threading.get_ident() == getattr(self, "_thread_id", None):
            fn(*args, **kwargs)                 # already on the UI thread
            return
        try:
            self.call_from_thread(fn, *args, **kwargs)
        except Exception:                       # app closing: nothing to show any more
            pass

    def _tg_log(self, text: str) -> None:
        self._ui(self.notify, text, severity="warning", timeout=10)

    def _tg_activity(self, kind: str, text: str) -> None:
        short = " ".join(text.split())[:70]
        if kind == "message":
            self._ui(self.notify, f"Phone: {short}", title="Telegram")
        elif kind == "approval":
            self._ui(self.notify, f"Waiting for your approval on the phone:\n{short}",
                     title="Telegram", severity="warning", timeout=10)
        elif kind == "answer":
            self._ui(self._refresh_if_idle)

    def _refresh_if_idle(self) -> None:
        if not self.busy:
            self.refresh_history()              # phone chats show up in the sidebar

    def _phone_owns(self, cid: str) -> bool:
        return bool(self.tg_bot) and cid in self.tg_bot.active_conversation_ids()

    # ------------------------------------------------------------------ helpers (UI thread)
    def _show_welcome(self) -> None:
        chat = self.query_one("#chat", VerticalScroll)
        chat.remove_children()
        self._mount_message("event", "system", HELP, label="help")

    def _mount_message(self, kind: str, role: str, text: str, label: str = "") -> None:
        chat = self.query_one("#chat", VerticalScroll)
        if kind == "chat":
            css, title = ("user", "You") if role == "user" else ("agent", "Agent")
        else:
            css, title = "event", label or "info"
            if label == "approval":
                css += " event-approval"
        widget = Static(Text(text), classes=f"msg {css}")
        widget.border_title = title
        chat.mount(widget)
        chat.scroll_end(animate=False)

    def add_message(self, kind: str, role: str, text: str, label: str = "") -> None:
        """Show a message AND store it in the conversation (UI thread only)."""
        hs.add_message(self.conv, kind, role, text, label)
        self.conv["cwd"] = str(self.agent.cwd) if self.agent else self.conv.get("cwd", "")
        try:
            hs.save(self.conv)
        except Exception as e:                  # never let a history problem close the TUI
            self.notify(f"History not saved: {e}", severity="error")
        self._mount_message(kind, role, text, label)
        if kind == "chat" and role == "user":
            self.refresh_history()

    def update_status(self) -> None:
        o = self.agent.osinfo
        host = "ON" if HOST_EXEC else "OFF (sandbox)"
        files = "real machine" if HOST_EXEC else "sandbox_workspace"
        text = (f" {o.name} | host exec: {host} | file tools: {files} | model: {MODEL} | "
                f"telegram: {self.tg_status} | dir: {self.agent.cwd}")
        if self.busy:
            text = " ⏳ working…  " + text
        self.query_one("#status", Static).update(Text(text))

    def refresh_history(self) -> None:
        lv = self.query_one("#history", ListView)
        convs = hs.list_conversations()
        lv.clear()
        items, current = [], None
        for i, c in enumerate(convs):
            label = f"{c['title']}\n{c['updated'][:16].replace('T', ' ')} · {c['count']} msg"
            items.append(ListItem(Label(label), name=c["id"]))
            if c["id"] == self.conv["id"]:
                current = i
        if items:
            lv.extend(items)
            if current is not None:
                self.call_after_refresh(setattr, lv, "index", current)

    def open_conversation(self, cid: str) -> None:
        if self.busy:
            self.notify("Wait for the current task to finish.", severity="warning")
            return
        if self._phone_owns(cid):
            self.notify("This conversation is in use from your phone. Send /new on the phone "
                        "first, then open it here.", severity="warning", timeout=8)
            return
        try:
            conv = hs.load(cid)
        except Exception as e:
            self.notify(f"Cannot open conversation: {e}", severity="error")
            return
        self.conv = conv
        self.agent.load_conversation(hs.chat_messages(conv), conv.get("cwd"))
        chat = self.query_one("#chat", VerticalScroll)
        chat.remove_children()
        for m in conv["messages"]:
            self._mount_message(m["kind"], m["role"], m["content"], m.get("label", ""))
        self.update_status()
        self.query_one("#prompt", Input).focus()

    def start_new_chat(self) -> None:
        if self.busy:
            self.notify("Wait for the current task to finish.", severity="warning")
            return
        self.conv = hs.new_conversation(str(HOST_WORKDIR))
        self.agent.load_conversation([], str(HOST_WORKDIR))
        self._show_welcome()
        self.refresh_history()
        self.update_status()
        self.query_one("#prompt", Input).focus()

    # ------------------------------------------------------------------ actions / events
    def action_new_chat(self) -> None:
        self.start_new_chat()

    def action_focus_history(self) -> None:
        self.query_one("#history", ListView).focus()

    def action_focus_prompt(self) -> None:
        self.query_one("#prompt", Input).focus()

    def action_toggle_sidebar(self) -> None:
        sb = self.query_one("#sidebar")
        sb.display = not sb.display

    def action_delete_chat(self) -> None:
        lv = self.query_one("#history", ListView)
        item = lv.highlighted_child
        cid = item.name if item is not None and item.name else self.conv["id"]
        title = next((c["title"] for c in hs.list_conversations() if c["id"] == cid), "this chat")

        if self._phone_owns(cid):
            self.notify("This conversation is in use from your phone. Send /new on the phone first.",
                        severity="warning")
            return

        def after(yes: bool | None) -> None:
            if not yes:
                return
            hs.delete(cid)
            if cid == self.conv["id"]:
                self.start_new_chat()
            else:
                self.refresh_history()

        self.push_screen(ConfirmScreen(f"Delete the conversation “{title}”?"), after)

    @on(Button.Pressed, "#new")
    def _btn_new(self) -> None:
        self.start_new_chat()

    @on(Button.Pressed, "#delete")
    def _btn_delete(self) -> None:
        self.action_delete_chat()

    @on(ListView.Selected, "#history")
    def _history_selected(self, event: ListView.Selected) -> None:
        if event.item.name:
            self.open_conversation(event.item.name)

    @on(Input.Submitted, "#prompt")
    def _submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        if not text:
            return
        if self.busy:
            self.notify("Still working on the previous request.", severity="warning")
            return
        event.input.value = ""
        if text == "/new":
            self.start_new_chat()
            return
        if text == "/help":
            self._mount_message("event", "system", HELP, label="help")
            return
        self.add_message("chat", "user", text)
        self.busy = True
        self.update_status()
        self.run_agent(text)

    # ------------------------------------------------------------------ worker thread
    @work(thread=True)
    def run_agent(self, text: str) -> None:
        try:
            answer = self.agent.handle(text)
        except InputRejected as e:
            answer = f"[Blocked] {e}"
        except Exception as e:                       # never let the UI die because of the agent
            answer = f"[Error] {type(e).__name__}: {e}"
        self.call_from_thread(self._finish, answer)

    def _finish(self, answer: str) -> None:
        self.busy = False
        self.add_message("chat", "assistant", answer)
        self.refresh_history()
        self.update_status()
        self.query_one("#prompt", Input).focus()

    def _emit(self, kind: str, text: str) -> None:
        """Called by the agent (worker thread): show progress as an event card."""
        self.call_from_thread(self.add_message, "event", "system", text, kind)

    def _approver(self, description: str, command: str, decision) -> bool:
        """Called by the agent (worker thread). Blocks until the human answers."""
        if decision.level == "read" and AUTO_RUN_READONLY:
            return True
        answers: queue.Queue = queue.Queue()
        screen = ApprovalScreen(description, command, decision.level, decision.reasons)
        self.call_from_thread(self.push_screen, screen, lambda r: answers.put(bool(r)))
        while True:
            try:
                allowed = answers.get(timeout=0.3)
                break
            except queue.Empty:
                if not self.is_running:              # app is closing: deny and let the thread end
                    return False
        verdict = "Approved" if allowed else "Denied"
        self.call_from_thread(self.add_message, "event", "system",
                              f"{verdict} ({decision.level}): {command}", "approval")
        return allowed


def main() -> None:
    parser = argparse.ArgumentParser(description="System Agent terminal UI")
    parser.add_argument("--no-telegram", action="store_true",
                        help="do not start the Telegram bot together with the TUI")
    args = parser.parse_args()
    AgentTUI(telegram=not args.no_telegram).run()


if __name__ == "__main__":
    main()
