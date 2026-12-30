"""Follow file names through Python code by reading its syntax tree. Nothing is executed.

A value is the list of things an expression can be (text, number, list, dict), or None when that is not known.
"""

from __future__ import annotations

import ast
import itertools
import posixpath
import re
import sys
import warnings

from .trace import Trace, quote

LIMIT = 200
WRITERS = set(
    "to_csv to_excel to_json to_parquet to_pickle to_feather to_html to_latex to_markdown to_stata to_hdf to_xml write_csv write_parquet write_json write_excel write_ipc "
    "write_image write_html savefig imsave save savez savez_compressed savetxt tofile".split()
)
LOADERS = {"load", "loadtxt", "genfromtxt", "fromfile", "imread", "scan_csv", "scan_parquet", "loadmat", "memmap"}
PANDAS_NOT_FILES = {"read_sql", "read_sql_query", "read_sql_table", "read_clipboard", "read_gbq"}
NETWORK = {"requests", "httpx", "urllib", "aiohttp", "socket", "ftplib", "smtplib", "yfinance", "openai", "anthropic", "boto3", "websocket", "selenium", "slack_sdk", "telegram", "twilio"}
SENDERS = {"ftplib", "smtplib", "openai", "anthropic", "boto3", "selenium", "slack_sdk", "telegram", "twilio"}
NO_RANDOM = {"seed", "default_rng", "RandomState", "Random", "SystemRandom", "set_state", "Generator", "SeedSequence", "getstate", "setstate", "PCG64", "get_state"}
CLOCK = {"datetime.datetime.now", "datetime.now", "datetime.datetime.today", "datetime.date.today", "date.today", "time.time", "pandas.Timestamp.now", "uuid.uuid4", "uuid.uuid1", "time.strftime"}
NEEDS_STATE = set(
    "train_test_split KFold StratifiedKFold ShuffleSplit StratifiedShuffleSplit RandomForestClassifier RandomForestRegressor ExtraTreesClassifier ExtraTreesRegressor GradientBoostingClassifier "
    "GradientBoostingRegressor KMeans MiniBatchKMeans MLPClassifier MLPRegressor GaussianMixture TSNE permutation_importance resample IsolationForest".split()
)
RANDOM = "uses random numbers without a seed"


class Handle:
    """An open file or other thing that is not a path."""


HANDLE = Handle()


def run_python(trace: Trace, code: str, file: str, argv: list[str]) -> None:
    if trace.depth > 6:
        return
    trace.depth += 1
    here = trace.cwd  # os.chdir ends with the program
    r = Reader(trace, file, argv)
    r.module(code, "__main__")
    r.finish()
    trace.cwd = here
    trace.depth -= 1


class Reader:
    def __init__(self, trace: Trace, file: str, argv: list[str]):
        self.t, self.file, self.argv = trace, file, argv
        self.env: dict[str, list | None] = {}
        self.alias: dict[str, str] = {}
        self.functions: dict[str, ast.FunctionDef] = {}
        self.called: set[str] = set()
        self.stack: list[str] = []
        self.returns: list[list | None] = []
        self.arguments: dict[str, tuple[list[str], list | None, bool]] = {}
        self.seeded = self.random = False
        self.loaded: set[str] = set()

    def module(self, code: str, name: str) -> None:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                tree = ast.parse(code)
        except (SyntaxError, ValueError):
            self.t.issue("its Python code has a syntax error for the Python that runs jaehyeon")
            self.t.unclear_reads = self.t.unclear_writes = True
            return
        old, self.env["__name__"] = self.env.get("__name__"), [name]
        self.env["__file__"] = [self.file] if self.file else None
        self.run(tree.body)
        self.env["__name__"] = old

    def finish(self) -> None:
        # Functions passed on as values, such as df.apply(f), are never seen being called.
        for name, f in list(self.functions.items()):
            if name not in self.called:
                self.call_function(name, f, [], {})
        if self.random and not self.seeded:
            self.t.issue(RANDOM)

    # statements

    def run(self, body: list[ast.stmt]) -> None:
        for s in body:
            self.statement(s)

    def branch(self, *bodies: list[ast.stmt]) -> None:
        """Any one of these may run: afterwards a name can have the value from each."""
        before, ends = dict(self.env), []
        for b in bodies:
            self.env = dict(before)
            self.run(b)
            ends.append(self.env)
        merged: dict[str, list | None] = {}
        for name in {k for e in ends for k in e}:
            have = [e[name] for e in ends if name in e]
            merged[name] = None if any(v is None for v in have) else _unique(x for v in have for x in v)
        self.env = merged

    def statement(self, s: ast.stmt) -> None:
        if isinstance(s, ast.Assign):
            v = self.ev(s.value)
            for target in s.targets:
                self.bind(target, v)
        elif isinstance(s, ast.AnnAssign):
            self.bind(s.target, self.ev(s.value) if s.value else None)
        elif isinstance(s, ast.AugAssign):
            self.bind(s.target, self.ev(ast.BinOp(s.target, s.op, s.value)))
        elif isinstance(s, ast.If):
            truth = self.truth(s.test)
            if truth is None:
                self.ev(s.test)
                self.branch(s.body, s.orelse)
            else:
                self.run(s.body if truth else s.orelse)
        elif isinstance(s, (ast.For, ast.AsyncFor)):
            self.bind(s.target, _items(self.ev(s.iter)))
            self.run(s.body)
            self.run(s.orelse)
        elif isinstance(s, ast.While):
            self.ev(s.test)
            self.run(s.body)
        elif isinstance(s, ast.Match):
            self.ev(s.subject)
            self.branch([], *[c.body for c in s.cases])
        elif isinstance(s, (ast.With, ast.AsyncWith)):
            for item in s.items:
                v = self.ev(item.context_expr)
                if item.optional_vars:
                    self.bind(item.optional_vars, v)
            self.run(s.body)
        elif isinstance(s, (ast.Try, ast.TryStar)):
            self.run(s.body)
            self.branch([], *[h.body for h in s.handlers])
            self.run(s.orelse)
            self.run(s.finalbody)
        elif isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self.functions[s.name] = s
        elif isinstance(s, ast.ClassDef):
            for b in s.body:
                if isinstance(b, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.functions[f"{s.name}.{b.name}"] = b
                else:
                    self.statement(b)
        elif isinstance(s, ast.Import):
            for a in s.names:
                self.alias[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
                self.imported(a.name)
        elif isinstance(s, ast.ImportFrom):
            for a in s.names:
                self.alias[a.asname or a.name] = f"{s.module or ''}.{a.name}"
            if s.module and not s.level:
                self.imported(s.module)
        elif isinstance(s, ast.Return):
            self.returns.append(self.ev(s.value) if s.value else None)
        else:
            for child in ast.iter_child_nodes(s):
                if isinstance(child, ast.expr):
                    self.ev(child)

    def truth(self, test: ast.expr) -> bool | None:
        if isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.left, ast.Name) and test.left.id == "__name__":
            return self.env.get("__name__") == self.ev(test.comparators[0])
        return None

    def bind(self, target: ast.expr, v: list | None) -> None:
        if isinstance(target, ast.Name):
            self.env[target.id] = v
        elif isinstance(target, (ast.Tuple, ast.List)):
            for i, t in enumerate(target.elts):
                fits = v is not None and all(isinstance(x, (list, tuple)) and len(x) == len(target.elts) for x in v)
                self.bind(t, [x[i] for x in v] if fits else None)
        elif isinstance(target, ast.Attribute):
            self.env[ast.unparse(target)] = v
        elif isinstance(target, ast.Subscript):
            self.ev(target.slice)

    def imported(self, name: str) -> None:
        top = name.split(".")[0]
        bases = [posixpath.dirname(self.file)] if self.file else [self.t.cwd]
        for base in bases:
            for p in (f"{base}/{name.replace('.', '/')}.py", f"{base}/{top}/__init__.py"):
                if not self.t.exists(p):
                    continue
                self.t.add("read", p)
                text = self.t.text(p)
                if text is not None and p not in self.loaded:
                    self.loaded.add(p)
                    keep, self.file = (self.file, dict(self.env)), p
                    self.module(text, name)
                    self.file = keep[0]
                    self.env = {**self.env, **keep[1]}
                return
        if top not in sys.stdlib_module_names:
            self.t.imports.add(top)

    # expressions

    def ev(self, n: ast.expr | None) -> list | None:
        method = getattr(self, "ev_" + type(n).__name__, None)
        if method:
            return method(n)
        for child in ast.iter_child_nodes(n) if n is not None else ():
            if isinstance(child, ast.expr):
                self.ev(child)
        return None

    def ev_Constant(self, n: ast.Constant) -> list | None:
        return [n.value] if isinstance(n.value, (str, int, float)) else None

    def ev_Name(self, n: ast.Name) -> list | None:
        return self.env.get(n.id)

    def ev_NamedExpr(self, n: ast.NamedExpr) -> list | None:
        v = self.ev(n.value)
        self.bind(n.target, v)
        return v

    def ev_List(self, n: ast.List | ast.Tuple) -> list | None:
        parts = [self.ev(e) for e in n.elts]
        if any(p is None for p in parts):
            return None
        return [list(x) for x in itertools.islice(itertools.product(*parts), LIMIT)]

    ev_Tuple = ev_List

    def ev_Dict(self, n: ast.Dict) -> list | None:
        out = {}
        for k, v in zip(n.keys, n.values, strict=True):
            key, value = self.ev(k), self.ev(v)
            if key and len(key) == 1 and isinstance(key[0], (str, int, float)):
                out[key[0]] = value[0] if value and len(value) == 1 else None
        return [out]

    def ev_JoinedStr(self, n: ast.JoinedStr) -> list | None:
        parts = []
        for v in n.values:
            if isinstance(v, ast.FormattedValue):
                got = self.ev(v.value)
                if v.format_spec is not None and got is not None:
                    spec = self.ev(v.format_spec) or [""]
                    got = [_format(x, spec[0]) for x in got]
                parts.append(got)
            else:
                parts.append(self.ev(v))
        if any(p is None or any(isinstance(x, (list, dict, Handle)) or x is None for x in p) for p in parts):
            return None
        return ["".join(map(str, x)) for x in itertools.islice(itertools.product(*parts), LIMIT)]

    def ev_BinOp(self, n: ast.BinOp) -> list | None:
        a, b = self.ev(n.left), self.ev(n.right)
        if a is None or b is None:
            return None
        out = []
        for x, y in itertools.islice(itertools.product(a, b), LIMIT):
            if isinstance(n.op, ast.Div) and isinstance(x, str) and isinstance(y, str):
                out.append(posixpath.join(x, y))
            elif isinstance(n.op, ast.Add) and type(x) is type(y) and isinstance(x, (str, list, int, float)):
                out.append(x + y)
            elif isinstance(n.op, ast.Mod) and isinstance(x, str):
                try:
                    out.append(x % (tuple(y) if isinstance(y, list) else y))
                except (TypeError, ValueError):
                    return None
            else:
                return None
        return out

    def ev_IfExp(self, n: ast.IfExp) -> list | None:
        self.ev(n.test)
        a, b = self.ev(n.body), self.ev(n.orelse)
        return None if a is None or b is None else _unique(a + b)

    def comprehension(self, n: ast.ListComp | ast.SetComp | ast.GeneratorExp) -> list | None:
        before = dict(self.env)
        for g in n.generators:
            self.bind(g.target, _items(self.ev(g.iter)))
            for test in g.ifs:
                self.ev(test)
        v = self.ev(n.elt)
        self.env = before
        return None if v is None else [v]

    ev_ListComp = ev_SetComp = ev_GeneratorExp = comprehension

    def ev_DictComp(self, n: ast.DictComp) -> None:
        before = dict(self.env)
        for g in n.generators:
            self.bind(g.target, _items(self.ev(g.iter)))
        self.ev(n.key)
        self.ev(n.value)
        self.env = before

    def ev_Lambda(self, n: ast.Lambda) -> None:
        before = dict(self.env)
        for a in n.args.args:
            self.env[a.arg] = None
        self.ev(n.body)
        self.env = before

    def ev_Subscript(self, n: ast.Subscript) -> list | None:
        v, k = self.ev(n.value), self.ev(n.slice)
        if ast.unparse(n.value) == "sys.argv" and k and isinstance(k[0], int):
            return [self.argv[k[0]]] if k[0] < len(self.argv) else None
        if v is None or not k or len(k) != 1:
            return None
        try:
            got = [x[k[0]] for x in v if isinstance(x, (list, dict))]
        except (KeyError, IndexError, TypeError):
            return None
        return got if got and all(x is not None for x in got) else None

    def ev_Attribute(self, n: ast.Attribute) -> list | None:
        text = ast.unparse(n)
        if text in self.env:
            return self.env[text]
        v = self.ev(n.value)
        if isinstance(n.value, ast.Name) and v is None and n.attr in self.arguments:
            return self.argument(n.attr)
        if v is None or not all(isinstance(x, str) for x in v):
            return None
        change = {"parent": lambda x: posixpath.dirname(x) or ".", "name": posixpath.basename,
            "stem": lambda x: posixpath.splitext(posixpath.basename(x))[0], "suffix": lambda x: posixpath.splitext(x)[1]}
        return [change[n.attr](x) for x in v] if n.attr in change else None

    def argument(self, name: str) -> list | None:
        """The value argparse gives, from the command line of the step or the default."""
        flags, default, positional = self.arguments[name]
        given = self.argv[1:]
        if positional:
            place = [k for k, a in self.arguments.items() if a[2]].index(name)
            with_value = {f for a in self.arguments.values() for f in a[0] if not a[2]}
            free = [g for i, g in enumerate(given) if not g.startswith("-") and not (i and given[i - 1] in with_value)]
            return [free[place]] if place < len(free) else default
        for i, g in enumerate(given):
            if g in flags and i + 1 < len(given):
                return [given[i + 1]]
            if "=" in g and g.split("=", 1)[0] in flags:
                return [g.split("=", 1)[1]]
        return default

    def dotted(self, n: ast.expr) -> str:
        parts = []
        while isinstance(n, ast.Attribute):
            parts.append(n.attr)
            n = n.value
        if not isinstance(n, ast.Name):
            return ""
        return ".".join([self.alias.get(n.id, n.id), *reversed(parts)])

    def ev_Call(self, n: ast.Call) -> list | None:
        name = self.dotted(n.func)
        attr = n.func.attr if isinstance(n.func, ast.Attribute) else name.rsplit(".", 1)[-1]
        base = self.ev(n.func.value) if isinstance(n.func, ast.Attribute) else None
        args = [self.ev(a.value if isinstance(a, ast.Starred) else a) for a in n.args]
        named = {k.arg: self.ev(k.value) for k in n.keywords if k.arg}
        first = args[0] if args else None
        self.check_random(name, attr, n, named)
        short = name.rsplit(".", 1)[-1]
        if isinstance(n.func, ast.Name) and n.func.id in self.functions:
            return self.call_function(n.func.id, self.functions[n.func.id], args, named)
        if short in self.functions and name.split(".")[0] not in sys.stdlib_module_names and short not in self.stack and len(name.split(".")) == 2:
            return self.call_function(short, self.functions[short], args, named)
        if name in CLOCK:
            self.t.issue("reads the clock or makes a random id")
        if name.split(".")[0] in NETWORK and not name.startswith("urllib.parse"):
            self.t.issue("uses the network")
        web = {a.split(".")[0] for a in self.alias.values()} & {"requests", "httpx", "aiohttp", "urllib3"}
        if name.split(".")[0] in SENDERS or web and attr in ("post", "put", "patch", "delete", "request") or attr == "urlopen" and (len(n.args) > 1 or "data" in named):
            self.t.act("may send data or messages over the network")
        if name in ("os.kill", "os.killpg"):
            self.t.act("stops other programs")
        if name == "input":
            self.t.issue("waits for a person to type (input)")
        if attr == "add_argument" and n.args:
            flags = [a[0] for a in args if a and isinstance(a[0], str)]
            if flags:
                positional = not flags[0].startswith("-")
                key = (named.get("dest") or [max(flags, key=len).lstrip("-").replace("-", "_")])[0]
                self.arguments[key] = (flags, named.get("default"), positional)
            return None
        return self.files(n, name, attr, base, args, named, first)

    def files(self, n: ast.Call, name: str, attr: str, base: list | None, args: list, named: dict, first: list | None) -> list | None:
        texts = base is not None and all(isinstance(x, str) for x in base)
        # building paths
        if name in ("pathlib.Path", "Path", "pathlib.PurePath", "str", "os.fspath", "os.path.abspath", "os.path.realpath", "os.path.normpath"):
            return ["."] if name.endswith("Path") and not args else self.join([args[0]] if name == "str" else args)
        if name == "os.path.join" or texts and attr == "joinpath":
            return self.join(([base] if texts else []) + args)
        if name in ("os.path.dirname", "os.path.basename") and first:
            f = posixpath.dirname if attr == "dirname" else posixpath.basename
            return [f(x) for x in first if isinstance(x, str)]
        if texts and attr in ("resolve", "absolute", "expanduser", "as_posix"):
            return base
        if texts and attr in ("with_suffix", "with_name") and first:
            return [posixpath.splitext(b)[0] + str(x) if attr == "with_suffix" else posixpath.join(posixpath.dirname(b), str(x)) for b in base for x in first]
        if texts and attr == "replace" and len(args) == 2 and all(a and isinstance(a[0], str) for a in args):
            return [b.replace(args[0][0], args[1][0]) for b in base]
        if name in ("sorted", "list", "set", "tuple", "reversed"):
            return first
        if name == "range" and args and all(a and len(a) == 1 and isinstance(a[0], int) for a in args):
            return [list(itertools.islice(range(*[a[0] for a in args]), LIMIT))] if args[2:] != [[0]] else None
        if name == "enumerate":
            return None if first is None else [[[i, x] for i, x in enumerate(_items(first) or [])]]
        if name == "zip":
            lists = [_items(a) for a in args]
            return None if any(x is None for x in lists) else [[list(x) for x in zip(*lists, strict=False)]]
        if base and len(base) == 1 and isinstance(base[0], dict) and attr in ("items", "values", "keys"):
            d = base[0]
            return [[[k, v] for k, v in d.items()] if attr == "items" else list(d.values()) if attr == "values" else list(d)]
        # listing folders
        if name in ("glob.glob", "glob.iglob") or texts and attr in ("glob", "rglob", "iterdir") or name in ("os.listdir", "os.scandir", "os.walk"):
            return self.listing(attr, base, first)
        # programs
        if name in ("os.system", "os.popen") or name.startswith("subprocess."):
            for x in first or []:
                if isinstance(x, (str, list)):
                    self.t.run_shell(x if isinstance(x, str) else quote([str(a) for a in x]))
            if first is None:
                self.t.issue("starts another program that this tool could not follow")
                self.t.unclear_reads = self.t.unclear_writes = True
            return None
        if name == "os.chdir":
            if first and isinstance(first[0], str):
                self.t.enter(first[0])
            return None
        if name in ("os.mkdir", "os.makedirs") or texts and attr == "mkdir":
            for x in (first if name.startswith("os.") else base) or []:
                if isinstance(x, str):
                    self.t.makes(x, named.get("exist_ok") != [True])
            return None
        # files
        if name in ("shutil.copy", "shutil.copy2", "shutil.copyfile", "shutil.move", "os.rename", "os.replace"):
            source, target = (args + [None, None])[:2]
            self.touch("read", source)
            if source and target:
                target = _unique(self.t.into(str(x), str(y)) for x in source for y in target)
            self.touch("write", target)
            if name in ("shutil.move", "os.rename", "os.replace"):
                self.touch("delete", source)
            return None
        if name in ("os.remove", "os.unlink", "os.rmdir", "os.removedirs", "shutil.rmtree") or attr in ("unlink", "rmdir") and isinstance(n.func, ast.Attribute):
            self.touch("delete", first if name.startswith(("os.", "shutil.")) else base if texts else None)
            return None
        if name == "sqlite3.connect" or name == "duckdb.connect" and first:
            if first != [":memory:"]:
                for x in first or [None]:
                    if x is not None and self.t.exists(self.t.path(str(x))):
                        self.touch("read", [x])
                    self.touch("write", None if x is None else [x])
            return [HANDLE]
        if attr in ("open", "ZipFile", "ExcelWriter", "TarFile") or name.endswith(".open"):
            return self.opened(attr, base if texts else None, args, named)
        if attr in ("read_text", "read_bytes", "write_text", "write_bytes") and isinstance(n.func, ast.Attribute):
            self.touch(attr.split("_")[0], base if texts else None)
            return None
        if attr.startswith("read_") and attr not in PANDAS_NOT_FILES or attr in LOADERS:
            source = first if args else next((named[k] for k in ("filepath_or_buffer", "io", "path", "source", "fname", "file") if k in named), None)
            by_handle = name.split(".")[0] in ("json", "pickle", "yaml", "tomllib", "marshal", "dill")
            if source is not None or args and not by_handle and name.split(".")[0] in ("pandas", "numpy", "polars", "joblib", "torch", "scipy", "geopandas"):
                self.touch("read", source)
            return None
        if attr in WRITERS or name == "joblib.dump" or name == "torch.save":
            if name in ("joblib.dump", "torch.save"):
                self.touch("write", args[1] if len(args) > 1 else None)
            elif args or named.keys() & {"path_or_buf", "path", "fname", "excel_writer", "buf", "file"}:
                target = first if args else next(v for k, v in named.items() if k in ("path_or_buf", "path", "fname", "excel_writer", "buf", "file"))
                self.touch("write", target)
        return None

    def join(self, parts: list) -> list | None:
        if any(p is None or not all(isinstance(x, (str, int, float)) for x in p) for p in parts):
            return None
        return [posixpath.join(*map(str, x)) for x in itertools.islice(itertools.product(*parts), LIMIT)] if parts else None

    def listing(self, attr: str, base: list | None, first: list | None) -> list | None:
        if attr in ("glob", "iglob", "rglob") and base and first:
            patterns = [posixpath.join(b, "**" if attr == "rglob" else "", str(x)) for b in base for x in first]
        elif attr in ("glob", "iglob"):
            patterns = first
        else:
            where = base or first or (["."] if attr in ("listdir", "scandir") else None)
            patterns = [posixpath.join(str(w), "*") for w in where] if where else None
        if not patterns or not all(isinstance(p, str) for p in patterns):
            self.t.unclear_reads = True
            return None
        found = []
        for p in patterns:
            hits = self.t.world.match(self.t.path(p))
            found += [posixpath.basename(h) if attr in ("listdir",) else h for h in hits]
            for h in hits:
                self.t.add("read", h)
        return [_unique(found)]

    def opened(self, attr: str, path: list | None, args: list, named: dict) -> list:
        if path is None:
            path, args = (args[0] if args else named.get("file")), args[1:]
        modes = args[0] if args and args[0] and isinstance(args[0][0], str) else named.get("mode")
        mode = str(modes[0]) if modes else "w" if attr == "ExcelWriter" else "r"
        if path and any(isinstance(x, Handle) for x in path):
            return [HANDLE]
        if "a" in mode or "+" in mode:
            for x in path or []:
                if isinstance(x, str) and self.t.exists(self.t.path(x)):
                    self.t.add("read", x)
            self.touch("write", path)
        else:
            self.touch("write" if mode[:1] in ("w", "x") else "read", path)
        return [HANDLE]

    def touch(self, kind: str, v: list | None) -> None:
        for x in v or ():
            if isinstance(x, str) and "\n" not in x:
                self.t.add(kind, x)
        if v is None and kind == "read":
            self.t.unclear_reads = True
        elif v is None and kind == "delete":
            self.t.act("deletes files whose names could not be worked out")
        elif v is None and kind == "write":
            self.t.unclear_writes = True

    def call_function(self, name: str, f: ast.FunctionDef, args: list, named: dict) -> list | None:
        self.called.add(name)
        if name in self.stack or len(self.stack) > 8:
            return None
        before, held = dict(self.env), self.returns
        names = [a.arg for a in f.args.posonlyargs + f.args.args]
        self.returns = []
        for a, d in zip(reversed(names), reversed(f.args.defaults), strict=False):
            self.env[a] = self.ev(d)
        for a, d in zip(f.args.kwonlyargs, f.args.kw_defaults, strict=True):
            self.env[a.arg] = self.ev(d) if d else None
        without = names[: len(names) - len(f.args.defaults)] if f.args.defaults else names
        for a in without:
            self.env[a] = None
        self.env.update(zip(names, args, strict=False))
        self.env.update({k: v for k, v in named.items()})
        self.stack.append(name)
        self.run(f.body)
        self.stack.pop()
        got, self.returns, self.env = self.returns, held, before
        return None if not got or any(g is None for g in got) else _unique(x for g in got for x in g)

    def check_random(self, name: str, attr: str, n: ast.Call, named: dict) -> None:
        given = bool(n.args or n.keywords)
        if attr in ("seed", "manual_seed", "set_seed") and given or attr in ("default_rng", "RandomState", "Random") and given:
            self.seeded = True
        elif attr in ("default_rng", "RandomState") and not given:
            self.random = True
        elif re.match(r"(random|secrets|numpy\.random|torch\.rand\w*)(\.|$)", name) and attr not in NO_RANDOM:
            self.random = True
        elif "random_state" not in named and "seed" not in named:
            folds = attr.endswith("Fold") and "shuffle" not in named
            if attr == "sample" and isinstance(n.func, ast.Attribute) or attr in NEEDS_STATE and not folds:
                self.random = True


def _items(v: list | None) -> list | None:
    """What a loop over v would give, for all the things v can be."""
    if v is None:
        return None
    out = []
    for x in v:
        if isinstance(x, (list, tuple)):
            out += x
        elif isinstance(x, dict):
            out += list(x)
        else:
            return None
    return None if any(x is None for x in out) else out[:LIMIT]


def _unique(xs) -> list:
    out = []
    for x in xs:
        if x not in out:
            out.append(x)
    return out[:LIMIT]


def _format(x: object, spec: object) -> str:
    try:
        return format(x, str(spec))
    except (TypeError, ValueError):
        return str(x)


