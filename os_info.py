import getpass
import platform
import shutil
from dataclasses import dataclass


@dataclass
class OSInfo:
    key: str          # "windows" | "macos" | "linux"
    name: str
    version: str
    arch: str
    shell: str        # human name of the shell
    shell_cmd: list   # argv prefix; the command string is appended
    user: str

    def describe(self) -> str:
        return (f"{self.name} {self.version} ({self.arch}), shell: {self.shell}, "
                f"user: {self.user}")


def detect() -> OSInfo:
    system = platform.system()
    if system == "Windows":
        exe = shutil.which("powershell") or shutil.which("pwsh") or "powershell"
        return OSInfo("windows", "Windows", platform.version(), platform.machine(),
                      "PowerShell", [exe, "-NoProfile", "-NonInteractive", "-Command"],
                      getpass.getuser())
    key = "macos" if system == "Darwin" else "linux"
    exe = shutil.which("bash") or shutil.which("sh") or "/bin/sh"
    name = "macOS" if key == "macos" else "Linux"
    return OSInfo(key, name, platform.release(), platform.machine(), "bash",
                  [exe, "-c"], getpass.getuser())
