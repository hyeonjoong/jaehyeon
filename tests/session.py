"""Make an invented session: run small steps for real in a folder, and write the record Claude Code would have kept."""

import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

BASH = shutil.which("bash") if sys.platform != "win32" else None


class Session:
    def __init__(self, folder: Path, files: dict[str, str]):
        self.root = folder / "study"
        self.root.mkdir()
        self.clock = time.time() - 86400
        self.lines: list[dict] = []
        for name, text in files.items():
            p = self.root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8", newline="")
            os.utime(p, (self.clock - 3600, self.clock - 3600))
        self.typed("Please analyse the data.")

    def _record(self, kind: str, content, **more) -> None:
        self.clock += 30
        stamp = datetime.fromtimestamp(self.clock, UTC).isoformat().replace("+00:00", "Z")
        self.lines.append({"type": kind, "cwd": str(self.root), "timestamp": stamp, "isSidechain": False, "message": {"role": kind, "content": content}, **more})

    def _call(self, tool: str, args: dict, shown: str, result: object, failed: bool = False) -> None:
        ident = f"toolu_{len(self.lines)}"
        self._record("assistant", [{"type": "tool_use", "id": ident, "name": tool, "input": args}])
        self._record("user", [{"type": "tool_result", "tool_use_id": ident, "content": shown, "is_error": failed}], toolUseResult=result)

    def _run(self, command: str, args: list[str], stdin: str = "") -> str:
        before = {p: p.stat().st_mtime_ns for p in self.root.rglob("*") if p.is_file()}
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        done = subprocess.run(args, input=stdin, cwd=self.root, capture_output=True, text=True, encoding="utf-8", env=env)
        for p in self.root.rglob("*"):
            if p.is_file() and before.get(p) != p.stat().st_mtime_ns:
                os.utime(p, (self.clock + 59, self.clock + 59))
        failed = done.returncode != 0
        shown = (f"Exit code {done.returncode}\n" if failed else "") + done.stdout + done.stderr
        self._call("Bash", {"command": command}, shown, f"Error: {shown}" if failed else {"stdout": done.stdout.rstrip("\n"), "stderr": done.stderr, "interrupted": False}, failed)
        return done.stdout

    def typed(self, text: str) -> None:
        self._record("user", text)

    def script(self, *args: str) -> str:
        return self._run(" ".join(["python3", *args]), [sys.executable, *args])

    def inline(self, code: str) -> str:
        return self._run(f"python3 - <<'EOF'\n{code}\nEOF", [sys.executable, "-"], code)

    def shell(self, command: str) -> str:
        return self._run(command, [BASH, "-c", re.sub(r"\bpython3\b", sys.executable, command)])

    def write(self, name: str, text: str) -> None:
        p = self.root / name
        old = p.read_text(encoding="utf-8") if p.exists() else None
        p.write_text(text, encoding="utf-8", newline="")
        os.utime(p, (self.clock + 59, self.clock + 59))
        self._call("Write", {"file_path": str(p), "content": text}, "ok", {"type": "create", "filePath": str(p), "content": text, "originalFile": old})

    def edit(self, name: str, old: str, new: str) -> None:
        p = self.root / name
        text = p.read_text(encoding="utf-8")
        assert text.count(old) == 1
        p.write_text(text.replace(old, new), encoding="utf-8", newline="")
        os.utime(p, (self.clock + 59, self.clock + 59))
        self._call("Edit", {"file_path": str(p), "old_string": old, "new_string": new}, "ok", {"filePath": str(p), "oldString": old, "newString": new, "originalFile": text})

    def read(self, name: str) -> None:
        text = (self.root / name).read_text(encoding="utf-8")
        n = text.count("\n") + 1
        self._call("Read", {"file_path": str(self.root / name)}, text, {"type": "text", "file": {"filePath": str(self.root / name), "content": text, "startLine": 1, "numLines": n, "totalLines": n}})

    def save(self, answer: str) -> str:
        self._record("assistant", [{"type": "text", "text": answer}])
        f = self.root.parent / "session.jsonl"
        f.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in self.lines), encoding="utf-8")
        return str(f)
