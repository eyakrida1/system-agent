# Skill: host shell commands (MODE: host)
- Use the syntax of the detected OS and shell (PowerShell on Windows, bash on Linux/macOS).
- Exactly one command per step (pipes allowed). Chain steps instead of long scripts.
- Non-interactive only: never use top, vim, nano, less, or anything that prompts.
- Prefer read-only inspection first (list, check, find) before any change.
- Quote paths that contain spaces. Never guess paths: discover them with a read-only step.
- Use the vetted reference snippets when one matches; replace every <PLACEHOLDER>.
- Do not use: nested shells, encoded commands, eval/iex, download-and-execute, wildcards on / or ~.
- Do not use sudo unless the task truly needs administrator rights.
