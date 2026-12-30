"""Paths are kept as absolute strings with forward slashes, whatever system the session ran on."""

from __future__ import annotations

import posixpath
import re

DRIVE = re.compile(r"^[A-Za-z]:[\\/]")


def absolute(p: str, cwd: str) -> str:
    if DRIVE.match(p) or DRIVE.match(cwd):
        p = p.replace("\\", "/")
    cwd = cwd.replace("\\", "/") if DRIVE.match(cwd) else cwd
    out = posixpath.normpath(p if p.startswith("/") or DRIVE.match(p) else posixpath.join(cwd, p))
    # On macOS /tmp and /var are links into /private.
    return out[len("/private") :] if out.startswith(("/private/tmp", "/private/var")) else out


def inside(p: str, root: str) -> bool:
    return p == root or p.startswith(root.rstrip("/") + "/")


def relative(p: str, root: str) -> str:
    return posixpath.relpath(p, root) if inside(p, root) else p
