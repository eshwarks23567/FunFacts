"""Checks that need no model. Each returns (check that failed, reason), or None when the candidate passes.
They run first, so obvious rejects never cost a model call."""
import re
import unicodedata

from .catalogue import spellings

WORDS = {w: str(i) for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
         "fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
WORDS |= {"thirty": "30", "forty": "40", "fifty": "50", "hundred": "100", "once": "1", "twice": "2", "single": "1", "half": "1/2"}
ABBR = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|St|Mt|Jr|Sr|vs|No|[A-Z])\.")
OPENERS = {"it", "its", "they", "their", "them", "he", "his", "she", "her", "this", "these", "those", "there"}


def plain(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).translate(str.maketrans("\u2018\u2019\u201c\u201d\u2010\u2011\u2013\u2014\u2212", "''\"\"-----"))
    return " ".join(s.split()).casefold()


def numbers(s: str) -> set[str]:
    s = re.sub(r"(?<=\d),(?=\d{3})", "", plain(s))
    return {n.rstrip("0").rstrip(".") if "." in n else n for n in re.findall(r"\d+(?:\.\d+)?", s)} | \
           {WORDS[w] for w in re.findall(r"[a-z]+", s) if w in WORDS and w not in ("one", "hundred", "half", "single", "once")}


def find_quote(quote: str, page: str) -> str | None:
    """The quote with the text around it, if the page really contains it."""
    q, p = plain(quote).strip(" .\"'"), plain(page)
    at = p.find(q) if len(q) >= 20 else -1
    return None if at < 0 else p[max(0, at - 300):at + len(q) + 300]


def check(fact: str, quote: str, page: str, names: list[str]) -> tuple[str, str] | None:
    fact = fact.strip()
    if not fact:
        return "clear", "The candidate is empty"
    if len(fact) > 140:
        return "clear", f"{len(fact)} characters long, the limit is 140"
    body = ABBR.sub("X", fact)
    if "\n" in fact or re.search(r"[.!?][\"')]*\s+\S", body) or fact[-1] not in ".!":
        return "clear", "Not exactly one finished sentence"
    first = re.match(r"[A-Za-z]+", fact)
    if first and first[0].lower() in OPENERS:
        return "clear", f"Starts with '{first[0]}', so it does not name its subject"
    said = f" {spellings(fact)[0] if spellings(fact) else ''} "
    forms = {f for n in names for f in spellings(re.sub(r" \(.*\)$", "", n)) if len(f) > 2}
    if not any(re.search(rf" {re.escape(f)}(?:s|es)? ", said) or (f.endswith("y") and f" {f[:-1]}ies " in said) for f in forms):
        return "clear", "Never names the topic"
    if not find_quote(quote, page):
        return "true", "The quote is not in the source page"
    if extra := numbers(fact) - numbers(quote):
        return "true", f"Has a number the quote does not support: {', '.join(sorted(extra))}"
    return None
