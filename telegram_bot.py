"""Telegram front-end for the System Agent: send commands from your phone.

Run:  python telegram_bot.py        (the computer must stay on, like for tui.py)

How it works (same idea as tui.py, different screen)
----------------------------------------------------
   Telegram servers  <--- long polling (getUpdates) ---  this program  --->  Agent
   (your phone)      ---- your message --------------->  main thread        (worker thread)
                     <--- plan / report / answer ------  sendMessage   <---  emit(...)
                     <--- [Run] [Deny] buttons --------  approver(...) waits for your tap

* Long polling: the program ASKS Telegram "any new message?" every few seconds. Nothing has to
  reach your computer from the internet: no open port, no router setup, no public server.
* Every message is checked against TELEGRAM_ALLOWED_USERS (your numeric Telegram id). Anyone
  else is refused and logged. Group chats are ignored: private chat with the bot only.
* The agent runs in a worker thread (it is slow and blocking); the main thread keeps polling,
  so it can receive your tap on [Run] / [Deny] while the agent waits for it.
* The SAME safety pipeline as on the computer: policy, approvals, audit log, HOST_EXEC.
  From the phone: read-only commands run automatically (AUTO_RUN_READONLY), write commands need
  a tap on Run, and 'danger' commands are refused unless TELEGRAM_ALLOW_DANGER=1 (then: tap Run
  AND send YES). No answer within TELEGRAM_APPROVAL_TIMEOUT seconds = denied.
* Messages sent while the bot was offline are DROPPED at start: a command you typed hours ago
  is never executed by surprise.
* Conversations are saved in history.db like the TUI ones (title starts with "[Telegram]"),
  so you can reopen them later in the TUI.

Bot commands:  /help  /new  /status  /cancel  /id
Uses only the Python standard library (urllib): nothing new to install.
"""
from __future__ import annotations

import html
import json
import queue
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field

import history_store as hs
from audit import log_event
from config import (AUTO_RUN_READONLY, HOST_EXEC, HOST_WORKDIR, MODEL, TELEGRAM_ALLOW_DANGER,
                    TELEGRAM_ALLOWED_USERS, TELEGRAM_APPROVAL_TIMEOUT, TELEGRAM_BOT_TOKEN,
                    TELEGRAM_VERBOSE)
from sanitizer import InputRejected

MAX_LEN = 3900          # Telegram's limit is 4096 characters per message; keep a margin

HELP = (
    "System Agent on your phone.\n\n"
    "Send a request as a normal message, for example:\n"
    "  is there a folder named reports? answer yes or no\n"
    "  create a folder named Hiiii\n"
    "  how much free disk space do I have\n\n"
    "Read-only commands run automatically. Anything that changes your computer asks you first "
    "with [Run] / [Deny] buttons.\n\n"
    "/search <question>  search the web (Firecrawl) and answer with sources\n"
    "/new     start a new conversation (forget the context)\n"
    "/status  host execution, current folder, model\n"
    "/cancel  deny the command waiting for approval\n"
    "/id      show your Telegram user id"
)


class TelegramError(Exception):
    pass


class TelegramAPI:
    """Minimal Telegram Bot API client: one HTTPS POST per call, JSON in and out."""

    def __init__(self, token: str):
        self.base = f"https://api.telegram.org/bot{token}/"

    def call(self, method: str, http_timeout: float = 30, **params):
        """`http_timeout` = how long we wait for Telegram. (Telegram's own `timeout`
        parameter, used by getUpdates for long polling, goes in params.)"""
        data = json.dumps({k: v for k, v in params.items() if v is not None}).encode("utf-8")
        req = urllib.request.Request(self.base + method, data=data,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=http_timeout) as r:
                body = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read().decode("utf-8"))
            except Exception:
                raise TelegramError(f"{method}: HTTP {e.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise TelegramError(f"{method}: network error: {e}") from None
        if not body.get("ok"):
            raise TelegramError(f"{method}: {body.get('description', body)}")
        return body.get("result")


def split_message(text: str, limit: int = MAX_LEN) -> list[str]:
    """Cut long text into Telegram-sized pieces, preferably at line breaks."""
    text = text or "(empty)"
    parts = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    parts.append(text)
    return parts


@dataclass
class Approval:
    token: str
    level: str
    answer: "queue.Queue[bool]" = field(default_factory=queue.Queue)
    message_id: int | None = None
    waiting_yes: bool = False


@dataclass
class Session:
    """One private chat = one agent (its own memory, current folder and history entry)."""
    chat_id: int
    agent: object
    conv: dict
    busy: bool = False
    approval: Approval | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


class TelegramBot:
    def __init__(self, api, allowed_users: set[int], agent_factory=None,
                 approval_timeout: int = TELEGRAM_APPROVAL_TIMEOUT,
                 allow_danger: bool = TELEGRAM_ALLOW_DANGER, verbose: bool = TELEGRAM_VERBOSE,
                 log=print, on_activity=None):
        """log(text): where problems are reported (print alone; a TUI notification inside the TUI).
        on_activity(kind, text): optional hook, kind = message | approval | answer."""
        self.api = api
        self.log = log
        self.on_activity = on_activity
        self.allowed = set(allowed_users)
        self.agent_factory = agent_factory
        self.approval_timeout = approval_timeout
        self.allow_danger = allow_danger
        self.verbose = verbose
        self.sessions: dict[int, Session] = {}
        self.offset = 0
        self.running = True

    # ------------------------------------------------------------------ sending
    def send(self, chat_id: int, text: str, pre: bool = False, buttons=None) -> int | None:
        """Send text (split if long). pre=True shows it as monospace (commands, reports)."""
        last_id = None
        pieces = split_message(text, MAX_LEN - 20 if pre else MAX_LEN)
        for i, piece in enumerate(pieces):
            params = {"chat_id": chat_id, "disable_web_page_preview": True}
            if pre:
                params.update(text=f"<pre>{html.escape(piece)}</pre>", parse_mode="HTML")
            else:
                params.update(text=piece)
            if buttons and i == len(pieces) - 1:
                params["reply_markup"] = {"inline_keyboard": buttons}
            try:
                msg = self.api.call("sendMessage", **params)
                last_id = msg.get("message_id") if isinstance(msg, dict) else None
            except TelegramError as e:
                self.log(f"[telegram] could not send a message: {e}")
        return last_id

    # ------------------------------------------------------------------ sessions
    def _session(self, chat_id: int) -> Session:
        s = self.sessions.get(chat_id)
        if s is None:
            s = Session(chat_id, self._make_agent(chat_id), self._new_conv())
            self.sessions[chat_id] = s
        return s

    def _new_conv(self) -> dict:
        conv = hs.new_conversation(str(HOST_WORKDIR))
        conv["title"] = "New chat"
        return conv

    def _make_agent(self, chat_id: int):
        approver = lambda desc, cmd, decision: self._approver(chat_id, desc, cmd, decision)  # noqa: E731
        emit = lambda kind, text: self._emit(chat_id, kind, text)                           # noqa: E731
        if self.agent_factory:
            return self.agent_factory(approver, emit)
        from agent import Agent                       # imported here: tests can run without it
        return Agent(approver=approver, emit=emit)

    def _record(self, s: Session, kind: str, role: str, text: str, label: str = "") -> None:
        """Same history as the TUI, so Telegram chats can be reopened there."""
        try:
            hs.add_message(s.conv, kind, role, text, label)
            if kind == "chat" and role == "user" and not s.conv["title"].startswith("[Telegram]"):
                s.conv["title"] = "[Telegram] " + s.conv["title"]
            s.conv["cwd"] = str(getattr(s.agent, "cwd", "") or "")
            hs.save(s.conv)
        except Exception as e:                         # history must never break the bot
            self.log(f"[telegram] history not saved: {e}")

    # ------------------------------------------------------------------ polling loop
    def drop_pending_updates(self) -> bool:
        """Skip everything sent while the bot was offline. offset=-1 returns only the newest
        waiting update; asking for the one after it tells Telegram to forget all older ones."""
        try:
            old = self.api.call("getUpdates", offset=-1, timeout=0)
        except TelegramError as e:
            self.log(f"[telegram] {e}")
            return False
        if old:
            self.offset = old[-1]["update_id"] + 1
        return bool(old)

    def poll_once(self, timeout: int = 30) -> None:
        updates = self.api.call("getUpdates", http_timeout=timeout + 15,
                                offset=self.offset or None, timeout=timeout,
                                allowed_updates=["message", "callback_query"])
        for u in updates or []:
            self.offset = u["update_id"] + 1
            try:
                self.handle_update(u)
            except Exception as e:                     # one bad update never stops the bot
                self.log(f"[telegram] error while handling an update: {type(e).__name__}: {e}")

    def run(self) -> None:
        delay = 1
        while self.running:
            try:
                self.poll_once()
                delay = 1
            except TelegramError as e:
                if "Conflict" in str(e):               # HTTP 409 from Telegram
                    self.log("[telegram] Another copy of this bot is already running (a second "
                             "tui.py or telegram_bot.py). Close it: only one can receive messages.")
                else:
                    self.log(f"[telegram] {e} - retrying in {delay}s")
                if not self.running:
                    break
                time.sleep(delay)
                delay = min(delay * 2, 60)             # back off when the network is down

    def stop(self) -> None:
        """Ask the polling loop to end (it finishes its current 30 s wait at most)."""
        self.running = False

    def active_conversation_ids(self) -> set[str]:
        """Conversations currently used from the phone (the TUI must not write into them)."""
        return {s.conv["id"] for s in self.sessions.values()}

    def _activity(self, kind: str, text: str) -> None:
        if self.on_activity:
            try:
                self.on_activity(kind, text)
            except Exception:
                pass                                   # a display problem must never stop the bot

    # ------------------------------------------------------------------ incoming
    def handle_update(self, u: dict) -> None:
        if "callback_query" in u:
            self._on_button(u["callback_query"])
        elif "message" in u:
            self._on_message(u["message"])

    def _authorized(self, user_id: int | None) -> bool:
        return user_id is not None and user_id in self.allowed

    def _on_message(self, msg: dict) -> None:
        chat = msg.get("chat", {})
        user = msg.get("from", {})
        user_id, chat_id = user.get("id"), chat.get("id")
        text = (msg.get("text") or "").strip()
        if chat.get("type") != "private":
            return                                     # never act on group messages
        if text in ("/id", "/start") and not self._authorized(user_id):
            log_event(source="telegram", user_id=user_id, event="unauthorized", text=text[:100])
            self.send(chat_id, f"Your Telegram user id is {user_id}.\nThis bot only obeys its "
                               "owner. If that is you, add this number to TELEGRAM_ALLOWED_USERS "
                               "in the .env file and restart the bot.")
            return
        if not self._authorized(user_id):
            log_event(source="telegram", user_id=user_id, event="unauthorized", text=text[:100])
            self.send(chat_id, "Not authorized.")
            return
        if not text:
            self.send(chat_id, "I only understand text messages.")
            return
        s = self._session(chat_id)
        log_event(source="telegram", user_id=user_id, event="message", text=text[:200])

        # A pending 'danger' approval waits for the word YES
        if s.approval and s.approval.waiting_yes and not text.startswith("/"):
            s.approval.answer.put(text.strip() == "YES")
            return
        if text in ("/start", "/help"):
            self.send(chat_id, HELP)
            return
        if text == "/id":
            self.send(chat_id, f"Your Telegram user id is {user_id} (authorized).")
            return
        if text == "/status":
            a = s.agent
            self.send(chat_id, f"Host execution: {'ON' if HOST_EXEC else 'OFF (sandbox only)'}\n"
                               f"Current folder: {getattr(a, 'cwd', '?')}\nModel: {MODEL}\n"
                               f"Dangerous commands from phone: {'allowed with YES' if self.allow_danger else 'refused'}\n"
                               f"Busy: {'yes' if s.busy else 'no'}")
            return
        if text == "/cancel":
            if s.approval:
                s.approval.answer.put(False)
                self.send(chat_id, "Cancelled: the waiting command was denied.")
            else:
                self.send(chat_id, "Nothing is waiting for approval.")
            return
        if text == "/new":
            if s.busy:
                self.send(chat_id, "Still working on the previous request. Try again after it finishes.")
                return
            s.conv = self._new_conv()
            if hasattr(s.agent, "load_conversation"):
                s.agent.load_conversation([], str(HOST_WORKDIR))
            self.send(chat_id, "New conversation started.")
            return
        if text.startswith("/") and not text.lower().startswith("/search"):
            self.send(chat_id, "Unknown command. Send /help.")
            return
        with s.lock:
            if s.busy:
                self.send(chat_id, "Still working on the previous request, please wait.")
                return
            s.busy = True
        self._record(s, "chat", "user", text)
        self._activity("message", text)
        try:
            self.api.call("sendChatAction", chat_id=chat_id, action="typing")
        except TelegramError:
            pass
        threading.Thread(target=self._work, args=(s, text), daemon=True).start()

    def _work(self, s: Session, text: str) -> None:
        """Worker thread: the slow agent call. The main thread keeps polling meanwhile."""
        try:
            answer = s.agent.handle(text)
        except InputRejected as e:
            answer = f"[Blocked] {e}"
        except Exception as e:
            answer = f"[Error] {type(e).__name__}: {e}"
        finally:
            s.busy = False
        self._record(s, "chat", "assistant", answer)
        self.send(s.chat_id, answer)
        self._activity("answer", answer)

    # ------------------------------------------------------------------ called by the agent
    def _emit(self, chat_id: int, kind: str, text: str) -> None:
        s = self.sessions.get(chat_id)
        if s:
            self._record(s, "event", "system", text, kind)
        if kind == "code" and not self.verbose:
            return                                     # commands are shown in the approval message
        self.send(chat_id, text, pre=kind in ("plan", "code", "report"))

    def _approver(self, chat_id: int, description: str, command: str, decision) -> bool:
        """Runs in the WORKER thread and blocks until you tap a button (or time runs out)."""
        s = self.sessions[chat_id]
        level = decision.level
        if level == "read" and AUTO_RUN_READONLY:
            return True
        if level == "danger" and not self.allow_danger:
            self.send(chat_id, f"Refused from the phone (dangerous command):\n$ {command}\n\n"
                               "Run it from the computer, or set TELEGRAM_ALLOW_DANGER=1.")
            log_event(source="telegram", event="approval", level=level, command=command,
                      approved=False, reason="danger refused from phone")
            return False
        ap = Approval(uuid.uuid4().hex[:10], level)
        s.approval = ap
        self._activity("approval", command)
        reasons = "\n".join(f"- {r}" for r in decision.reasons)
        text = (f"{level.upper()} command, approval needed\n{description}\n\n$ {command}\n{reasons}"
                f"\n\nNo answer within {self.approval_timeout // 60} min = denied.")
        ap.message_id = self.send(chat_id, text, buttons=[[
            {"text": "Run", "callback_data": f"ap:{ap.token}:run"},
            {"text": "Deny", "callback_data": f"ap:{ap.token}:deny"}]])
        try:
            allowed = ap.answer.get(timeout=self.approval_timeout)
            if allowed and level == "danger":          # second factor for destructive commands
                ap.waiting_yes = True
                self.send(chat_id, "This command can be destructive. Send YES (capital letters) "
                                   "to run it, anything else to cancel.")
                allowed = ap.answer.get(timeout=self.approval_timeout)
        except queue.Empty:
            allowed = False
            self.send(chat_id, "No answer in time: the command was denied.")
        finally:
            s.approval = None
        log_event(source="telegram", event="approval", level=level, command=command, approved=allowed)
        self.send(chat_id, "Approved, running..." if allowed else "Denied: nothing was run.")
        return allowed

    def _on_button(self, cq: dict) -> None:
        user_id = cq.get("from", {}).get("id")
        data = cq.get("data") or ""
        chat_id = cq.get("message", {}).get("chat", {}).get("id")
        if not self._authorized(user_id):
            log_event(source="telegram", user_id=user_id, event="unauthorized_button")
            self._answer_button(cq, "Not authorized.")
            return
        s = self.sessions.get(chat_id)
        parts = data.split(":")
        if not s or not s.approval or len(parts) != 3 or parts[0] != "ap" \
                or parts[1] != s.approval.token or s.approval.waiting_yes:
            self._answer_button(cq, "This request is no longer waiting.")
            return
        run = parts[2] == "run"
        self._answer_button(cq, "Run" if run else "Denied")
        try:                                           # remove the buttons: one answer only
            self.api.call("editMessageReplyMarkup", chat_id=chat_id,
                          message_id=cq["message"]["message_id"], reply_markup={"inline_keyboard": []})
        except (TelegramError, KeyError):
            pass
        s.approval.answer.put(run)

    def _answer_button(self, cq: dict, text: str) -> None:
        try:
            self.api.call("answerCallbackQuery", callback_query_id=cq.get("id"), text=text)
        except TelegramError:
            pass


def start_in_background(log=print, on_activity=None, agent_factory=None):
    """Start the bot in a daemon thread (used by tui.py). Returns (bot, status_text).
    bot is None when it cannot start (no token, no network, wrong token)."""
    if not TELEGRAM_BOT_TOKEN:
        return None, "off (no TELEGRAM_BOT_TOKEN in .env)"
    api = TelegramAPI(TELEGRAM_BOT_TOKEN)
    try:
        me = api.call("getMe")
    except TelegramError as e:
        return None, f"error: {e}"
    bot = TelegramBot(api, TELEGRAM_ALLOWED_USERS, agent_factory=agent_factory,
                      log=log, on_activity=on_activity)
    bot.drop_pending_updates()
    threading.Thread(target=bot.run, name="telegram-bot", daemon=True).start()
    name = f"@{me.get('username')}"
    if not TELEGRAM_ALLOWED_USERS:
        return bot, f"{name} SETUP MODE (send /id, then set TELEGRAM_ALLOWED_USERS)"
    return bot, name


def main() -> None:
    if not TELEGRAM_BOT_TOKEN:
        print("TELEGRAM_BOT_TOKEN is missing in .env.\n"
              "1. In Telegram, open @BotFather, send /newbot and follow the steps.\n"
              "2. Put the token it gives you in .env:  TELEGRAM_BOT_TOKEN=123456:ABC...\n"
              "3. Run this program again.")
        return
    api = TelegramAPI(TELEGRAM_BOT_TOKEN)
    try:
        me = api.call("getMe")
    except TelegramError as e:
        print(f"Cannot reach Telegram or the token is wrong: {e}")
        return
    bot = TelegramBot(api, TELEGRAM_ALLOWED_USERS)
    skipped = bot.drop_pending_updates()
    print(f"Telegram bot @{me.get('username')} is running. Press Ctrl+C to stop.")
    print(f"Host execution: {'ON' if HOST_EXEC else 'OFF (sandbox only)'} | model: {MODEL}")
    if skipped:
        print("Ignored the messages sent while the bot was offline (they are never executed).")
    if not TELEGRAM_ALLOWED_USERS:
        print("SETUP MODE: TELEGRAM_ALLOWED_USERS is empty, so nobody can use the bot yet.\n"
              f"Send /id to @{me.get('username')} from your phone, put the number it replies "
              "in .env as TELEGRAM_ALLOWED_USERS=..., then restart.")
    else:
        print(f"Allowed user id(s): {', '.join(map(str, sorted(TELEGRAM_ALLOWED_USERS)))}")
    try:
        bot.run()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
