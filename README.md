# System Agent

A local AI agent that does system tasks on your computer (files, folders, processes, disk,
network, software) from plain-language requests. It runs on a **local model through Ollama**,
in a **terminal UI**, and can also be controlled **from your phone through Telegram**.

The model only _proposes_; deterministic code _checks, approves and executes_.

## Features

- **Plan → validate → execute** pipeline with a safety policy (read / write / danger / deny).
- **File tools that check before acting** (`ensure_directory`, `copy_file`, `delete_path`, ...):
  "already exists" instead of redoing work, never overwrite or delete without asking.
- **Human approval** for anything that changes the machine (`YES` for destructive actions).
- **Docker sandbox** (no network) for scripts, and a host mode for the real machine (`HOST_EXEC`).
- **Reflection**: failed commands are corrected from their real error output (max 3 tries).
- **Answers in the format you ask** ("answer yes or no"), with follow-ups and `redo`.
- **Topic limit**: refuses requests unrelated to computers and system work.
- **Conversation history** in SQLite (`history.db`), searchable.
- **Telegram bot** with Run / Deny buttons, restricted to your own Telegram id.
- **`/search <question>`**: web search with Firecrawl, answers with numbered sources.
- **Audit log** of every command, decision and approval.

## Requirements

- Python 3.10+
- [Ollama](https://ollama.com) with a model, e.g. `ollama pull qwen2.5-coder:14b`
- Docker (only for sandbox steps)
- Optional: a Telegram bot token, a Firecrawl API key

## Install

```bash
git clone https://github.com/eyakrida1/system-agent.git
cd system-agent
python -m venv venv
venv\Scripts\activate          # Windows   (macOS/Linux: source venv/bin/activate)
pip install -r requirements.txt
copy .env.example .env         # Windows   (macOS/Linux: cp .env.example .env)
```

Then edit `.env` (model, `HOST_EXEC`, optional Telegram and Firecrawl keys).

## Run

```bash
python tui.py                  # terminal UI + Telegram bot (if a token is set)
python tui.py --no-telegram    # terminal UI only
python telegram_bot.py         # Telegram bot only
python main.py                 # simple command-line version
```

TUI keys: `Ctrl+N` new chat, `Ctrl+S` web search, `Ctrl+L` history, `Ctrl+Q` quit.

## Examples

```
is there a folder named reports? answer yes or no
create a folder named reports with a file notes.txt inside
copy notes.txt to backup
how much free disk space do I have
/search how to increase the context length in Ollama
```

## Tests

```bash
python -m unittest discover -s tests -t .
```

The tests use a fake model, a fake Telegram server and a fake Firecrawl: no network or keys needed.

## Project structure

| File                                      | Role                                                            |
| ----------------------------------------- | --------------------------------------------------------------- |
| `agent.py`                                | Orchestrator: routing, planning, validation, execution, answers |
| `router.py`                               | Task / chat / off-topic classification                          |
| `tools.py`                                | Deterministic file tools (dry run, then act)                    |
| `policy.py`                               | Risk classification of commands and tool paths                  |
| `executor_host.py`, `executor_sandbox.py` | Run on the real machine / in Docker                             |
| `llm.py`                                  | Calls the local model (Ollama)                                  |
| `rag.py`, `knowledge/`, `skills/`         | Vetted command snippets and planner skills                      |
| `history_store.py`                        | Conversation history (SQLite)                                   |
| `tui.py`                                  | Terminal UI (Textual)                                           |
| `telegram_bot.py`                         | Telegram front end                                              |
| `websearch.py`                            | `/search` with Firecrawl                                        |
| `audit.py`                                | Audit log                                                       |

## Safety

Host execution is **off by default**. When enabled, every command is classified by fixed rules
and needs your approval unless it is read-only. The policy is a safety net, not a guarantee:
**read what you approve.** Keep your `.env` private: it holds your bot token and API keys.

## License

MIT (see `LICENSE`).
