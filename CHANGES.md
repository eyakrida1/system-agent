# System Agent v3: changes

## New: deterministic file tools (`tools.py`)
The planner can now write a step as `MODE: tool` with a JSON call:

    STEP: Create the reports folder
    MODE: tool
    ```json
    {"tool": "ensure_directory", "args": {"path": "reports"}}
    ```

Each tool step runs in five stages: **check (dry run) → nothing to do? report it → risk check → approval → act**.

| Tool | Level | Behaviour |
|---|---|---|
| path_exists | read | exists? type, size, date |
| list_directory | read | folders first, sizes, optional pattern |
| read_file | read | text only, size-limited, refuses binary files |
| find_files | read | recursive name search, scan limit, skips .git/node_modules |
| ensure_directory | write | creates only if missing; "already exists" otherwise; conflict if a FILE has that name |
| ensure_file | write | creates only if missing; never touches an existing file |
| write_file | write | identical content = nothing to do; different = conflict unless overwrite=true (then YES approval) |
| append_file | write | appends on a new line, creates if missing |
| copy_file | write | into folder like cp; identical = nothing; different = conflict unless overwrite |
| copy_directory | write | conflict if destination exists unless overwrite (merge) |
| move_path | write | move or rename; never replaces silently |
| delete_path | danger | absent = nothing to do; non-empty folder needs recursive=true |

The statuses are: DONE / NOTHING TO DO / STOPPED (conflict) / FAILED / BLOCKED / DECLINED / SKIPPED.
If there's nothing to do, the agent asks for no approval and runs nothing.

* With `HOST_EXEC=1`, tools act on the real machine, relative to the agent's current directory (`cd` steps move it).
* With `HOST_EXEC=0`, tools act only inside `./sandbox_workspace`, and `..` or absolute paths are rejected. This also means simple file work no longer needs Docker.
* Tool paths are judged by `policy.classify_tool`:
  * Writing into system folders is denied.
  * Writing into the agent's own folder (code, `.env`, logs) is denied, except inside `sandbox_workspace`.
  * Deleting or moving home, the current directory, the agent folder, or any of their parents is denied.
  * Key and credential paths (`.ssh`, `.aws`, `.env`, `id_rsa`...) need YES, even to read.

## Planner
* The prompt was rewritten. The old one had ~20 contradictory rules: "don't add inspection steps" vs "check before creating", "creation must be conditional" when plans have no conditions, and the New-Item rule written twice.
* The prompt now says to prefer tools for files and never to add separate existence checks. It includes one worked example.
* The tool catalog is generated from the registry, so it can't drift from the code.
* The whole plan is validated before anything runs: step format, JSON, tool names, argument names and types, and leftover `<PLACEHOLDERS>`.
* If validation fails, the model gets one repair attempt and is told the exact errors (before, it only got a generic "reformat"). If the plan is still invalid, nothing runs.
* The planner now sees the last 6 chat messages, so "now copy it into that folder" works.
* The report lists the steps that were not run after a stop.

## Problems fixed
1. **The "check then create" plan never worked.** `Test-Path` prints `False` with exit code 0, so the step counted as OK, and the next step ran (or was skipped) blindly. Tools now do the check and the action together.
2. **Clarification lost the request.** After an `ASK:`, only your answer ("Documents") went to the fixer, the audit log and the host-disabled check. The full request now goes to all of them.
3. **Typo fixer renamed your things.** "a folder named fils" became "files" in the hint the planner got. Words after named/called/nommé, and words joined to digits or symbols (`fils2`), are now never changed.
4. **Typo fixer changed common words.** "list the files here" became "list the files where". A keep-list now covers common words.
5. **Policy false positive.** `cat README.md` needed approval because `md` matched as the mkdir command. Write commands are now matched only in command position.
6. **Policy false negatives.** These counted as read-only and ran without asking: `docker cp/start/run…`, `git branch -D`, `pip download`, `npm publish`, `crontab file` (which replaces your crontab), and `sort -o`. Multi-purpose programs are now read-only only for listed subcommands; anything else asks.
7. **Windows output was garbled for accents.** PowerShell 5 output is now forced to UTF-8.
8. **Secrets reached the commands it ran.** Only `LLM_`/`OPENAI_`/`ANTHROPIC_` variables were removed before. Any `*API_KEY*`, `*SECRET*`, `*PASSWORD*` or `*_TOKEN` variable is now removed too.
9. **Docker files were owned by root.** On Linux/macOS, files the sandbox created were root-owned, and you couldn't edit or delete them. The container now runs as your user.
10. **The reflection loop could re-run the same failing command.** It now stops when the "fix" is identical.
11. **Missing knowledge file.** A missing or broken `knowledge/commands.json` or `skills/` folder crashed start-up. The agent now warns and continues.
12. **"What is today?"** went to the model instead of being answered locally. The French answer now also says it comes from your computer's clock.
13. **Slow startup on a big workspace.** `tree()` sorted the whole sandbox workspace before cutting it to 40 entries. It now stops early.
14. **`cd /d D:\x`** (cmd.exe style) is now understood.

## Tests
`python -m unittest -v tests.test_agent` runs 17 offline tests (fake model, no Docker, no network).

---

# v3.1: fixes after the first Windows test ("create a dir named Hiiii")

What happened:
* The model wrote `New-Item` (MODE host) instead of using the tool.
* The command printed nothing, but exit code 0 was reported as DONE.
* "where is Hiiii" was answered by the chat model, which guessed instead of checking.

Fixes:
1. **Removed the UTF-8 prefix** that v3 added to every PowerShell command. With captured output, Windows PowerShell 5.1 can lose that output. Output is now decoded with Windows' own code page (`oem`), and the command runs exactly as approved.
2. **Shell file commands are converted to tools** before they run: `New-Item`, `mkdir`/`md`, `touch`, `Test-Path`, `Move-Item`/`mv`, `Copy-Item`/`cp`, `Rename-Item`, and `Remove-Item`/`rm`/`del`/`rmdir`. So they get the check, the "already exists" message and the safety rules even when the model ignores the tools. Commands with pipes, variables, wildcards, `;` or unknown options still run unchanged.
3. **Exit code 0 is no longer trusted blindly.**
   * A PowerShell error record (`FullyQualifiedErrorId`) with no normal output now counts as FAILED.
   * Warnings are shown even when a step succeeds.
   * A host step that prints nothing is reported as "not verified".
4. **"Where is X" / "does X exist" now goes to the task path**, which checks the disk. The chat prompt also forbids claiming anything about the user's files.
5. **New planner rules:**
   * never use host commands for file work
   * never hide errors (`-ErrorAction SilentlyContinue`, `2>$null`)
   * no `&&` in Windows PowerShell 5.1
   * names are case-insensitive on Windows (`hiiii` = `Hiiii`)
6. **Moving a folder into itself** now gives a clear error, with a hint when the names differ only in upper/lower case.

The test suite now has 21 tests.

---

# v3.2: answer the question, in the format asked, with context

What happened:
* "is there a folder named Hello_test answer with yes or no" returned the raw step report.
* The follow-up "answer with yes or no" was answered "No", even though the check had found the folder.

Fixes:
1. **The agent now answers the question.** After a task, the reply answers what you asked and follows your format instructions ("yes or no", "only the number", "one line", "in French"). The code-built step report is still shown, as a separate `report` card in the TUI or printout in the CLI.
2. **Yes/no existence questions are answered by code.** When there is one existence check, the code answers Yes/No (or Oui/Non) directly, so the model can't get it wrong.
3. **Failures always return the full code-built report.** The model never summarises a failure.
4. **Follow-up formatting messages reuse the last answer.** "answer with yes or no", "shorter", "in French", "réponds par oui ou non" and similar don't start a new task. They are answered from the conversation.
5. **The conversation memory keeps the real results.** Each task's answer is stored with its `Facts:` (the step report), so follow-ups are answered from what was actually found.
6. **The chat rule from v3.1 was replaced.** It said "never say whether something exists", which caused the wrong "No". The new rule: use the facts already in the conversation, and never invent new ones.
7. **New planner rules:**
   * "is there / does X exist" → one `path_exists` step, not a folder listing
   * format instructions are never turned into steps
8. **New `.env` setting: `DIRECT_ANSWER`** (default 1). Set it to 0 to get the old behaviour, where the report itself is the answer. The old setting `LLM_SUMMARY` still works.

The test suite now has 25 tests, including a replay of this conversation.

---

# v3.3: conversation history in SQLite

* `history_store.py` now stores everything in one file, `history.db`, using Python's built-in `sqlite3` (nothing to install).
* Same functions as before, so `tui.py` and `agent.py` are unchanged.
* Each save inserts only the new messages, inside a transaction. The JSON version rewrote the whole file on every message.
* Old `history/*.json` conversations are imported automatically on first start, then moved to `history/imported/` as a backup. A broken file is reported and left in place.
* New: `search()` and a small command-line tool:
  * `python history_store.py --stats`: number of chats and messages, and the latest chats
  * `python history_store.py --search "Hiiii"`: find old messages
* Config: `HISTORY_DB = BASE_DIR / "history.db"`.
* Tests: `tests/test_history.py` (7 tests).

---

# v3.4: "redo my last command", no more endless questions, topic limit

What happened:
* "redo my last command" went to the planner, which asked "What was your last command?".
* Every answer you gave was joined to "redo my last command" and planned again, so the planner asked the same question forever.

Fixes:
1. **Redo is handled by code.** "redo / repeat / do it again / again / retry / refais (la dernière commande)" repeats your previous real request. Earlier redo, format follow-ups and "cancel" messages are skipped when looking for it. If there is no earlier request, the agent says so.
2. **The planner can ask at most one question per request.** If your answer still doesn't make the request plannable, your answer is handled as a new message.
3. **"cancel" / "never mind" / "annule" ends a pending question.** Nothing runs.
4. **Topic limit:** `CHAT_SYSTEM` now refuses off-topic requests (recipes, sport, poems…) with a fixed sentence in the user's language. Greetings, "what can you do" and follow-ups are always allowed.

The test suite now has 36 tests, including a replay of the pizza/redo conversation.

---

# v3.5: Telegram, send commands from your phone

New files:
* `telegram_bot.py`: run `python telegram_bot.py`. It uses only the standard library (urllib), so nothing to install.
* `tests/test_telegram.py`: 16 tests with a fake Telegram server, including phone → real agent → folder created.

Changed files:
* `config.py`: new settings `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USERS`, `TELEGRAM_APPROVAL_TIMEOUT`, `TELEGRAM_ALLOW_DANGER`, `TELEGRAM_VERBOSE`.

No other file changed: the agent, the policy, the tools and the history are reused as they are.

New `.env` lines:

    TELEGRAM_BOT_TOKEN=123456789:AA...your token from @BotFather...
    TELEGRAM_ALLOWED_USERS=123456789        # your numeric id, from /id
    TELEGRAM_APPROVAL_TIMEOUT=300           # seconds before an unanswered command is denied
    TELEGRAM_ALLOW_DANGER=0                 # 1 = delete/kill/overwrite allowed after Run + YES
    TELEGRAM_VERBOSE=0                      # 1 = also send every generated command

Design:
* Long polling: the bot asks Telegram for new messages, so no port is opened on your computer.
* Only `TELEGRAM_ALLOWED_USERS` can use the bot. Others get "Not authorized" and are logged. Group chats are ignored.
* Approvals arrive as Run / Deny buttons. If you don't answer within the timeout, the command is denied. Dangerous commands are refused from the phone unless you enable them; then they need Run and the word YES.
* Messages sent while the bot was offline are dropped at start, never executed.
* One agent per chat: its own memory, current folder and history. Conversations are saved in `history.db` with "[Telegram]" in the title, so you can reopen them in the TUI.
* The agent runs in a worker thread, so the bot keeps receiving your button taps while it waits.

---

# v3.6: topic limit enforced by code

What happened:
* History questions were still answered, despite the scope rule in `CHAT_SYSTEM`.
* A small model (qwen2.5-coder:7b) often ignores a "don't answer" rule when it knows the answer.
* The router prompt itself said "CHAT = general knowledge questions".

Fixes:
1. **`router.py`: a third label, OFF.** The router now classifies each message as TASK, CHAT or OFF, with examples (history, recipes, sport, poems → OFF; computing questions, greetings, "what can you do" → CHAT). A one-word label is much easier for a small model than obeying a refusal rule. Clear system requests are still decided by rules, before any model call.
2. **`agent.py`: OFF messages get a fixed refusal sent by code**, in English or French. The chat model never sees the question, so it can't answer it anyway. This also covers "redo" of an off-topic request.
3. **`CHAT_SYSTEM` keeps your scope rule** as a second safety net.

Changed files: `agent.py`, `router.py`, `tests/test_agent.py`. The test suite now has 57 tests.

---

# v3.7: one program, TUI and Telegram together (threads)

`python tui.py` now opens the TUI and starts the Telegram bot in a background thread (when `TELEGRAM_BOT_TOKEN` is in `.env`). Use `python tui.py --no-telegram` for the TUI alone; `python telegram_bot.py` still runs the bot alone.

Threads in one process:
* UI thread (Textual)
* TUI agent worker (per request)
* `telegram-bot` thread (long polling, never blocks the screen)
* one phone agent worker per phone request

Each side has its own Agent: its own memory and current folder.

Changes:
* `tui.py`:
  * starts the bot in a thread (so the network can't freeze the screen)
  * the status bar shows `telegram: @YourBot`, `off` or `error`
  * phone requests and phone approvals appear as notifications
  * phone chats appear in the sidebar as `[Telegram] …`
  * a conversation in use from the phone can't be opened or deleted in the TUI meanwhile
  * a history error no longer closes the TUI
  * the bot is stopped on exit
  * new option `--no-telegram`
* `telegram_bot.py`:
  * no more `print()` inside the bot: messages go to a `log` callback (Textual owns the terminal, so a print would garble the screen)
  * `on_activity` hook for the TUI
  * `start_in_background()`, `stop()`, `active_conversation_ids()`
  * a clear message when a second copy of the bot is running (Telegram allows only one)
* `audit.py`: a lock, so log lines from two threads never mix.
* `history_store.py`: a module lock, so the TUI and phone threads never write at the same moment and the first-start setup runs once.
* `tests/test_together.py` (new): 6 tests (threaded history and audit writes, background start, stop, conflict message). Total: 63 tests.
