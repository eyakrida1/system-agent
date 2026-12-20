"""Deterministic file tools (Layer 4b): check FIRST, then act, then report what happened.

Why tools instead of letting the model write shell commands for files?
  * A plan cannot express "if the folder exists, stop; otherwise create it": steps simply
    run one after the other. `Test-Path` prints False with exit code 0, so the agent saw
    "OK" and still ran (or skipped) the creation blindly.
  * A tool does the check and the action in ONE place, in Python, the same way every
    time, on Windows, macOS and Linux. No quoting problems, no PowerShell vs bash mix-up.
  * Every tool runs twice: first as a DRY RUN (what would change?), then for real.
    If nothing would change ("folder already exists") nothing is executed and no approval
    is asked. If something would be destroyed (overwrite, delete) the dry run says so and
    the approval level goes up to 'danger'.

Each tool returns a ToolResult with a status:
  ok         -> it did (or, in a dry run, would do) what was asked
  unchanged  -> nothing to do: the goal was already true ("already exists")
  conflict   -> cannot do it without destroying something the user did not mention
                (e.g. a FILE named like the folder to create, destination exists)
  error      -> could not do it (missing source, permission denied, ...)

Paths:
  host scope    -> the real machine; relative paths start at the agent's current directory
  sandbox scope -> confined to ./sandbox_workspace (the container sees it as /app/workspace);
                   nothing outside it can be touched, '..' tricks are rejected.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from config import TOOL_MAX_LIST, TOOL_MAX_READ_CHARS, TOOL_MAX_SCAN, WORKSPACE_DIR

SANDBOX_MOUNT = "/app/workspace"


class ToolError(Exception):
    """The CALL is wrong: unknown tool, missing/invalid argument, path outside the sandbox."""


@dataclass
class ToolResult:
    status: str                  # ok | unchanged | conflict | error
    message: str                 # one human sentence
    data: str = ""               # long output (listing, file content)
    risk: str | None = None      # dry run only: raise the approval level (e.g. 'danger')

    @property
    def changed(self) -> bool:
        return self.status == "ok"


@dataclass
class ToolContext:
    scope: str                   # "host" | "sandbox"
    cwd: Path                    # host: agent.cwd ; ignored in sandbox scope

    @property
    def root(self) -> Path:
        return WORKSPACE_DIR.resolve()

    def resolve(self, raw) -> Path:
        if not isinstance(raw, str) or not raw.strip():
            raise ToolError("a path must be a non-empty string")
        s = os.path.expandvars(raw.strip().strip("\"'"))
        if self.scope == "sandbox":
            s = s.replace("\\", "/")
            if s == SANDBOX_MOUNT or s.startswith(SANDBOX_MOUNT + "/"):
                s = s[len(SANDBOX_MOUNT):].lstrip("/") or "."
            p = Path(s)
            if p.is_absolute() or s.startswith("~") or (len(s) > 1 and s[1] == ":"):
                raise ToolError(f"sandbox paths must be relative to {SANDBOX_MOUNT}: {raw!r}")
            p = (self.root / p).resolve()
            if p != self.root and self.root not in p.parents:
                raise ToolError(f"path escapes the sandbox workspace: {raw!r}")
            return p
        p = Path(s).expanduser()
        return (p if p.is_absolute() else self.cwd / p).resolve()

    def show(self, p: Path) -> str:
        if self.scope == "sandbox":
            rel = p.relative_to(self.root).as_posix()
            return SANDBOX_MOUNT if rel == "." else f"{SANDBOX_MOUNT}/{rel}"
        return str(p)


@dataclass
class Arg:
    name: str
    kind: type                   # str | bool | int
    required: bool
    help: str
    is_path: bool = False


@dataclass
class Tool:
    name: str
    level: str                   # read | write | danger : what it does WHEN it changes something
    summary: str
    args: list[Arg]
    fn: Callable[[ToolContext, dict, bool], ToolResult] = field(repr=False)

    def signature(self) -> str:
        parts = [a.name if a.required else f"{a.name}?" for a in self.args]
        return f"{self.name}({', '.join(parts)})"


# ----------------------------------------------------------------------------- helpers
def _kind(p: Path) -> str:
    if p.is_symlink():
        return "link"
    return "folder" if p.is_dir() else "file" if p.exists() else "missing"


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def _missing_parents(p: Path) -> list[Path]:
    out, cur = [], p.parent
    while not cur.exists() and cur != cur.parent:
        out.append(cur)
        cur = cur.parent
    return list(reversed(out))


def _same_bytes(a: Path, b: Path) -> bool:
    if a.stat().st_size != b.stat().st_size:
        return False
    with open(a, "rb") as fa, open(b, "rb") as fb:
        while True:
            x, y = fa.read(65536), fb.read(65536)
            if x != y:
                return False
            if not x:
                return True


def _parents_note(ctx: ToolContext, parents: list[Path], dry: bool = False) -> str:
    if not parents:
        return ""
    verb = "will also create" if dry else "also created"
    return f" ({verb} missing folder(s): {', '.join(ctx.show(x) for x in parents)})"


# ----------------------------------------------------------------------------- read tools
def path_exists(ctx, a, dry):
    p = ctx.resolve(a["path"])
    if dry:
        return ToolResult("ok", f"Will check {ctx.show(p)}")
    k = _kind(p)
    if k == "missing":
        return ToolResult("unchanged", f"Does not exist: {ctx.show(p)}")
    st = p.stat()
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
    extra = f", {_size(st.st_size)}" if k == "file" else ""
    return ToolResult("unchanged", f"Exists ({k}{extra}, modified {when}): {ctx.show(p)}")


def list_directory(ctx, a, dry):
    p = ctx.resolve(a.get("path") or ".")
    pattern = a.get("pattern") or "*"
    if not p.is_dir():
        return ToolResult("error", f"Not a folder: {ctx.show(p)}")
    if dry:
        return ToolResult("ok", f"Will list {ctx.show(p)}")
    entries = sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
    entries = [e for e in entries if fnmatch.fnmatch(e.name.lower(), pattern.lower())]
    lines = []
    for e in entries[:TOOL_MAX_LIST]:
        try:
            lines.append(f"[dir]  {e.name}/" if e.is_dir() else f"[file] {e.name}  ({_size(e.stat().st_size)})")
        except OSError:
            lines.append(f"[?]    {e.name}")
    if len(entries) > TOOL_MAX_LIST:
        lines.append(f"... and {len(entries) - TOOL_MAX_LIST} more")
    n_dir = sum(1 for e in entries if e.is_dir())
    return ToolResult("unchanged", f"{ctx.show(p)}: {n_dir} folder(s), {len(entries) - n_dir} file(s)",
                      "\n".join(lines) or "(empty)")


def read_file(ctx, a, dry):
    p = ctx.resolve(a["path"])
    if not p.is_file():
        return ToolResult("error", f"Not a file: {ctx.show(p)}")
    if dry:
        return ToolResult("ok", f"Will read {ctx.show(p)}")
    limit = min(int(a.get("max_chars") or TOOL_MAX_READ_CHARS), TOOL_MAX_READ_CHARS)
    raw = p.read_bytes()[: limit * 4]
    if b"\x00" in raw[:8192]:
        return ToolResult("error", f"{ctx.show(p)} looks like a binary file; not shown.")
    text = raw.decode("utf-8", "replace")
    cut = len(text) > limit or p.stat().st_size > len(raw)
    text = text[:limit]
    return ToolResult("unchanged", f"Read {ctx.show(p)} ({_size(p.stat().st_size)})"
                      + (" - truncated" if cut else ""), text)


SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "$Recycle.Bin", "AppData"}


def find_files(ctx, a, dry):
    base = ctx.resolve(a.get("path") or ".")
    pattern = a["pattern"]
    if not base.is_dir():
        return ToolResult("error", f"Not a folder: {ctx.show(base)}")
    if dry:
        return ToolResult("ok", f"Will search {ctx.show(base)} for {pattern}")
    hits, scanned, stopped = [], 0, False
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in dirs + files:
            scanned += 1
            if fnmatch.fnmatch(name.lower(), pattern.lower()):
                hits.append(Path(root) / name)
        if scanned >= TOOL_MAX_SCAN or len(hits) >= TOOL_MAX_LIST:
            stopped = True
            break
    msg = f"Found {len(hits)} match(es) for '{pattern}' under {ctx.show(base)}"
    if stopped:
        msg += " (search stopped early: limit reached)"
    return ToolResult("unchanged", msg, "\n".join(ctx.show(h) for h in hits) or "(no match)")


# ----------------------------------------------------------------------------- write tools
def ensure_directory(ctx, a, dry):
    p = ctx.resolve(a["path"])
    k = _kind(p)
    if k == "folder":
        return ToolResult("unchanged", f"Folder already exists: {ctx.show(p)} - nothing created.")
    if k != "missing":
        return ToolResult("conflict", f"A {k} with that name already exists: {ctx.show(p)}. "
                                      "No folder was created.")
    parents = _missing_parents(p)
    if dry:
        return ToolResult("ok", f"Will create folder {ctx.show(p)}{_parents_note(ctx, parents, dry=True)}")
    p.mkdir(parents=True, exist_ok=True)
    return ToolResult("ok", f"Created folder {ctx.show(p)}{_parents_note(ctx, parents)}")


def ensure_file(ctx, a, dry):
    p = ctx.resolve(a["path"])
    k = _kind(p)
    if k == "file":
        return ToolResult("unchanged", f"File already exists: {ctx.show(p)} - left unchanged.")
    if k != "missing":
        return ToolResult("conflict", f"A {k} with that name already exists: {ctx.show(p)}.")
    parents = _missing_parents(p)
    if dry:
        return ToolResult("ok", f"Will create file {ctx.show(p)}{_parents_note(ctx, parents, dry=True)}")
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "x", encoding="utf-8", newline="") as f:     # 'x' = fail if it appeared meanwhile
        f.write(a.get("content") or "")
    return ToolResult("ok", f"Created file {ctx.show(p)}{_parents_note(ctx, parents)}")


def write_file(ctx, a, dry):
    p = ctx.resolve(a["path"])
    content = a["content"]
    overwrite = bool(a.get("overwrite"))
    k = _kind(p)
    if k not in ("missing", "file"):
        return ToolResult("conflict", f"A {k} with that name already exists: {ctx.show(p)}.")
    risk = None
    if k == "file":
        if p.read_bytes() == content.encode("utf-8"):
            return ToolResult("unchanged", f"{ctx.show(p)} already has exactly this content.")
        if not overwrite:
            return ToolResult("conflict", f"{ctx.show(p)} already exists with different content; "
                                          "NOT overwritten. Ask explicitly to overwrite it.")
        risk = "danger"
    parents = _missing_parents(p)
    verb = "overwrite" if k == "file" else "create"
    if dry:
        return ToolResult("ok", f"Will {verb} {ctx.show(p)} ({len(content)} characters)"
                          + _parents_note(ctx, parents, dry=True), risk=risk)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="")
    return ToolResult("ok", f"{'Overwrote' if k == 'file' else 'Created'} {ctx.show(p)} "
                            f"({len(content)} characters){_parents_note(ctx, parents)}")


def append_file(ctx, a, dry):
    p = ctx.resolve(a["path"])
    content = a["content"]
    k = _kind(p)
    if k not in ("missing", "file"):
        return ToolResult("conflict", f"A {k} with that name already exists: {ctx.show(p)}.")
    if dry:
        return ToolResult("ok", f"Will append {len(content)} characters to {ctx.show(p)}"
                          + (" (the file does not exist yet: it will be created)" if k == "missing" else ""))
    p.parent.mkdir(parents=True, exist_ok=True)
    prefix = ""
    if k == "file" and p.stat().st_size:
        with open(p, "rb") as f:
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                prefix = "\n"                        # new text starts on its own line
    with open(p, "a", encoding="utf-8", newline="") as f:
        f.write(prefix + content)
    return ToolResult("ok", f"Appended {len(content)} characters to {ctx.show(p)}"
                      + (" (file created)" if k == "missing" else ""))


def _destination(ctx, src: Path, raw_dst: str) -> Path:
    dst = ctx.resolve(raw_dst)
    return dst / src.name if dst.is_dir() else dst       # like cp/mv: into an existing folder


def copy_file(ctx, a, dry):
    src = ctx.resolve(a["source"])
    if _kind(src) == "missing":
        return ToolResult("error", f"Source not found: {ctx.show(src)}")
    if src.is_dir():
        return ToolResult("error", f"{ctx.show(src)} is a folder: use copy_directory.")
    dst = _destination(ctx, src, a["destination"])
    if dst == src:
        return ToolResult("unchanged", "Source and destination are the same file.")
    overwrite, risk = bool(a.get("overwrite")), None
    if dst.exists():
        if dst.is_dir():
            return ToolResult("conflict", f"A folder already exists at {ctx.show(dst)}.")
        if _same_bytes(src, dst):
            return ToolResult("unchanged", f"{ctx.show(dst)} already exists and is identical - nothing copied.")
        if not overwrite:
            return ToolResult("conflict", f"{ctx.show(dst)} already exists with different content; "
                                          "NOT overwritten. Ask explicitly to overwrite it.")
        risk = "danger"
    parents = _missing_parents(dst)
    if dry:
        return ToolResult("ok", f"Will copy {ctx.show(src)} -> {ctx.show(dst)}"
                          + (" (REPLACING the existing file)" if risk else "")
                          + _parents_note(ctx, parents, dry=True), risk=risk)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return ToolResult("ok", f"Copied {ctx.show(src)} -> {ctx.show(dst)}{_parents_note(ctx, parents)}")


def copy_directory(ctx, a, dry):
    src = ctx.resolve(a["source"])
    if not src.is_dir():
        return ToolResult("error", f"Not a folder: {ctx.show(src)}")
    dst = _destination(ctx, src, a["destination"])
    if dst == src or src in dst.parents:
        return ToolResult("error", "Cannot copy a folder into itself.")
    merge, risk = bool(a.get("overwrite")), None
    if dst.exists():
        if not merge:
            return ToolResult("conflict", f"{ctx.show(dst)} already exists; nothing copied. "
                                          "Ask explicitly to merge/overwrite.")
        risk = "danger"
    if dry:
        n = sum(len(f) for _, _, f in os.walk(src))
        return ToolResult("ok", f"Will copy folder {ctx.show(src)} -> {ctx.show(dst)} ({n} file(s))"
                          + (" MERGING into the existing folder, replacing same-name files" if risk else ""),
                          risk=risk)
    shutil.copytree(src, dst, dirs_exist_ok=merge)
    return ToolResult("ok", f"Copied folder {ctx.show(src)} -> {ctx.show(dst)}")


def move_path(ctx, a, dry):
    src = ctx.resolve(a["source"])
    if _kind(src) == "missing":
        return ToolResult("error", f"Source not found: {ctx.show(src)}")
    dst = _destination(ctx, src, a["destination"])
    if dst == src:
        return ToolResult("unchanged", "Source and destination are the same.")
    if src.is_dir() and src in dst.parents:
        same_name = a["source"].lower() == a["destination"].lower() and a["source"] != a["destination"]
        hint = " (Windows ignores upper/lower case: these are the SAME folder)" if same_name else ""
        return ToolResult("error", f"Cannot move a folder into itself{hint}: {ctx.show(src)}")
    overwrite, risk = bool(a.get("overwrite")), None
    if dst.exists():
        if dst.is_dir() or src.is_dir() or not overwrite:
            return ToolResult("conflict", f"{ctx.show(dst)} already exists; nothing moved.")
        risk = "danger"
    parents = _missing_parents(dst)
    if dry:
        return ToolResult("ok", f"Will move {ctx.show(src)} -> {ctx.show(dst)}"
                          + (" (REPLACING the existing file)" if risk else "")
                          + _parents_note(ctx, parents, dry=True), risk=risk)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    return ToolResult("ok", f"Moved {ctx.show(src)} -> {ctx.show(dst)}{_parents_note(ctx, parents)}")


def delete_path(ctx, a, dry):
    p = ctx.resolve(a["path"])
    recursive = bool(a.get("recursive"))
    k = _kind(p)
    if k == "missing":
        return ToolResult("unchanged", f"Already absent: {ctx.show(p)} - nothing deleted.")
    if ctx.scope == "sandbox" and p == ctx.root:
        raise ToolError("refusing to delete the sandbox workspace itself")
    if k == "folder":
        n = sum(len(f) + len(d) for _, d, f in os.walk(p))
        if n and not recursive:
            return ToolResult("conflict", f"{ctx.show(p)} is a folder with {n} item(s) inside; "
                                          "NOT deleted (ask explicitly to delete it with its content).")
        if dry:
            return ToolResult("ok", f"Will DELETE folder {ctx.show(p)} and its {n} item(s)", risk="danger")
        shutil.rmtree(p)
        return ToolResult("ok", f"Deleted folder {ctx.show(p)} ({n} item(s) inside)")
    if dry:
        return ToolResult("ok", f"Will DELETE {k} {ctx.show(p)}", risk="danger")
    p.unlink()
    return ToolResult("ok", f"Deleted {k} {ctx.show(p)}")


# ----------------------------------------------------------------------------- registry
_P = lambda name, help_: Arg(name, str, True, help_, is_path=True)      # noqa: E731

TOOLS: dict[str, Tool] = {t.name: t for t in [
    Tool("path_exists", "read", "check whether a file/folder exists (type, size, date)",
         [_P("path", "file or folder")], path_exists),
    Tool("list_directory", "read", "list a folder (folders first, sizes); pattern like '*.pdf'",
         [Arg("path", str, False, "folder, default current", True),
          Arg("pattern", str, False, "glob filter")], list_directory),
    Tool("read_file", "read", "show the content of a text file",
         [_P("path", "file"), Arg("max_chars", int, False, "limit")], read_file),
    Tool("find_files", "read", "search recursively by name pattern, e.g. '*.docx' or 'report*'",
         [Arg("pattern", str, True, "glob"), Arg("path", str, False, "where to start", True)], find_files),
    Tool("ensure_directory", "write", "create a folder (and missing parents) ONLY if missing; "
         "otherwise reports 'already exists'", [_P("path", "folder")], ensure_directory),
    Tool("ensure_file", "write", "create a file ONLY if missing (optional initial content); "
         "an existing file is never touched",
         [_P("path", "file"), Arg("content", str, False, "initial text")], ensure_file),
    Tool("write_file", "write", "write text to a file; an existing different file is only replaced "
         "when overwrite=true",
         [_P("path", "file"), Arg("content", str, True, "text"),
          Arg("overwrite", bool, False, "default false")], write_file),
    Tool("append_file", "write", "add text at the end of a file (creates it if missing)",
         [_P("path", "file"), Arg("content", str, True, "text")], append_file),
    Tool("copy_file", "write", "copy ONE file; if destination is a folder, copies into it; "
         "identical destination = nothing to do; different = conflict unless overwrite=true",
         [_P("source", "file"), _P("destination", "file or folder"),
          Arg("overwrite", bool, False, "default false")], copy_file),
    Tool("copy_directory", "write", "copy a folder with its content",
         [_P("source", "folder"), _P("destination", "new folder or existing parent"),
          Arg("overwrite", bool, False, "merge into existing, default false")], copy_directory),
    Tool("move_path", "write", "move OR rename a file/folder",
         [_P("source", "file or folder"), _P("destination", "new path or existing folder"),
          Arg("overwrite", bool, False, "replace an existing file, default false")], move_path),
    Tool("delete_path", "danger", "delete a file, or a folder (non-empty folder needs recursive=true)",
         [_P("path", "file or folder"), Arg("recursive", bool, False, "default false")], delete_path),
]}


def catalog() -> str:
    """Tool list for the planner prompt."""
    return "\n".join(f"- {t.signature()}  [{t.level}] {t.summary}" for t in TOOLS.values())


def parse_call(code: str) -> tuple[Tool, dict]:
    """Accept {"tool": "x", "args": {...}} or the flat {"tool": "x", "path": ...}."""
    try:
        obj = json.loads(code)
    except json.JSONDecodeError as e:
        raise ToolError(f"tool call is not valid JSON ({e.msg})") from None
    if not isinstance(obj, dict) or "tool" not in obj:
        raise ToolError('tool call must be a JSON object with a "tool" key')
    name = str(obj["tool"]).strip()
    tool = TOOLS.get(name)
    if tool is None:
        raise ToolError(f"unknown tool {name!r}; available: {', '.join(TOOLS)}")
    args = obj.get("args")
    if args is None:
        args = {k: v for k, v in obj.items() if k != "tool"}
    if not isinstance(args, dict):
        raise ToolError('"args" must be an object')
    known = {a.name: a for a in tool.args}
    unknown = set(args) - set(known)
    if unknown:
        raise ToolError(f"{name}: unknown argument(s) {sorted(unknown)}; expected {tool.signature()}")
    clean = {}
    for spec in tool.args:
        if spec.name not in args or args[spec.name] is None:
            if spec.required:
                raise ToolError(f"{name}: missing argument '{spec.name}'")
            continue
        v = args[spec.name]
        if spec.kind is bool:
            if isinstance(v, str):
                v = v.strip().lower() in {"true", "1", "yes"}
            clean[spec.name] = bool(v)
        elif spec.kind is int:
            try:
                clean[spec.name] = int(v)
            except (TypeError, ValueError):
                raise ToolError(f"{name}: '{spec.name}' must be a number") from None
        else:
            if not isinstance(v, str):
                raise ToolError(f"{name}: '{spec.name}' must be text")
            if "<" in v and ">" in v and spec.is_path:
                raise ToolError(f"{name}: placeholder left in '{spec.name}': {v!r}")
            clean[spec.name] = v
    return tool, clean


def describe_call(tool: Tool, args: dict) -> str:
    shown = ", ".join(f"{k}={v!r}" if len(str(v)) < 80 else f"{k}=<{len(str(v))} chars>"
                      for k, v in args.items())
    return f"{tool.name}({shown})"


def path_args(tool: Tool, args: dict, ctx: ToolContext) -> list[Path]:
    return [ctx.resolve(args[a.name]) for a in tool.args if a.is_path and a.name in args]


def removed_paths(tool: Tool, args: dict, ctx: ToolContext) -> list[Path]:
    """Paths that DISAPPEAR when the tool runs."""
    if tool.name == "delete_path":
        return [ctx.resolve(args["path"])]
    if tool.name == "move_path":
        return [ctx.resolve(args["source"])]
    return []


def run_tool(tool: Tool, args: dict, ctx: ToolContext, dry_run: bool) -> ToolResult:
    """Never raises for OS problems: they become status 'error'. ToolError still raises."""
    try:
        return tool.fn(ctx, args, dry_run)
    except ToolError:
        raise
    except PermissionError as e:
        return ToolResult("error", f"Permission denied: {e.filename or e}")
    except FileExistsError as e:
        return ToolResult("conflict", f"Appeared meanwhile, not touched: {e.filename or e}")
    except OSError as e:
        return ToolResult("error", f"{type(e).__name__}: {e}")


# ----------------------------------------------------------------------------- shell -> tool
# Safety net: small models keep writing `New-Item` / `mkdir` / `Move-Item` even when told to use
# tools (and old skills may tell them to). A plain shell command gives NO check: exit code 0 and
# no output was reported as "DONE". So before a host command runs, simple file commands are
# converted into the equivalent tool call. Anything we do not fully understand is left alone.
_TOKEN = re.compile(r'"([^"]*)"|\'([^\']*)\'|(\S+)')
_UNSAFE_CHARS = set(";|&$(){}`<>*?\n")

_SPEC = {   # command names -> (kind, value flags, switch flags)
    "mkdir": "mkdir", "md": "mkdir",
    "new-item": "new-item", "ni": "new-item",
    "touch": "touch",
    "test-path": "test-path",
    "move-item": "move", "mv": "move", "move": "move", "mi": "move",
    "copy-item": "copy", "cp": "copy", "copy": "copy", "cpi": "copy",
    "rename-item": "rename", "ren": "rename", "rni": "rename",
    "remove-item": "remove", "rm": "remove", "del": "remove", "erase": "remove",
    "rd": "remove", "ri": "remove", "rmdir": "rmdir",
}
_VALUE_FLAGS = {"-path": "path", "-literalpath": "path", "-destination": "dest", "-name": "name",
                "-itemtype": "type", "-type": "type", "-newname": "newname", "-value": "value"}
_SWITCHES = {"-force": "force", "-f": "force", "-recurse": "recurse", "-r": "recurse",
             "-R": "recurse", "-rf": "recurse_force", "-fr": "recurse_force", "-p": "parents",
             "--parents": "parents", "-v": None, "-verbose": None, "-confirm:$false": None}


def _tokens(cmd: str) -> list[str] | None:
    if any(c in _UNSAFE_CHARS for c in cmd.replace("-Confirm:$false", "")):
        return None                       # pipes, variables, wildcards, several commands...
    return [next(g for g in m.groups() if g is not None) for m in _TOKEN.finditer(cmd)]


def from_shell(cmd: str, ctx: ToolContext) -> tuple[Tool, dict] | None:
    """'New-Item -ItemType Directory -Path "x"' -> (ensure_directory, {'path': 'x'}), else None."""
    toks = _tokens(cmd.strip())
    if not toks:
        return None
    kind = _SPEC.get(toks[0].lower())
    if not kind:
        return None
    named, flags, pos = {}, set(), []
    it = iter(toks[1:])
    for t in it:
        low = t if t in ("-R",) else t.lower()
        if low in _VALUE_FLAGS:
            v = next(it, None)
            if v is None:
                return None
            named[_VALUE_FLAGS[low]] = v
        elif low in _SWITCHES:
            if _SWITCHES[low] == "recurse_force":
                flags |= {"recurse", "force"}
            elif _SWITCHES[low]:
                flags.add(_SWITCHES[low])
        elif t.startswith("-") and len(t) > 1:
            return None                   # an option we do not model: run the real command
        else:
            pos.append(t)

    def first_path():
        return named.get("path") or (pos.pop(0) if pos else None)

    if kind in ("mkdir", "new-item", "touch", "test-path"):
        path = first_path()
        if kind == "new-item" and "name" in named:
            path = str(Path(path) / named["name"]) if path else named["name"]
        if not path or pos:
            return None
        if kind == "mkdir":
            return TOOLS["ensure_directory"], {"path": path}
        if kind == "touch":
            return TOOLS["ensure_file"], {"path": path}
        if kind == "test-path":
            return TOOLS["path_exists"], {"path": path}
        t = named.get("type", "").lower()
        if t in ("directory", "dir", "folder"):
            return TOOLS["ensure_directory"], {"path": path}
        if t == "file":
            args = {"path": path}
            if "value" in named:
                args["content"] = named["value"]
            return TOOLS["ensure_file"], args
        return None

    if kind in ("move", "copy"):
        src = first_path()
        dst = named.get("dest") or (pos.pop(0) if pos else None)
        if not src or not dst or pos:
            return None
        if kind == "move":
            args = {"source": src, "destination": dst}
            if "force" in flags:
                args["overwrite"] = True
            return TOOLS["move_path"], args
        try:
            is_dir = ctx.resolve(src).is_dir()
        except ToolError:
            return None
        if is_dir:
            if "recurse" not in flags:
                return None
            return TOOLS["copy_directory"], {"source": src, "destination": dst}
        args = {"source": src, "destination": dst}
        if "force" in flags:
            args["overwrite"] = True
        return TOOLS["copy_file"], args

    if kind == "rename":
        src = first_path()
        new = named.get("newname") or (pos.pop(0) if pos else None)
        if not src or not new or pos or "/" in new or "\\" in new:
            return None
        return TOOLS["move_path"], {"source": src, "destination": str(Path(src).parent / new)}

    if kind in ("remove", "rmdir"):
        path = first_path()
        if not path or pos:
            return None
        return TOOLS["delete_path"], {"path": path, "recursive": "recurse" in flags}
    return None
