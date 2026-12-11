"""Small reversible installer. No permission changes, tool removal or model changes."""
import base64
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shlex
import sys
import time
import tomllib
from . import __version__
from .storage import atomic_write, read_json, write_json

SOURCE = Path(__file__).resolve().parent.parent
MANIFEST = "grok-umbrella/install-record.json"
# Grok Build always loads every *.md in $GROK_HOME/rules/ and every *.json in $GROK_HOME/hooks/,
# so both are whole files this installer owns instead of sections of a user's file.
RULES = "rules/grok-umbrella.md"
HOOKS = "hooks/grok-umbrella.json"
RUNTIME_FILES = {"grok-umbrella/runtime/umbrella.py", "grok-umbrella/runtime/templates/rules.md"} | {
    f"grok-umbrella/runtime/grok_umbrella/{name}.py"
    for name in ("__init__", "analyze", "audit", "cli", "install", "monitor", "storage", "usage")}
OWNED_FILES = RUNTIME_FILES | {"config.toml", RULES, HOOKS}
# Experimental starting budgets; Grok Build's own defaults are 30,000 (bash) and 20,000 (MCP) bytes.
BUDGETS = {"bash output": ("toolset", "[toolset.bash]\noutput_byte_limit = 12000"),
           "mcp output": ("mcp", "[mcp]\nmax_output_bytes = 12000")}


def markers(label):
    return f"# Grok Umbrella {label}: begin", f"# Grok Umbrella {label}: end"


def load_record(home):
    """The journal is data, never authority to touch arbitrary Grok-home files."""
    record = read_json(safe_path(home, MANIFEST))
    if not isinstance(record, dict) or record.get("version") != 1 or record.get("status") not in ("pending", "installed"):
        raise ValueError("invalid installation record")
    files = record.get("files")
    if not isinstance(files, dict) or set(files) - OWNED_FILES or not RUNTIME_FILES.issubset(files):
        raise ValueError("installation record contains unowned or missing runtime paths")
    if not {RULES, HOOKS}.issubset(files):
        raise ValueError("installation record is missing owned rules or hooks files")
    is_hash = lambda value: isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)
    for name, info in files.items():
        if not isinstance(info, dict) or not is_hash(info.get("after")):
            raise ValueError("invalid recorded file checksum")
        before, backup = info.get("before"), info.get("backup")
        if before is None:
            if backup is not None:
                raise ValueError("unexpected backup for a newly created file")
        else:
            if name != "config.toml" or not is_hash(before) or not isinstance(backup, str):
                raise ValueError("invalid recorded backup")
            parts = backup.split("/")
            if len(parts) < 4 or parts[:2] != ["grok-umbrella", "backups"] or not parts[2].isascii() or not parts[2].isdigit() or "/".join(parts[3:]) != name:
                raise ValueError("backup is outside its owned namespace")
        safe_path(home, name)
    blocks = record.get("blocks")
    if not isinstance(blocks, list) or len(blocks) > len(BUDGETS):
        raise ValueError("invalid managed block list")
    for block in blocks:
        if not isinstance(block, dict) or block.get("file") != "config.toml" or not isinstance(block.get("text"), str):
            raise ValueError("invalid owned config block")
        lines = block["text"].strip().splitlines()
        if len(lines) < 3 or not any((lines[0], lines[-1]) == markers(label) for label in BUDGETS):
            raise ValueError("recorded block lacks owned markers")
    hooks = record.get("hooks")
    if not isinstance(hooks, dict) or set(hooks) != {"PostToolUse"}:
        raise ValueError("invalid recorded hook events")
    for entry in hooks.values():
        if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list) or len(entry["hooks"]) != 1:
            raise ValueError("invalid owned hook group")
        hook = entry["hooks"][0]
        if not isinstance(hook, dict) or hook.get("type") != "command" or not isinstance(hook.get("command"), str):
            raise ValueError("invalid owned hook definition")
    return record


@contextmanager
def mutation_lock(home):
    path = safe_path(home, "grok-umbrella/mutation.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise ValueError("another install/uninstall is active; inspect mutation.lock if a previous process crashed")
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(str(os.getpid()))
        yield
    finally:
        path.unlink(missing_ok=True)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def safe_path(home, relative):
    p = home / relative
    if p.resolve().is_relative_to(home.resolve()) is False:
        raise ValueError("install path escapes Grok home")
    current = p
    while current != home.parent:
        if current.is_symlink() or (hasattr(current, "is_junction") and current.is_junction()):
            raise ValueError(f"linked install path is not supported: {current}")
        current = current.parent
    if p.exists() and not p.is_file():
        raise ValueError(f"expected a file: {p}")
    return p


def command_quote(value):
    # Quote the explicit PowerShell payload on Windows, independent of the host shell.
    if os.name == "nt":
        return "'" + str(value).replace("'", "''") + "'"
    return shlex.quote(str(value))


def hook_entries(home):
    script = home / "grok-umbrella/runtime/umbrella.py"
    parts = [sys.executable, "-I", script, "hook", "--home", home]
    command = ("& " if os.name == "nt" else "") + " ".join(command_quote(p) for p in parts)
    if os.name == "nt":
        payload = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
        command = "powershell.exe -NoProfile -NonInteractive -EncodedCommand " + payload
    # No matcher: every tool call. Grok Build drops additionalContext from an allowing
    # UserPromptSubmit hook, so PostToolUse is the event whose note reaches the model.
    return {"PostToolUse": {"hooks": [{"type": "command", "command": command, "timeout": 5}]}}


def hooks_document(entries):
    # Only the documented shape: unknown keys might not be accepted by every Grok Build version.
    return {"hooks": {event: [entry] for event, entry in entries.items()}}


def marked(label, body, newline="\n"):
    start, end = markers(label)
    return newline.join((start, body.strip().replace("\n", newline), end, ""))


def plan(home, preset):
    if (home / MANIFEST).exists():
        record = load_record(home)
        if record.get("status") == "installed":
            issues = verify(home)
            if issues:
                raise ValueError("installation was changed; uninstall before reinstalling: " + "; ".join(issues))
            if record.get("preset") != preset:
                raise ValueError("uninstall before selecting a different preset")
            if record.get("package_version") != __version__:
                raise ValueError("installed version differs; uninstall and reinstall to update")
            return {}, record
        raise ValueError("incomplete install record; run uninstall to recover before reinstalling")
    changes, blocks, notices = {}, [], []
    config = safe_path(home, "config.toml")
    raw = config.read_bytes() if config.exists() else b""
    text = raw.decode("utf-8-sig")
    bom = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
    nl = "\r\n" if "\r\n" in text else "\n"
    settings = tomllib.loads(text)
    if "Grok Umbrella" in text:
        raise ValueError("untracked Grok Umbrella config markers; resolve before installation")
    if preset == "balanced":
        for label, (key, body) in BUDGETS.items():
            if key in settings:
                notices.append(f"Existing [{key}] configuration preserved; {label} budget not changed.")
                continue
            # Tables go at the end, where they cannot capture a user's top-level keys.
            block = (nl if text and not text.endswith("\n") else "") + (nl if text.strip() else "") + marked(label, body, nl)
            text += block
            blocks.append({"file": "config.toml", "text": block})
    tomllib.loads(text)
    if bom + text.encode() != raw:
        changes["config.toml"] = bom + text.encode()
    for name in (RULES, HOOKS):
        if safe_path(home, name).exists():
            raise ValueError(f"untracked file already exists: {home / name}")
    rules = (SOURCE / "templates/rules.md").read_text(encoding="utf-8")
    changes[RULES] = ("<!-- " + "Grok Umbrella rules: managed by grok/umbrella.py -->\n" + rules.strip() + "\n").encode()
    entries = hook_entries(home)
    changes[HOOKS] = (json.dumps(hooks_document(entries), indent=2, ensure_ascii=True) + "\n").encode()
    runtime = [SOURCE / "umbrella.py", *sorted((SOURCE / "grok_umbrella").glob("*.py")), SOURCE / "templates/rules.md"]
    for path in runtime:
        relative = "grok-umbrella/runtime/" + path.relative_to(SOURCE).as_posix()
        dest = safe_path(home, relative)
        if dest.exists():
            raise ValueError(f"untracked runtime file: {dest}")
        changes[relative] = path.read_bytes()
    record = {"version": 1, "package_version": __version__, "preset": preset, "status": "pending", "blocks": blocks,
              "hooks": entries, "notices": notices, "files": {}}
    return changes, record


def install(home, preset="balanced", dry_run=False):
    home = Path(home).absolute()
    # Preflight first, so invalid inputs and previews do not create a lock directory.
    plan(home, preset)
    if dry_run:
        return _install(home, preset, True)
    with mutation_lock(home):
        return _install(home, preset, False)


def _install(home, preset="balanced", dry_run=False):
    home = Path(home).absolute()
    changes, record = plan(home, preset)
    result = {"home": str(home), "preset": preset, "changes": list(changes),
              "notices": record.get("notices", []),
              "hook_loading": "Global hooks in the Grok home need no folder trust; start a new Grok session and check /hooks."}
    if dry_run or not changes:
        result["dry_run"] = dry_run
        return result
    # Validate every path and existing file before the first write.
    originals = {}
    for name in changes:
        path = safe_path(home, name)
        if path.exists() and not path.stat().st_mode & 0o200:
            raise ValueError(f"read-only file: {path}")
        originals[name] = path.read_bytes() if path.exists() else None
    stamp = str(time.time_ns())
    for name, data in changes.items():
        old = originals[name]
        backup = f"grok-umbrella/backups/{stamp}/{name}" if old is not None else None
        if backup:
            atomic_write(safe_path(home, backup), old)
        record["files"][name] = {"before": digest(old) if old is not None else None,
                                 "after": digest(data), "backup": backup}
    write_json(safe_path(home, MANIFEST), record)  # durable rollback information first
    applied = []
    try:
        for name, data in changes.items():
            target = safe_path(home, name)
            current = target.read_bytes() if target.exists() else None
            if current != originals[name]:
                raise ValueError(f"file changed during installation: {name}")
            atomic_write(target, data)
            applied.append(name)
        record["status"] = "installed"
        write_json(home / MANIFEST, record)
    except Exception:
        complete = True
        for name in reversed(applied):
            target = safe_path(home, name)
            if not target.exists() or digest(target.read_bytes()) != record["files"][name]["after"]:
                complete = False  # preserve edits made by another process
                continue
            old = originals[name]
            if old is not None:
                atomic_write(target, old)
            else:
                target.unlink(missing_ok=True)
        if complete:
            (home / MANIFEST).unlink(missing_ok=True)
        raise
    result["installed"] = True
    return result


def verify(home):
    path = home / MANIFEST
    if not path.exists():
        return ["not installed"]
    record = load_record(home)
    issues = []
    if record.get("status") != "installed":
        issues.append("incomplete installation")
    for name, info in record["files"].items():
        target = safe_path(home, name)
        if not target.exists() or digest(target.read_bytes()) != info["after"]:
            issues.append(f"changed or missing: {name}")
    return issues


def uninstall(home, dry_run=False):
    home = Path(home).absolute()
    preview = _uninstall(home, True)
    if dry_run or not (home / MANIFEST).exists():
        return preview
    with mutation_lock(home):
        return _uninstall(home, False)


def _uninstall(home, dry_run=False):
    path = safe_path(home, MANIFEST)
    if not path.exists():
        return {"changes": [], "notices": ["Not installed."]}
    record = load_record(home)
    changes, notices = {}, []
    hook_file = safe_path(home, HOOKS)
    # An edited hooks file may still point at the runtime; keep the runtime for inspection.
    keep_runtime = hook_file.exists() and digest(hook_file.read_bytes()) != record["files"][HOOKS]["after"]
    if keep_runtime:
        notices.append("Runtime retained because the hooks file was changed; inspect it before deleting the runtime.")
    originals = {}
    for name, info in record["files"].items():
        if keep_runtime and name.startswith("grok-umbrella/runtime/"):
            continue
        target = safe_path(home, name)
        if not target.exists():
            continue
        current = target.read_bytes()
        originals[name] = current
        if digest(current) == info["after"]:
            if info["backup"]:
                old = safe_path(home, info["backup"]).read_bytes()
                if digest(old) != info["before"]:
                    raise ValueError("backup checksum mismatch")
                changes[name] = old
            else:
                changes[name] = None
        elif info["before"] is not None and digest(current) == info["before"]:
            continue  # pending transaction did not write this file
        elif name == "config.toml":
            edited = current
            for block in record["blocks"]:
                needle = block["text"].encode()
                if edited.count(needle) == 1:
                    edited = edited.replace(needle, b"", 1)
                else:
                    notices.append("Preserved edited/missing managed block in config.toml.")
            tomllib.loads(edited.decode("utf-8-sig"))
            if edited != current:
                changes[name] = edited
        else:
            notices.append(f"Preserved edited file: {name}.")
    result = {"changes": list(changes), "notices": notices, "dry_run": dry_run,
              "retained": "Backups and numeric monitor state are retained under grok-umbrella/."}
    if not dry_run:
        # The manifest remains until every write succeeds; rerunning finishes an interrupted undo.
        for name, data in changes.items():
            target = safe_path(home, name)
            if not target.exists() or target.read_bytes() != originals[name]:
                raise ValueError(f"file changed during uninstall: {name}")
            if data is None:
                target.unlink(missing_ok=True)
            else:
                atomic_write(target, data)
        path.unlink()
    return result
