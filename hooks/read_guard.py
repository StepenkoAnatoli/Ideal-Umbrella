"""Ideal-Umbrella read guard: stop whole reads of big files before they enter the context.

PreToolUse hook for Read and Bash (opt-in; `--print-config` prints the hook entry).
A file read whole stays in the context and is paid for again, as a cache read, on every
later call of the session. When a Read, or a plain `cat`, `head`, `tail`, `nl`, `less`,
`more` or `bat` in Bash, would put more than IDEAL_UMBRELLA_READ_MAX_LINES lines (default
350) of one file into the context, the hook denies the call and tells Claude what to do
instead:
  - a question about the file goes to scripts/bulk_read.py, which sends the file to a cheap
    model and prints only the answer, as bullets with line numbers (offered only when
    IDEAL_UMBRELLA_API_KEY or ANTHROPIC_API_KEY is set and the script is there);
  - text to edit or quote is read in part, with Read's offset and a limit at or under the
    threshold (Claude Code requires a Read before an Edit, and a part read counts).
Moving this rule from CLAUDE.md into a hook is the point: an instruction is advice the
model may skip, a denied call is not (Spotify's "shunt" plugin, 2026-09, found the same).

What passes untouched: a Read with a limit at or under the threshold, or one whose part
(offset to the end) is short; a file that is missing, not a regular file, binary (a NUL in
its first 8 KB), an image, a PDF or a notebook. In Bash only two shapes are judged:
`READER FILE...` and `cd DIR && READER FILE...`, with cat (options that still print every
line only), nl, head, tail, less, more or bat and no option the guard does not know. Any
other command passes: a list or condition (; || & `false && cat`), more than one cd, a
wrapper (builtin, eval, source), an assignment prefix (FOO=1), a cd that CDPATH may
redirect, a quoted ~, a pipe or redirect, a script, $(...), backquotes, a
backslash, a heredoc, or a variable or glob in a file name. Each of those can change
whether the reader runs, where, or how much it prints, which only a shell could tell.

It never blocks by mistake: any error (bad event JSON, a file it cannot read) ends with
exit 0 and no output, which Claude Code takes as no decision. It reads stdin and the file
named in the call (stat, then lines counted up to SCAN_BYTES), writes nothing and opens no
network connection. Stdlib only; run with `python -I`.

Environment:
  IDEAL_UMBRELLA_READ_MAX_LINES  lines one call may put into the context (default 350)
  IDEAL_UMBRELLA_READ_GUARD      "off" turns the hook off
  IDEAL_UMBRELLA_API_KEY         key for scripts/bulk_read.py (ANTHROPIC_API_KEY also counts)
"""
import json
import os
import shlex
import stat
import sys
from pathlib import Path

DEFAULT_MAX_LINES = 350
READ_TOOL_LINES = 2000         # Claude Code's Read returns at most this many lines without a limit
READ_PREFIX_CHARS = 7          # Read numbers each line: "   123\t"
SCAN_BYTES = 64 * 1024 * 1024  # past this the line count is "at least"
SNIFF_BYTES = 8192
SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".pdf", ".ipynb"}
READERS = {"cat", "nl", "less", "more", "bat", "batcat", "head", "tail"}
SEPARATORS = {";", "&&", "||", "&"}
UNSAFE = set("$`*?[{")         # a word with one of these is expanded by the shell: cannot judge it

HERE = Path(__file__).resolve().parent
BULK_READ = HERE.parent / "scripts" / "bulk_read.py"


def _quote(value):
    if os.name == "nt":
        return '"' + str(value).replace('"', '\\"') + '"'
    return shlex.quote(str(value))


def max_lines():
    value = os.environ.get("IDEAL_UMBRELLA_READ_MAX_LINES", "")
    try:
        number = int(value)
    except ValueError:
        return DEFAULT_MAX_LINES
    return number if number > 0 else DEFAULT_MAX_LINES


class FileInfo:
    """Line count and size of a regular text file, or None from inspect() when it is not one."""

    def __init__(self, path, lines, size, complete):
        self.path = path
        self.lines = lines          # lines counted; a lower bound when complete is False
        self.size = size
        self.complete = complete


def inspect(path):
    if path.suffix.lower() in SKIP_SUFFIXES:
        return None
    try:
        info = os.stat(path)            # follows links; a FIFO or device is never opened
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    lines = 0
    read = 0
    last = b""
    try:
        with open(path, "rb") as f:
            first = True
            while read < SCAN_BYTES:
                chunk = f.read(min(1024 * 1024, SCAN_BYTES - read))
                if not chunk:
                    break
                if first and b"\0" in chunk[:SNIFF_BYTES]:
                    return None
                first = False
                lines += chunk.count(b"\n")
                read += len(chunk)
                last = chunk[-1:]
            complete = not f.read(1)
    except OSError:
        return None
    if complete and last and last != b"\n":
        lines += 1                      # a last line without a line break is still a line
    return FileInfo(path, lines, info.st_size, complete)


def tokens_estimate(info, printed, numbered):
    """About how many tokens `printed` lines of the file are, at 4 characters a token."""
    if not info.lines:
        return 0
    chars = info.size * min(printed, info.lines) / info.lines
    if numbered:
        chars += READ_PREFIX_CHARS * printed
    return int(chars / 4)


# ---------------------------------------------------------------- Read

def check_read(tool_input, cwd, limit):
    path = Path(str(tool_input.get("file_path", "")))
    if not str(path):
        return None
    if not path.is_absolute() and cwd:
        path = Path(cwd) / path
    asked = tool_input.get("limit")
    if isinstance(asked, int) and not isinstance(asked, bool) and 0 < asked <= limit:
        return None
    info = inspect(path)
    if info is None:
        return None
    offset = tool_input.get("offset")
    start = offset if isinstance(offset, int) and not isinstance(offset, bool) and offset > 1 else 1
    remaining = max(info.lines - (start - 1), 0)
    cap = asked if isinstance(asked, int) and not isinstance(asked, bool) and asked > 0 else READ_TOOL_LINES
    printed = min(remaining, cap)       # a lower bound when the scan stopped early
    if printed <= limit:
        return None
    return Finding("Read", info, printed, numbered=True)


# ---------------------------------------------------------------- Bash

class Finding:
    def __init__(self, tool, info, printed, numbered):
        self.tool = tool
        self.info = info
        self.printed = printed
        self.numbered = numbered


OPERATOR_CHARS = "();<>|&"
RESERVED = {"if", "then", "else", "elif", "fi", "for", "while", "until", "do", "done", "case",
            "esac", "function", "select", "time", "coproc", "{", "}", "[[", "]]", "!"}
CAT_FLAGS = set("nbAETvetu")       # cat options that still print every line
CAT_LONG = {"--number", "--number-nonblank", "--show-all", "--show-ends", "--show-tabs",
            "--show-nonprinting"}


def _tokens(line):
    """Shell words and operators of one line, as Bash splits them: ("word", value, quoted) or
    ("op", text, False). Quoted parts are literal and join the bare text next to them, so
    `"big.py".bak` is one word. An unquoted # at a word start ends the line. The caller has
    already refused backslashes, so quotes are the only escaping. ValueError: unclosed quote."""
    i, n = 0, len(line)
    while i < n:
        c = line[i]
        if c.isspace():
            i += 1
        elif c == "#":
            return
        elif c in OPERATOR_CHARS:
            j = i
            while j < n and line[j] in OPERATOR_CHARS:
                j += 1
            yield "op", line[i:j], False
            i = j
        else:
            value, quoted = [], False
            while i < n and not line[i].isspace() and line[i] not in OPERATOR_CHARS:
                if line[i] in "'\"":
                    close = line.find(line[i], i + 1)
                    if close < 0:
                        raise ValueError("unclosed quote")
                    value.append(line[i + 1:close])
                    quoted = True
                    i = close + 1
                else:
                    value.append(line[i])
                    i += 1
            yield "word", "".join(value), quoted


def _segments(line):
    """Commands of one line, split at ; && || &: (words, odd), where words is a list of
    (value, quoted) and odd means a pipe or redirect made the command unjudgeable.
    CompoundCommand: a subshell, group, function, loop or test, whose commands may run
    zero or many times, or in another directory."""
    words, odd = [], False
    for kind, value, quoted in _tokens(line):
        if kind == "op" and ("(" in value or ")" in value):
            raise CompoundCommand(value)
        if kind == "op" and value in SEPARATORS:
            yield words, odd
            words, odd = [], False
        elif kind == "op":
            odd = True
        else:
            if not words and not quoted and value in RESERVED:
                raise CompoundCommand(value)
            words.append((value, quoted))
    yield words, odd


class CompoundCommand(Exception):
    pass


def _count(value):
    """'500' -> 500; anything else (a size suffix, a sign) -> None."""
    return int(value) if value.isdigit() else None


def _printed_by(program, args):
    """(files, how): how(info) gives the lines printed from one file, or None when the
    command cannot be judged (an option it does not know, -c, -f)."""
    files = []
    mode = ("all", None)
    after_dashes = False
    i = 0
    while i < len(args):
        arg = args[i]
        if after_dashes or not arg.startswith("-") and not (program == "tail" and arg.startswith("+")) \
                or arg == "+":
            if arg == "-":
                return None             # stdin
            files.append(arg)
        elif arg == "--":
            after_dashes = True
        elif program in ("head", "tail"):
            value = None
            if arg in ("-n", "--lines"):
                if i + 1 >= len(args):
                    return None
                value = args[i + 1]
                i += 1
            elif arg.startswith("--lines="):
                value = arg[len("--lines="):]
            elif arg.startswith("-n"):
                value = arg[2:]
            elif arg[1:].isdigit() and arg[0] == "-":
                value = arg[1:]
            elif program == "tail" and arg[0] == "+" and arg[1:].isdigit():
                value = arg
            elif arg in ("-q", "-v", "--quiet", "--silent", "--verbose"):
                value = None
            else:
                return None             # -c, --bytes, -f, -F, --follow, anything unknown
            if value is not None:
                if value.startswith("+") and program == "tail" and _count(value[1:]) is not None:
                    mode = ("from", _count(value[1:]))
                elif value.startswith("-") and program == "head" and _count(value[1:]) is not None:
                    mode = ("but_last", _count(value[1:]))
                elif _count(value) is not None:
                    mode = ("first", _count(value))
                else:
                    return None
        elif program == "cat":
            if arg not in CAT_LONG and not (arg[1:2] != "-" and set(arg[1:]) <= CAT_FLAGS):
                return None             # -s squeezes lines, --help prints help: cannot judge
        else:
            return None                 # nl, less, more, bat with an option: cannot judge
        i += 1
    if program in ("head", "tail") and mode[0] == "all":
        mode = ("first", 10)

    def how(info):
        kind, number = mode
        if kind == "all":
            return info.lines
        if kind == "first":
            return min(number, info.lines)
        if kind == "from":
            return max(info.lines - number + 1, 0)
        return max(info.lines - number, 0)     # head -n -N: all but the last N
    return files, how


def _simple(pairs):
    """The (value, quoted) words of a plain command, or None when it is empty, starts with
    an assignment (CDPATH=... or LANG=... can change what runs) or holds ! { }."""
    if not pairs or not pairs[0][1] and "=" in pairs[0][0] \
            and pairs[0][0].split("=", 1)[0].isidentifier():
        return None
    if any(not quoted and value[:1] in "!{}" for value, quoted in pairs):
        return None
    return pairs


def _path(value, quoted):
    """A word as the path the shell opens: a bare ~ is the home folder, a quoted one is
    literal; None when quoting makes it unclear (~ inside a partly quoted word)."""
    if not quoted:
        return os.path.expanduser(value)
    return None if "~" in value else value


def check_bash(tool_input, cwd, limit):
    """Judge only two shapes, whose reader is sure to run in a folder the guard knows:
    `READER ARGS` and `cd DIR && READER ARGS`. Everything else passes: a list or a
    condition (`;`, `||`, `&`, `false && cat`), more than one cd, a wrapper (builtin,
    eval, source), a pipe or redirect, a script. Each of those can change whether the
    reader runs or where, which only a shell could tell."""
    command = str(tool_input.get("command", ""))
    if "`" in command or "$(" in command or "\\" in command or "<<" in command:
        return None                     # substitution, escapes, heredocs: cannot judge without a shell
    lines = [line for line in command.splitlines() if line.strip()]
    if len(lines) != 1:
        return None                     # a script: function bodies, loops, quotes across lines
    try:
        segments = list(_segments(lines[0]))
        separators = [value for kind, value, _ in _tokens(lines[0])
                      if kind == "op" and value in SEPARATORS]
    except (ValueError, CompoundCommand):
        return None                     # an unclosed quote, or a compound command
    if any(odd for _, odd in segments):
        return None                     # | > < and the like: piped or redirected
    here = cwd
    if len(segments) == 2 and separators == ["&&"]:
        first = _simple(segments[0][0])
        if not first or first[0] != ("cd", False) or len(first) != 2:
            return None
        target = _path(*first[1])
        if target is None or UNSAFE & set(target) or target.startswith("-") \
                or not here and not os.path.isabs(target):
            return None
        if os.environ.get("CDPATH") and not os.path.isabs(target) \
                and target not in (".", "..") and not target.startswith(("./", "../")):
            return None                 # cd searches CDPATH first
        # Bash's default cd -L resolves .. in the path text before following links
        here = os.path.normpath(os.path.join(here or "", target))
        if not os.path.isdir(here):
            return None                 # cd fails, and && keeps the reader from running
    elif len(segments) != 1:
        return None
    pairs = _simple(segments[-1][0])
    if not pairs:
        return None
    words = [value for value, _ in pairs]
    program = os.path.basename(words[0])
    if program not in READERS:
        return None
    parsed = _printed_by(program, words[1:])
    if parsed is None:
        return None
    files, how = parsed
    quoting = {}
    for value, quoted in pairs[1:]:
        quoting[value] = quoting.get(value, False) or quoted
    worst = None
    for name in files:
        literal = _path(name, quoting.get(name, False))
        if literal is None or UNSAFE & set(literal):
            continue
        path = Path(literal)
        if not path.is_absolute():
            if not here:
                continue
            path = Path(here) / path
        info = inspect(path)
        if info is None:
            continue
        printed = how(info)
        if printed > limit and (worst is None or printed > worst.printed):
            worst = Finding(program, info, printed, numbered=program == "nl")
    return worst


# ---------------------------------------------------------------- message

def key_is_set():
    return bool(os.environ.get("IDEAL_UMBRELLA_API_KEY") or os.environ.get("ANTHROPIC_API_KEY"))


def reason(finding, limit):
    info = finding.info
    size = f"{info.lines:,}" if info.complete else f"more than {info.lines:,}"
    tokens = tokens_estimate(info, finding.printed, finding.numbered)
    what = "this Read" if finding.tool == "Read" else f"this `{finding.tool}`"
    about = f" (about {tokens // 1000:,}k tokens)" if info.complete and tokens >= 1000 else ""
    lines = [
        f"Ideal-Umbrella read guard: {info.path} has {size} lines, and {what} would put "
        f"{'' if info.complete else 'at least '}{finding.printed:,} of them{about} into the context, where every later call pays for "
        f"them again. The limit is {limit} lines per call. Instead:",
    ]
    if key_is_set() and BULK_READ.is_file():
        lines.append(
            f"- To learn something about the file, ask a cheaper model, which reads it and prints "
            f"only bullets with line numbers: {_quote(sys.executable)} -I {_quote(BULK_READ)} "
            f"--question \"<what you need to know>\" {_quote(info.path)} (more files may follow).")
    lines.append(
        f"- To edit or quote exact text, find the lines (Grep, or the bullets' line numbers) and "
        f"Read only those: offset plus a limit of {limit} or less. Read the next part the same "
        f"way if you need it.")
    return "\n".join(lines)


def decide(event):
    if os.environ.get("IDEAL_UMBRELLA_READ_GUARD", "").strip().lower() == "off":
        return None
    tool = event.get("tool_name")
    tool_input = event.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    cwd = event.get("cwd") if isinstance(event.get("cwd"), str) else os.getcwd()
    limit = max_lines()
    if tool == "Read":
        finding = check_read(tool_input, cwd, limit)
    elif tool == "Bash":
        finding = check_bash(tool_input, cwd, limit)
    else:
        return None
    if finding is None:
        return None
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason(finding, limit),
        }
    }


def print_config():
    """Print a hook entry that points at this interpreter and this file."""
    command = f"{_quote(sys.executable)} -I {_quote(Path(__file__).resolve())}"
    print(json.dumps({
        "hooks": {
            "PreToolUse": [{
                "matcher": "Read|Bash",
                "hooks": [{"type": "command", "command": command, "timeout": 10}],
            }]
        }
    }, indent=2))


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    if sys.argv[1:] == ["--print-config"]:
        print_config()
        return 0
    try:
        raw = sys.stdin.buffer.read().decode("utf-8")
        event = json.loads(raw)
        decision = decide(event) if isinstance(event, dict) else None
        if decision is not None:
            print(json.dumps(decision))
    except Exception:       # noqa: BLE001 - a guard that fails lets the call through
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
