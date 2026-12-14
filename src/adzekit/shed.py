"""Find, create, and refresh a shed.

Everything ``init`` writes is generated here from the same constants and
settings the rest of the code reads, so the instructions agents follow cannot
drift from the formats the CLI parses. Generated text lives between managed
markers and is rewritten on every ``init``; anything outside them is yours.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from adzekit import __version__

MARKER = ".adzekit"
DEFAULTS = {
    "max_active_projects": 3,
    "max_daily_tasks": 5,
    "stale_loop_days": 7,
    "stale_project_days": 14,
    "archive_daily_days": 30,
}

DAILY_DIR = "daily"
LOOPS_FILE = "loops/active.md"
LOOPS_ARCHIVE = "loops/archive.md"
PROJECTS_DIR = "projects"
REVIEWS_DIR = "reviews"
SKILLS_DIR = "skills"
SOUL_FILE = "SOUL.md"
SKILL_FILE = "SKILL.md"
# Where harnesses look for project skills; init links each shed skill there.
SKILL_LINK_DIRS = (".claude/skills",)
# How agents date log entries; the parser reads both.
LOG_DATES = ("YYYY-MM-DD", "YYYYMMDD")
RECORD_DIRS = ("daily", "loops", "projects", "knowledge", "reviews")


class WorkspaceError(Exception):
    """Raised when a shed cannot be found or used."""


def global_config_path() -> Path:
    return Path.home() / ".config" / "adzekit" / "config"


def read_kv(path: Path) -> dict[str, str]:
    """Parse ``key = value`` lines, ignoring blanks and ``#`` comments."""
    if not path.is_file():
        return {}
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and not key.strip().startswith("#"):
            values[key.strip()] = value.strip()
    return values


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


_LEGACY_KEYS = {"workspace", "shed"}


def registry() -> dict[str, Path]:
    """Sheds registered on this machine, as ``name = path`` lines in the global config."""
    sheds: dict[str, Path] = {}
    for key, value in read_kv(global_config_path()).items():
        path = Path(value).expanduser().resolve()
        if path not in sheds.values():
            sheds[path.name if key in _LEGACY_KEYS else key] = path
    return sheds


def register(name: str, root: Path) -> bool:
    """Record ``name = root`` in the global config. Returns True if it changed."""
    config = global_config_path()
    lines = config.read_text(encoding="utf-8").splitlines() if config.is_file() else []
    kept = []
    for line in lines:
        key, sep, value = line.partition("=")
        same_key = sep and key.strip() == name
        same_root = sep and Path(value.strip()).expanduser().resolve() == root
        if not (same_key or same_root):  # a rename replaces the old name's line
            kept.append(line)
    new = "\n".join([*kept, f"{name} = {root}"]) + "\n"
    if config.is_file() and config.read_text(encoding="utf-8") == new:
        return False
    write_atomic(config, new)
    return True


def _enclosing() -> Path | None:
    here = Path.cwd().resolve()
    return next((p for p in (here, *here.parents) if (p / MARKER).is_file()), None)


@dataclass(frozen=True)
class Workspace:
    root: Path

    def __post_init__(self) -> None:
        object.__setattr__(self, "root", Path(self.root).expanduser().resolve())

    @classmethod
    def find(cls, explicit: str | Path | None = None) -> "Workspace":
        """One shed: a name or path, then env, the enclosing folder, then the first registered."""
        if explicit and str(explicit) in registry():
            explicit = registry()[str(explicit)]
        candidate = explicit or os.environ.get("ADZEKIT_WORKSPACE") or _enclosing()
        if not candidate:
            candidate = next(iter(registry().values()), None)
        if not candidate:
            raise WorkspaceError("No shed found. Run `adze init PATH` first.")
        return cls._checked(Path(candidate))

    @classmethod
    def targets(cls, explicit: str | Path | None = None) -> list["Workspace"]:
        """The sheds a command acts on: the named or enclosing one, else every registered shed."""
        if explicit or os.environ.get("ADZEKIT_WORKSPACE") or _enclosing():
            return [cls.find(explicit)]
        sheds = [cls(path) for path in registry().values() if (path / MARKER).is_file()]
        return sheds or [cls.find()]

    @classmethod
    def _checked(cls, root: Path) -> "Workspace":
        ws = cls(root)
        if not (ws.root / MARKER).is_file():
            raise WorkspaceError(f"{ws.root} has no {MARKER} file. Run `adze init {ws.root}`.")
        return ws

    @property
    def name(self) -> str:
        return read_kv(self.root / MARKER).get("name") or self.root.name

    def setting(self, key: str) -> int:
        raw = read_kv(self.root / MARKER).get(key)
        try:
            return int(raw) if raw is not None else DEFAULTS[key]
        except ValueError:
            return DEFAULTS[key]

    @property
    def log_date(self) -> str:
        raw = read_kv(self.root / MARKER).get("log_date", LOG_DATES[0])
        return raw if raw in LOG_DATES else LOG_DATES[0]

    def path(self, relative: str) -> Path:
        return self.root / relative

    def daily_path(self, day: date) -> Path:
        return self.root / DAILY_DIR / f"{day.isoformat()}.md"


# --- managed blocks ------------------------------------------------------


def _block(begin: str, end: str, body: str) -> str:
    return f"{begin}\n{body.strip()}\n{end}\n"


def upsert(path: Path, block: str, begin_prefix: str, end: str, *, tail: str = "") -> bool:
    """Replace the managed block in ``path``, or put it first. Returns True if changed."""
    old = path.read_text(encoding="utf-8") if path.is_file() else ""
    pattern = re.compile(re.escape(begin_prefix) + r".*?" + re.escape(end) + r"\n?", re.S)
    if pattern.search(old):
        new = pattern.sub(lambda _: block, old, count=1)
    elif old:
        new = block + "\n" + old
    else:
        new = block + tail
    if new == old:
        return False
    write_atomic(path, new)
    return True


def _md_markers() -> tuple[str, str, str]:
    prefix = "<!-- adzekit:begin"
    begin = f"{prefix} v{__version__} (generated by `adze init`; edits here are replaced) -->"
    return prefix, begin, "<!-- adzekit:end -->"


def _hash_markers() -> tuple[str, str, str]:
    prefix = "# adzekit:begin"
    return prefix, f"{prefix} v{__version__} (generated by `adze init`)", "# adzekit:end"


def block_version(ws: Workspace) -> str | None:
    """Version that last wrote AGENTS.md's managed block, if any."""
    agents = ws.path("AGENTS.md")
    text = agents.read_text(encoding="utf-8") if agents.is_file() else ""
    match = re.search(r"<!-- adzekit:begin v([\w.]+)", text)
    return match[1] if match else None


def agents_contract(ws: Workspace) -> str:
    s = ws.setting
    return f"""
# Shed

This folder is the **{ws.name}** shed: plain Markdown shared by a person and every
agent that helps them. It is their persistent memory: **records** (their state)
and **skills** (how they want recurring work done). These files are the source of
truth; any index, database, or memory service built from them is a cache. Read
this whole file before working here. A person may
keep several sheds; keep each record in the shed it belongs to, and never copy
content between sheds unless they ask.

## Soul

`{SOUL_FILE}` is mine: the objectives this shed serves and the principles I work
by. Read it before you plan, prioritize, or review, and weigh choices against it.
Weekly reviews grade the week against its objectives. Don't edit it unless I ask.

## Records

- `{DAILY_DIR}/YYYY-MM-DD.md` — one note per day with three sections:
  `## Intention` (at most {s("max_daily_tasks")} checkboxes), `## Log`, `## Reflection`.
  Notes older than {s("archive_daily_days")} days move to `{DAILY_DIR}/archive/` on `adze today`.
- `{LOOPS_FILE}` — open commitments, one line each:
  `- [ ] (S) [YYYY-MM-DD] What I owe, to whom (YYYY-MM-DD)`. The date in
  **[brackets]** is the day it opened (its age makes it "stale"); the date in
  **(parentheses)** at the end is an optional **due** date (a past one makes it
  "overdue"). Both are optional — tell them apart by the delimiter, not the
  position. `(S)` is an optional size. Tick with `[x]`.
- `{LOOPS_ARCHIVE}` — ticked loops, moved here by `adze today`.
- `{PROJECTS_DIR}/*.md` — active projects, at most {s("max_active_projects")}. There
  is no backlog: finished or dropped work moves to `{PROJECTS_DIR}/archive/` (move the
  file). Each has `## Context` and a `## Log` of dated entries, newest first.
- `knowledge/*.md` — durable notes. Link with `[[note-name]]`; tag with `#kebab-case`.
- `{REVIEWS_DIR}/YYYY-Www.md` — weekly reviews and other reports.

## Skills

Each skill is a procedure in `{SKILLS_DIR}/<name>/{SKILL_FILE}`: a header with
`name` and `description`, then plain steps (the open Agent Skills format, so any
harness can load it). When I name one ("run daily start", "/weekly-review"), read
it and follow it. If I ask for something I'll clearly ask for again, offer to save
it as a new skill.

## Rules

1. **Sync first and last.** Run `adze sync` before you start and after you
   finish. If it reports a problem, stop and tell me.
2. **Edit the files directly**, in the formats above, in small changes. Git is
   the undo button.
3. **Keep it plain.** No frontmatter, IDs, or new folders unless I ask. A
   skill's two-line header is the one exception.
4. **Don't invent.** If it isn't in these files or a source you checked, say so.
5. **Date what you add.** Log entries start with `{ws.log_date}:`. Filenames,
   headings, and loop dates stay `YYYY-MM-DD`.
6. **Respect the limits.** When something new competes for a full daily list or
   the project cap, propose a trade-off instead of exceeding it.
7. **Close loops explicitly.** Tick it, or rewrite it with a new date and reason.
8. **Be brief.** I may be reading on a phone.

## Unattended runs

When a scheduler (an Omnigent automation, cron, a CI job) runs a skill and nobody
is watching: read anything, but write only to this shed. Take no outward action
(no sending, posting, CRM writes, or email changes). Don't ask and don't decide
for me: write each choice as a proposal in the skill's report, and don't tick,
reschedule, or drop loops. Sync first and last as usual; git is the undo.

## CLI

`adze today` (create today's note, carry forward, sweep ticked loops, archive old
dailies), `adze status`, `adze review` (weekly scaffold), `adze sync`. Nothing
else is needed. If the CLI isn't installed, the formats above are the contract.
"""


GITIGNORE = """
# Raw material stays out of git (a folder, or a symlink into a synced drive).
/stock
*.tmp
.DS_Store
.obsidian/workspace*.json
# Shed settings and merge rules must travel with the shed.
!.adzekit
!.gitattributes
"""

# Records are append-heavy and line-oriented: keep both sides instead of
# stopping on a conflict. Instructions (AGENTS.md, skills) merge normally.
GITATTRIBUTES = "\n".join(f"{d}/**/*.md merge=union" for d in RECORD_DIRS)

SOUL = """# Soul

What this shed is for. Agents read it before planning or reviewing; only I edit it.

## Objectives

<!-- 3-5 outcomes this shed serves this year, each with how you'd know it moved. -->

## Principles

<!-- A few short rules you work by: what to say no to, what "done" means. -->
"""

SKILLS = {
    "daily-start": f"""---
name: daily-start
description: Create today's note and choose intentions; decide each stale or overdue loop.
---

# Daily start

**Goal:** today's note with intentions I actually chose.

1. Run `adze today`. Unfinished intentions carry forward; ticked loops move
   to the archive.
2. Read `{LOOPS_FILE}`. For each loop that is overdue or older than the stale
   threshold in `.adzekit`, ask me: act today, reschedule, or drop? One question
   at a time. Apply each answer to the loop line.
3. Write the chosen intentions under `## Intention`, most important first. If
   more compete than the cap allows, show me the trade-off.
4. Reply with the list and nothing else.
""",
    "daily-close": f"""---
name: daily-close
description: Close the day: tick intentions, capture new loops, log project progress, reflect.
---

# Daily close

**Goal:** leave nothing open in my head overnight.

1. Read today's note. Ask which intentions got done, and tick them.
2. Add a line to `{LOOPS_FILE}` for anything I promised someone today. Tick
   loops that got resolved.
3. Add a dated `## Log` entry to each project that moved.
4. Write two or three lines under `## Reflection`: what moved, what's stuck,
   the first thing to do tomorrow.
""",
    "weekly-review": f"""---
name: weekly-review
description: Decide stale loops and quiet projects, grade the week against SOUL.md, plan next.
---

# Weekly review

**Goal:** every stale loop and quiet project gets a decision.

1. Run `adze review` to write this week's `{REVIEWS_DIR}/YYYY-Www.md`.
2. Walk me through each **Decide** item, one at a time. Loops: act, schedule,
   or drop. Projects: continue or archive (move the file) — there is no backlog,
   so a project is either alive this week or filed. Apply each answer as I give it.
3. If active projects exceed the cap, ask me which to archive.
4. Grade the week against each objective in `{SOUL_FILE}`: one line each, with
   the evidence, or "nothing this week". Write it under `## Objectives`.
5. Draft up to three **Next week** checkboxes, aimed at the weakest objective,
   and let me edit them.
6. Ask me one reflection question; record the answer under `## Reflection`.
""",
    "capture": f"""---
name: capture
description: Turn a thread, meeting notes, or memo into loops, project logs, and knowledge.
---

# Capture

**Goal:** turn something messy (a thread, meeting notes, a memo) into the right
lines in the right files.

1. Pull out, quoting the source for each:
   - commitments (who owes what, by when) as lines in `{LOOPS_FILE}`;
   - progress and decisions as dated entries in the matching `{PROJECTS_DIR}/<slug>.md`;
   - durable facts as notes in `knowledge/`, linked with `[[...]]`.
2. Show me the planned edits as a short list; apply them once I confirm. One
   loop or one log line can go straight in.
3. Never create a project without asking.
4. Keep long originals out of notes: save them under `stock/<slug>/` and link.
""",
}


# --- skills --------------------------------------------------------------


def _skill_description(text: str, fallback: str) -> str:
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("**Goal:**"):
            para = [line.removeprefix("**Goal:**")]
            for more in lines[i + 1:]:
                if not more.strip():
                    break
                para.append(more)
            return " ".join(" ".join(para).split())
    heading = next((ln[2:].strip() for ln in text.splitlines() if ln.startswith("# ")), "")
    return heading or fallback


def _yaml_scalar(text: str) -> str:
    """Quote a one-line value when plain YAML would misread it."""
    text = " ".join(text.split())
    if ": " in text or " #" in text or text[:1] in "\"'[]{}&*!|>%@`,?:-":
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return text


def migrate_skills(ws: Workspace) -> list[str]:
    """Move flat ``skills/<name>.md`` files into ``skills/<name>/SKILL.md`` with a header."""
    changed = []
    for flat in sorted(ws.path(SKILLS_DIR).glob("*.md")):
        target = flat.parent / flat.stem / SKILL_FILE
        if target.exists():
            continue
        text = flat.read_text(encoding="utf-8")
        if not text.startswith("---\n"):
            desc = _yaml_scalar(_skill_description(text, flat.stem))
            text = f"---\nname: {flat.stem}\ndescription: {desc}\n---\n\n{text}"
        write_atomic(target, text)
        flat.unlink()
        changed.append(f"{SKILLS_DIR}/{flat.name} → {SKILLS_DIR}/{flat.stem}/{SKILL_FILE}")
    return changed


def link_skills(ws: Workspace) -> list[str]:
    """Symlink each shed skill into the folders harnesses read. Never replaces a real file."""
    changed = []
    for skill in sorted(ws.path(SKILLS_DIR).glob(f"*/{SKILL_FILE}")):
        for link_dir in SKILL_LINK_DIRS:
            link = ws.path(link_dir) / skill.parent.name
            if link.exists() or link.is_symlink():
                continue
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(os.path.relpath(skill.parent, link.parent))
            changed.append(f"{link_dir}/{skill.parent.name} → {SKILLS_DIR}/{skill.parent.name}")
    return changed


# --- init ----------------------------------------------------------------

SHED_NAME = r"[a-z0-9][a-z0-9-]*"


def slug(text: str) -> str:
    """A folder name as a shed name: ``My_Life Notes`` → ``my-life-notes``."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)


def init(root: str | Path, remote: str | None = None,
         name: str | None = None) -> tuple[Workspace, list[str]]:
    """Create or refresh a shed. Idempotent; never touches text outside managed blocks."""
    root = Path(root).expanduser().resolve()
    changed: list[str] = []
    # Check the name before writing anything, so a bad name leaves no half-made shed.
    default = read_kv(root / MARKER).get("name") or slug(root.name)
    for candidate in (name, default):
        if candidate is not None and not re.fullmatch(SHED_NAME, candidate):
            raise WorkspaceError("Shed names are lowercase letters, digits, and hyphens.")

    if remote and (not root.exists() or not any(root.iterdir())):
        result = subprocess.run(["git", "clone", remote, str(root)], capture_output=True, text=True)
        if result.returncode != 0:
            raise WorkspaceError(f"git clone failed:\n{result.stderr.strip()}")
        changed.append(f"cloned {remote}")
        if _git(root, "rev-parse", "-q", "--verify", "HEAD").returncode != 0:
            _git(root, "symbolic-ref", "HEAD", "refs/heads/main")
    root.mkdir(parents=True, exist_ok=True)
    if _git(root, "rev-parse", "--is-inside-work-tree").returncode != 0:
        _git(root, "init", "-q", "-b", "main")
        changed.append("git init")
    if remote and not _git(root, "remote").stdout.split():
        _git(root, "remote", "add", "origin", remote)
        changed.append(f"remote origin → {remote}")

    marker = root / MARKER
    if not marker.exists():
        marker.write_text("".join(f"{k} = {v}\n" for k, v in DEFAULTS.items()), encoding="utf-8")
        changed.append(MARKER)
    settings = read_kv(marker)
    shed_name = name or settings.get("name") or default  # a cloned shed keeps its name
    if not re.fullmatch(SHED_NAME, shed_name):
        raise WorkspaceError("Shed names are lowercase letters, digits, and hyphens.")
    if settings.get("name") != shed_name:
        lines = [ln for ln in marker.read_text(encoding="utf-8").splitlines()
                 if ln.partition("=")[0].strip() != "name"]
        write_atomic(marker, f"name = {shed_name}\n" + "".join(f"{ln}\n" for ln in lines))
        changed.append(f"{MARKER} name = {shed_name}")
    ws = Workspace(root)

    prefix, begin, end = _md_markers()
    about = "\n## About me\n\n<!-- Who you are, what you work on, how you like answers. -->\n"
    if upsert(root / "AGENTS.md", _block(begin, end, agents_contract(ws)), prefix, end, tail=about):
        changed.append("AGENTS.md")
    for shim in ("CLAUDE.md", "GEMINI.md"):
        path = root / shim
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        if "@AGENTS.md" in text and prefix not in text:
            continue  # already imports the contract by hand
        if upsert(path, _block(begin, end, "@AGENTS.md"), prefix, end):
            changed.append(shim)

    prefix, begin, end = _hash_markers()
    for name, body in ((".gitignore", GITIGNORE), (".gitattributes", GITATTRIBUTES)):
        path = root / name
        old = path.read_text(encoding="utf-8") if path.is_file() else ""
        block = _block(begin, end, body)
        # Appended, not prepended: later gitignore rules win, so re-includes stick.
        if prefix in old:
            if upsert(path, block, prefix, end):
                changed.append(name)
        else:
            write_atomic(path, old + ("\n" if old and not old.endswith("\n") else "") + block)
            changed.append(name)

    soul = ws.path(SOUL_FILE)
    if not soul.exists():
        write_atomic(soul, SOUL)
        changed.append(SOUL_FILE)
    loops = ws.path(LOOPS_FILE)
    if not loops.exists():
        write_atomic(loops, "# Active Loops\n")
        changed.append(LOOPS_FILE)
    changed += migrate_skills(ws)
    for name, text in SKILLS.items():
        path = ws.path(f"{SKILLS_DIR}/{name}/{SKILL_FILE}")
        if not path.exists():
            write_atomic(path, text)
            changed.append(f"{SKILLS_DIR}/{name}/{SKILL_FILE}")
    changed += link_skills(ws)

    if register(shed_name, root):
        changed.append(f"registered {shed_name} in {global_config_path()}")
    return ws, changed
