"""What one step reads and writes, worked out from its text without running it."""

from __future__ import annotations

import itertools
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import shell
from .paths import absolute

READERS = set("cat head tail wc grep egrep rg sort uniq cut awk gawk sed less more diff cmp md5 md5sum shasum sha256sum jq column file nl paste join tr comm xxd stat csvlook csvstat tac".split())
QUIET = set(
    "echo printf cd ls pwd export set true false test [ sleep which type date find du df tree mkdir "
    "chmod source . read exit wait kill ps unset : seq basename dirname for case esac in uname whoami env hash".split()
)
# Programs that act on other computers, other programs or the system. Their steps are not run without being asked for.
OUTSIDE = set(
    "ssh scp sftp rsync gh glab aws gcloud gsutil az kubectl terraform vercel heroku fly firebase twine hf huggingface-cli mail mailx sendmail mutt msmtp osascript "
    "psql mysql mongosh redis-cli kill pkill killall crontab launchctl systemctl defaults diskutil dd mkfs shutdown reboot".split()
)
SENDS = re.compile(r"-[A-Za-z]*[dFTX].*|--(data|form|upload-file|json|request|post-|method|body-).*")
RUNNERS = {"Rscript", "R", "julia", "node", "ruby", "make", "pytest", "python -m pytest"}
FORMATTERS = {"black", "ruff", "isort", "autopep8", "yapf", "prettier", "patch", "pre-commit", "python -m black", "python -m ruff", "python -m isort"}
NETWORK = {"curl", "wget", "ssh", "scp", "rsync", "gh", "aws", "gcloud"}
INSTALL = {"pip", "pip3", "conda", "mamba", "brew", "apt", "apt-get", "npm"}
PYTHON = re.compile(r"(^|/)(python|pypy)[\d.]*(\.exe)?$")


@dataclass
class World:
    """The files as they were just before the step."""

    text: Callable[[str], str | None]
    exists: Callable[[str], bool]
    match: Callable[[str], list[str]]


@dataclass
class Trace:
    world: World
    cwd: str
    ops: list[tuple[str, str]] = field(default_factory=list)  # ("read" | "write" | "delete", path) in order
    issues: list[str] = field(default_factory=list)
    outside: list[str] = field(default_factory=list)  # what it does that a rerun must not repeat without being asked
    imports: set[str] = field(default_factory=set)
    unclear_reads: bool = False
    unclear_writes: bool = False
    not_analysed: list[str] = field(default_factory=list)
    typed: dict[str, str] = field(default_factory=dict)  # files whose whole text is in the command
    folders: set[str] = field(default_factory=set)  # folders the step makes
    fresh: set[str] = field(default_factory=set)  # those of them that must not exist before, as with a plain mkdir
    entered: set[str] = field(default_factory=set)  # folders it goes into without making them
    depth: int = 0

    def path(self, p: str) -> str:
        return absolute(p, self.cwd)

    def add(self, kind: str, p: str) -> None:
        if not p or p == "-" or p.startswith("/dev/"):
            return
        if re.match(r"\w{2,}://", p):
            self.issue("uses the network")
            return
        op = (kind, self.path(p))
        if op not in self.ops[-1:]:
            self.ops.append(op)

    def text(self, p: str) -> str | None:
        return self.typed[p] if p in self.typed else self.world.text(p)

    def exists(self, p: str) -> bool:
        return ("write", p) in self.ops or self.world.exists(p)

    def issue(self, text: str) -> None:
        if text not in self.issues:
            self.issues.append(text)

    def act(self, text: str) -> None:
        if text not in self.outside:
            self.outside.append(text)

    def makes(self, p: str, fresh: bool) -> None:
        self.folders.add(self.path(p))
        if fresh:
            self.fresh.add(self.path(p))

    def enter(self, p: str) -> None:
        self.cwd = self.path(p)
        if self.cwd not in self.folders:
            self.entered.add(self.cwd)

    def into(self, source: str, target: str) -> str:
        """Where a copy ends up: inside the target when that is a folder."""
        p = self.path(target)
        folder = target.endswith("/") or target in (".", "..") or p in self.folders or Path(p).is_dir()
        return f"{target.rstrip('/')}/{source.rstrip('/').rsplit('/', 1)[-1]}" if folder else target

    @property
    def reads(self) -> list[str]:
        """Files taken from outside the step, not those it made itself first."""
        out, made = [], set()
        for kind, p in self.ops:
            if kind == "write":
                made.add(p)
            elif kind == "read" and p not in made and p not in out:
                out.append(p)
        return out

    @property
    def writes(self) -> list[str]:
        last = {p: kind for kind, p in self.ops if kind != "read"}
        return [p for p, kind in last.items() if kind == "write"]

    @property
    def deletes(self) -> list[str]:
        last = {p: kind for kind, p in self.ops if kind != "read"}
        return [p for p, kind in last.items() if kind == "delete"]

    # shell

    def run_shell(self, command: str) -> None:
        if self.depth > 6:
            return
        try:
            commands = shell.parse(command)
        except shell.ShellError as e:
            self.issue(f"its shell line could not be read ({e}), so its files are not known")
            self.act("has a shell line that could not be read")
            self.unclear_reads = self.unclear_writes = True
            return
        self.depth += 1
        outer: list[tuple[int, str]] = []  # a cd inside ( ) or $( ) ends there
        variables: dict[str, list[str]] = {}
        for c in commands:
            while outer and outer[-1][0] not in c.groups:
                self.cwd = outer.pop()[1]
            outer += [(g, self.cwd) for g in c.groups[len(outer) :]]
            for w in c.words:
                for sub in w.subs:
                    here = self.cwd
                    self.run_shell(sub)
                    self.cwd = here
            self._command(c, variables)
        self.depth -= 1

    def _expand(self, w: shell.Word, variables: dict[str, list[str]], glob: bool = True) -> list[str]:
        """The texts a word can stand for. A piece that is not known stays as $NAME."""
        found = [""]
        for part in re.split(r"(\$\{?\w+\}?)", w.text):
            name = part.strip("${}") if part.startswith("$") else None
            choices = variables.get(name, [part]) if name else [part]
            found = [a + b for a, b in itertools.product(found, choices)][:50]
        out = []
        for t in found:
            hits = self.world.match(self.path(t)) if glob and not w.literal and re.search(r"[*?\[]", t) else []
            out += hits or [t.replace("\0", "$")]
        return out

    def _command(self, c: shell.Command, variables: dict[str, list[str]]) -> None:
        words = list(c.words)
        while words and (m := re.match(r"([A-Za-z_]\w*)=", words[0].text)):
            w = words.pop(0)
            variables[m[1]] = [t[len(m[0]) :] for t in self._expand(w, variables, glob=False)]
        if words and words[0].text == "for" and len(words) > 2 and words[2].text == "in":
            variables[words[1].text] = [t for w in words[3:] for t in self._expand(w, variables)]
            return
        args = [t for w in words for t in self._expand(w, variables)]
        if "sudo" in args[:1]:
            self.act("uses sudo")
        while args and args[0] in ("sudo", "nohup", "command", "exec", "time", "env") or args[:2] == ["uv", "run"] or args[:2] == ["poetry", "run"]:
            args = args[2:] if args[0] in ("uv", "poetry") else args[1:]
            while args and re.match(r"\w+=", args[0]):
                args = args[1:]
        if args and args[0] == "timeout":
            args = args[2:]
        for _, op, w in c.redirects:
            if op == "<":
                for t in self._expand(w, variables):
                    self.add("read", t)
        if args:
            self._program(args, c.stdin)
        for _, op, w in c.redirects:
            if op in (">", ">>", ">|") or op == ">&" and not re.fullmatch(r"\d|-", w.text):
                for t in self._expand(w, variables):
                    if "$" in t:
                        self.unclear_writes = True
                        continue
                    if op == ">>" and self.exists(self.path(t)):
                        self.add("read", t)
                    self.add("write", t)
                    if op != ">>" and [w.text for w in words] == ["cat"] and c.stdin is not None and not c.expands:
                        self.typed[self.path(t)] = c.stdin

    def _program(self, args: list[str], stdin: str | None) -> None:
        name, rest = args[0].rsplit("/", 1)[-1], args[1:]
        plain = [a for a in rest if not a.startswith("-")]
        if PYTHON.search(args[0]):
            self._python(rest, stdin)
        elif name == "cd":
            if plain and "$" not in plain[0]:
                self.enter(plain[0])
        elif name in ("bash", "sh", "zsh") and "-c" in rest and rest.index("-c") + 1 < len(rest):
            here = self.cwd
            self.run_shell(rest[rest.index("-c") + 1])
            self.cwd = here
        elif name in ("bash", "sh", "zsh", "source", ".") or args[0].endswith(".sh"):
            script = args[0] if args[0].endswith(".sh") else plain[0] if plain else ""
            if script.endswith("activate"):
                return
            if script:
                self.add("read", script)
            text = self.text(self.path(script)) if script else stdin
            if text is not None:
                here = self.cwd
                self.run_shell(text)
                if name not in ("source", "."):
                    self.cwd = here
            else:
                self.issue(f"the text of {script or 'a shell script'} is not known")
                self.act("runs a shell script whose text is not known")
                self.unclear_reads = self.unclear_writes = True
        elif name in ("cp", "mv") and len(plain) >= 2:
            *sources, target = plain
            for s in sources:
                to = self.into(s, target + "/" if len(sources) > 1 else target)
                self.add("read", s)
                self.add("write", to)
                if name == "mv":
                    self.add("delete", s)
        elif name == "mkdir":
            for p in plain:
                self.makes(p, not any(re.fullmatch(r"-[a-z]*p[a-z]*|--parents", a) for a in rest))
        elif name == "rm":
            for p in plain:
                if "$" in p:
                    self.act("deletes files whose names could not be worked out")
                else:
                    self.add("delete", p)
        elif name in ("find", "xargs") and {"-delete", "-exec", "-execdir", "rm"} & set(rest):
            self.act("deletes or changes files that find or xargs picks")
            self.unclear_writes = True
        elif name == "touch":
            for p in plain:
                if not self.exists(self.path(p)):
                    self.add("write", p)
        elif name == "tee":
            for p in plain:
                if any(a in ("-a", "--append") for a in rest) and self.exists(self.path(p)):
                    self.add("read", p)
                self.add("write", p)
        elif name in INSTALL:
            self._install(plain)
        elif name in OUTSIDE and name not in NETWORK:
            self.act(f"runs {name}")
            self._unknown(name, plain, stdin)
        elif name in NETWORK:
            self.issue("uses the network")
            if name in OUTSIDE:
                self.act(f"runs {name}")
            elif any(SENDS.fullmatch(a) for a in rest):
                self.act(f"may send data with {name}")
            for flag in ("-o", "-O", "--output"):
                if flag in rest and rest.index(flag) + 1 < len(rest) and not rest[rest.index(flag) + 1].startswith("-"):
                    self.add("write", rest[rest.index(flag) + 1])
        elif name == "git":
            if "push" in plain:
                self.act("runs git push")
            if plain[:1] and plain[0] in ("checkout", "restore", "reset", "stash", "pull", "apply", "merge", "switch", "clone"):
                self.issue(f"runs git {plain[0]}, which can change files in ways this tool does not follow")
        elif name in READERS:
            in_place = name == "sed" and any(re.match(r"-i|-[nErs]+i", a) for a in rest)
            for p in plain:
                if self.exists(self.path(p)):
                    self.add("read", p)
                    if in_place:
                        self.add("write", p)
        elif name not in QUIET:
            self._unknown(name, plain, stdin)

    def _unknown(self, name: str, plain: list[str], stdin: str | None) -> None:
        """A program this tool cannot read: names of files in its text are a guess."""
        if name not in self.not_analysed:
            self.not_analysed.append(name)
        texts = [stdin or ""]
        for p in plain:
            if self.exists(self.path(p)):
                self.add("read", p)
                if re.search(r"\.(r|R|jl|js|mjs|ts|pl|rb|do|m|sql|awk)$", p):
                    texts.append(self.text(self.path(p)) or "")
        for a, b in re.findall(r"\"([^\"\n]+\.\w{1,8})\"|'([^'\n]+\.\w{1,8})'", "\n".join(texts)):
            p = a or b
            self.add("read" if self.exists(self.path(p)) else "write", p)
        self.unclear_writes = True

    def _install(self, args: list[str]) -> None:
        if {"install", "uninstall", "add", "remove", "update", "upgrade", "create", "i", "ci", "publish"} & set(args):
            self.act("installs or removes software")

    def _python(self, args: list[str], stdin: str | None) -> None:
        from .pycode import run_python  # the two modules call each other

        i = 0
        while i < len(args) and args[i].startswith("-") and args[i] not in ("-", "-c", "-m"):
            i += 2 if args[i] in ("-W", "-X") else 1
        rest = args[i:]
        if not rest or rest[0] == "-":
            if stdin is not None:
                run_python(self, stdin, "", ["-", *rest[1:]])
            elif "-V" not in args and "--version" not in args:
                self.issue("runs Python on input that this tool cannot see")
                self.unclear_reads = self.unclear_writes = True
        elif rest[0] == "-c":
            run_python(self, rest[1] if len(rest) > 1 else "", "", ["-c", *rest[2:]])
        elif rest[0] == "-m":
            module = rest[1] if len(rest) > 1 else ""
            if module == "pip":
                self._install(rest[2:])
            elif module in ("ensurepip", "venv"):
                self.issue("installs software")
            else:
                self._unknown(f"python -m {module}", [a for a in rest[2:] if not a.startswith("-")], stdin)
        else:
            self.add("read", rest[0])
            text = self.text(self.path(rest[0]))
            if text is None:
                self.issue(f"the text of {rest[0].rsplit('/', 1)[-1]} is not known")
                self.unclear_reads = self.unclear_writes = True
            else:
                run_python(self, text, self.path(rest[0]), rest)


def quote(args: list[str]) -> str:
    return shlex.join(args)
