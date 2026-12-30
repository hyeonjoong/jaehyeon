"""Replay the session on paper: which version of each file every step used, and which steps lead to the result."""

from __future__ import annotations

import fnmatch
import glob
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import numbers
from .paths import absolute, inside, relative
from .trace import FORMATTERS, RUNNERS, Trace, World
from .transcript import Event, Session

SCRIPT = re.compile(r"\.(py|r|sh|jl|js|mjs|ts|sql|ipynb|pl|do|m|toml|yaml|yml|cfg|ini)$", re.I)
SLACK = 2.0  # seconds between a file's time stamp and the session's clock


@dataclass
class Version:
    """One state of a file."""

    step: int  # the step that made it, 0 for "before the session"
    text: str | None = None
    typed: bool = False  # its whole content is in the session
    failed: bool = False  # the step that made it ended in an error


@dataclass
class Step:
    event: Event
    trace: Trace
    used: dict[str, Version | None] = field(default_factory=dict)  # None: it was there before the session
    notes: list[str] = field(default_factory=list)

    @property
    def n(self) -> int:
        return self.event.n


class Replay:
    def __init__(self, session: Session):
        self.session = session
        self.root = absolute(session.root, session.root)
        self.files: dict[str, Version | None] = {}  # None: deleted
        self.seen: dict[str, str] = {}  # files from before the session whose whole text was shown
        self.writers: dict[str, list[int]] = {}
        self.steps: dict[int, Step] = {}
        self.notes: list[str] = []
        self.doubt: dict[str, str] = {}  # scripts that something this tool cannot follow may have changed
        self.ended = {e.n: e.ended for e in session.events}
        self.start = min((e.started for e in session.events), default=0.0)
        self.end = max((e.ended for e in session.events), default=0.0)
        for e in session.events:
            self.replay(e)
        gone = [e.n for e in session.events if e.abandoned]
        if gone:
            self.notes.append(
                f"The conversation was rewound. Steps {', '.join(map(str, gone))} belong to the abandoned part and were read as if they counted. "
                "Whether their file changes were undone is not known, so a script may not be the version that ran."
            )

    # the disk, read only

    def stamp(self, p: str) -> float | None:
        try:
            return Path(p).stat().st_mtime if Path(p).is_file() else None
        except OSError:
            return None

    def disk_text(self, p: str) -> str | None:
        try:
            if Path(p).is_file() and Path(p).stat().st_size < 5_000_000:
                return Path(p).read_text(encoding="utf-8")
        except (OSError, ValueError):
            pass
        return None

    # the files as they were before a step

    def world(self, e: Event) -> World:
        def exists(p: str) -> bool:
            if p in self.files:
                return self.files[p] is not None
            at = self.stamp(p)
            # A file last changed after this step began, while the session went on, was probably made later.
            return p in self.seen or at is not None and not e.started - SLACK < at < self.end + SLACK

        def text(p: str) -> str | None:
            v = self.files.get(p)
            if v and v.text is not None:
                return v.text
            if p in self.files and v is None:
                return None
            if v is None and p in self.seen:
                return self.seen[p]
            at = self.stamp(p)
            return self.disk_text(p) if at is not None and (v is None or at < e.started + SLACK) else None

        def match(pattern: str) -> list[str]:
            flat = pattern.replace("**/", "")
            here = [p for p, v in self.files.items() if v and (fnmatch.fnmatchcase(p, pattern) or fnmatch.fnmatchcase(p, flat)) and ("**" in pattern or p.count("/") == pattern.count("/"))]
            there = [absolute(p, e.cwd) for p in _take(glob.iglob(pattern, recursive=True), 2000)]
            return sorted({*here, *(p for p in there if p not in self.files and self.stamp(p) is not None and exists(p))})

        return World(text, exists, match)

    def replay(self, e: Event) -> None:
        if e.tool == "Bash":
            self.shell(e)
        elif not e.failed:
            p = absolute(str(e.input.get("file_path") or ""), e.cwd)
            if e.tool == "Read":
                self.shown(e, p)
            else:
                self.typed(e, p)

    def shown(self, e: Event, p: str) -> None:
        f = e.result.get("file")
        if isinstance(f, dict) and isinstance(f.get("content"), str) and f.get("startLine", 1) == 1 and f.get("numLines") == f.get("totalLines") and f.get("totalLines") is not None:
            if p not in self.files:
                self.seen.setdefault(p, f["content"])
        t = Trace(self.world(e), e.cwd)
        t.add("read", p)
        self.steps[e.n] = Step(e, t, {p: self.files.get(p)})

    def typed(self, e: Event, p: str) -> None:
        old = self.files.get(p)
        base = e.result.get("originalFile")
        base = base if isinstance(base, str) else None
        if base is not None and old and old.text is not None and _lines(base) != _lines(old.text):
            self.notes.append(
                f"{relative(p, self.root)} was changed between two recorded steps by something else (a person, an editor or a formatter), before step {e.n}. "
                "The version from the session was used."
            )
        if base is None:
            base = old.text if old and old.text is not None else self.world(e).text(p)
        if e.tool == "Write":
            text = str(e.result.get("content") if isinstance(e.result.get("content"), str) else e.input.get("content", ""))
        else:
            edits = e.input.get("edits") if e.tool == "MultiEdit" else [e.input]
            if e.tool == "Edit" and isinstance(e.result.get("newString"), str) and isinstance(e.result.get("oldString"), str):
                edits = [{"old_string": e.result["oldString"], "new_string": e.result["newString"], "replace_all": e.input.get("replace_all")}]
            text = _edit(base, edits if isinstance(edits, list) else [])
        if e.result.get("userModified"):
            self.notes.append(f"A person changed the edit to {relative(p, self.root)} at step {e.n} before it was saved.")
        if old and not old.typed and not SCRIPT.search(p):
            self.notes.append(f"{relative(p, self.root)}, made by step {old.step}, was edited by hand at step {e.n}. The edited text is used as it is and is not computed again.")
        if text is None:
            self.notes.append(f"The text of {relative(p, self.root)} after the edit at step {e.n} could not be worked out.")
        self.files[p] = Version(e.n, text, typed=text is not None)
        self.doubt.pop(p, None)
        self.writers.setdefault(p, []).append(e.n)

    def changed_outside(self, e: Event) -> None:
        """A script saved again after its last recorded edit and before this step, for example in an editor. The text on disk is what ran."""
        for p, v in self.files.items():
            if not v or not v.typed:
                continue
            at = self.stamp(p)
            if at is None or not self.ended[v.step] + SLACK < at < e.started:
                continue
            now = self.disk_text(p)
            if now is not None and _lines(now) != _lines(v.text or ""):
                self.files[p] = Version(v.step, now, typed=True)
                self.doubt.pop(p, None)
                self.notes.append(
                    f"The file {relative(p, self.root)} was changed after step {v.step} and before step {e.n} of the session, not by a recorded edit (perhaps by a person, an editor or a formatter). "
                    f"From then on, the text on disk was used."
                )

    def shell(self, e: Event) -> None:
        self.changed_outside(e)
        t = Trace(self.world(e), e.cwd)
        t.run_shell(str(e.input.get("command") or ""))
        s = self.steps[e.n] = Step(e, t)
        for p in t.reads:
            v = self.files.get(p)
            if v is None and p not in self.files:
                v = self.by_time(p, e)
            s.used[p] = v
            if v and v.typed and p in self.doubt and _lines(self.disk_text(p) or "") != _lines(v.text or ""):
                s.notes.append(f"the text of {relative(p, self.root)} at step {e.n} is not certain: {self.doubt[p]} may have changed it after it was last shown")
        for p in t.writes:
            self.doubt.pop(p, None)
            old = self.files.get(p)
            if e.failed and old and p not in t.typed:
                s.notes.append(f"step {e.n} failed and may have changed {relative(p, self.root)} before it stopped")
                old_step = self.steps.get(old.step)
                if old_step:
                    old_step.notes.append(s.notes[-1])
                continue
            self.files[p] = Version(e.n, t.typed.get(p), typed=p in t.typed, failed=e.failed)
            self.writers.setdefault(p, []).append(e.n)
        command = str(e.input.get("command") or "")
        tools = [x for x in t.not_analysed if x not in RUNNERS]
        for p, v in self.files.items():
            if v and v.typed and p not in t.writes:
                if any("runs git" in x for x in t.issues) or set(tools) & FORMATTERS and SCRIPT.search(p) or tools and p.rsplit("/", 1)[-1] in command:
                    self.doubt[p] = f"step {e.n}"
        if not e.failed:
            for p in t.deletes:
                self.files[p] = None
                for q in [q for q in self.files if inside(q, p)]:
                    self.files[q] = None

    def by_time(self, p: str, before: Event | None = None) -> Version | None:
        """The step that was running when a file was last changed, if that step may have written files we could not name."""
        at = self.stamp(p)
        if at is None:
            return None
        for n, s in self.steps.items():
            if (before is None or n < before.n) and s.trace.unclear_writes and s.event.started - 0.5 <= at <= s.event.ended + 0.5:
                s.notes.append(f"the file {relative(p, self.root)} is taken to be written by step {n} because of its time stamp")
                return Version(n, failed=s.event.failed)
        return None


def _take(xs, n: int) -> list:
    return [x for _, x in zip(range(n), xs, strict=False)]


def _lines(s: str) -> list[str]:
    return s.rstrip("\n").splitlines()


def _edit(base: str | None, edits: list) -> str | None:
    for x in edits:
        old, new = str(x.get("old_string", "")), str(x.get("new_string", ""))
        if base is None and not old:
            base = ""
        if base is None or old not in base:
            return None
        base = base.replace(old, new) if x.get("replace_all") else base.replace(old, new, 1)
    return base


@dataclass
class Target:
    """A number to trace back. Exactly one of step and file says where it was seen."""

    text: str
    step: int = 0
    file: str = ""


@dataclass
class Chain:
    steps: list[int]
    files: list[str]  # outputs asked for
    numbers: list[Target]
    untraced: list[str]  # numbers of the answer that no step printed
    typed: list[str]  # numbers that only appear where the agent typed them
    inputs: list[str]
    dropped: dict[int, str]
    notes: list[str]


class ChainError(Exception):
    pass


def needed(r: Replay, starts: set[int]) -> tuple[list[int], list[str]]:
    """Every step the starts depend on, and the files that were there before."""
    todo, got, inputs = sorted(starts), set(), []
    while todo or (todo := _cleaners(r, got)):
        n = todo.pop()
        if n in got:
            continue
        got.add(n)
        for p, v in r.steps[n].used.items():
            if v is None or v.step not in r.steps and not v.typed:  # the text after an edit is not known: use the file as it is
                if p not in inputs and not Path(p).is_dir():
                    inputs.append(p)
            elif not v.typed:
                todo.append(v.step)
    return sorted(got), sorted(inputs)


def _cleaners(r: Replay, chain: set[int]) -> list[int]:
    """Steps that removed files a kept step had made, before a later kept step ran: without them a folder listing would differ."""
    made = {(p, n) for n in chain for p in r.steps[n].trace.writes}
    end = max(chain, default=0)
    return [k for k, s in r.steps.items() if k not in chain and k < end and not s.event.failed and any(n < k and (p == d or p.startswith(d + "/")) for d in s.trace.deletes for p, n in made)]


def _find_file(r: Replay, name: str) -> str:
    p = absolute(name, r.root)
    if p in r.writers:
        return p
    hits = [w for w in r.writers if w.endswith("/" + name.lstrip("./"))]
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise ChainError(f"{name} could be any of: " + ", ".join(sorted(relative(h, r.root) for h in hits)))
    if r.stamp(p) is not None:
        return p
    known = sorted(relative(w, r.root) for w in r.writers if not SCRIPT.search(w))
    raise ChainError(f"no step in this session was seen writing {name}. Files written: {', '.join(known) or 'none'}")


def choose(r: Replay, outputs: list[str], wanted: list[str]) -> Chain:
    answer, notes = r.session.answer, []
    files = [_find_file(r, o) for o in outputs]
    quoted: list[numbers.Number] = []
    for w in wanted:
        got = numbers.find(w)
        if len(got) != 1 or got[0].text != w.strip():
            raise ChainError(f"{w!r} is not one number")
        quoted += got
    if not outputs and not wanted:
        for p in r.writers:
            name = p.rsplit("/", 1)[-1]
            v = r.files.get(p)
            if v and (v.typed or v.step in r.steps) and not SCRIPT.search(p) and re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", answer):
                files.append(p)
        given = numbers.find(r.session.asked)
        quoted = [q for q in numbers.find(answer) if q.telling and not any(g.value == q.value for g in given)]
        short = list(dict.fromkeys(q.text for q in numbers.find(answer) if not q.telling))
        if short:
            notes.append(f"Too short to trace unasked, because they could be found by chance: {'; '.join(short[:10])}{' and more' if len(short) > 10 else ''}. Use --number for one of them.")
    starts: set[int] = set()
    kept = []
    for p in dict.fromkeys(files):
        v = r.files.get(p) or r.by_time(p)
        if v is None:
            raise ChainError(f"{relative(p, r.root)} was {'deleted' if p in r.files else 'not written'} in this session")
        if not v.typed and v.step not in r.steps:
            raise ChainError(f"{relative(p, r.root)} was last changed by an edit at step {v.step} whose result is not known")
        if v.typed:
            more = [q for q in numbers.find(v.text or "") if q.telling]
            quoted += [q for q in more if q.text not in {x.text for x in quoted}]
            notes.append(f"{relative(p, r.root)} was typed by the agent, not computed. The numbers in it are traced instead.")
        else:
            starts.add(v.step)
            kept.append(p)
    quoted = list({q.text: q for q in quoted}.values())
    where: dict[str, list[int]] = {}
    typed, untraced = [], []
    for q in quoted:
        shown = [n for n, s in r.steps.items() if not s.event.failed and numbers.shown_in(q, s.event.output or s.event.shown)]
        real = [n for n in shown if not _typed_there(r, n, q)]
        real = [n for n in real if not r.steps[n].event.abandoned] or real
        if real and (not q.telling or len(re.sub(r"\D", "", q.text).lstrip("0")) < 3 and len(real) > 1):
            notes.append(f"{q.text} is a short number and can be found by chance. It was printed by step(s) {', '.join(map(str, real))} of the session. Check that the right one was traced.")
        if real:
            where[q.text] = real
        else:
            (typed if shown or _typed_anywhere(r, q) else untraced).append(q.text)
    targets: list[Target] = []
    while where:
        chain = set(needed(r, starts)[0])
        for text in [t for t, ns in where.items() if chain & set(ns)]:
            targets.append(Target(text, step=max(chain & set(where.pop(text)))))
        if not where:
            break
        best = max({n for ns in where.values() for n in ns}, key=lambda n: (sum(n in ns for ns in where.values()), n))
        s = r.steps[best]
        if s.event.tool == "Read":
            p, v = next(iter(s.used.items()))
            targets += [Target(t, file=p) for t, ns in where.items() if best in ns]
            where = {t: ns for t, ns in where.items() if best not in ns}
            if v and v.step in r.steps:
                starts.add(v.step)
                kept.append(p)
        else:
            starts.add(best)
    if not starts and not targets:
        known = sorted(relative(w, r.root) for w, v in r.files.items() if v and w in r.writers and not v.typed)
        raise ChainError(
            "nothing to trace: the final answer names no file and no number that a step of this session made. "
            f"Choose with --output or --number. Files written: {', '.join(known) or 'none'}"
        )
    steps, inputs = needed(r, starts)
    blind = [n for n, s in r.steps.items() if steps and n < steps[-1] and n not in steps and (s.trace.unclear_writes or any("runs git" in x for x in s.trace.issues))]
    if blind:
        notes.append(f"These steps of the session were left out, but may have changed files in ways that could not be followed: {', '.join(map(str, blind))}.")
    inputs = sorted({*inputs, *(t.file for t in targets if t.file and t.file not in kept)})
    order = {q.text: i for i, q in enumerate(quoted)}
    targets.sort(key=lambda t: order[t.text])
    return Chain(steps, list(dict.fromkeys(kept)), targets, untraced, typed, inputs, _dropped(r, steps), notes)


def _typed_there(r: Replay, n: int, q: numbers.Number) -> bool:
    """The number stands in the code or text the step printed it from, so it was not computed there."""
    s = r.steps[n]
    texts = [str(s.event.input.get("command", ""))] + [v.text or "" for v in s.used.values() if v and v.typed]
    return any(x.value == q.value for t in texts for x in numbers.find(t))


def _typed_anywhere(r: Replay, q: numbers.Number) -> bool:
    texts = [str(s.event.input.get("command", "")) for s in r.steps.values()] + [v.text or "" for v in r.files.values() if v and v.typed]
    return any(x.value == q.value for t in texts for x in numbers.find(t))


def _dropped(r: Replay, chain: list[int]) -> dict[int, str]:
    out = {}
    for n, s in r.steps.items():
        if n in chain or s.event.tool != "Bash":
            continue
        later = {k for p in s.trace.writes for k in r.writers.get(p, []) if k > n and k in chain}
        if s.event.failed:
            out[n] = "failed"
        elif later:
            out[n] = f"its output was replaced by step {min(later)}"
        elif again := [(p, k) for p, v in s.used.items() if v and v.typed and SCRIPT.search(p) for k in chain if k > n and p in r.steps[k].used]:
            out[n] = f"an earlier run of {again[0][0].rsplit('/', 1)[-1]}, which ran again at step {again[0][1]}"
        elif s.trace.writes:
            out[n] = "made files that the result does not use"
        else:
            out[n] = "only printed something"
    return out

