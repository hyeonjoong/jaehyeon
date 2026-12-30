"""Paths are kept as absolute strings with forward slashes, whatever system the session ran on."""

from __future__ import annotations

import posixpath
import re

DRIVE = re.compile(r"^[A-Za-z]:[\\/]")


def absolute(p: str, cwd: str) -> str:
    if DRIVE.match(p) or DRIVE.match(cwd):
        p = p.replace("\\", "/")
    cwd = cwd.replace("\\", "/") if DRIVE.match(cwd) else cwd
    out = p if p.startswith("/") or DRIVE.match(p) else posixpath.join(cwd, p)
    # ".." stops at the top of a drive, as it does at "/".
    out = out[:2] + posixpath.normpath(out[2:]) if DRIVE.match(out) else posixpath.normpath(out)
    # On macOS /tmp and /var are links into /private.
    return out[len("/private") :] if out.startswith(("/private/tmp", "/private/var")) else out


def inside(p: str, root: str) -> bool:
    return p == root or p.startswith(root.rstrip("/") + "/")


def climbs(p: str, root: str, texts: list[str]) -> bool:
    """True when p is outside root and no text names it in full, so that it was reached through a relative path."""
    forms = (p, p.replace("/", "\\"), p.replace("/", "\\\\"))
    # "/x" is also the end of "../x", so a full path counts only where a word can start.
    full = re.compile(r"(?:^|(?<=[\s'\"=(,\[]))(?:" + "|".join(map(re.escape, forms)) + r")(?![\w-]|\.\w)", re.MULTILINE)
    return not inside(p, root) and not any(full.search(t) for t in texts)


def relative(p: str, root: str) -> str:
    return posixpath.relpath(p, root) if inside(p, root) else p
