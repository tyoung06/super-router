"""MCP brief 3 (nights), section 3.3: the tier reader. Pure functions over the router's own snapshots and records,
never the Commander's words. Row 4 needs the tier-4 path rule for the evening check; row 5 builds the reader on it."""
import re

TOP_ONLY = ("SPEC.md", "CLAUDE.md", "AGENTS.md")          # the owner's, at the project's top level (SPEC.md's case twins too)
PLAN_MD = "docs/PLAN.md"                                    # only the router writes it
ANYWHERE = (".git", ".claude", ".mcp.json", ".cursor", ".codex")  # copies.EXCLUDED_ANYWHERE: never the change
_PATHY = re.compile(r"[A-Za-z0-9_.\-/]+")


def _parts(path):
    return [p for p in str(path or "").replace("\\", "/").split("/") if p not in ("", ".")]


def is_tier4_path(path):
    """A path no fix may touch: SPEC.md (any case) at the top level; docs/PLAN.md; a top-level CLAUDE.md or AGENTS.md;
    any `.env` or `.env.*`; `.git`, `.claude`, `.mcp.json`, `.cursor` or `.codex` anywhere. (A link is tier 4 too: the
    reader checks the file itself.)"""
    parts = _parts(path)
    if not parts:
        return False
    if len(parts) == 1 and (parts[0].lower() == "spec.md" or parts[0] in TOP_ONLY):
        return True
    if "/".join(parts) == PLAN_MD:
        return True
    if any(p == ".env" or p.startswith(".env.") for p in parts):
        return True
    return any(p in ANYWHERE for p in parts)


def path_words(text):
    """The path-shaped words of a step's text or done-when, each whole: a run of path characters holding a `/` or a
    `.` (the words' own ends trimmed of the sentence's dots and commas)."""
    found = []
    for raw in _PATHY.findall(str(text or "")):
        word = raw.strip(".,;:")
        word = raw if raw in (".env", ".git", ".claude", ".cursor", ".codex", ".mcp.json") else word
        if word and ("/" in word or "." in word):
            found.append(word)
    return found


def tier4_named(text):
    """The tier-4 paths a step's words name, matched whole, in order, once each."""
    seen = []
    for word in path_words(text):
        if is_tier4_path(word) and word not in seen:
            seen.append(word)
    return seen


# ---------- the reader (row 5) ----------

import difflib  # noqa: E402 (the reader's own; the path rule above needs none)
import fnmatch  # noqa: E402
from dataclasses import dataclass, field  # noqa: E402

from router import safety  # noqa: E402

TEST_SEGMENTS = ("test", "tests", "__tests__", "spec", "specs")
TEST_NAMES = ("test_*", "*_test.*", "*.test.*", "*.spec.*", "conftest.py")
STEP_FIELDS = ("text", "done_when")  # the only words of a step a fix may change, for this run only
OVERRIDE_KEYS = ("steps", "tests")   # the only overrides a night holds


class Link:
    """A path that is a link (in either snapshot): tier 4, whatever it points at."""

    def __repr__(self):
        return "Link()"


LINK = Link()


@dataclass(frozen=True)
class Reading:
    tier: int                              # 0 (nothing changed) to 4
    files: list = field(default_factory=list)   # [{path, kind, status, plus, minus}]
    why: list = field(default_factory=list)     # the reader's own words, never the Commander's
    from_step: object = None               # a test command set or changed: tier 3 from this step on (A5)


def _flat(text):
    return "".join(str(text or "").split())


def _test_word_paths(test_words):
    found = []
    for w in test_words or ():
        w = str(w).strip()
        if not w or w.startswith("-"):
            continue
        w = w[2:] if w.startswith("./") else w
        w = w.rstrip("/")
        if w and w not in found:
            found.append(w)
    return found


def _done_when_paths(plan_record):
    found = []
    for step in (plan_record or {}).get("steps") or ():
        for w in path_words(step.get("done_when")):
            w = w[2:] if w.startswith("./") else w
            if w not in found:
                found.append(w)
    return found


def kind(path, test_words=(), plan_record=None):
    """A path's kind for the tier: `tier4` (is_tier4_path), `test` (erring to tier 3: a path segment test, tests,
    __tests__, spec or specs; a name like test_*, *_test.*, *.test.*, *.spec.* or conftest.py; a word of the run's test
    command naming it or a folder above it; a plan step's done-when naming it, whole,
    when its name looks like a check: _looks_like_a_check) or `code`."""
    if is_tier4_path(path):
        return "tier4"
    parts = _parts(path)
    if any(p in TEST_SEGMENTS for p in parts[:-1]) or any(fnmatch.fnmatchcase(parts[-1], n) for n in TEST_NAMES):
        return "test"
    whole = "/".join(parts)
    for w in _test_word_paths(test_words):
        if whole == w or whole.startswith(w + "/"):
            return "test"
    if whole in _done_when_paths(plan_record) and _looks_like_a_check(parts[-1]):
        return "test"
    return "code"


DONE_WHEN_PIECES = ("test", "tests", "check", "checks", "spec", "specs")


def _looks_like_a_check(name):
    """A done-when's path counts as a test file only when a piece of its name (split at `_`, `-` and `.`) is one of
    DONE_WHEN_PIECES: `checks/sums_check.py` does, `cli.py` doesn't (the owner's call at STOP L, 18 Nov)."""
    return any(piece.lower() in DONE_WHEN_PIECES for piece in re.split(r"[_.\-]+", name))


def _text(value):
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return None
    return value


def _size(before, after):
    a = (_text(before) or "").splitlines() if before is not None and not isinstance(before, Link) else []
    b = (_text(after) or "").splitlines() if after is not None and not isinstance(after, Link) else []
    plus = minus = 0
    for line in difflib.unified_diff(a, b, lineterm="", n=0):
        if line.startswith("+") and not line.startswith("+++"):
            plus += 1
        elif line.startswith("-") and not line.startswith("---"):
            minus += 1
    added = [line[1:] for line in difflib.unified_diff(a, b, lineterm="", n=0)
             if line.startswith("+") and not line.startswith("+++")]
    return plus, minus, added


def _override_problem(before, after):
    """Words for an override no tool offers (tier 4, refused by construction and caught here anyway), or None."""
    for found in (before or {}, after or {}):
        extra = [k for k in found if k not in OVERRIDE_KEYS]
        if extra:
            return f"the overrides hold {', '.join(sorted(map(str, extra)))}, which no fix may change"
        for k, fields in (found.get("steps") or {}).items():
            bad = [f for f in (fields or {}) if f not in STEP_FIELDS]
            if bad:
                return f"step {k}'s {', '.join(sorted(map(str, bad)))} changed, which no fix may change"
    return None


def read(before_files, after_files, overrides_before=None, overrides_after=None, *, test_words=(), plan_record=None,
         step=None, secrets=()):
    """Section 3.3: the tier of one fix, from the router's own two snapshots of the run's copy (`before_files` and
    `after_files`, {path: text, bytes or LINK}) and the night's overrides before and after it ({steps: {k: {text,
    done_when}}, tests}). Highest wins: 4 refused (a tier-4 path, a link, a key shape or `.env` value in an added line, an
    override no tool offers); 3 (a test file changed beyond whitespace, or added or deleted; a step's text or done-when
    changed beyond whitespace; the run's test command set or changed: tier 3 from `step` on); 2 (every such change
    whitespace only); 1 (only code). 0 when nothing changed. The Commander's own words never reach it."""
    tier, files, why, from_step = 0, [], [], None
    before_files, after_files = dict(before_files or {}), dict(after_files or {})

    def lift(n, words):
        nonlocal tier
        tier = max(tier, n)
        why.append(words)

    for path in sorted(set(before_files) | set(after_files)):
        a, b = before_files.get(path), after_files.get(path)
        if a == b:
            continue
        status = "added" if a is None else "deleted" if b is None else "changed"
        k = kind(path, test_words, plan_record)
        plus, minus, added = _size(a, b)
        files.append({"path": path, "kind": k, "status": status, "plus": plus, "minus": minus})
        if k == "tier4":
            lift(4, f"{path} is the owner's or the router's: no fix may touch it")
            continue
        if isinstance(a, Link) or isinstance(b, Link):
            lift(4, f"{path} is a link")
            continue
        found_key = next((line for line in added if safety.key_like(line) is not None
                          or safety.redact(line, secrets) != line), None)
        if found_key is not None:
            lift(4, f"{path} gains a line that looks like a key or holds a value from .env")
            continue
        if k == "test":
            if status != "changed":
                lift(3, f"{path} {status} (a test file)")
            elif _text(a) is None or _text(b) is None or _flat(_text(a)) != _flat(_text(b)):
                lift(3, f"{path} changed (a test file)")
            else:
                lift(2, f"{path}: whitespace only (a test file)")
        else:
            lift(1, f"{path} {status}")
    problem = _override_problem(overrides_before, overrides_after)
    if problem:
        lift(4, problem)
    else:
        steps_a = (overrides_before or {}).get("steps") or {}
        steps_b = (overrides_after or {}).get("steps") or {}
        record_steps = (plan_record or {}).get("steps") or []
        named = set(steps_a) | set(steps_b)
        bad = [k for k in named if not str(k).isdigit() or not 1 <= int(k) <= len(record_steps)]
        if bad:  # a step added: no step k in the plan (refused by construction, caught here anyway)
            lift(4, f"step {', '.join(sorted(map(str, bad)))} isn't a step of the plan: no fix adds one")
        for k in sorted(named - set(bad), key=lambda x: int(x)):
            for f in STEP_FIELDS:
                was = (steps_a.get(k) or {}).get(f)
                now = (steps_b.get(k) or {}).get(f)
                if was == now:
                    continue
                kk = int(k)
                base = record_steps[kk - 1].get(f) if 1 <= kk <= len(record_steps) else None
                old = was if was is not None else base
                new = now if now is not None else base
                if _flat(old) == _flat(new):
                    lift(2, f"step {kk}'s {f.replace('_', '-')}: whitespace only")
                else:
                    lift(3, f"step {kk}'s {f.replace('_', '-')} changed")
        tests_a = (overrides_before or {}).get("tests")
        tests_b = (overrides_after or {}).get("tests")
        if tests_a != tests_b:
            from_step = step
            lift(3, f"the run's test command {'set' if tests_a is None else 'changed'}" +
                 (f", from step {step} on" if step is not None else ""))
    return Reading(tier, files, why, from_step)
