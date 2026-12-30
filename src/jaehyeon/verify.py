"""Run a rebuilt folder in a fresh copy and compare it with what the session showed."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import zipfile
from decimal import Decimal
from pathlib import Path

from . import numbers
from .build import TOKEN, _hash

SAME, NEAR, DIFFERENT, MISSING, UNKNOWN = "same", "different within tolerance", "different", "missing", "cannot be compared"
ANY_NUMBER = re.compile(r"(?<![\w.])[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?")


class VerifyError(Exception):
    pass


def compare_text(old: str, new: str, tolerance: float) -> tuple[str, str]:
    old, new = (s.replace("\r\n", "\n").strip() for s in (old, new))
    if old == new:
        return SAME, ""
    if [" ".join(x.split()) for x in ANY_NUMBER.split(old)] == [" ".join(x.split()) for x in ANY_NUMBER.split(new)]:
        pairs = [(Decimal(a), Decimal(b)) for a, b in zip(ANY_NUMBER.findall(old), ANY_NUMBER.findall(new), strict=True)]
        try:
            off = [(a, b, abs(a - b) / max(abs(a), abs(b))) for a, b in pairs if a != b]
        except ArithmeticError:  # digits of a checksum, read as a number with a huge exponent
            return DIFFERENT, "a number differs"
        if not off:
            return SAME, "only the spacing or the form of numbers differs"
        a, b, worst = max(off, key=lambda x: x[2])
        note = f"{len(off)} of {len(pairs)} numbers differ, most: {a} was {b} in the rerun"
        return (NEAR if worst <= Decimal(str(tolerance)) else DIFFERENT), note
    a, b = old.splitlines(), new.splitlines()
    for i, (x, y) in enumerate(zip(a, b, strict=False), 1):
        if x != y:
            return DIFFERENT, f"first difference in line {i}"
    return DIFFERENT, f"{len(a)} lines in the session, {len(b)} in the rerun"


def compare_number(quoted: numbers.Number, old: str | None, new: str, cut: bool) -> tuple[str, str]:
    """The number must stand at the same place as in the session. Anywhere else it may be there by chance."""
    if not numbers.shown_in(quoted, new):
        return MISSING, "the rerun did not give this number"
    if old is None or cut:
        return UNKNOWN, "the rerun gives this number, but the session does not hold the full text to compare its place"
    if old.split() == new.split():
        return SAME, ""
    a, b = numbers.find(old, columns=True), numbers.find(new, columns=True)
    if len(a) != len(b):
        return UNKNOWN, "the number is in the rerun, but the output has another shape, so it may stand for something else"
    hits = [numbers.backs(y, quoted) for x, y in zip(a, b, strict=True) if numbers.backs(x, quoted)]
    if hits and all(hits):
        return SAME, ""
    return (UNKNOWN, "the rerun gives this number only at some of its places") if any(hits) else (DIFFERENT, "the rerun has this number only at another place")


def compare_file(old: Path, new: Path, tolerance: float) -> tuple[str, str]:
    a, b = old.read_bytes(), new.read_bytes()
    if a == b:
        return SAME, ""
    try:
        return compare_text(a.decode("utf-8"), b.decode("utf-8"), tolerance)
    except UnicodeDecodeError:
        pass
    if zipfile.is_zipfile(old) and zipfile.is_zipfile(new):  # xlsx, docx, npz
        with zipfile.ZipFile(old) as x, zipfile.ZipFile(new) as y:
            one, two = ({n: z.read(n) for n in z.namelist() if not n.startswith("docProps/")} for z in (x, y))
        if one == two:
            return SAME, "only the time stamps inside the file differ"
    return DIFFERENT, "a binary file, not compared further"


def verify(folder: Path, work: Path, python: str | None, data: str | None, tolerance: float, timeout: float, allow_outside: bool = False) -> dict:
    record = load(folder)
    edited = [f for f, sha in record.get("files", {}).items() if not (folder / f).is_file() or _hash(folder / f) != sha]
    command = [sys.executable, "-P", str(folder / "run_all.py"), "--work", str(work), "--timeout", str(timeout), "--python", python or sys.executable]
    command += (["--data", data] if data else []) + (["--allow-outside"] if allow_outside else [])
    try:
        done = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL)
    except OSError as e:
        raise VerifyError(f"cannot start {command[0]}: {e.strerror or e}") from e
    project, logs = work / "project", work / "logs"
    rows = []
    token = re.compile("|".join(re.escape(p) for p in sorted({project.as_posix(), str(project), project.as_posix().removeprefix("/private")}, key=len, reverse=True)))
    printed: dict[int, str] = {}

    def clean(log: Path) -> str:
        return token.sub(lambda m: TOKEN, log.read_bytes().decode("utf-8", "replace"))

    for s in record["steps"]:
        log = logs / f"{s['number']:02d}.out.txt"
        name = f"printed by step {s['number']}"
        if not log.is_file():
            rows.append((name, MISSING, "the step did not finish"))
            continue
        printed[s["number"]] = clean(log)
        if s["output_cut"]:
            rows.append((name, UNKNOWN, "the session does not hold the full output"))
            continue
        old = (folder / f"expected/{s['number']:02d}.out.txt").read_text(encoding="utf-8")
        if old.strip() or printed[s["number"]].strip():
            # Some versions of Claude Code keep warnings and output in one text.
            errors = clean(logs / f"{s['number']:02d}.err.txt")
            out = printed[s["number"]]
            tries = [compare_text(old, t, tolerance) for t in (out, out.rstrip() + "\n" + errors, errors.rstrip() + "\n" + out)]
            best = min(range(3), key=lambda i: (SAME, NEAR, DIFFERENT).index(tries[i][0]))
            rows.append((name, *tries[best]))
            if best:
                printed[s["number"]] = out + "\n" + errors if best == 1 else errors + "\n" + out
    for o in record["outputs"]:
        new = project / o["path"]
        if not new.is_file():
            rows.append((o["path"], MISSING, "the rerun did not make it"))
        elif o["expected"]:
            rows.append((o["path"], *compare_file(folder / o["expected"], new, tolerance)))
        elif o["sha256"]:
            same = _hash(new) == o["sha256"]
            rows.append((o["path"], SAME if same else DIFFERENT, "" if same else "too large to compare further"))
        else:
            rows.append((o["path"], UNKNOWN, o["note"]))
    for n in record["numbers"]:
        text, old, cut = printed.get(n["step"], ""), None, False
        if n["step"]:
            old, cut = (folder / f"expected/{n['step']:02d}.out.txt").read_text(encoding="utf-8"), record["steps"][n["step"] - 1]["output_cut"]
        if n["file"]:
            f = project / n["file"]
            text = f.read_text(encoding="utf-8", errors="replace") if f.is_file() else ""
            kept = folder / "expected/files" / n["file"]
            old = kept.read_text(encoding="utf-8", errors="replace") if kept.is_file() else None
        rows.append((f"{n['text']} (in the final answer)", *compare_number(numbers.find(n["text"])[0], old, text, cut)))
    changed = [f"{f} was {'changed' if (folder / f).is_file() else 'removed'} after this folder was made, so this is not a comparison with the session as it was." for f in edited]
    error = done.stderr.decode("utf-8", "replace").strip()
    return {"finished": done.returncode == 0, "error": error, "results": [{"what": a, "result": b, "note": c} for a, b, c in rows], "issues": changed + record["issues"]}


def load(folder: Path) -> dict:
    try:
        return json.loads((folder / "jaehyeon.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise VerifyError(f"{folder} was not made by jaehyeon: jaehyeon.json cannot be read") from e
