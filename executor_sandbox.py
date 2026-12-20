"""Docker sandbox: runs a Python script in an isolated, network-less container."""
import os
import shutil
import uuid
import docker
from config import (DOCKER_IMAGE, EXEC_TIMEOUT, MAX_OUTPUT_CHARS, MEM_LIMIT,
                    RUNS_DIR, WORKSPACE_DIR)
from results import ExecResult


def _dec(b: bytes) -> str:
    s = b.decode("utf-8", "replace")
    return s if len(s) <= MAX_OUTPUT_CHARS else s[:MAX_OUTPUT_CHARS] + "\n...[truncated]"


def _user() -> str | None:
    """Run as YOUR uid on Linux/macOS. Before, the container ran as root and every file it
    created in ./sandbox_workspace was owned by root: you could not edit or delete it."""
    if hasattr(os, "getuid"):
        return f"{os.getuid()}:{os.getgid()}"
    return None                                  # Windows: Docker Desktop maps ownership itself


def run_in_sandbox(code: str) -> ExecResult:
    run_dir = RUNS_DIR / uuid.uuid4().hex
    run_dir.mkdir(parents=True)
    (run_dir / "task.py").write_text(code, encoding="utf-8")
    container = None
    try:
        try:
            client = docker.from_env()
            client.ping()
        except Exception as e:
            return ExecResult(False, "", f"Docker is not available: {e}", -1)
        try:
            container = client.containers.run(
                DOCKER_IMAGE, ["python", "/app/script/task.py"], detach=True,
                network_mode="none", mem_limit=MEM_LIMIT, nano_cpus=1_000_000_000,
                pids_limit=128, cap_drop=["ALL"], security_opt=["no-new-privileges"],
                working_dir="/app/workspace", user=_user(),
                environment={"HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1"},
                volumes={
                    str(WORKSPACE_DIR): {"bind": "/app/workspace", "mode": "rw"},
                    str(run_dir): {"bind": "/app/script", "mode": "ro"},
                },
            )
            try:
                code_ = container.wait(timeout=EXEC_TIMEOUT).get("StatusCode", -1)
            except Exception:
                container.kill()
                out = _dec(container.logs(stdout=True, stderr=False))
                return ExecResult(False, out, f"Timeout: killed after {EXEC_TIMEOUT}s", -1)
            out = _dec(container.logs(stdout=True, stderr=False))
            err = _dec(container.logs(stdout=False, stderr=True))
            return ExecResult(code_ == 0, out, err, code_)
        except docker.errors.ImageNotFound:
            return ExecResult(False, "", f"Image missing. Run: docker pull {DOCKER_IMAGE}", -1)
        except Exception as e:
            return ExecResult(False, "", f"Sandbox error: {e}", -1)
    finally:
        if container is not None:
            try:
                container.remove(force=True)
            except Exception:
                pass
        shutil.rmtree(run_dir, ignore_errors=True)
