"""Split a shell command into simple commands. Enough for what agents type, not a full shell."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

OPS = ("&&", "||", ";;", "|&", ";", "|", "&", "(", ")", "\n")
REDIRECT = re.compile(r"(\d*|&)(<<<|<<-|<<|>>|>\||>&|<&|>|<)")
KEYWORDS = {"do", "done", "then", "else", "elif", "fi", "if", "while", "until", "{", "}", "!", "time"}


class ShellError(Exception):
    pass


@dataclass
class Word:
    text: str
    literal: bool = True  # False when it holds a $ or a glob the shell would expand
    subs: list[str] = field(default_factory=list)  # commands inside $( )


@dataclass
class Command:
    words: list[Word] = field(default_factory=list)
    redirects: list[tuple[str, str, Word]] = field(default_factory=list)  # (fd, operator, target)
    stdin: str | None = None  # a here-document
    expands: bool = False  # the here-document holds $ or ` that the shell would replace
    after: str = ""  # the operator that follows
    groups: tuple[int, ...] = ()  # the ( ) it stands in, each with its own number


def _closing(s: str, i: int) -> int:
    """Index of the parenthesis that closes the one opened just before i."""
    depth, quote = 1, ""
    while i < len(s):
        c = s[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 1
            elif c == quote:
                quote = ""
        elif c in "'\"":
            quote = c
        elif c == "\\":
            i += 1
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if not depth:
                return i
        i += 1
    raise ShellError("a $( is not closed")


def _word(s: str, i: int) -> tuple[Word, int]:
    w, out = Word(""), []
    while i < len(s):
        c = s[i]
        if c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                raise ShellError("a quote is not closed")
            out.append(s[i + 1 : j].replace("$", "\0"))
            i = j + 1
        elif c == '"':
            i += 1
            while i < len(s) and s[i] != '"':
                if s[i] == "\\" and i + 1 < len(s) and s[i + 1] in '"\\$`\n':
                    out.append({"$": "\0", "\n": ""}.get(s[i + 1], s[i + 1]))
                    i += 2
                elif s.startswith("$(", i) and not s.startswith("$((", i):
                    j = _closing(s, i + 2)
                    w.subs.append(s[i + 2 : j])
                    out.append("$()")
                    i = j + 1
                else:
                    w.literal = w.literal and s[i] != "$"
                    out.append(s[i])
                    i += 1
            if i >= len(s):
                raise ShellError("a quote is not closed")
            i += 1
        elif s.startswith("$(", i):
            j = _closing(s, i + 2)
            w.subs.append(s[i + 2 : j])
            out.append("$()")
            w.literal = False
            i = j + 1
        elif c == "\\":
            out.append(s[i + 1 : i + 2].replace("\n", "").replace("$", "\0"))
            i += 2
        elif c in " \t\n;|&()<>":
            break
        else:
            w.literal = w.literal and c not in "$*?["
            out.append(c)
            i += 1
    w.text = "".join(out)
    return w, i


def parse(s: str) -> list[Command]:
    s = s.replace("\r\n", "\n")
    out, cur, i = [], Command(), 0
    groups: tuple[int, ...] = ()
    opened = 0
    pending: list[tuple[Command, str, bool, bool]] = []

    def close(op: str) -> None:
        nonlocal cur, groups, opened
        if cur.words or cur.redirects:
            cur.after, cur.groups = op, groups
            out.append(cur)
        if op == "(":
            opened += 1
            groups += (opened,)
        elif op == ")":
            groups = groups[:-1]
        cur = Command()

    while i < len(s):
        c = s[i]
        if c in " \t":
            i += 1
        elif s.startswith("\\\n", i):
            i += 2
        elif c == "#":
            j = s.find("\n", i)
            i = len(s) if j < 0 else j
        elif c == "\n":
            close("\n")
            i += 1
            for cmd, end, dash, quoted in pending:
                body = []
                while i < len(s):
                    j = s.find("\n", i)
                    j = len(s) if j < 0 else j
                    line, i = s[i:j], j + 1
                    line = line.lstrip("\t") if dash else line
                    if line == end:
                        break
                    body.append(line)
                cmd.stdin = "".join(x + "\n" for x in body)
                cmd.expands = not quoted and any(c in cmd.stdin for c in "$`\\")
            pending = []
        elif m := REDIRECT.match(s, i):
            fd, op = m[1], m[2]
            i = m.end()
            while i < len(s) and s[i] in " \t":
                i += 1
            start = i
            w, i = _word(s, i)
            if op in ("<<", "<<-"):
                pending.append((cur, w.text.replace("\0", "$"), op == "<<-", any(q in s[start:i] for q in "'\"\\")))
            elif op == "<<<":
                cur.stdin = w.text.replace("\0", "$") + "\n"
            else:
                cur.redirects.append((fd, op, w))
        elif op := next((o for o in OPS if s.startswith(o, i)), None):
            close(op)
            i += len(op)
        else:
            w, j = _word(s, i)
            if j == i:
                raise ShellError(f"cannot read the command at {s[i : i + 20]!r}")
            i = j
            if not cur.words and w.text in KEYWORDS and w.literal:
                continue
            cur.words.append(w)
    close("")
    return out
