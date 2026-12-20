"""Which configured MCP servers does Claude actually call?

Every connected MCP server puts its tool definitions into every session's context, called or
not. This script lists the servers configured for Claude Code and counts the calls to each in
your transcripts, so a server you never use can be removed.

Usage:
  python -I scripts/mcp_usage.py TRANSCRIPT_DIR [--claude-json FILE] [--project DIR ...]

Configured servers are read from:
  - Claude Code's ~/.claude.json (or <CLAUDE_CONFIG_DIR>/.claude.json, or --claude-json): the
    top-level "mcpServers" (scope user) and each "projects.<folder>.mcpServers" (scope local);
  - <DIR>/.mcp.json for each --project DIR (scope project).
Servers that plugins, claude.ai connectors or the desktop app add are not in these files; a
server that was called but is not configured here is listed under "called, not in these
files".

A call is a tool_use named mcp__<server>__<tool>, where <server> is the configured name with
every character outside A-Z, a-z, 0-9, "_" and "-" replaced by "_" (as Claude Code names the
tools). Transcripts are the *.jsonl files under TRANSCRIPT_DIR (usually ~/.claude/projects),
subagent transcripts included; a line whose uuid was already read counts once. Read-only: it
changes nothing. Exit 0 with a report, 1 when a file or folder cannot be read, 2 for bad
arguments.
"""
import argparse
import collections
import json
import os
import re
import stat
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # -I leaves the script folder off
import unused_tools                                               # noqa: E402

UNSAFE = re.compile(r"[^A-Za-z0-9_-]")


class ConfigError(Exception):
    pass


def tool_prefix(server):
    """The tool-name prefix Claude Code gives a server's tools."""
    return "mcp__" + UNSAFE.sub("_", server) + "__"


def default_claude_json():
    value = os.environ.get("CLAUDE_CONFIG_DIR")
    if value:
        return os.path.join(os.path.realpath(os.path.expanduser(value)), ".claude.json")
    return os.path.join(os.path.expanduser("~"), ".claude.json")


def read_json(path):
    """The parsed file, or None when it is not there. Raises ConfigError for a file that
    cannot be read or parsed."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as e:
        raise ConfigError(f"cannot read {path} ({e})") from e


def _servers(block):
    servers = block.get("mcpServers") if isinstance(block, dict) else None
    return [name for name in servers if isinstance(name, str) and name] if isinstance(servers, dict) else []


def configured(claude_json, projects):
    """[(server, scope, where)] from Claude Code's config file and each project's .mcp.json."""
    found = []
    data = read_json(claude_json)
    if data is not None:
        for name in _servers(data):
            found.append((name, "user", claude_json))
        folders = data.get("projects") if isinstance(data, dict) else None
        for folder, block in (folders.items() if isinstance(folders, dict) else []):
            for name in _servers(block):
                found.append((name, "local", folder))
    for folder in projects:
        path = os.path.join(folder, ".mcp.json")
        data = read_json(path)
        for name in _servers(data):
            found.append((name, "project", path))
    return found


def mcp_calls(folder):
    """(transcripts, {tool name: calls}, {tool name: last timestamp}) for mcp__ tools."""
    calls = collections.Counter()
    last = {}
    seen = set()
    files = sorted(unused_tools.transcripts(folder))
    for path in files:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                try:
                    event = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(event, dict):
                    continue
                uuid = event.get("uuid")
                if isinstance(uuid, str) and uuid:
                    if uuid in seen:
                        continue
                    seen.add(uuid)
                message = event.get("message")
                content = message.get("content") if isinstance(message, dict) else None
                stamp = event.get("timestamp") if isinstance(event.get("timestamp"), str) else ""
                for block in content if isinstance(content, list) else []:
                    if not (isinstance(block, dict) and block.get("type") == "tool_use"):
                        continue
                    name = block.get("name")
                    if isinstance(name, str) and name.startswith("mcp__"):
                        calls[name] += 1
                        if stamp > last.get(name, ""):
                            last[name] = stamp
    return len(files), calls, last


def report(servers, calls, last):
    """Rows (server, scope, where, calls, tools used, last used) and the tools that no
    configured server claims."""
    rows = []
    claimed = set()
    prefixes = {tool_prefix(server) for server, _, _ in servers}
    # A tool belongs to the longest configured prefix it starts with, so with servers "foo"
    # and "foo__bar" the call mcp__foo__bar__ping counts for foo__bar alone.
    owner = {}
    for tool in calls:
        matches = [p for p in prefixes if tool.startswith(p)]
        if matches:
            owner[tool] = max(matches, key=len)
    for server, scope, where in servers:
        prefix = tool_prefix(server)
        tools = [t for t in calls if owner.get(t) == prefix]
        claimed.update(tools)
        stamps = [last[t] for t in tools if t in last]
        rows.append((server, scope, where, sum(calls[t] for t in tools), len(tools),
                     max(stamps)[:10] if stamps else "never"))
    unclaimed = collections.Counter()
    for tool, n in calls.items():
        if tool not in claimed:
            unclaimed[tool.split("__")[1] if tool.count("__") >= 2 else tool] += n
    return rows, unclaimed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.strip(),
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("dir")
    parser.add_argument("--claude-json", default=None)
    parser.add_argument("--project", action="append", default=[])
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        # -I ignores PYTHONUTF8: set UTF-8 output here
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    claude_json = args.claude_json or default_claude_json()
    try:
        if not unused_tools._is(args.dir, stat.S_ISDIR):
            print(f"error: {args.dir} is not a folder", file=sys.stderr)
            return 2
        servers = configured(claude_json, args.project)
        sessions, calls, last = mcp_calls(args.dir)
    except ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except OSError as e:
        print(f"error: cannot read {e.filename or args.dir} ({e.strerror or e})", file=sys.stderr)
        return 1
    if not sessions:
        print(f"error: no *.jsonl transcripts under {args.dir}", file=sys.stderr)
        return 1
    rows, unclaimed = report(servers, calls, last)
    print(f"{sessions} transcripts, {sum(calls.values())} MCP calls, {len(servers)} configured servers")
    if rows:
        print(f"\n{'server':28} {'scope':8} {'calls':>6} {'tools':>6}  last used")
        for server, scope, _, n, tools, used in sorted(rows, key=lambda r: (r[3], r[0])):
            print(f"{server[:28]:28} {scope:8} {n:>6} {tools:>6}  {used}")
    unused = [r for r in rows if r[3] == 0]
    print("\nConfigured, never called:" if unused else "\nEvery configured server was called.")
    for server, scope, where, *_ in unused:
        print(f"  {server} ({scope}, {where})")
    if unused:
        print("  Remove one with: claude mcp remove <name> --scope <scope>")
    if unclaimed:
        print("\nCalled, not in these files (a plugin, a claude.ai connector or the app):")
        for server, n in unclaimed.most_common():
            print(f"  {server}: {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
