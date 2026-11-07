"""A Claude builder call's sandbox (rules 2.60, Commands; lift brief 1, row 4): the per-call settings file the router
writes for Claude Code's own Bash sandbox, the call's scratch folder in the system temp folder, its environment, and
`command_domains` with its one writer, `sr commands domains`.

- **The file** holds the keys Phase 0's P0 named from Claude Code's sandboxing docs: the sandbox on, failing if it isn't
  available, no unsandboxed escape (`dangerouslyDisableSandbox` is then ignored: P1 saw it refused), Bash allowed when
  sandboxed, writes only in the copy and the scratch folder, reads under the home folder denied but those two, and the
  network only to the task's `command_domains`. Every path is absolute: a relative one would resolve from the file's own
  folder (the docs). `-p` ignores a settings file that fails validation without a word, so the probe proves it holds.
- **The scratch folder**, `sr-claude-*` in the system temp folder, owner-only, removed after the call, holds the file and
  every cache: `TMPDIR`, `PIP_CACHE_DIR`, `npm_config_cache`, `XDG_CACHE_HOME`, so pip and npm never write under home.
  Two more from Phase 0's P1: pip 26 checks certificates through macOS's own store, which the sandbox can't reach
  (`OSStatus -26276`), so `PIP_USE_DEPRECATED=legacy-certs` points it at its bundled CA file, and `SSL_CERT_FILE` names
  the system's for anything else.
- **`command_domains`**: the default in `config/settings.json`; the owner's list in this Mac's local settings, written
  only by `sr commands domains --add/--remove`, each change kept with its time in `command_domains_changes`. Plain site
  names only; read at intake into the task's record, so a change mid-task never changes a running task."""
import ipaddress
import json
import os
import re
import shutil
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from router import settings

SETTINGS_NAME = "claude-settings.json"
SCRATCH_PREFIX = "sr-claude-"
CACHE_VARS = ("TMPDIR", "PIP_CACHE_DIR", "npm_config_cache", "XDG_CACHE_HOME")
CERT_FILE = "/etc/ssl/cert.pem"
DEFAULT_DOMAINS = ("registry.npmjs.org", "pypi.org", "files.pythonhosted.org")
KEY, CHANGES_KEY = "command_domains", "command_domains_changes"
_HOST = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")


def _deny_read():
    """The home folder, and since lift brief 3 (row 1) the copies root too, now outside home: other tasks' copies and
    the router's history stay unreadable (Phase 0's P33 proved (s) and (h) blocked with the copy still readable)."""
    from router import copies  # kept local: copies reads settings
    found = [str(Path.home())]
    try:
        root = str(copies.root())
    except copies.CopyError:
        return found
    return found if root == found[0] or root.startswith(found[0] + "/") else found + [root]


def doc(scratch, copy, domains):
    copy, scratch = str(Path(copy)), str(Path(scratch))
    return {"sandbox": {
        "enabled": True,
        "failIfUnavailable": True,
        "allowUnsandboxedCommands": False,
        "autoAllowBashIfSandboxed": True,
        "filesystem": {"allowWrite": [copy, scratch], "denyRead": _deny_read(), "allowRead": [copy, scratch]},
        "network": {"allowedDomains": list(domains)},
    }}


def write(scratch, copy, domains):
    """The settings file in the call's scratch folder, owner-only. Returns its path."""
    path = Path(scratch) / SETTINGS_NAME
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(doc(scratch, copy, domains), indent=2) + "\n")
    os.chmod(path, 0o600)
    return path


def cc_temp_folder(copy):
    """Claude Code's own temp folder for a call in `copy` (lift brief 3's Phase 0, P33: `/tmp/claude-<uid>/<the copy's
    path, every character but a letter or digit as ->`), made for any Claude call in a copy; a helper's output file goes
    in it. Only this one name is ever touched."""
    return Path("/tmp") / f"claude-{os.getuid()}" / re.sub(r"[^A-Za-z0-9]", "-", str(copy))


def remove_cc_temp(copy):
    """Lift brief 3, row 3 [the brief's my call]: after a Claude call in a copy, the folder named by the copy's path goes,
    and nothing else in Claude Code's temp folder is touched (a link is never followed)."""
    for folder in {cc_temp_folder(copy), cc_temp_folder(Path(copy).resolve())}:
        if not folder.is_symlink() and folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)


def make_scratch():
    scratch = Path(tempfile.mkdtemp(prefix=SCRATCH_PREFIX))
    os.chmod(scratch, 0o700)
    return scratch


def remove_scratch(scratch):
    shutil.rmtree(scratch, ignore_errors=True)


# Lift brief 2, row 1 (lift 1's friction, L1): a builder's own test run leaves no .pytest_cache/ or __pycache__/ in the
# copy, so neither lands in a change on a project whose .gitignore doesn't ignore them.
TEST_CACHE_ENV = {"PYTEST_ADDOPTS": "-p no:cacheprovider", "PYTHONDONTWRITEBYTECODE": "1"}


def env(scratch, base):
    """The call's environment: `base` (the four names a Claude call gets) with every cache in the scratch folder."""
    found = dict(base)
    for name in CACHE_VARS:
        sub = Path(scratch) / name.lower()
        sub.mkdir(mode=0o700, exist_ok=True)
        found[name] = str(sub) + ("/" if name == "TMPDIR" else "")
    found["PIP_USE_DEPRECATED"] = "legacy-certs"
    found["SSL_CERT_FILE"] = CERT_FILE
    found.update(TEST_CACHE_ENV)
    return found


def codex_env(scratch, base):
    """A ChatGPT builder's environment (lift brief 3, row 1; Phase 0's P30): `env`'s, plus npm's cache inside the call's
    `TMPDIR` (Codex's `:tmpdir` is that folder alone, so a cache beside it can't be written: rung b3) with empty user and
    global config files (two files: npm refuses one loaded twice), and git with no user or system settings (c1). Claude's
    environment is unchanged: Claude Code's own process reads it, and `HOME` is its own."""
    found = env(scratch, base)
    npm_cache = Path(found["TMPDIR"]) / "npm-cache"
    npm_cache.mkdir(mode=0o700, exist_ok=True)
    found["npm_config_cache"] = str(npm_cache)
    for name, file in (("npm_config_userconfig", "npmrc-user"), ("npm_config_globalconfig", "npmrc-global")):
        path = Path(scratch) / file
        path.write_text("")
        os.chmod(path, 0o600)
        found[name] = str(path)
    found["GIT_CONFIG_GLOBAL"] = os.devnull
    found["GIT_CONFIG_NOSYSTEM"] = "1"
    return found


# ---------- command_domains ----------

def check_host(host):
    """Why `host` can't go on the list (`bad_domain`), or None: a plain site name, lower case, with a dot; never `*`, an
    IP address, `localhost`, a scheme, a port or a path."""
    host = host if isinstance(host, str) else ""
    if not host:
        return "the site name is empty"
    if "*" in host:
        return "a wildcard is never allowed"
    if "://" in host or "/" in host:
        return "a site name only: no scheme and no path"
    try:
        ipaddress.ip_address(host.strip("[]"))
        return "a bare IP address is never allowed"
    except ValueError:
        pass
    if ":" in host:
        return "a site name only: no port"
    if host == "localhost" or host.endswith(".localhost"):
        return "localhost is never allowed"
    if not _HOST.fullmatch(host):
        return "a site name is lower-case letters, digits, dots and dashes, with at least one dot"
    return None


def domains():
    """The list now: this Mac's own when set, else the tracked default."""
    found = settings.read().get(KEY)
    if isinstance(found, list) and all(isinstance(h, str) for h in found):
        return list(found)
    return list(DEFAULT_DOMAINS)


def change(*, add=None, remove=None, now=None):
    """Add or remove one site in this Mac's list, the change kept with its time. Returns (the list, whether it changed).
    ValueError with the reason for a bad site; nothing is written then."""
    host = add if add is not None else remove
    why = check_host(host)
    if why:
        raise ValueError(why)
    found = domains()
    if add is not None:
        if add in found:
            return found, False
        found.append(add)
    else:
        if remove not in found:
            return found, False
        found.remove(remove)
    at = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    changes = settings.read().get(CHANGES_KEY)
    changes = list(changes) if isinstance(changes, list) else []
    changes.append({"at": at, **({"add": add} if add is not None else {"remove": remove})})
    settings.set_local_keys({KEY: found, CHANGES_KEY: changes})
    return found, True
