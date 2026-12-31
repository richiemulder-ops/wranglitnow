"""Open a named document straight away, without asking the model (17 Dec speed fix).

"Bring up Friday's cash forecast dashboard" took 7 s on average and up to 25 s, because the model
searched the folders step by step. find() does the same match on file names in about 0.05 s.

It is deliberately strict: every word that isn't filler has to match, and only one document may fit.
Anything vague ("open it up", "bring up the email"), or that asks for more than opening, returns None
and goes to the model exactly as before. A wrong file is worse than a slow one.
"""
import datetime
import difflib
import os
import re

ROOTS = ("Deliverables", "copilot/projects")
SKIP_DIRS = {"archive", "archived", "working", "qa", "node_modules", "old", "superseded"}
TYPES = {".docx": 0, ".pptx": 0, ".xlsx": 0, ".html": 1, ".pdf": 2, ".md": 3}   # which copy to prefer
MAX_WORDS = 30

ASK = re.compile(r"\b(open|bring|pull|put)\b", re.I)
# Asks for more than opening, points at something said earlier, or isn't ready yet: the model's job.
NOT_JUST_OPEN = re.compile(
    r"\b(it|them|these|those|once|when|after|if|then|because|summari[sz]e\w*|(?:a|the|quick) summary (?:of|on)|"
    r"compare|comparison|check|confirm|draft|write|rewrite|change(?! requests?\b)|update|edit|add|remove|create a|make|send|email|save|copy|print|convert|explain|tell|"
    r"new (?:project|note|folder|document|file)|folders?|need to|want to|where|why|how|what|who|path|explorer|alongside|both|all|previous|earlier|older|"
    r"not|don'?t|meetings?|calendar|tutorial|inbox|actions?|client board|discuss\w*)\b", re.I)
# Politeness around a request, dropped before the test above: "... so I can have a look at it".
TAIL = re.compile(
    r"\b(?:(?:so (?:that )?i can|for me to|and let me|i want to) (?:have|take) a look(?: at(?: it)?)?|if you can|go for it|"
    r"i can'?t remember when|(?:and |but )?(?:just )?(?:open|bring|put|pull) it up(?: on (?:my|the) (?:desktop|screen))?)\b", re.I)
GENERIC = {"web", "website", "app", "final"}   # words in a file name nobody says
FILLER = set("""a an the of for me my our us we i you your can could would will please hello hi hey halo jarvis_ ok okay yes
yeah right now up open bring pull put on in to from at with and that this is was were have has had been be
desktop screen show get so just look have's uh um go ahead thanks thank there here by s
thats document documents doc file files copy version one carbonhalo carbon halo
latest last newest recent recently current new done made created built completed finished produced today todays
yesterday yesterdays week weeks thus friday fridays monday mondays tuesday tuesdays wednesday wednesdays
thursday thursdays saturday saturdays sunday sundays see did see team""".split())
KINDS = [(r"\b(excel|spreadsheets?|workbooks?)\b", (".xlsx",)), (r"\b(power ?point|presentations?|decks?|slides?)\b", (".pptx",)),
         (r"\bword\b", (".docx",)), (r"\bpdfs?\b", (".pdf",)), (r"\bmarkdown\b", (".md",))]
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december"]


def _words(text):
    """Lower-case words, with ABCDairy -> abc dairy and Stage3 -> stage 3, and spoken variants folded."""
    text = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", text)
    text = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=\d)(?=[A-Z][a-z])", " ", text)
    text = re.sub(r"(?<=[a-z]{3})(\d)", r" \1", text.lower())
    text = text.replace("cash flow", "cash").replace("cashflow", "cash").replace("'", "")
    return re.findall(r"[a-z0-9]+", text)


def _list(vault):
    for root in ROOTS:
        for folder, dirs, files in os.walk(os.path.join(vault, root)):
            dirs[:] = [d for d in dirs if d[0] not in "._" and d.lower() not in SKIP_DIRS]
            for name in files:
                stem, ext = os.path.splitext(name)
                if ext.lower() in TYPES and name[0] not in "._~":
                    full = os.path.join(folder, name)
                    try:
                        yield os.path.relpath(full, vault).replace("\\", "/"), stem, ext.lower(), os.path.getmtime(full)
                    except OSError:
                        pass


def _same(a, b, close=0.88):
    """The same word, allowing a plural and a slip of the dictation (plaice / place)."""
    if a == b or a.rstrip("s") == b.rstrip("s") or {a, b} == {"review", "report"}:
        return True
    return min(len(a), len(b)) >= 4 and a[0] == b[0] and difflib.SequenceMatcher(None, a, b).ratio() >= close


def _dates(q, now):
    """(first day, last day) the request names, None when it names none, False when it can't be read."""
    today = now.date()
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(%s|%s)\b" % ("|".join(MONTHS), "|".join(x[:3] for x in MONTHS)), q)
    if m:
        month = next(i for i, x in enumerate(MONTHS, 1) if x[:3] == m.group(2)[:3])
        try:
            d = datetime.date(today.year, month, int(m.group(1)))
            d = d if d <= today else d.replace(year=today.year - 1)
        except ValueError:
            return False
        return d, d
    if re.search(r"\byesterday", q):
        return today - datetime.timedelta(1), today - datetime.timedelta(1)
    if re.search(r"\btoday", q):
        return today, today
    for i, day in enumerate(DAYS):
        if re.search(rf"\b{day}", q):
            back = (today.weekday() - i) % 7
            d = today - datetime.timedelta(back or (7 if "last " + day in q else 0))
            return d, d
    monday = today - datetime.timedelta(today.weekday())
    if re.search(r"\b(this|thus) week", q):
        return monday, today
    if re.search(r"\blast week", q):
        return monday - datetime.timedelta(7), monday - datetime.timedelta(1)
    return None


def find(question, vault, now=None, files=None):
    """{"path", "title", "date", "versions"} for the one document asked for, or None."""
    now = now or datetime.datetime.now()
    q = " ".join(str(question).replace("\u2019", "'").split())
    whole, q = q, " ".join(TAIL.sub(" ", q).split())
    if not ASK.search(whole) or len(whole.split()) > MAX_WORDS or NOT_JUST_OPEN.search(q):
        return None
    low = q.lower()
    span = _dates(low, now)
    if span is False:
        return None
    rest = re.sub(r"\b\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:%s|%s)\b" % ("|".join(MONTHS), "|".join(x[:3] for x in MONTHS)), " ", q, flags=re.I)
    m = re.search(r"\b(?:version|v)\s*(\d+(?:\.\d+)*)\b", rest, re.I)
    version = m.group(1) if m else None
    if m:
        rest = rest.replace(m.group(0), " ")
    exts = None
    for pattern, kinds in KINDS:
        if re.search(pattern, rest, re.I):
            exts, rest = kinds, re.sub(pattern, " ", rest, flags=re.I)
    want = [w for w in _words(rest) if w not in FILLER]
    if len(set(want)) < 2:          # "open the report": not enough to be sure
        return None

    groups = {}
    for rel, stem, ext, mtime in (files if files is not None else _list(vault)):
        if exts and ext not in exts:
            continue
        m = re.match(r"(\d{8})[_ -]+", stem)
        named = None
        if m:
            try:
                named = datetime.datetime.strptime(m.group(1), "%Y%m%d").date()
            except ValueError:
                pass
        saved = datetime.datetime.fromtimestamp(mtime).date()
        if span and not any(d and span[0] <= d <= span[1] for d in ((named,) if named else (saved,))):
            continue
        v = re.search(r"[_ ]v(\d+(?:[._]\d+)*)$", stem, re.I)
        ver = v.group(1).replace("_", ".") if v else None
        if version and ver != version:
            continue
        name = _words(re.sub(r"^\d{8}[_ -]+", "", stem[:v.start()] if v else stem))
        folder = _words(os.path.dirname(rel))
        if not all(any(_same(w, x) for x in name + folder) for w in want):
            continue
        if sum(any(_same(w, x) for x in name) for w in set(want)) < min(2, len(set(want))):
            continue                # mostly the folder's name: that's a project, not a document
        key = tuple(w for w in name if w not in ("carbonhalo", "carbon", "halo"))
        groups.setdefault(key, []).append((named or saved, tuple(int(x) for x in ver.split(".")) if ver else (),
                                           -TYPES[ext], mtime, rel, bool(ver)))
    if len(groups) > 1:             # the tray's copy of a job report (no version) beside the report itself
        versioned = {k: g for k, g in groups.items() if any(x[5] for x in g)}
        groups = versioned or groups
    if len(groups) > 1:             # "the deed" is the deed itself, not the tax review of the deed
        exact = {k: g for k, g in groups.items() if all(x in GENERIC or any(_same(w, x) for w in want) for x in k)}
        groups = exact or groups
    if len(groups) != 1:
        return None
    key, group = next(iter(groups.items()))
    best = max(group)
    if re.search(r"\bjust\b", low) and now.timestamp() - best[3] > 86400:
        return None                 # "just created", but the newest match is old: it may still be on its way
    title = re.sub(r"^\d{8}[_ -]+", "", os.path.splitext(os.path.basename(best[4]))[0]).replace("_", " ")
    return {"path": best[4], "title": re.sub(r"^Carbonhalo ", "", title), "date": best[0],
            "versions": len({x[:2] for x in group})}


def shortlist(question, vault, recent=20, matching=15):
    """File paths for the model to pick from when find() isn't sure: the best name matches, then the
    newest documents. With these in front of it, it rarely has to search (3-6 s a step)."""
    files = [f for f in _list(vault)]
    want = {w for w in _words(str(question)[:600]) if w not in FILLER and len(w) > 1}
    vocab = {}
    def score(rel):
        n = 0
        for x in set(_words(rel)):
            if x not in vocab:
                vocab[x] = any(_same(w, x, 0.8) for w in want)
            n += vocab[x]
        return n
    newest = sorted(files, key=lambda f: f[3], reverse=True)
    exts = [e for pattern, kinds in KINDS if re.search(pattern, str(question)[:600], re.I) for e in kinds]
    scored = [(score(f[0]) + 2 * (f[2] in exts), i, f) for i, f in enumerate(newest)]
    top = [f for n, _, f in sorted((s for s in scored if s[0] >= 1), key=lambda s: (-s[0], s[1]))[:matching]]
    seen = {f[0] for f in top}
    out = top + [f for f in newest[:recent] if f[0] not in seen]
    return [(f[0], datetime.datetime.fromtimestamp(f[3]).strftime("%a %d %b %H:%M")) for f in out]
