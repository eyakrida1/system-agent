"""Host executor: runs ONE command on the real machine, with the guard rails
that can be enforced from Python. Approval/risk checks happen BEFORE this."""
import os
import re
import subprocess
from config import HOST_TIMEOUT, HOST_WORKDIR, MAX_OUTPUT_CHARS
from os_info import OSInfo
from results import ExecResult


def _clip(s: str) -> str:
    if len(s) <= MAX_OUTPUT_CHARS:
        return s
    half = MAX_OUTPUT_CHARS // 2
    return s[:half] + "\n...[truncated]...\n" + s[-half:]


def _text(x) -> str:
    if x is None:
        return ""
    return x.decode("utf-8", "replace") if isinstance(x, bytes) else x


# Never hand the agent's secrets to the commands it runs (a generated command could
# print or upload them). Before: only LLM_/ANTHROPIC_/OPENAI_ were removed.
_SECRET_ENV = re.compile(r"^(LLM_|ANTHROPIC_|OPENAI_)|(API_?KEY|SECRET|PASSWORD|PASSWD|_TOKEN$|^TOKEN$)",
                         re.IGNORECASE)

# Output encoding. PowerShell (5.1 and 7) writes redirected output in the console's OEM code
# page (cp437 / cp850 on French Windows), NOT UTF-8. v3 forced UTF-8 by prefixing every command
# with [Console]::OutputEncoding=...; in Windows PowerShell 5.1 that can fail or swallow the
# output when it is captured (no real console) -> empty output, "DONE" with nothing done.
# The command now runs EXACTLY as approved, and we decode with the matching code page instead.
def _encoding(osinfo: OSInfo) -> str:
    if osinfo.key == "windows":
        try:
            "".encode("oem")                    # the 'oem' codec only exists on Windows
            return "oem"
        except LookupError:
            return "utf-8"
    return "utf-8"


def run_host(command: str, osinfo: OSInfo, cwd=None) -> ExecResult:
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}
    try:
        p = subprocess.run(
            osinfo.shell_cmd + [command],      # no shell=True: explicit interpreter
            capture_output=True, text=True, encoding=_encoding(osinfo), errors="replace",
            timeout=HOST_TIMEOUT, cwd=str(cwd or HOST_WORKDIR), env=env,
            stdin=subprocess.DEVNULL,          # nothing can wait for keyboard input
        )
        return ExecResult(p.returncode == 0, _clip(p.stdout), _clip(p.stderr), p.returncode)
    except subprocess.TimeoutExpired as e:
        return ExecResult(False, _clip(_text(e.stdout)),
                          f"Timeout after {HOST_TIMEOUT}s (command killed)", -1)
    except FileNotFoundError as e:
        return ExecResult(False, "", f"Shell not found: {e}", -1)
    except Exception as e:
        return ExecResult(False, "", f"Host execution error: {e}", -1)
