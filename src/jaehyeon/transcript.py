"""Read a Claude Code session file (one JSON object per line)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path


class SessionError(Exception):
    pass


@dataclass
class Event:
    """One tool call that ran: a shell command, or a change to a file."""

    n: int
    tool: str
    input: dict
    cwd: str
    started: float
    ended: float = 0.0
    output: str = ""  # what the command printed on standard output
    shown: str = ""  # everything the agent was shown
    failed: bool = False
    ident: str = ""
    abandoned: bool = False  # in a part of the conversation that was rewound
    cut: bool = False  # the session holds only part of the output
    result: dict = field(default_factory=dict)


@dataclass
class Session:
    root: str
    events: list[Event]
    answer: str
    asked: str  # what the person typed
    others: dict[str, int]  # tools whose work is not in this file or not understood


def _seconds(stamp: object) -> float:
    try:
        return datetime.fromisoformat(str(stamp)).timestamp()
    except ValueError:
        return 0.0


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(x.get("text", "")) for x in content if isinstance(x, dict) and x.get("type") == "text")
    return ""


FILE_TOOLS = ("Bash", "Write", "Edit", "MultiEdit", "Read")
NOT_FOLLOWED = ("Agent", "Task", "NotebookEdit", "AskUserQuestion")


def load(file: Path) -> Session:
    try:
        lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as e:
        raise SessionError(f"cannot read {file}: {e.strerror or e}") from e
    waiting: dict[str, Event] = {}
    seen: set[str] = set()
    done: list[Event] = []
    others: dict[str, int] = {}
    root = answer = ""
    asked: list[str] = []
    parents: dict[str, object] = {}  # each record and the one it follows
    children: dict[object, list[str]] = {}
    left: set[str] = set()  # first records of the parts that were abandoned by going back
    where: dict[str, str] = {}  # tool call: its record
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        ident, parent = d.get("uuid"), d.get("parentUuid")
        fresh = isinstance(ident, str) and ident not in parents and not d.get("isSidechain") and (parent is None or isinstance(parent, str))
        earlier = list(children.get(parent, [])) if fresh else []
        if fresh:
            parents[ident] = parent
            children.setdefault(parent, []).append(ident)
        if not isinstance(d.get("message"), dict):
            continue
        root = root or str(d.get("cwd") or "")
        content = d["message"].get("content")
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        if d.get("type") == "assistant":
            said = _text(content).strip()
            if said and not d.get("isSidechain"):
                answer = said
            for b in blocks:
                if b.get("type") != "tool_use" or b.get("id") in seen:
                    continue
                seen.add(b.get("id"))
                name = str(b.get("name", ""))
                where[str(b.get("id"))] = str(ident)
                if name in FILE_TOOLS and isinstance(b.get("input"), dict):
                    waiting[b["id"]] = Event(0, name, b["input"], str(d.get("cwd") or root), _seconds(d.get("timestamp")), ident=str(b["id"]))
                elif name in NOT_FOLLOWED or name.startswith("mcp__"):
                    others[name] = others.get(name, 0) + 1
        elif d.get("type") == "user":
            for b in blocks:
                if b.get("type") == "tool_result" and b.get("tool_use_id") in waiting:
                    done.append(_finish(waiting.pop(b["tool_use_id"]), b, d))
            if not any(b.get("type") == "tool_result" for b in blocks) and not d.get("isMeta") and not d.get("isCompactSummary"):
                asked.append(_text(content))
                left.update(earlier)  # a new prompt at a place that already had an answer
    if not root:
        raise SessionError(f"{file} does not look like a Claude Code session: no line has a message and a folder")
    gone: set[str] = set()
    todo = list(left)
    while todo:
        x = todo.pop()
        if x not in gone:
            gone.add(x)
            todo += children.get(x, [])
    for i, e in enumerate(done, 1):
        e.n = i
        e.abandoned = where.get(e.ident) in gone
    return Session(root, done, answer, "\n".join(asked), others)


def _finish(e: Event, block: dict, record: dict) -> Event:
    e.ended = _seconds(record.get("timestamp"))
    e.shown = _text(block.get("content"))
    r = record.get("toolUseResult")
    e.result = r if isinstance(r, dict) else {}
    e.failed = bool(block.get("is_error")) or bool(e.result.get("interrupted"))
    e.output = str(e.result["stdout"]) if isinstance(e.result.get("stdout"), str) else re.sub(r"\AExit code \d+\n?", "", e.shown)
    if e.tool == "Bash":
        # "python x.py | tail" ends well even when the script crashed, and may cut the start of the error away.
        said = e.output + "\n" + e.shown
        piped = re.search(r"\|\s*(tail|head|grep|tee)\b", str(e.input.get("command", "")))
        e.failed = e.failed or "Traceback (most recent call last):" in said or bool(piped and re.search(r"^(\w+\.)*[A-Z]\w*(Error|Exception): ", said, re.M))
        e.cut = bool(e.result.get("persistedOutputPath") or e.input.get("run_in_background")) or bool(re.search(r"\[\d+ (lines|characters) truncated\]|Output too large", e.shown))
    return e
