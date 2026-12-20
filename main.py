from agent import Agent
from config import ENV_FILE, ENV_FILE_FOUND, HOST_EXEC, HOST_WORKDIR, MODEL
from sanitizer import InputRejected


def main():
    agent = Agent()
    print("System Agent v2 ready. Type 'exit' to quit.")
    print(f"Detected: {agent.osinfo.describe()}")
    print(f".env file: {'found' if ENV_FILE_FOUND else 'NOT FOUND (expected at ' + str(ENV_FILE) + ')'}"
          f" | model: {MODEL}")
    print("Host execution:", "ENABLED (approval rules apply)" if HOST_EXEC
          else "DISABLED (sandbox only; set HOST_EXEC=1 in .env to enable)")
    if HOST_EXEC:
        print(f"Host commands start in: {HOST_WORKDIR}")
    print("Sandbox folder: ./sandbox_workspace  (seen as /app/workspace)")
    print("File tools act on:", "the real machine (relative to the current directory)" if HOST_EXEC
          else "./sandbox_workspace only")
    print()
    while True:
        try:
            user = input("You > ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if user.lower() in {"exit", "quit"}:
            break
        if not user:
            continue
        try:
            print("\nAgent >", agent.handle(user), "\n")
        except InputRejected as e:
            print(f"\n[Blocked] {e}\n")
        except Exception as e:
            print(f"\n[Error] {type(e).__name__}: {e}\n")


if __name__ == "__main__":
    main()
