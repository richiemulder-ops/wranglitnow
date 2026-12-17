"""Claude Code skills in Halo's chat: the "/" menu and what a "/name ..." message means.

The list is what Claude Code itself reports when it starts in the vault, the way Larry does, so a new
skill appears by itself. Asking costs nothing (a local /usage, no model call). It is kept in
data/skills.json and refreshed in the background; descriptions come from each skill's own file, or
from PLAIN below where that file is written for Claude rather than for people.
"""
import difflib
import glob
import json
import os
import re
import shutil
import subprocess
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "data", "skills.json")
MAX_AGE = 6 * 3600     # refreshed when older than this and somebody looks
RETRY = 300            # after a failed refresh, wait this long
CLAUDE_HOME = os.path.join(os.path.expanduser("~"), ".claude")

# "/name" then a space or the end: never a path such as /c/Users/...
SLASH = re.compile(r"^/([a-z0-9][\w.-]*(?::[\w.-]+)?)(?=\s|$)\s*(.*)$", re.I | re.S)

# Built-in commands (not skills) that do something useful when sent exactly as typed, in a run of their own.
RAW = {"insights": "A report on how you use Claude Code, and what to improve"}
# Claude Code's own bundled skills worth offering. The rest are for coding or for its own settings.
BUILTIN = {"deep-research", "dataviz"}
# Need something a Halo job hasn't got (a browser, the desktop, Claude's app) or only make sense inside it.
HIDDEN = {"built-in-browser", "chrome-browser", "computer-use", "setup-claude", "import-memory",
          "consolidate-memory", "google-workspace", "docs", "morning", "explain-usage", "doctor", "remember"}

PLAIN = {
    "ai-seo": "Get cited and recommended in AI answers (ChatGPT, Perplexity, AI Overviews)",
    "close-session": "Close the day: session logs and the journal entry",
    "content-strategy": "Plan content: what to write about and what comes first",
    "copy-editing": "Tighten or proofread copy you already have",
    "copywriting": "Write or rewrite page copy",
    "dataviz": "Design a clear chart or dashboard",
    "de-slop": "Check a finished piece for AI-sounding writing and errors; suggests, never edits",
    "deep-research": "Research a topic across many sources and write it up",
    "docx": "Create, read or edit a Word document",
    "no-ai-slop": "Write or edit so it doesn't sound like AI",
    "pdf": "Read, fill, merge, split or make PDFs",
    "pptx": "Create, read or edit a PowerPoint deck",
    "product-marketing": "Set out positioning, ideal customers and brand voice",
    "roast": "Pressure-test an idea with a five-person council",
    "seo-audit": "Find out why a site or page isn't ranking",
    "session-handoff": "Summarise Larry's thread so work can carry on fresh",
    "skill-creator": "Create or improve a skill",
    "update-scaffold": "Check for vault framework updates",
    "xlsx": "Create, read or edit a spreadsheet",
}

# Set by server.py: where the claude program is, and the environment it runs in.
find_claude = lambda: shutil.which("claude")
claude_env = lambda: dict(os.environ)

_lock = threading.Lock()
_state = {"tried": 0, "busy": False}


def _front(path):
    """The description line from a skill or command file's front matter ("" without one)."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            head = f.read(6000)
    except OSError:
        return ""
    m = re.match(r"﻿?---\s*\n(.*?)\n---", head, re.S)
    d = re.search(r"^description:[ \t]*(?:[>|][-+]?[ \t]*\n)?(.+?)(?=^\S[^\n]*?:|\Z)", m.group(1), re.S | re.M) if m else None
    return " ".join(d.group(1).split()).strip("'\"") if d else ""


def _short(text, n=90):
    text = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0].rstrip(".")
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "..."


def _vault_file(vault, name):
    for p in (os.path.join(vault, ".claude", "skills", name, "SKILL.md"),
              os.path.join(vault, ".claude", "commands", name + ".md"),
              os.path.join(CLAUDE_HOME, "skills", name, "SKILL.md"),
              os.path.join(CLAUDE_HOME, "commands", name + ".md")):
        if os.path.isfile(p):
            return p
    return None


def build(names, vault):
    """Menu rows from the names Claude Code reported. One row per short name: the vault's own copy of a
    skill comes before the account's, and that before a bundled one."""
    rows = {}
    for full in names:
        short = full.split(":")[-1]
        own = None if ":" in full else _vault_file(vault, full)
        if short in HIDDEN or full in HIDDEN:
            continue
        if own:
            rank, group, path = 0, "Your vault", own
        elif ":" in full:
            hits = glob.glob(os.path.join(CLAUDE_HOME, "skills", "synced", "*", short, "SKILL.md"))
            rank, group, path = 1, "Your Claude account", hits[0] if hits else ""
        elif full in RAW or full in BUILTIN:
            rank, group, path = 2, "Claude Code", ""
        else:
            continue
        if short in rows and rows[short]["rank"] <= rank:
            continue
        about = RAW.get(full) or PLAIN.get(short) or _short(_front(path) if path else "")
        rows[short] = {"name": short, "full": full, "about": about, "group": group, "rank": rank,
                       "raw": full in RAW}
    return sorted(rows.values(), key=lambda r: (r["rank"], r["name"]))


def probe(vault):
    """The slash commands Claude Code has in the vault, or None. Hooks and connectors stay off."""
    exe = find_claude()
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "-p", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
                              "--settings", '{"disableAllHooks": true}', "--strict-mcp-config"],
                             input="/usage", capture_output=True, text=True, encoding="utf-8", errors="replace",
                             cwd=vault, env=claude_env(), timeout=90,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict) and e.get("subtype") == "init":
            return list(dict.fromkeys((e.get("slash_commands") or []) + (e.get("skills") or []))) or None
    return None


def _read():
    try:
        with open(CACHE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d.get("names"), list) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def refresh(vault):
    with _lock:
        if _state["busy"]:
            return
        _state.update(busy=True, tried=time.time())
    try:
        names = probe(vault)
        if names:
            tmp = CACHE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"at": time.time(), "names": names}, f)
            os.replace(tmp, CACHE)
    except OSError:
        pass
    finally:
        _state["busy"] = False


def listing(vault):
    """What we know now, straight away; an old or missing list is refreshed behind it."""
    d = _read()
    if time.time() - d.get("at", 0) > MAX_AGE and time.time() - _state["tried"] > RETRY:
        threading.Thread(target=refresh, args=(vault,), daemon=True).start()
    return build(d.get("names") or [], vault)


def public(vault):
    rows = listing(vault)
    return {"skills": [{k: r[k] for k in ("name", "about", "group")} for r in rows],
            "loading": not rows and _state["busy"]}


def parse(text, vault):
    """None when this isn't a slash message. Else {"skill": row, "args": str}, or {"say": a reply}."""
    m = SLASH.match(text.strip())
    if not m:
        return None
    typed, args = m.group(1), m.group(2).strip()
    rows, want = listing(vault), typed.lower()
    row = next((r for r in rows if want in (r["name"].lower(), r["full"].lower())), None)
    if row:
        return {"skill": row, "args": args}
    if not rows:
        return {"say": "I'm still fetching the list of skills. Give it half a minute and try again."}
    if any(want in (n.lower(), n.split(":")[-1].lower()) for n in _read().get("names") or []):
        return {"say": f"`/{typed}` only works inside Claude Code itself, so I can't run it from here. "
                       "Type `/` to see the ones I can."}
    near = difflib.get_close_matches(want, [r["name"] for r in rows], n=3, cutoff=0.5)
    return {"say": f"There's no skill called `/{typed}`." +
                   (" Did you mean " + " or ".join(f"`/{n}`" for n in near) + "?" if near else
                    " Type `/` to see what there is.")}


def task_for(row, args):
    """Larry's instruction for a skill: the user's words first, since the job card shows the start of it."""
    how = f"Use the `{row['full']}` skill: load it with the Skill tool before anything else and follow it."
    return (f"{args}\n\n({how})" if args else
            f"Run /{row['name']}. {how} The user gave no further detail. If the skill needs to know something first "
            "(which file, client, page or topic), ask them with AskUserQuestion; otherwise get on with it.")


def prompt(vault):
    """What Halo's chat is told, so plain English reaches the same skills."""
    rows = [r for r in listing(vault) if not r["raw"]]
    if not rows:
        return ""
    return ("\n\nLarry's team also has these skills, each a ready-made way of doing one kind of work:\n" +
            "\n".join(f"- {r['name']}: {r['about']}" for r in rows) +
            "\nWhen the user names one for a piece of work (\"use the copy-editing skill on this\"), always DELEGATE it, "
            "however small the work and even if you could do it yourself: they chose how it's done. Without a name, "
            "DELEGATE when the work is plainly what one of these is for; a short document, an email draft or a quick "
            "answer is still yours, as above. Either way begin the task with \"Use the <name> skill.\" and keep "
            "everything they gave you, word for word. They can also pick a skill themselves by typing / in the chat box. If they ask what skills there "
            "are, tell them from this list.\n")
