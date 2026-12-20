"""Typo tolerance for the agent's RULES (router, local answers).

Idea: users type "wat is the dat tody". Before the rules look at the text we repair
words that are *almost* a word we know. We repair conservatively, because a wrong
"fix" is worse than no fix:
  - only words of 3+ letters, only outside "quotes" and outside paths/file names
  - only towards a small vocabulary (words the rules care about)
  - a swap of two adjacent letters ("tiem" -> "time") or a very close match
  - NEVER the name the user gives to something: the word after "named", "called",
    "nommé"... is a name, not a typo ("a folder named fils" must stay "fils")
  - never a word glued to digits or symbols ("fils2", "notes_v2"): it is an identifier
"""
import difflib
import re
import unicodedata

VOCAB = {
    # English
    "date", "time", "today", "now", "day", "what", "which", "current", "directory",
    "folder", "folders", "file", "files", "create", "make", "delete", "remove", "list",
    "show", "display", "system", "operating", "computer", "memory", "disk", "space",
    "free", "address", "process", "processes", "running", "install", "count", "find",
    "search", "read", "write", "copy", "move", "rename", "named", "containing", "inside",
    "where", "then", "change", "open", "check", "print", "user", "username", "network",
    "internet", "connection", "version", "name", "ping", "please", "tell", "give",
    "working", "location", "path", "size", "largest", "biggest", "many", "content",
    "contents", "using", "my", "the", "is", "are", "and", "who", "how", "much", "have", "platform",
    "exist", "exists", "already", "into", "ensure", "append", "overwrite", "called",
    # French (accents are folded before matching)
    "aujourd", "heure", "jour", "quelle", "quel", "dossier", "dossiers", "fichier",
    "fichiers", "repertoire", "creer", "supprimer", "systeme", "memoire", "afficher",
    "montre", "liste",
}
# Ordinary words that must be left alone (they are NOT targets). Before this list
# "list the files here" became "list the files WHERE", "this" could become "this"->"which"...
KEEP = {
    "here", "there", "this", "that", "these", "those", "its", "for", "from", "with", "all",
    "new", "old", "out", "set", "get", "run", "use", "add", "put", "can", "you", "your",
    "not", "but", "was", "were", "has", "had", "him", "her", "his", "our", "any", "one",
    "two", "into", "onto", "over", "under", "when", "why", "yes", "also", "only", "just",
    "same", "back", "test", "data", "text", "word", "words", "line", "lines", "hello",
    "les", "des", "une", "dans", "sur", "pour", "avec", "mon", "mes", "ici", "tous",
}
_VOCAB_SORTED = sorted(VOCAB)
_WORD = re.compile(r"[A-Za-z\u00C0-\u024F]+")
# after these words comes a NAME chosen by the user: never "correct" it
NAME_MARKERS = {"named", "called", "name", "nomme", "nommee", "appele", "appelee", "intitule"}
_LAST_WORD = re.compile(r"([A-Za-z\u00C0-\u024F]+)[\s'\"`:=]*$")


def fold(text: str) -> str:
    """Remove accents: 'répertoire' -> 'repertoire'."""
    return "".join(c for c in unicodedata.normalize("NFKD", text)
                   if not unicodedata.combining(c))


def _adjacent_swap(a: str, b: str) -> bool:
    """True if a equals b with exactly one pair of neighbouring letters swapped."""
    if len(a) != len(b) or a == b:
        return False
    diff = [i for i in range(len(a)) if a[i] != b[i]]
    return len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] \
        and a[diff[1]] == b[diff[0]]


def _best(word: str) -> str | None:
    for v in _VOCAB_SORTED:
        if _adjacent_swap(word, v):
            return v
    cutoff = 0.8 if len(word) <= 4 else 0.75
    m = difflib.get_close_matches(word, _VOCAB_SORTED, n=1, cutoff=cutoff)
    return m[0] if m else None


def _fix_segment(segment: str) -> str:
    def repl(m: re.Match) -> str:
        w = m.group(0)
        if len(w) < 3 or (w.isupper() and len(w) > 1):
            return w                                   # tiny words and acronyms (CPU, DNS)
        before = segment[m.start() - 1] if m.start() else " "
        after = segment[m.end()] if m.end() < len(segment) else " "
        if before in "./\\_-:@~$" or after in "./\\_-:@" or before.isalnum() or after.isalnum():
            return w                                   # part of a path / file name / option / id
        prev = _LAST_WORD.search(segment[:m.start()])
        if prev and fold(prev.group(1).lower()) in NAME_MARKERS:
            return w                                   # a name the user chose

        key = fold(w.lower())
        if key in VOCAB or key in KEEP:
            return w
        fixed = _best(key)
        if not fixed:
            return w
        return fixed.capitalize() if w[0].isupper() else fixed
    return _WORD.sub(repl, segment)


def correct_typos(text: str) -> str:
    """Repair typos; text inside "double quotes" or `backticks` is never touched."""
    parts = re.split(r'("[^"]*"|`[^`]*`)', text)
    return "".join(p if i % 2 else _fix_segment(p) for i, p in enumerate(parts))


def normalize(text: str) -> str:
    """Lowercase, accent-free, typo-repaired text for the RULES (never sent as 'the request')."""
    return fold(correct_typos(text)).lower()
