"""Deterministic risk classifier (Layer 7).

It does NOT use the LLM: a model that can be tricked must never be the one
deciding what is safe. Levels:
  deny   -> never runs
  danger -> runs only if the user types YES
  write  -> runs only if the user answers y
  read   -> runs automatically (if AUTO_RUN_READONLY=1)

This is a safety NET, not a proof of safety. The human approval step is the
real gate. Unknown commands default to 'write' (= ask).
"""
import re
from dataclasses import dataclass, field


def _rx(patterns):
    return [re.compile(p, re.IGNORECASE) for p in patterns]


PROTECTED = r"(/etc/|/boot/|/usr/|/bin/|/sbin/|/System/|C:\\Windows|C:\\Program Files)"

DENY = _rx([
    r"\brm\b[^;|&\n]*\s(/|/\*|~|~/|\$HOME/?)(\s|$)",         # rm ... /  or ~
    r"\bmkfs(\.\w+)?\b",
    r"\bdd\b[^;|&\n]*\bof=/dev/",
    r">\s*/dev/(sd|nvme|hd|disk)",
    r":\(\)\s*\{",                                           # fork bomb
    r"\b(curl|wget|iwr|Invoke-WebRequest|irm|Invoke-RestMethod)\b[^;\n]*\|\s*(sudo\s+)?(ba|z)?sh\b",
    r"\|\s*(iex|Invoke-Expression)\b",
    r"\b(eval|Invoke-Expression|iex)\b",
    r"-EncodedCommand|\s-enc\s|FromBase64String|base64\s+(-d|--decode)",
    r"\bchmod\s+-R\s+777\s+/(\s|$)",
    r"\bformat(-volume)?\s+[a-z]:",
    r"\b(Format-Volume|Clear-Disk|Remove-Partition|Initialize-Disk)\b",
    r"\b(diskpart|bcdedit|vssadmin\s+delete)\b|cipher\s+/w",
    r"\breg\s+delete\s+hk(lm|cr)",
    r"Remove-Item\b[^;\n]*\s[A-Za-z]:\\?\*?(\s|$)",
    r"\b(bash|sh|zsh|cmd|powershell|pwsh)\s+(-c|-Command|/c)\b",   # nested shell hides intent
    r"(>>?|\b(tee|cp|mv|rm|rmdir|Set-Content|Add-Content|Out-File|Copy-Item|Move-Item|Remove-Item|del)\b)"
    r"[^;|&\n]*" + PROTECTED,                                # writing into system dirs
])

DANGER = _rx([
    r"\bsudo\b|\bdoas\b",
    r"\b(rm|rmdir|del|erase|rd|unlink|Remove-Item)\b",
    r"\s-delete\b",
    r"\b(kill|pkill|killall|taskkill|Stop-Process)\b",
    r"\b(shutdown|reboot|halt|poweroff|Stop-Computer|Restart-Computer)\b",
    r"\b(apt|apt-get|dnf|yum|pacman|zypper|snap)\s+(install|remove|purge|upgrade|update|autoremove)\b",
    r"\bbrew\s+(install|uninstall|upgrade|remove)\b",
    r"\bwinget\s+(install|uninstall|upgrade)\b",
    r"\b(choco|scoop)\s+(install|uninstall|upgrade)\b",
    r"\bpip3?\s+(install|uninstall)\b",
    r"\bsystemctl\s+(stop|restart|disable|enable|start|mask|reload)\b",
    r"\blaunchctl\s+(load|unload|bootstrap|bootout|kickstart|enable|disable|remove|stop|start)\b",
    r"\b(Stop|Restart|Set|New|Remove)-Service\b",
    r"\bSet-ExecutionPolicy\b",
    r"\b(chown|chmod|chgrp|icacls|takeown|setfacl)\b",
    r"\b(useradd|userdel|usermod|net\s+user|New-LocalUser|Remove-LocalUser)\b|(^|[;&|]\s*)passwd\b",
    r"\bcrontab\s+-r\b",
    r"\bschtasks\s+/(create|delete)\b|\b(Register|Unregister)-ScheduledTask\b",
    r"\breg\s+(add|delete|import)\b|\b(Set|New|Remove)-ItemProperty\b|\bsetx\b",
    r"\b(iptables|ufw|netsh|New-NetFirewallRule|Set-NetFirewallRule|Remove-NetFirewallRule)\b",
    r"\bgit\s+(push|reset\s+--hard|clean\s+-\w*f)\b",
    r"\bdocker\s+(rm|rmi|kill|stop|system\s+prune|volume\s+rm)\b",
    r"\bwmic\b[^;\n]*\b(call|delete)\b",
    # sensitive data
    r"(\.ssh|\.aws|\.gnupg|\.kube|id_rsa|id_ed25519|\.netrc|credentials|/etc/shadow|\.env\b)",
    r"(^|[;&|]\s*)(printenv|env)\s*($|[;&|])",
    r"Get-ChildItem\s+Env:|\bdir\s+env:",
])

WRITE = _rx([
    r">{1,2}(?!\s*(/dev/null|\$null|&|nul\b))",              # redirection (2>/dev/null is fine)
    # in COMMAND position only: "cat README.md" must not look like the `md` command
    r"(^|[;&|({=]\s*)(mkdir|md|New-Item|ni|touch|cp|copy|Copy-Item|cpi|mv|move|Move-Item|mi|ren|"
    r"rename|Rename-Item|rni|ln|truncate)\b",
    r"\b(Set-Content|Add-Content|Out-File|Clear-Content|tee)\b",
    r"\bsed\b[^;|&\n]*\s-i",
    r"\bsort\b[^;|&\n]*\s-o\b",
    r"\bcrontab\s+(?!-l\b)\S",                               # `crontab file` REPLACES the crontab
    r"\b(curl|wget|Invoke-WebRequest|iwr|Invoke-RestMethod|irm)\b",
    r"\btar\s+-?\w*[cx]\w*|\b(zip|unzip|Compress-Archive|Expand-Archive|gzip|gunzip)\b",
    r"\bgit\s+(commit|pull|clone|checkout|switch|merge|rebase|add|stash|fetch|config|remote|tag|"
    r"restore|rm|mv|init|apply|am|cherry-pick|revert|submodule|worktree|gc|prune)\b",
    r"\bgit\s+branch\s+(-[dDmMcC]|--delete|--move|--copy|--force)\b",
    r"\bxdg-open\b|\bStart-Process\b|(^|[;&|]\s*)open\s",
    r"\bdocker\s+(run|build|pull|exec|compose)\b",
    r"\bnpm\s+(install|i|run|ci)\b",
    r"\b(python3?|node|ruby|perl)\s+(?!--version|-V\b)",
    r"\bfind\b[^;|&\n]*\s-(exec|execdir|ok)\b",
    r"\$\(|`",                                                # command substitution
])

READ_TOKENS = {
    "ls", "dir", "cat", "head", "tail", "grep", "egrep", "fgrep", "rg", "find", "pwd",
    "whoami", "hostname", "uname", "df", "du", "free", "ps", "pgrep", "uptime", "date",
    "cal", "echo", "printf", "wc", "sort", "uniq", "tr", "cut", "awk", "sed", "column",
    "ip", "ifconfig", "ss", "netstat", "lsof", "ping", "nslookup", "dig", "host",
    "traceroute", "tracert", "sw_vers", "sysctl", "vm_stat", "lscpu", "lsblk", "lsusb",
    "lspci", "sha256sum", "shasum", "md5sum", "stat", "file", "which", "where", "type",
    "id", "groups", "ipconfig", "systeminfo", "tasklist", "ver", "findstr", "systemctl",
    "launchctl", "crontab", "git", "docker", "python", "python3", "pip", "pip3", "dpkg",
    "rpm", "brew", "winget", "pmset", "realpath", "basename", "dirname", "nproc", "arch",
    "tree", "journalctl", "log", "system_profiler", "dscl", "node", "npm", "true",
    "select-object", "where-object", "sort-object", "measure-object", "format-list",
    "format-table", "select-string", "test-connection", "test-path", "test-netconnection",
    "resolve-dnsname", "write-output", "write-host", "out-string", "foreach-object",
    "group-object", "convertto-json",
}


# Multi-purpose programs are only read-only for SOME subcommands.
# Before: `docker cp`, `docker start`, `git branch -D x`, `pip download`, `npm publish`
# passed as 'read' and ran without asking. Now an unknown subcommand = ask.
READ_SUBCOMMANDS = {
    "git": {"status", "log", "diff", "show", "branch", "rev-parse", "ls-files", "blame",
            "describe", "shortlog", "version", "--version", "grep", "reflog"},
    "docker": {"ps", "images", "version", "--version", "info", "inspect", "logs", "stats", "top"},
    "pip": {"list", "show", "freeze", "check", "--version", "-V"},
    "pip3": {"list", "show", "freeze", "check", "--version", "-V"},
    "npm": {"list", "ls", "view", "outdated", "--version", "-v", "config"},
    "brew": {"list", "info", "search", "outdated", "config", "doctor", "--version"},
    "winget": {"list", "show", "search", "--version"},
    "systemctl": {"status", "list-units", "list-unit-files", "is-active", "is-enabled", "show",
                  "--version", "--failed"},
    "launchctl": {"list", "print", "version"},
    "crontab": {"-l"},
    "dpkg": {"-l", "-L", "-s", "-S", "--list", "--status", "--listfiles", "--search"},
    "rpm": {"-q", "-qa", "-qi", "-ql", "-qf", "--query"},
    "python": {"--version", "-V"}, "python3": {"--version", "-V"},
    "node": {"--version", "-v"},
}


@dataclass
class Decision:
    level: str                    # read | write | danger | deny
    reasons: list = field(default_factory=list)


_RANK = {"read": 0, "write": 1, "danger": 2, "deny": 3}


def _segments(cmd: str):
    return [s.strip() for s in re.split(r"\|\||&&|[;|\n]", cmd) if s.strip()]


def _first_token(segment: str) -> str:
    s = segment.strip()
    s = re.sub(r"^\$\w+\s*=\s*", "", s)        # PowerShell: $t = ...
    s = s.lstrip("({$ ").lstrip("(")
    if not s:
        return ""
    return s.split()[0].lower().strip("()'\"{}")


def _all_segments_read_only(cmd: str) -> bool:
    for seg in _segments(cmd):
        raw_first = seg.split()[0] if seg.split() else ""
        tok = _first_token(seg)
        if not tok:
            continue
        if raw_first.startswith(("$", "'", '"', "[", "(")) and tok not in READ_TOKENS \
                and not tok.startswith("get-"):
            continue                           # expression / variable (dangerous cmdlets caught elsewhere)
        if tok in READ_SUBCOMMANDS:
            parts = seg.split()
            sub = parts[1].lower() if len(parts) > 1 else ""
            if sub not in READ_SUBCOMMANDS[tok]:
                return False
            continue
        if tok[0].isdigit() or tok in READ_TOKENS or tok.startswith("get-"):
            continue
        return False
    return True


def classify(command: str, os_key: str = "linux") -> Decision:
    cmd = command.strip()
    if not cmd:
        return Decision("deny", ["empty command"])

    for rx in DENY:
        if rx.search(cmd):
            return Decision("deny", [f"forbidden pattern: {rx.pattern[:60]}"])

    level, reasons = "read", []

    def bump(new, why):
        nonlocal level
        if _RANK[new] > _RANK[level]:
            level = new
        if why not in reasons:
            reasons.append(why)

    for rx in DANGER:
        m = rx.search(cmd)
        if m:
            bump("danger", f"risky operation: {m.group(0).strip()[:40]}")
    for rx in WRITE:
        m = rx.search(cmd)
        if m:
            bump("write", f"modifies state or runs code: {m.group(0).strip()[:40]}")
    if level == "read" and not _all_segments_read_only(cmd):
        bump("write", "command is not on the read-only allow-list")
    return Decision(level, reasons)


# ----------------------------------------------------------------------------- file tools
# Tools have no command line to scan, so they are judged on their PATHS instead.
_SYSTEM_PREFIXES = (
    "/etc", "/boot", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/proc", "/sys", "/dev",
    "/system", "/library", "/private/etc", "/var/lib", "/var/db",
    "c:/windows", "c:/program files", "c:/program files (x86)", "c:/programdata",
)
_SENSITIVE = re.compile(r"(^|/)(\.ssh|\.aws|\.gnupg|\.kube|\.docker|\.azure|\.config/gcloud)(/|$)|"
                        r"(^|/)(id_rsa|id_ed25519|\.netrc|\.pgpass|credentials(\.\w+)?|\.env(\.\w+)?)$",
                        re.IGNORECASE)


def _norm(p) -> str:
    return str(p).replace("\\", "/").rstrip("/").lower() or "/"


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def classify_tool(tool_level: str, paths: list, scope: str, preview_risk: str | None = None,
                  protected_dirs: tuple = (), keep_out_of: tuple = (),
                  except_in: tuple = (), removed: tuple = ()) -> Decision:
    """tool_level = what the tool does when it changes something (read|write|danger).
    preview_risk  = what the DRY RUN found (e.g. 'danger' when it would overwrite).
    protected_dirs: folders that must never be deleted/moved/overwritten as a whole
                    (home, filesystem roots, the agent's current dir).
    keep_out_of:    folders whose CONTENT must never be modified (the agent's own code/.env),
                    except inside except_in (the sandbox workspace).
    removed:        paths that disappear (delete target, move source): they must not be a
                    protected folder or a parent of one."""
    level = preview_risk if preview_risk and _RANK[preview_risk] > _RANK[tool_level] else tool_level
    reasons = [f"file tool ({level})"]
    if scope == "sandbox":                       # already confined to ./sandbox_workspace
        return Decision(level, reasons)
    writes = level != "read"
    for p in paths:
        n = _norm(p)
        if writes and (n == "/" or re.fullmatch(r"[a-z]:", n)):
            return Decision("deny", [f"refusing to modify a drive/filesystem root: {p}"])
        if writes and any(_under(n, s) for s in _SYSTEM_PREFIXES):
            return Decision("deny", [f"system location: {p}"])
        if writes and any(_under(n, _norm(k)) for k in keep_out_of) \
                and not any(_under(n, _norm(e)) for e in except_in):
            return Decision("deny", [f"the agent's own files are protected: {p}"])
        if _SENSITIVE.search(n):
            if _RANK["danger"] > _RANK[level]:
                level = "danger"
            reasons.append(f"sensitive location (keys/credentials): {p}")
    for p in removed:
        n = _norm(p)
        if any(n == _norm(d) or _under(_norm(d), n) for d in protected_dirs):
            return Decision("deny", [f"refusing to delete/move a protected folder or one of its parents: {p}"])
    return Decision(level, reasons)
