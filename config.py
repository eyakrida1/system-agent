import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).parent.resolve()
ENV_FILE = BASE_DIR / ".env"
ENV_FILE_FOUND = ENV_FILE.exists()
load_dotenv(ENV_FILE, override=True)

WORKSPACE_DIR = BASE_DIR / "sandbox_workspace"
RUNS_DIR = BASE_DIR / ".runs"
SKILLS_DIR = BASE_DIR / "skills"
KNOWLEDGE_FILE = BASE_DIR / "knowledge" / "commands.json"
AUDIT_LOG = BASE_DIR / "audit.log.jsonl"
HISTORY_DIR = BASE_DIR / "history"         # old JSON history (imported once into the DB)
HISTORY_DB = BASE_DIR / "history.db"       # conversation history (SQLite)

for _d in (WORKSPACE_DIR, RUNS_DIR, HISTORY_DIR):
    _d.mkdir(exist_ok=True)


def _flag(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


# ---- LLM ----
MODEL = os.getenv("LLM_MODEL", "qwen2.5-coder:14b")
BASE_URL = os.getenv("LLM_BASE_URL", "http://localhost:11434/v1")
API_KEY = os.getenv("LLM_API_KEY", "ollama")
TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", "0.1"))

# ---- Behaviour ----
SHOW_CODE = _flag("SHOW_CODE", "1")
# After a task, answer the QUESTION (in the format asked: "yes or no", "just the number"...).
# The code-built step report is still shown, as a separate "report" card/print.
# DIRECT_ANSWER=0 -> old behaviour: the step report IS the answer.
DIRECT_ANSWER = _flag("DIRECT_ANSWER", os.getenv("LLM_SUMMARY", "1"))
LLM_SUMMARY = DIRECT_ANSWER               # old name kept so existing .env files still work
HOST_EXEC = _flag("HOST_EXEC", "0")
AUTO_RUN_READONLY = _flag("AUTO_RUN_READONLY", "1")
HOST_TIMEOUT = int(os.getenv("HOST_TIMEOUT", "60"))
HOST_WORKDIR = Path(os.getenv("HOST_WORKDIR") or Path.home())

MAX_INPUT_CHARS = 4000
MAX_ATTEMPTS = 3          # reflection: tries per step
MAX_STEPS = 8             # steps per plan
MAX_OUTPUT_CHARS = 6000   # clip command output
MAX_CONTEXT_TURNS = 6     # recent chat messages the planner sees ("now copy it there")

# ---- File tools ----
TOOL_MAX_READ_CHARS = 20000   # read_file
TOOL_MAX_LIST = 200           # list_directory / find_files results
TOOL_MAX_SCAN = 20000         # find_files: entries visited before giving up

# ---- Docker sandbox ----
DOCKER_IMAGE = "python:3.11-slim"
MEM_LIMIT = "512m"
EXEC_TIMEOUT = 30

# ---- Telegram (python telegram_bot.py) ----
# Token from @BotFather. Keep it secret: anyone with it can impersonate your bot.
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
# ONLY these Telegram user ids may use the bot (comma-separated numbers). Empty = nobody.
TELEGRAM_ALLOWED_USERS = {int(x) for x in os.getenv("TELEGRAM_ALLOWED_USERS", "").replace(" ", "").split(",")
                          if x.lstrip("-").isdigit()}
# Seconds to wait for your tap on Run/Deny before the command is denied automatically.
TELEGRAM_APPROVAL_TIMEOUT = int(os.getenv("TELEGRAM_APPROVAL_TIMEOUT", "300"))
# 'danger' commands (delete, kill, sudo, overwrite...) from the phone: 0 = always refused,
# 1 = allowed after tapping Run AND sending the word YES.
TELEGRAM_ALLOW_DANGER = _flag("TELEGRAM_ALLOW_DANGER", "0")
# 1 = also send every generated command/script as a message (noisy on a phone)
TELEGRAM_VERBOSE = _flag("TELEGRAM_VERBOSE", "0")

# ---- Web search (/search ...) with Firecrawl ----
# Key from https://www.firecrawl.dev (free plan available). Without it, /search explains how to set it.
FIRECRAWL_API_KEY = os.getenv("FIRECRAWL_API_KEY", "").strip()
FIRECRAWL_API_URL = os.getenv("FIRECRAWL_API_URL", "https://api.firecrawl.dev").rstrip("/")
# Few, short pages: everything must fit in the model's context window (Ollama default ~4096 tokens).
SEARCH_MAX_RESULTS = int(os.getenv("SEARCH_MAX_RESULTS", "3"))
SEARCH_CHARS_PER_PAGE = int(os.getenv("SEARCH_CHARS_PER_PAGE", "1500"))
SEARCH_TIMEOUT = int(os.getenv("SEARCH_TIMEOUT", "45"))          # seconds
# 0 = /search obeys the same topic limit as chat (computers/system only); 1 = any topic.
SEARCH_ANY_TOPIC = _flag("SEARCH_ANY_TOPIC", "0")
