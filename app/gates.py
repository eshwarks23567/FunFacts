"""Checks that need no model. Each returns (check that failed, reason), or None when the candidate passes.
They run first, so obvious rejects never cost a model call."""
import re
import unicodedata

WORDS = {w: str(i) for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
         "fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
WORDS |= {w: str(10 * i) for i, w in enumerate("thirty forty fifty sixty seventy eighty ninety".split(), 3)}
TENS = "twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety"
ONES = "one|two|three|four|five|six|seven|eight|nine"
WORDS |= {"hundred": "100", "once": "1", "twice": "2", "single": "1", "half": "1/2"}
ABBR = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|St|Mt|Jr|Sr|vs|No|[A-Z])\.")
OPENERS = {"it", "its", "they", "their", "them", "he", "his", "she", "her", "this", "these", "those", "there"}


def tidy(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).translate(str.maketrans("\u2018\u2019\u201c\u201d\u2010\u2011\u2013\u2014\u2212", "''\"\"-----"))
    return " ".join(s.split())


def plain(s: str) -> str:
    return tidy(s).casefold()


def numbers(s: str) -> set[str]:
    s = re.sub(r"(?<=\d),(?=\d{3})", "", plain(s))
    s = re.sub(rf"\b({TENS})[- ]({ONES})\b", lambda m: str(int(WORDS[m[1]]) + int(WORDS[m[2]])), s)  # thirty-two
    return {n.rstrip("0").rstrip(".") if "." in n else n for n in re.findall(r"\d+(?:\.\d+)?", s)} | \
           {WORDS[w] for w in re.findall(r"[a-z]+", s) if w in WORDS and w not in ("one", "hundred", "half", "single", "once")}


def find_quote(quote: str, page: str) -> str | None:
    """The quote with the text around it, if the page really contains it. A quote shortened with "..." needs every part."""
    p, shown = plain(page), tidy(page)
    if len(shown) != len(p):  # a few letters fold to two, which would shift the positions
        shown = p
    parts = [x.strip(" .\"'") for x in re.split(r"\.\.\.|\[\.\.\.\]", plain(quote))]
    parts = [x for x in parts if x]
    if not parts or max(map(len, parts)) < 20:
        return None
    found, at = [], 0
    for x in parts:
        i = p.find(x, at)  # in page order
        if i < 0:
            return None
        found.append(shown[max(at, i - 200):i + len(x) + 200])
        at = i + len(x)
    return " ... ".join(found)


def check(fact: str, quote: str, page: str) -> tuple[str, str] | None:
    fact = fact.strip()
    if not fact:
        return "clear", "The candidate is empty"
    if len(fact) > 140:
        return "clear", f"{len(fact)} characters long, the limit is 140"
    body = ABBR.sub("X", fact)
    if "\n" in fact or re.search(r"[.!?][\"')]*\s+\S", body) or fact[-1] not in ".!":
        return "clear", "It must be exactly one sentence, ending with a full stop or an exclamation mark"
    first = re.match(r"[A-Za-z]+", fact)
    if first and first[0].lower() in OPENERS:
        return "clear", f"Starts with '{first[0]}', so it does not name its subject"
    if not find_quote(quote, page):
        return "true", "The quote is not in the source page"
    if extra := numbers(fact) - numbers(quote):
        return "true", f"Has a number the quote does not support: {', '.join(sorted(extra))}"
    return None
