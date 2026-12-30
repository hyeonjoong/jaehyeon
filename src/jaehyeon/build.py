"""Write the folder: numbered steps, inputs with checksums, what the session showed, and a README."""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import shutil
from pathlib import Path

from . import __version__, shell
from .chain import SLACK, Chain, Replay
from .paths import absolute, climbs, inside, relative
from .trace import PYTHON

TOKEN = "{{PROJECT}}"
COPY_LIMIT = 20_000_000
PLACES = r"(?:/private)?/(?:Users|home|tmp|var/folders|mnt|media|Volumes|root|workspace|data|srv|content)"
FULL_PATH = re.compile(rf"(?<![\w.:/}}~$]){PLACES}(?:/[\w.@%+=,~-]+)+")
KEYS = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|AKIA[A-Z0-9]{16}|AIza[\w-]{30,}|hf_[A-Za-z0-9]{20,}|xox[abprs]-[A-Za-z0-9-]{10,})"
    r"|-----BEGIN [A-Z ]{0,20}PRIVATE KEY|(?i:bearer) [\w.~+/-]{16,}|://[^/\s:@]{1,64}:[^/\s@]{3,64}@"
    r"|(?i:password|passwd|pwd|secret|token|api_?key|access_?key)(?:[\"']?\s{0,3}[=:]\s{0,3}[\"'][^\s\"']{6,}[\"']|=(?=\S{0,60}[A-Za-z])[^\s\"'$();,]{6,})"
)
KEY_FILES = re.compile(r"^(\.env(\..+)?|\.netrc|\.pgpass|id_(rsa|ed25519|ecdsa)|.*\.(pem|key|p12)|credentials(\.json)?)$", re.I)
VERSION = re.compile(r"\bPython (\d+\.\d+\.\d+)|\bSuccessfully installed ([^\n]+)|^([A-Za-z][\w.-]*)==([\w.]+)\s*$|^(?:Name: ([\w.-]+)\nVersion: ([\w.]+))", re.M)


class BuildError(Exception):
    pass


class Places:
    """Move every full path of the session under one project folder, so that a rerun cannot reach the originals."""

    def __init__(self, r: Replay, paths: list[str], texts: list[str]):
        self.base = r.root
        for p in paths:
            # A neighbour such as ../data keeps its position, unless only the home folder is shared.
            shared = posixpath.commonpath([self.base, p]) if p.startswith("/") == self.base.startswith("/") and p[:2] == self.base[:2] else ""
            if not inside(p, self.base) and shared.count("/") >= 3 and not shared.startswith("/var/folders"):
                self.base = shared
        outside = {posixpath.dirname(p) for p in paths if not inside(p, self.base)}
        for t in texts:
            for m in FULL_PATH.finditer(t):
                p = absolute(m[0], "/")
                if not inside(p, self.base):
                    outside.add(posixpath.dirname(p) if posixpath.splitext(p)[1] else p)
        if any(d in ("/", "") or re.fullmatch(r"[A-Za-z]:/?", d) for d in outside):
            raise BuildError("a step uses a file directly in the top folder of the disk, which cannot be moved into a new folder")
        self.outside = {d: f"_outside/{i}" for i, d in enumerate(sorted(outside), 1)}
        swaps: dict[str, str] = {}
        for d, to in [(self.base, ""), *self.outside.items()]:
            new = TOKEN + ("/" + to if to else "")
            home = re.match(r"(/Users/[^/]+|/home/[^/]+|[A-Za-z]:/Users/[^/]+)/", d + "/")
            forms = [d, "/private" + d, d.replace("/", "\\"), d.replace("/", "\\\\")]
            if home and len(d) > len(home[1]):
                forms += [h + d[len(home[1]) :] for h in ("~", "$HOME", "${HOME}")]
            for f in forms:
                swaps[f] = new
        found = "|".join(re.escape(f) for f in sorted(swaps, key=len, reverse=True))
        self.pattern, self.swaps = re.compile(rf"(?<![\w.])(?:{found})(?![\w-]|\.\w)"), swaps

    def text(self, s: str) -> str:
        return self.pattern.sub(lambda m: self.swaps[m[0]], s)

    def path(self, p: str) -> str:
        if inside(p, self.base):
            return relative(p, self.base)
        best = max((d for d in self.outside if inside(p, d)), key=len, default=None)
        if best is None:
            raise BuildError(f"{p} is outside the project and could not be moved into the new folder")
        return posixpath.normpath(posixpath.join(self.outside[best], relative(p, best)))


def simple_python(command: str, cwd: str) -> tuple[list[str], str | None, str] | None:
    """(arguments, code on standard input, folder) when the command is one plain Python call, perhaps after a cd."""
    try:
        cs = shell.parse(command)
    except shell.ShellError:
        return None
    while cs and cs[0].words and cs[0].words[0].text == "cd" and len(cs[0].words) == 2 and cs[0].words[1].literal and cs[0].after in ("&&", ";", "\n") and not cs[0].words[1].text.startswith("~"):
        cwd = absolute(cs[0].words[1].text, cwd)
        cs = cs[1:]
    if len(cs) != 1 or not cs[0].words or cs[0].after not in ("", "\n", ";") or cs[0].expands:
        return None
    c = cs[0]
    if not PYTHON.search(c.words[0].text) or any(not w.literal or w.subs for w in c.words) or any((fd, op, w.text) != ("2", ">&", "1") for fd, op, w in c.redirects):
        return None
    args = [w.text.replace("\0", "$") for w in c.words[1:]]
    return (args, c.stdin, cwd) if args or c.stdin is not None else None


def _portable(command: str) -> str:
    """Virtual environments of the original project are not copied; use the Python of the rerun."""
    command = re.sub(r"(?:source|\.)\s+[^\s;&|]*/bin/activate\b", "true", command)
    return re.sub(r"(?<![\w/.~{}-])[\w./~{}-]*/bin/(python[\d.]*)(?=\s)", "python3", command)


def _hash(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _slug(s: str) -> str:
    return re.sub(r"[^\w.-]+", "_", s)[:40] or "file"


def versions_seen(r: Replay) -> dict[str, str]:
    out: dict[str, str] = {}
    for e in r.session.events:
        if e.tool != "Bash":
            continue
        for m in VERSION.finditer(e.shown):
            if m[1]:
                out["python"] = m[1]
            elif m[2]:
                for x in m[2].split():
                    name, _, v = x.rpartition("-")
                    if name and v[:1].isdigit():
                        out[name.lower()] = v
            elif m[3] or m[5]:
                out[(m[3] or m[5]).lower()] = m[4] or m[6]
    return out


def build(r: Replay, c: Chain, out: Path, include_data: bool = True) -> dict:
    out = out.absolute()
    if out.exists():
        raise BuildError(f"{out} already exists. Choose a new folder")
    if inside(absolute(str(out.resolve()), "/"), r.root):
        raise BuildError("the new folder would be inside the original project. Choose a place outside it")
    chain = [r.steps[n] for n in c.steps]
    commands = {s.n: str(s.event.input.get("command", "")) for s in chain}
    placed = {s.n: {p: v.text or "" for p, v in s.used.items() if v and v.typed} for s in chain}
    paths = [s.event.cwd for s in chain] + [p for s in chain for p in [*s.used, *s.trace.writes, *s.trace.deletes]] + c.files + c.inputs + [t.file for t in c.numbers if t.file]
    paths = [absolute(p, r.root) for p in paths]
    places = Places(r, paths, [*commands.values(), *(t for x in placed.values() for t in x.values())])
    issues: list[str] = []
    last = {p: v.step for p, v in r.files.items() if v}
    expected: dict[str, tuple[str, str]] = {}  # path: (where its content is, why not)

    record = {"made_by": f"jaehyeon {__version__}", "steps": [], "inputs": [], "outputs": [], "numbers": [], "issues": issues}
    record |= {"versions_seen": versions_seen(r), "imports": sorted({i for s in chain for i in s.trace.imports})}
    out.mkdir(parents=True)
    for d in ("steps", "expected"):
        (out / d).mkdir()

    for i, s in enumerate(chain, 1):
        command = commands[s.n]
        plain = simple_python(command, s.event.cwd)
        scripts = {}
        for p, text in placed[s.n].items():
            name = f"steps/{i:02d}_{_slug(posixpath.basename(p))}"
            while name in scripts.values():
                name = name.replace("_", "_x", 1)
            _write(out / name, places.text(text))
            scripts[places.path(p)] = name
        code, args, cwd = "", [], absolute(s.event.cwd, "/")
        if plain:
            args, stdin, cwd = plain
            cwd = absolute(cwd, "/")
            args = [places.text(a) for a in args]
            if "-c" in args and stdin is None:
                k = args.index("-c")
                code, stdin = f"steps/{i:02d}_inline.py", args[k + 1] if k + 1 < len(args) else ""
                args[k : k + 2] = ["-"]
            elif stdin is not None:
                code, stdin = f"steps/{i:02d}_inline.py", places.text(stdin)
            if code:
                _write(out / code, stdin or "")
            title = " ".join(["python", *(["(inline code)"] if code else [x if len(x) < 60 else x[:57] + "..." for x in args])])
        else:
            code = f"steps/{i:02d}_command.sh"
            _write(out / code, _portable(places.text(command)) + "\n")
            first = places.text(command).strip().splitlines()[0] if command.strip() else ""
            title = "shell: " + (first if len(first) < 70 else first[:67] + "...")
        _write(out / f"expected/{i:02d}.out.txt", places.text(s.event.output))
        for p in s.trace.deletes:
            # Not places.base: that one grows to take in neighbours, and then a delete above the project looks harmless.
            if climbs(p, r.root, [command, *placed[s.n].values()]):
                s.trace.act("deletes files above the project folder through a relative path")
        title = KEYS.sub("(hidden)", title)
        # A folder that the step makes itself must not be there already, or a plain mkdir fails.
        needs = {posixpath.dirname(p) for p in s.trace.writes} | {p for p in s.trace.entered | {posixpath.dirname(d) for d in s.trace.fresh} if inside(p, places.base)}
        folders = sorted({places.path(p) for p in needs if not any(inside(p, d) for d in s.trace.fresh)})
        record["steps"].append(
            {
                "number": i,
                "session_step": s.n,
                "title": title,
                "kind": "python" if plain else "shell",
                "args": args,
                "code": code,
                "cwd": places.path(cwd),
                "place": scripts,
                "folders": folders,
                "reads": sorted(places.path(p) for p in s.used),
                "writes": sorted(places.path(p) for p in s.trace.writes),
                "deletes": sorted(places.path(p) for p in s.trace.deletes),
                "outside": s.trace.outside,
                "may_fail": s.event.failed,
                "output_cut": s.event.cut,
            }
        )
        at = f"step {i}"
        issues += [f"{at} {x}." for x in s.trace.issues]
        issues += [f"{at} {x}. It is not run unless you add --allow-outside." for x in s.trace.outside]
        issues += [places.text(x[0].upper() + x[1:] + ".") for x in dict.fromkeys(s.notes)]
        if s.trace.not_analysed:
            issues.append(f"{at} runs {', '.join(s.trace.not_analysed)}, which was copied but not analysed. Its inputs and outputs are guessed from file names in the text.")
        if s.trace.unclear_reads:
            issues.append(f"{at} reads files whose names could not be worked out. An input or an earlier step may be missing.")
        if s.trace.unclear_writes and not s.trace.not_analysed:
            issues.append(f"{at} writes files whose names could not be worked out.")
        if s.event.failed:
            issues.append(f"{at} ended in an error in the session, but a later step used what it left behind.")
        if s.event.cut:
            issues.append(f"The session holds only part of what {at} printed, or none of it.")
        for p in s.trace.writes:
            if any(k.n > s.n and inside(p, d) for k in chain for d in k.trace.deletes) and r.files.get(p) is None:
                continue  # moved or removed again by a later step, here and in the session
            if last.get(p) != s.n:
                expected[p] = ("", "a later step of the session replaced it")
            elif (stamp := r.stamp(p)) is None:
                expected[p] = ("", "the file is no longer there")
            elif stamp > s.event.ended + SLACK:
                expected[p] = ("", "the file was changed after the step that made it")
                if not s.event.input.get("run_in_background"):
                    issues.append(f"The file {places.path(p)} was changed after {at} made it, and no step was seen doing that. The rerun makes it again without that change.")
            else:
                expected[p] = (p, "")

    for p in dict.fromkeys(c.files):
        expected.setdefault(p, ("", "the step that wrote it is not certain") if r.stamp(p) is None else (p, ""))
    maker = {p: i for i, s in enumerate(chain, 1) for p in s.trace.writes}
    for p, (source, why) in expected.items():
        row = {"path": places.path(p), "asked_for": p in c.files, "step": maker.get(p, 0), "expected": "", "sha256": "", "note": why}
        if source:
            row["sha256"] = _hash(Path(source))
            if Path(source).stat().st_size <= COPY_LIMIT:
                row["expected"] = "expected/files/" + row["path"]
                _copy(Path(source), out / row["expected"])
        record["outputs"].append(row)

    for p in c.inputs:
        record["inputs"].append(_input(r, places, p, out, include_data, issues))
    for t in c.numbers:
        record["numbers"].append({"text": t.text, "step": c.steps.index(t.step) + 1 if t.step else 0, "file": places.path(t.file) if t.file else ""})
    issues += [f"{x} in the final answer was not printed by any step." for x in c.untraced]
    issues += [f"{x} in the final answer appears only in text the agent typed, not in a computed output." for x in c.typed]
    issues += [places.text(x) for x in [*c.notes, *r.notes]]
    for name, count in r.session.others.items():
        if name in ("Agent", "Task"):
            issues.append(f"{count} task(s) were given to other agents. Their work is in other files and was not read.")
        elif name == "NotebookEdit":
            issues.append(f"{count} notebook edit(s) were not followed.")
        elif name.startswith("mcp__"):
            issues.append(f"{count} call(s) to the outside tool {name} were not followed.")
    issues[:] = list(dict.fromkeys(issues))
    written = sorted(f for f in out.rglob("*") if f.is_file() and f.stat().st_size <= COPY_LIMIT)
    found = [f.relative_to(out).as_posix() for f in written if KEYS.search(f.read_text(encoding="utf-8", errors="ignore"))]
    if found:
        issues.insert(0, f"Something that looks like a password or an access key is in {', '.join(found)}. Remove it before you share this folder.")
    record["files"] = {f.relative_to(out).as_posix(): _hash(f) for d in ("steps", "expected") for f in sorted((out / d).rglob("*")) if f.is_file()}
    record["left_out"] = [{"session_step": n, "why": why} for n, why in c.dropped.items()]
    _write(out / "jaehyeon.json", json.dumps(record, ensure_ascii=False, indent=1) + "\n")
    shutil.copyfile(Path(__file__).with_name("run_all.py"), out / "run_all.py")
    _write(out / "README.md", readme(record))
    return record


def _write(p: Path, text: str) -> None:
    p.write_text(text, encoding="utf-8", newline="")


def _copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)


def _input(r: Replay, places: Places, p: str, out: Path, include: bool, issues: list[str]) -> dict:
    name = places.path(p)
    row = {"path": name, "sha256": "", "bytes": 0, "included": False, "note": ""}
    target, source, seen = out / "inputs" / name, Path(p), r.seen.get(p)
    now = r.disk_text(p) if seen is not None else None
    if seen is not None and (now is None or now.replace("\r\n", "\n").rstrip("\n") != seen.rstrip("\n")):
        # The session showed the whole file, so its content then is known.
        row["note"] = "taken from the session, because the file is gone or different now"
        issues.append(f"Input {name}: {row['note']}.")
        row["sha256"], row["bytes"] = hashlib.sha256(seen.encode()).hexdigest(), len(seen.encode())
        if include:
            target.parent.mkdir(parents=True, exist_ok=True)
            _write(target, seen)
            row["included"] = True
        return row
    stamp = r.stamp(p)
    if stamp is None:
        row["note"] = "no longer exists"
        issues.append(f"Input {name} no longer exists, so the steps that read it cannot run.")
        return row
    if p not in r.writers and r.start - SLACK < stamp <= r.end + SLACK:
        running = [n for n, s in r.steps.items() if s.event.tool == "Bash" and s.event.started - 0.5 <= stamp <= s.event.ended + 0.5]
        during = f" while step {running[-1]} ran" if running else ""
        issues.append(f"Input {name} was made or changed during the session{during}, but no step was seen writing it. A step that matters is probably missing here.")
    if p in r.writers and seen is None:
        row["note"] = "overwritten during the session"
        issues.append(f"Input {name} was overwritten by step {r.writers[p][0]} of the session. Only the later version is left, so results from the first version cannot be reproduced.")
    elif stamp > r.end + SLACK and seen is None:
        row["note"] = "changed after the session, or copied since"
        issues.append(f"Input {name} has a time stamp later than the session. It may have changed since.")
    row["sha256"], row["bytes"] = _hash(source), source.stat().st_size
    if KEY_FILES.match(posixpath.basename(p)):
        include = False
        issues.append(f"Input {name} looks like a file with keys or passwords.")
    if include and row["bytes"] <= COPY_LIMIT:
        _copy(source, target)
        row["included"] = True
    else:
        issues.append(f"Input {name} was not copied. Give its folder with --data when you run the steps.")
    return row


def readme(record: dict) -> str:
    def cell(s: object) -> str:
        return str(s).replace("|", "\\|").replace("\n", " ") or "-"

    lines = [
        "# Steps of an analysis, rebuilt from a Claude Code session",
        "",
        f"Made by {record['made_by']}. Everything here was copied or worked out from the session record. Nothing was run to make it.",
        "",
        "Run all steps in a fresh folder: `python run_all.py`. Run them and compare with the session: `jaehyeon verify THIS_FOLDER --run`. Read the steps first, because running them runs their code.",
        "",
        "This folder can hold data and text from the session. Look through it before you share it.",
        "",
        "## Steps",
        "",
        "| step | in session | what runs | reads | writes |",
        "|---|---|---|---|---|",
    ]
    for s in record["steps"]:
        lines.append(f"| {s['number']} | {s['session_step']} | {cell(s['title'])} | {cell(', '.join(s['reads']))} | {cell(', '.join(s['writes']))} |")
    if any(s["place"] for s in record["steps"]):
        lines += ["", "Scripts are the versions of that point of the session, as far as the session shows them (doubts are listed below):", ""]
        lines += [f"- step {s['number']}: {path} is {file}" for s in record["steps"] for path, file in s["place"].items()]
    lines += ["", "## Results", ""]
    lines += [f"- {o['path']} (step {o['step']})" for o in record["outputs"] if o["asked_for"]]
    lines += [f"- {n['text']}: " + (f"printed by step {n['step']}" if n["step"] else f"in {n['file']}") for n in record["numbers"]]
    lines += ["", "## Inputs", ""]
    lines += [f"- {x['path']}: {x['bytes']} bytes, sha256 {x['sha256'] or 'unknown'}" + (f" ({x['note']})" if x["note"] else "") for x in record["inputs"]] or ["None."]
    risky = [s for s in record["steps"] if s["outside"] or s["deletes"]]
    if risky:
        lines += ["", "## Steps that delete files or act outside the folder", ""]
        lines += [f"- step {s['number']}: " + "; ".join([*s["outside"], *([f"deletes {', '.join(s['deletes'])} in the copy"] if s["deletes"] else [])]) for s in risky]
    seen = record["versions_seen"]
    lines += ["", "## Versions", ""]
    lines.append("- python: " + (seen.get("python") or "not shown in the session"))
    lines += [f"- {i}: {seen.get(i.lower()) or 'imported, version not shown in the session'}" for i in record["imports"]]
    lines += ["", "## What may not reproduce", ""]
    lines += [f"- {x}" for x in record["issues"]] or ["Nothing was found. Only a rerun can show whether the results are the same."]
    if record["left_out"]:
        lines += ["", "## Steps of the session that were left out", ""]
        lines += [f"- {x['session_step']}: {x['why']}" for x in record["left_out"]]
    return clean("\n".join(lines) + "\n")


def clean(s: str) -> str:
    return s.replace(TOKEN, "PROJECT")
