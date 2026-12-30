"""Run the steps of this folder again, in order. Made by jaehyeon. Needs Python 3.11 or later and nothing else, apart from what the steps import.

    python run_all.py                 work in ./work, which must not exist yet
    python run_all.py --work DIR      work somewhere else
    python run_all.py --data DIR      where to find input files that were left out of this folder
    python run_all.py --allow-outside also run steps that act outside this folder, such as git push or an upload
    python run_all.py --python FILE   run the steps with another Python, such as the one of the original project
"""

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import site
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOKEN = "{{PROJECT}}"


def stop(message):
    print(message, file=sys.stderr)
    raise SystemExit(3)


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def place_inputs(record, project, data):
    for x in record["inputs"]:
        target = project / x["path"]
        source = HERE / "inputs" / x["path"]
        if not source.is_file() and data:
            source = next((c for c in (Path(data) / x["path"], Path(data) / Path(x["path"]).name) if c.is_file()), source)
        if not source.is_file():
            stop(f"input {x['path']} is not in this folder. Give the folder that holds it with --data")
        if x["sha256"] and sha256(source) != x["sha256"]:
            print(f"warning: {x['path']} is not the same file as when this folder was made", file=sys.stderr)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def python_commands(folder, python):
    """Make "python" and "python3" in shell steps mean the Python that runs the steps."""
    folder.mkdir(parents=True)
    if os.name != "nt":
        for name in ("python", "python3"):
            f = folder / name
            f.write_text(f'#!/bin/sh\nexec {shlex.quote(python)} "$@"\n', encoding="utf-8")
            f.chmod(0o755)
    return str(folder)


def run(command, code, cwd, env, limit):
    """Run one step. When it takes too long or is interrupted, the programs it started are stopped with it."""
    p = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env, start_new_session=os.name != "nt")
    try:
        out, err = p.communicate(code, timeout=limit)
    except BaseException:
        if os.name == "nt":
            p.kill()
        else:
            try:
                os.killpg(p.pid, signal.SIGKILL)  # the group holds this step only
            except ProcessLookupError:
                pass
        p.wait()
        raise
    return subprocess.CompletedProcess(command, p.returncode, out, err)


def main():
    ap = argparse.ArgumentParser(description="Run the steps of this folder again.")
    ap.add_argument("--work", default=str(HERE / "work"))
    ap.add_argument("--data")
    ap.add_argument("--python", default=sys.executable, help="the Python that runs the steps")
    ap.add_argument("--timeout", type=float, default=600, help="seconds for each step")
    ap.add_argument("--allow-outside", action="store_true", help="also run steps that act outside this folder, such as git push or an upload")
    a = ap.parse_args()
    work = Path(a.work).resolve()
    if work.exists() and any(work.iterdir()):
        stop(f"{work} already has files in it. Remove it or choose another folder with --work")
    record = json.loads((HERE / "jaehyeon.json").read_text(encoding="utf-8"))
    outside = [f"step {s['number']} {x}" for s in record["steps"] for x in s["outside"]]
    if outside and not a.allow_outside:
        stop("nothing was run, because " + "; ".join(outside) + ". Read those steps. To run them all the same, add --allow-outside")
    project, logs, home = work / "project", work / "logs", work / "home"
    if re.search(r"['\"\\$`\n]", project.as_posix()):
        stop(f"{work} has a quote or another special character in it. Choose another folder with --work")
    if re.search(r"[\s&;|<>()*?\[\]]", project.as_posix()):
        for s in record["steps"]:
            if s["kind"] == "shell" and TOKEN in (HERE / s["code"]).read_text(encoding="utf-8"):
                stop(f"step {s['number']} is a shell command with full paths in it, which fails in a folder with spaces. Choose another folder with --work")
    for d in (project, logs, home):
        d.mkdir(parents=True)
    place_inputs(record, project, a.data)
    python = shutil.which(a.python)
    if not python:
        stop(f"{a.python} is not a Python that can be started")
    python = os.path.abspath(python)
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "MPLBACKEND": "Agg", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    env.setdefault("PYTHONUSERBASE", site.getuserbase())
    env["PATH"] = python_commands(work / "bin", python) + os.pathsep + env.get("PATH", "")
    for s in record["steps"]:
        cwd = project / s["cwd"]
        for d in [s["cwd"], *s["folders"]]:
            (project / d).mkdir(parents=True, exist_ok=True)

        def ready(file):
            return (HERE / file).read_text(encoding="utf-8").replace(TOKEN, project.as_posix())

        for path, file in s["place"].items():
            (project / path).parent.mkdir(parents=True, exist_ok=True)
            (project / path).write_text(ready(file), encoding="utf-8", newline="")
        args = [x.replace(TOKEN, project.as_posix()) for x in s["args"]]
        code = ready(s["code"]) if s["code"] else ""
        if s["kind"] == "shell":
            shell = shutil.which("bash")
            if not shell:
                stop(f"step {s['number']} needs bash, which was not found")
            command, code = [shell, "-c", code], ""
        else:
            command = [python, *args]
        print(f"step {s['number']}: {s['title'].replace(TOKEN, 'PROJECT')}", flush=True)
        try:
            done = run(command, code.encode("utf-8"), cwd, env, a.timeout)
        except subprocess.TimeoutExpired:
            stop(f"step {s['number']} was stopped after {a.timeout:g} seconds")
        (logs / f"{s['number']:02d}.out.txt").write_bytes(done.stdout)
        (logs / f"{s['number']:02d}.err.txt").write_bytes(done.stderr)
        sys.stdout.write(done.stdout.decode("utf-8", "replace"))
        sys.stdout.flush()
        if done.returncode and not s["may_fail"]:
            sys.stderr.write(done.stderr.decode("utf-8", "replace")[-3000:])
            stop(f"step {s['number']} ended with code {done.returncode}. Files are in {project}")
    print(f"done. Files are in {project}")


if __name__ == "__main__":
    main()
