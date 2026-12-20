import re
import llm as _llm
from textfix import normalize

# Inputs that look like shell commands -> always a task
COMMAND_WORDS = {
    "ls", "dir", "pwd", "cd", "whoami", "hostname", "ipconfig", "ifconfig", "ping",
    "cat", "type", "df", "du", "ps", "tasklist", "systeminfo", "uname", "uptime",
    "mkdir", "cp", "mv", "rm", "del", "echo", "netstat", "tree", "git", "docker",
}

# NOTE: these patterns run on normalize(text): lowercase, accent-free, typo-repaired.
SYSTEM_HINTS = re.compile(
    r"\b(my (os|system|computer|pc|laptop|machine|ip|disk|ram|memory|cpu|folder|"
    r"directory|files?|drive|network|processes)|"
    r"(current|working) (folder|directory|dir|path)|operating system|which os|what os|"
    r"os version|ip address|disk space|free space|memory usage|cpu usage|"
    r"running processes|open ports|installed (programs|software|apps)|"
    # French
    r"mon (systeme|ordinateur|pc|ip|disque|memoire|dossier|repertoire)|"
    r"(dossier|repertoire) (courant|actuel)|espace disque|adresse ip)\b",
    re.IGNORECASE,
)

ACTION_ON_FILES = re.compile(
    r"\b(create|make|delete|remove|rename|move|copy|list|show|find|count|read|write|zip|unzip|"
    r"creer|cree|supprime\w*|efface\w*|liste\w*|affiche\w*|montre\w*|trouve\w*|compte\w*|"
    r"renomme\w*|deplace\w*|copie\w*|lis|ecris)\b"
    r".{0,60}\b(folders?|directory|directories|files?|dossiers?|fichiers?|repertoires?)\b",
    re.IGNORECASE,
)

# A file name (word.ext) next to an action verb is a file task: "copy hello.txt to b.txt"
FILENAME = re.compile(r"(?<![\w/.])[\w\-]+\.[a-z][a-z0-9]{0,4}\b", re.IGNORECASE)
FILE_VERBS = re.compile(
    r"\b(create|make|delete|remove|rename|move|copy|list|show|find|count|read|write|zip|unzip|"
    r"open|cat|display|print|content|contents|edit|append|search|check|"
    r"creer|cree|supprime\w*|efface\w*|affiche\w*|montre\w*|trouve\w*|compte\w*|"
    r"renomme\w*|deplace\w*|copie\w*|lis|ecris|contenu|where|locate|ou)\b", re.IGNORECASE)

# "where is reports" / "does notes exist" / "ou est le dossier X": a question about THEIR disk.
# Before, these went to CHAT and the model invented an answer from the conversation.
LOOKUP = re.compile(
    r"\b(where (is|are|'s)|does .{1,60} exist|is there an? (file|folder|directory)|"
    r"ou (est|sont|se trouve)|existe)\b", re.IGNORECASE)

# "where is Paris / the Eiffel tower" stays general knowledge.
GENERAL_PLACE = re.compile(r"\bwhere (is|are) (the )?(capital|country|city|eiffel|mount|river|ocean)\b",
                           re.IGNORECASE)

ROUTER_SYSTEM = """Classify the user's message. Answer with exactly one word: TASK, CHAT or OFF.

TASK = the user wants something done or looked up on THEIR computer (files, folders,
       processes, OS info, network, disk, memory, installed software, running commands).
CHAT = a question about computers, operating systems, software, networks, terminal commands,
       Docker or programming; OR a greeting, thanks, or a question about what you can do.
OFF  = anything else: cooking, recipes, history, historical events, wars, politics, sport,
       health, travel, geography, celebrities, relationships, finance advice, poems, stories,
       jokes, homework outside computing.

Examples:
"what is my os" -> TASK
"what is my current folder" -> TASK
"how much free disk space do I have" -> TASK
"list the files in Documents" -> TASK
"create a folder called test" -> TASK
"is the internet working" -> TASK
"where is the folder reports" -> TASK
"where is Hiiii" -> TASK
"does notes.txt exist" -> TASK
"what is a Docker container" -> CHAT
"explain recursion" -> CHAT
"how do I write a for loop in Python" -> CHAT
"what is the history of Linux" -> CHAT
"hello" -> CHAT
"thanks" -> CHAT
"what can you do" -> CHAT
"give me pizza ingredients" -> OFF
"when did World War II end" -> OFF
"who was Napoleon" -> OFF
"quelle est la capitale de la France" -> OFF
"who won the football match" -> OFF
"write me a poem" -> OFF

Reply only: TASK, CHAT or OFF."""


def route(text: str, llm_fn=None) -> str:
    """Returns 'task', 'chat' or 'offtopic'."""
    norm = normalize(text)                      # typo-tolerant reading, for the rules only
    words = norm.split()
    first = words[0].strip("\"'") if words else ""
    if (first in COMMAND_WORDS or first.startswith("get-")
            or SYSTEM_HINTS.search(norm) or ACTION_ON_FILES.search(norm)
            or (FILENAME.search(norm) and FILE_VERBS.search(norm))
            or (LOOKUP.search(norm) and not GENERAL_PLACE.search(norm))):
        return "task"                           # decided by code, no model call
    fn = llm_fn or _llm.complete
    out = fn(ROUTER_SYSTEM, [{"role": "user", "content": text}], max_tokens=300).upper()
    if "TASK" in out:
        return "task"
    if re.search(r"\bOFF\b", out):
        return "offtopic"                       # refused by code in agent.py, never answered
    return "chat"
