from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from . import __version__
from .build import BuildError, build, clean
from .chain import ChainError, Replay, choose
from .paths import relative
from .transcript import SessionError, load
from .verify import DIFFERENT, MISSING, NEAR, SAME, UNKNOWN, VerifyError, verify
from .verify import load as load_folder


def _steps(a: argparse.Namespace) -> int:
    r = Replay(load(a.session))
    for n, s in r.steps.items():
        if s.event.tool != "Bash":
            continue
        first = " ".join(str(s.event.input.get("command", "")).split())
        print(f"{n}. {'(failed) ' if s.event.failed else ''}{first[:90]}")
        for word, paths in (("reads", s.used), ("writes", s.trace.writes)):
            if paths:
                print(f"   {word}: " + ", ".join(relative(p, r.root) for p in paths))
        for x in s.trace.issues:
            print(f"   note: {x}")
    return 0


def _build(a: argparse.Namespace) -> int:
    r = Replay(load(a.session))
    c = choose(r, a.output, a.number)
    record = build(r, c, a.out, include_data=not a.no_data)
    ran = sum(s.event.tool == "Bash" for s in r.steps.values())
    print(f"{len(record['steps'])} of {ran} commands lead to the result. Written to {a.out}")
    for s in record["steps"]:
        print(f"  {s['number']}. {clean(s['title'])}" + (f"  makes {', '.join(s['writes'])}" if s["writes"] else "") + (f"  deletes {', '.join(s['deletes'])}" if s["deletes"] else ""))
    asked = [o["path"] for o in record["outputs"] if o["asked_for"]]
    if asked:
        print("Files traced: " + ", ".join(asked))
    if record["numbers"]:
        print("Numbers traced: " + ", ".join(n["text"] for n in record["numbers"]))
    if record["issues"]:
        print("May not reproduce:")
        for x in record["issues"]:
            print(f"  - {x}")
    print(f"Nothing was run. Read the steps, then: jaehyeon verify {a.out} --run")
    return 0


def _verify(a: argparse.Namespace) -> int:
    record = load_folder(a.folder)
    if not a.run:
        print(f"This would run {len(record['steps'])} steps on this computer, in a new temporary folder:")
        for s in record["steps"]:
            print(f"  {s['number']}. {clean(s['title'])}  ({s['code'] or ', '.join(s['place'].values()) or 'file from inputs'})")
            for x in s["outside"]:
                print(f"     {x}: not run without --allow-outside")
        print("The code can do anything your account can do. Read it, then add --run.")
        return 2
    outside = [f"step {s['number']} {x}" for s in record["steps"] for x in s["outside"]]
    if outside and not a.allow_outside:
        raise VerifyError("nothing was run, because " + "; ".join(outside) + ". Read those steps. To run them all the same, add --allow-outside")
    if not a.tolerance >= 0:
        raise VerifyError("--tolerance must be 0 or more")
    if a.work:
        got = verify(a.folder.resolve(), a.work.resolve(), a.python, a.data, a.tolerance, a.timeout, a.allow_outside)
    else:
        with tempfile.TemporaryDirectory(prefix="jaehyeon-", ignore_cleanup_errors=True) as d:
            got = verify(a.folder.resolve(), Path(d).resolve() / "work", a.python, a.data, a.tolerance, a.timeout, a.allow_outside)
    if a.json:
        print(json.dumps(got, ensure_ascii=False, indent=1))
    else:
        for x in got["results"]:
            print(f"{x['result']}: {x['what']}" + (f" ({x['note']})" if x["note"] else ""))
        if not got["finished"]:
            print("The rerun stopped early:\n" + got["error"])
        if got["issues"]:
            print("Known before the run:")
            for x in got["issues"]:
                print(f"  - {x}")
    bad = sum(x["result"] in (DIFFERENT, MISSING) for x in got["results"])
    if not a.json:
        counts = {k: sum(x["result"] == k for x in got["results"]) for k in (SAME, NEAR, DIFFERENT, MISSING, UNKNOWN)}
        print("Total: " + ", ".join(f"{v} {k}" for k, v in counts.items() if v))
    return 1 if bad or not got["finished"] else 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="jaehyeon", description="Turn the analysis in a Claude Code session into a folder that can be run again and checked.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("steps", help="list the commands of a session with the files they read and wrote")
    p.add_argument("session", type=Path, help="a session file, ~/.claude/projects/PROJECT/SESSION.jsonl")
    p.set_defaults(do=_steps)
    p = sub.add_parser("build", help="write a new folder with the steps that lead to a result. Runs nothing")
    p.add_argument("session", type=Path)
    p.add_argument("-o", "--out", type=Path, required=True, help="a new folder outside the project")
    p.add_argument("--output", action="append", default=[], metavar="FILE", help="a file of the session to trace. Can be repeated. Default: what the final answer names")
    p.add_argument("--number", action="append", default=[], help="a number to trace, as it is written in the answer. Can be repeated")
    p.add_argument("--no-data", action="store_true", help="do not copy input files, only their checksums")
    p.set_defaults(do=_build)
    p = sub.add_parser("verify", help="run a built folder in a fresh copy and compare with the session")
    p.add_argument("folder", type=Path)
    p.add_argument("--run", action="store_true", help="really run the code")
    p.add_argument("--allow-outside", action="store_true", help="also run steps that act outside the folder, such as git push, an upload or an installation")
    p.add_argument("--tolerance", type=float, default=1e-6, help="relative difference between numbers that is accepted (default 1e-6)")
    p.add_argument("--python", help="the Python to run the steps with, such as the one of the original project")
    p.add_argument("--data", help="folder with inputs that were not copied")
    p.add_argument("--work", type=Path, help="run here and keep the files")
    p.add_argument("--timeout", type=float, default=600, help="seconds for each step (default 600)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(do=_verify)
    a = ap.parse_args(argv)
    try:
        return a.do(a)
    except (SessionError, ChainError, BuildError, VerifyError, OSError) as e:
        print(f"jaehyeon: {e}", file=sys.stderr)
        return 3
