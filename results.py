from dataclasses import dataclass


@dataclass
class ExecResult:
    success: bool
    stdout: str
    stderr: str
    exit_code: int
