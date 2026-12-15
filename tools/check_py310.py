"""
tools/check_py310.py - make sure the code still runs on Python 3.10 (F23).

Only a newer Python may be installed on the development PC, while the lab PCs may
have 3.10. Newer interpreters happily run code that 3.10 rejects, so this script
checks every .py file for the usual traps:

  SYNTAX          ast.parse(source, feature_version=(3, 10)) fails, e.g. `except*`,
                  `type X = ...`, `class A[T]:`, `except A, B:` (3.14), t-strings
  F701-QUOTE      PEP 701 f-strings (3.12+): the expression reuses the enclosing
                  quote, e.g.  f"{d["x"]}"   ->  write  f"{d['x']}"
  F701-BACKSLASH  a backslash inside an f-string expression: f"{'\\n'.join(x)}"
  F701-COMMENT    a # comment inside an f-string expression
  F701-NEWLINE    a line break inside the {} of a single-quoted f-string
  PEP646          a[*b] or *args: *Ts (3.11+)
  STDLIB          3.11+ standard library: tomllib, typing.Self, datetime.UTC,
                  ExceptionGroup, asyncio.TaskGroup, enum.StrEnum, itertools.batched ...

The f-string checks use the tokenizer of Python 3.12+ (FSTRING_START/MIDDLE/END
tokens). On 3.10/3.11 those f-strings are plain syntax errors, so SYNTAX catches them.
Uses inside `try: ... except ImportError` or `if sys.version_info >= ...` are allowed.
Silence one line with a comment:  # py310: ok

    python tools/check_py310.py                 # whole project (skips venv, build, dist ...)
    python tools/check_py310.py server.py tools # selected files / folders
    python tools/check_py310.py --selftest      # check the checker

Exit code: 0 clean, 1 findings, 2 usage error. Standard library only; Python 3.10+.
"""
from __future__ import annotations

import argparse
import ast
import io
import os
import sys
import tokenize
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", "__pycache__", "venv", ".venv", "env", "build", "dist", "node_modules", ".agents",
             "logs", "sessions", "saves", ".tox", ".mypy_cache", ".pytest_cache", "site-packages"}
TARGET = (3, 10)
NEW_TOKENIZER = sys.version_info >= (3, 12)
FSTRING_START = getattr(tokenize, "FSTRING_START", None)
FSTRING_MIDDLE = getattr(tokenize, "FSTRING_MIDDLE", None)
FSTRING_END = getattr(tokenize, "FSTRING_END", None)

NEW_MODULES = {"tomllib": "3.11", "wsgiref.types": "3.11"}
NEW_NAMES = {
    "typing": {"Self": "3.11", "LiteralString": "3.11", "Never": "3.11", "assert_never": "3.11",
               "assert_type": "3.11", "reveal_type": "3.11", "Required": "3.11", "NotRequired": "3.11",
               "TypeVarTuple": "3.11", "Unpack": "3.11", "dataclass_transform": "3.11",
               "get_overloads": "3.11", "clear_overloads": "3.11", "override": "3.12",
               "TypeAliasType": "3.12", "ReadOnly": "3.13", "TypeIs": "3.13", "NoDefault": "3.13"},
    "datetime": {"UTC": "3.11"},
    "asyncio": {"TaskGroup": "3.11", "timeout": "3.11", "timeout_at": "3.11", "Timeout": "3.11",
                "Runner": "3.11", "Barrier": "3.11"},
    "enum": {"StrEnum": "3.11", "ReprEnum": "3.11", "verify": "3.11", "member": "3.11",
             "nonmember": "3.11", "global_enum": "3.11", "EnumCheck": "3.11", "FlagBoundary": "3.11"},
    "itertools": {"batched": "3.12"},
    "hashlib": {"file_digest": "3.11"},
    "contextlib": {"chdir": "3.11"},
    "operator": {"call": "3.11"},
    "math": {"cbrt": "3.11", "exp2": "3.11", "sumprod": "3.12", "fma": "3.13"},
    "logging": {"getLevelNamesMapping": "3.11", "getHandlerByName": "3.12", "getHandlerNames": "3.12"},
    "re": {"NOFLAG": "3.11", "PatternError": "3.13"},
    "sys": {"exception": "3.11", "monitoring": "3.12"},
    "queue": {"ShutDown": "3.13"},
    "copy": {"replace": "3.13"},
    "warnings": {"deprecated": "3.13"},
    "random": {"binomialvariate": "3.12"},
}
NEW_BUILTINS = {"ExceptionGroup": "3.11", "BaseExceptionGroup": "3.11", "PythonFinalizationError": "3.13"}
GUARD_EXCEPTIONS = {"ImportError", "ModuleNotFoundError", "AttributeError", "NameError", "Exception",
                    "BaseException"}


class Finding:
    def __init__(self, line: int, col: int, code: str, msg: str):
        self.line, self.col, self.code, self.msg = line, col, code, msg

    def key(self):
        return (self.line, self.code)


# ---------------------------------------------------------------- 1. syntax via ast
def check_syntax(src: str) -> tuple[ast.AST | None, list[Finding]]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")              # e.g. 3.14's "return in finally" warning
        try:
            return ast.parse(src, feature_version=TARGET), []
        except SyntaxError as e:
            return None, [Finding(e.lineno or 1, (e.offset or 1) - 1, "SYNTAX", f"{e.msg} (Python 3.10 parser)")]


# ---------------------------------------------------------------- 2. PEP 701 f-strings via tokenize
def _quote_of(start_token: str) -> str:
    q = start_token.lstrip("rRbBfFuUtT")
    return q[:3] if q[:3] in ('"""', "'''") else q[:1]


def check_fstrings(src: str) -> list[Finding]:
    """Find f-string expressions that only Python 3.12+ accepts (PEP 701)."""
    if not NEW_TOKENIZER:
        return []                                    # 3.10/3.11: the syntax check already covers it
    found: list[Finding] = []
    stack: list[dict] = []                           # open f-strings: quote, line, col

    def inspect(tok, levels):
        for lv in levels:
            q = lv["quote"]   # ' or " : any use ends the string before 3.12; ''' or """ : only the triple
            if q in tok.string:
                found.append(Finding(tok.start[0], tok.start[1], "F701-QUOTE",
                                     f"f-string expression reuses the enclosing {q} quote "
                                     f"(Python 3.12+ only): {tok.string[:30]!r}"))
            if len(q) == 1 and tok.start[0] != lv["line"]:
                found.append(Finding(tok.start[0], tok.start[1], "F701-NEWLINE",
                                     f"line break inside {{}} of a single-quoted f-string started on "
                                     f"line {lv['line']} (Python 3.12+ only)"))
        if levels and "\\" in tok.string:
            found.append(Finding(tok.start[0], tok.start[1], "F701-BACKSLASH",
                                 "backslash inside an f-string expression (Python 3.12+ only)"))
        if levels and tok.type == tokenize.COMMENT:
            found.append(Finding(tok.start[0], tok.start[1], "F701-COMMENT",
                                 "comment inside an f-string expression (Python 3.12+ only)"))

    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type == FSTRING_START:
                inspect(tok, stack)                  # a nested f-string sits inside every open one
                stack.append({"quote": _quote_of(tok.string), "line": tok.start[0]})
            elif tok.type == FSTRING_END:
                if stack:
                    stack.pop()
            elif tok.type == FSTRING_MIDDLE:
                inspect(tok, stack[:-1])             # literal text of the innermost f-string
            elif stack and tok.type not in (tokenize.NL, tokenize.NEWLINE):
                inspect(tok, stack)
    except (tokenize.TokenError, SyntaxError) as e:
        found.append(Finding(1, 0, "SYNTAX", f"tokenizer error: {e}"))
    return found


# ---------------------------------------------------------------- 3. AST checks (PEP 646, stdlib)
class _Visitor(ast.NodeVisitor):
    def __init__(self, src_lines: list[str]):
        self.lines = src_lines
        self.found: list[Finding] = []
        self.aliases: dict[str, str] = {}            # local name -> module
        self.guard = 0                               # >0 inside try/except ImportError or version checks

    def add(self, node, code, msg):
        if not self.guard:
            self.found.append(Finding(node.lineno, node.col_offset, code, msg))

    # guards -------------------------------------------------------------
    def visit_Try(self, node):
        names = set()
        for h in node.handlers:
            if h.type is None:
                names.add("BaseException")      # bare except:
                continue
            names.update(n.id for n in ast.walk(h.type) if isinstance(n, ast.Name))
        guarded = bool(names & GUARD_EXCEPTIONS)
        self.guard += guarded
        for stmt in node.body:
            self.visit(stmt)
        self.guard -= guarded
        for part in node.handlers + node.orelse + node.finalbody:
            self.visit(part)

    visit_TryStar = visit_Try

    def visit_If(self, node):
        test_src = ast.dump(node.test)
        guarded = "version_info" in test_src or "hexversion" in test_src
        self.visit(node.test)
        self.guard += guarded
        for stmt in node.body + node.orelse:
            self.visit(stmt)
        self.guard -= guarded

    # imports ------------------------------------------------------------
    def visit_Import(self, node):
        for a in node.names:
            if a.name in NEW_MODULES:
                self.add(node, "STDLIB", f"module {a.name} needs Python {NEW_MODULES[a.name]}+")
            self.aliases[(a.asname or a.name).split(".")[0]] = a.name if a.asname else a.name.split(".")[0]

    def visit_ImportFrom(self, node):
        mod = node.module or ""
        if node.level == 0 and mod in NEW_MODULES:
            self.add(node, "STDLIB", f"module {mod} needs Python {NEW_MODULES[mod]}+")
        names = NEW_NAMES.get(mod, {}) if node.level == 0 else {}
        for a in node.names:
            if a.name in names:
                self.add(node, "STDLIB", f"{mod}.{a.name} needs Python {names[a.name]}+")

    def visit_Attribute(self, node):
        if isinstance(node.value, ast.Name):
            mod = self.aliases.get(node.value.id)
            if mod in NEW_NAMES and node.attr in NEW_NAMES[mod]:
                self.add(node, "STDLIB", f"{mod}.{node.attr} needs Python {NEW_NAMES[mod][node.attr]}+")
        self.generic_visit(node)

    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Load) and node.id in NEW_BUILTINS:
            self.add(node, "STDLIB", f"builtin {node.id} needs Python {NEW_BUILTINS[node.id]}+")

    # PEP 646 ------------------------------------------------------------
    def visit_Subscript(self, node):
        sl = node.slice
        if isinstance(sl, ast.Tuple) and any(isinstance(e, ast.Starred) for e in sl.elts):
            line = self.lines[sl.lineno - 1] if sl.lineno - 1 < len(self.lines) else ""
            # a[(*b,)] is fine in 3.10; only the unparenthesised a[*b] is new
            if line[sl.col_offset:sl.col_offset + 1] != "(":
                self.add(node, "PEP646", "star expression in a subscript a[*b] needs Python 3.11+")
        self.generic_visit(node)

    def visit_arguments(self, node):
        if node.vararg is not None and isinstance(node.vararg.annotation, ast.Starred):
            self.add(node.vararg, "PEP646", "*args: *Ts annotation needs Python 3.11+")
        self.generic_visit(node)


def check_ast(tree: ast.AST, src: str) -> list[Finding]:
    v = _Visitor(src.splitlines())
    v.visit(tree)
    return v.found


# ---------------------------------------------------------------- driver
def check_source(src: str) -> list[Finding]:
    tree, found = check_syntax(src)
    found += check_fstrings(src)
    if tree is not None:
        found += check_ast(tree, src)
    lines = src.splitlines()
    seen, result = set(), []
    for f in sorted(found, key=lambda f: (f.line, f.col, f.code)):
        if f.key() in seen:
            continue
        if 0 < f.line <= len(lines) and "py310: ok" in lines[f.line - 1]:
            continue
        seen.add(f.key())
        result.append(f)
    return result


def iter_py_files(paths: list[Path]):
    for p in paths:
        if p.is_file():
            yield p
            continue
        for dirpath, dirnames, filenames in os.walk(p):
            dirnames[:] = sorted(d for d in dirnames
                                 if d not in SKIP_DIRS and not d.startswith("venv") and not d.endswith(".egg-info"))
            for fn in sorted(filenames):
                if fn.endswith(".py"):
                    yield Path(dirpath) / fn


def show_path(p: Path) -> str:
    try:
        return str(p.resolve().relative_to(Path.cwd()))
    except ValueError:
        return str(p)


# ---------------------------------------------------------------- self-test
# (name, source, expected codes). The sources are ordinary strings here, so this
# file itself stays 3.10-clean.
SELFTEST = [
    ("clean f-strings", 'd = {"x": 1}\nw = 5\nprint(f"{d[\'x\']:>{w}} {{literal}} {w!r}")\n', set()),
    ("nested other quote", "x = 1\ns = f\"{f'{x}'}\"\n", set()),
    ("triple outer, same single quote", 'd = {}\ns = f"""{d["k"]}"""\n', set()),
    ("raw f-string backslash in literal part", 'a = 1\ns = rf"\\d+{a}"\n', set()),
    ("pep701 same quote", 'd = {}\ns = f"{d["x"]}"\n', {"F701-QUOTE"}),
    ("pep701 same quote single", "d = {}\ns = f'{d['x']}'\n", {"F701-QUOTE"}),
    ("pep701 nested same quote", 's = f"{f"{1}"}"\n', {"F701-QUOTE"}),
    ("pep701 backslash", 'x = []\ns = f"{\'\\n\'.join(x)}"\n', {"F701-BACKSLASH"}),
    ("pep701 comment", 'x = 1\ns = f"""{x  # note\n}"""\n', {"F701-COMMENT"}),
    ("pep701 newline", 'x = 1\ns = f"{x +\n 1}"\n', {"F701-NEWLINE"}),
    ("format spec same quote", "w = 3\ns = f'{w:{'>'}}'\n", {"F701-QUOTE"}),
    ("except star", "try:\n    pass\nexcept* ValueError:\n    pass\n", {"SYNTAX"}),
    ("type statement", "type X = int\n", {"SYNTAX"}),
    ("generic class", "class A[T]:\n    pass\n", {"SYNTAX"}),
    ("pep646 subscript", "a = {}\nb = (1,)\nx = a[*b]\n", {"PEP646"}),
    ("pep646 parenthesised ok", "a = {}\nb = (1,)\nx = a[(*b,)]\n", set()),
    ("pep646 annotation", "def f(*args: *tuple[int, ...]):\n    pass\n", {"PEP646"}),
    ("tomllib", "import tomllib\n", {"STDLIB"}),
    ("typing.Self", "from typing import Self\n", {"STDLIB"}),
    ("typing attr", "import typing\nx: typing.Self\n", {"STDLIB"}),
    ("datetime.UTC", "import datetime\nnow = datetime.datetime.now(datetime.UTC)\n", {"STDLIB"}),
    ("from datetime import UTC", "from datetime import UTC\n", {"STDLIB"}),
    ("ExceptionGroup", "raise ExceptionGroup('x', [ValueError()])\n", {"STDLIB"}),
    ("asyncio.TaskGroup", "import asyncio\nasync def f():\n    async with asyncio.TaskGroup() as tg:\n"
                          "        pass\n", {"STDLIB"}),
    ("guarded import", "try:\n    import tomllib\nexcept ImportError:\n    tomllib = None\n", set()),
    ("version guard", "import sys\nif sys.version_info >= (3, 11):\n    from typing import Self\n", set()),
    ("silenced line", "import tomllib  # py310: ok\n", set()),
    ("match is 3.10", "match 1:\n    case 1:\n        pass\n", set()),
    ("union types are 3.10", "def f(x: int | None) -> list[str] | None:\n    return None\n", set()),
]


def selftest() -> int:
    failed = 0
    for name, src, expected in SELFTEST:
        got = {f.code for f in check_source(src)}
        exp = expected
        if not NEW_TOKENIZER and any(c.startswith("F701") for c in expected):
            exp = {"SYNTAX"}                         # old interpreters reject these at parse time
        ok = got == exp
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name:40} expected {sorted(exp) or '-'} got {sorted(got) or '-'}")
    print(f"\nselftest: {len(SELFTEST) - failed}/{len(SELFTEST)} passed (Python {sys.version.split()[0]}, "
          f"{'PEP 701 tokenizer checks active' if NEW_TOKENIZER else 'syntax-only mode'})")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check .py files for Python 3.10 compatibility")
    ap.add_argument("paths", nargs="*", type=Path, help="files or folders (default: the whole project)")
    ap.add_argument("--selftest", action="store_true", help="run the built-in test cases")
    ap.add_argument("-q", "--quiet", action="store_true", help="print findings only")
    args = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    if args.selftest:
        return selftest()
    paths = args.paths or [ROOT]
    for p in paths:
        if not p.exists():
            print(f"error: {p} does not exist", file=sys.stderr)
            return 2
    nfiles, bad_files, total = 0, 0, 0
    for path in iter_py_files(paths):
        nfiles += 1
        try:
            with tokenize.open(path) as fh:           # honours encoding cookies / BOM
                src = fh.read()
        except (OSError, SyntaxError, UnicodeDecodeError) as e:
            print(f"{show_path(path)}:1:1: READ cannot read file: {e}")
            bad_files += 1
            total += 1
            continue
        found = check_source(src)
        if found:
            bad_files += 1
            total += len(found)
            for f in found:
                print(f"{show_path(path)}:{f.line}:{f.col + 1}: {f.code} {f.msg}")
    if not args.quiet:
        mode = "syntax + PEP 701 tokenizer + stdlib" if NEW_TOKENIZER else "syntax + stdlib"
        print(f"\nchecked {nfiles} file(s) for Python 3.10 ({mode}): "
              + (f"{total} finding(s) in {bad_files} file(s)" if total else "no problems found"))
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
