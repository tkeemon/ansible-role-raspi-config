"""Property 19: Only upstream functions are called.

*For all* ``raspi-config nonint`` and ``raspi-config nonint batch`` calls in
``tasks/``, every function name is defined as a shell function (``^name() {``) in
a pinned copy of the trixie Upstream_Script (upstream also writes ``name () {``,
which the test accepts). None of ``do_rgpio``, ``do_pixdub``,
``do_memory_split``, ``do_boot_wait``, or ``get_serial`` appears. No task combines
``ansible.builtin.fail`` with ``ignore_errors: true``. Every module name is fully
qualified, and every ``command`` or ``shell`` task has ``changed_when``.

How the test finds the calls
----------------------------
* Tasks come from ``taskparser.parse_role``. Only ``command``, ``shell``, ``raw``
  and ``script`` tasks execute anything, so only their arguments are read
  (messages in ``fail``/``assert``/``debug`` tasks that name a function are text,
  not calls).
* Three shapes are recognised:

  - a static ``argv`` list (``[raspi-config, nonint, get_ssh]``);
  - a Jinja list literal inside a string (``['raspi-config', 'nonint', 'do_ssh', '0']``),
    as used by the Change_Tasks' ``argv: "{{ noop if check_mode else [...] }}"``;
  - a shell command line (``raspi-config nonint get_can_expand``), including
    scripts stored in task or block ``vars`` and referenced as ``{{ name }}``.
    Referenced variables are resolved through the task vars, the enclosing
    blocks (innermost first) and ``vars/main.yml``.

* ``raspi-config batch f1 f2 ...`` and ``raspi-config nonint batch f1 ...`` call
  every listed function (upstream ``batch()`` runs ``$cmd`` for each argument).

Argument checks (where the design names the codes)
--------------------------------------------------
* Menu codes: a call argument of the form ``B1`` / ``W2`` (a literal, or a value
  of a mapping variable referenced in the call, e.g.
  ``raspi_config__desktop_backend_codes``) must be one of the menu items or case
  labels of that function in the fixture (``"B1 Console"``, ``W1*)``).
* Arity: a call passes no more arguments than the highest positional parameter
  (``$N``) the fixture's function body reads, unless the body forwards ``$@``/``$*``.
  A function that reads no positional parameter takes no arguments.

``do_serial`` is still defined on trixie but only drives whiptail dialogs (it
takes no argument and calls ``do_serial_cons``/``do_serial_hw``), so it is in
the forbidden set too.

The generated input is the choice of call or task (``st.sampled_from``). An
exhaustive companion test runs the same check on every item and lists all
violations at once.

**Validates: Requirements 8.1, 8.2, 8.3**
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Optional

from hypothesis import given

import harness
import strategies
import taskparser

FIXTURE = harness.ROLE_ROOT / "tests" / "unit" / "fixtures" / "raspi-config-trixie"
UPSTREAM_TEXT = FIXTURE.read_text(encoding="utf-8")
UPSTREAM_FUNCTIONS = frozenset(
    re.findall(r"^([A-Za-z_][A-Za-z0-9_]*)\s*\(\)\s*\{", UPSTREAM_TEXT, flags=re.MULTILINE)
)

#: Functions the design forbids (Requirement 8.2), plus the interactive-only do_serial.
FORBIDDEN = ("do_rgpio", "do_pixdub", "do_memory_split", "do_boot_wait", "get_serial", "do_serial")
#: Names that must not appear anywhere in tasks/ (design, Property 19).
FORBIDDEN_TEXT_RE = re.compile(r"\b(" + "|".join(map(re.escape, FORBIDDEN)) + r")\b")

EXEC_MODULES = frozenset({"command", "shell", "raw", "script"})
CHANGED_WHEN_MODULES = frozenset({"command", "shell"})
MENU_CODE_RE = re.compile(r"^[A-Z][0-9]+$")
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
JINJA_NAME_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\b")
SHELL_CALL_RE = re.compile(
    r"(?<![\w'\"-])raspi-config[ \t]+(nonint|batch)((?:[ \t]+[A-Za-z_][A-Za-z0-9_]*)*)"
)

ROLE = taskparser.parse_role()
ROLE_VARS: dict = harness.load_role_vars() or {}


# --------------------------------------------------------------------------
# Upstream function bodies
# --------------------------------------------------------------------------


def _function_bodies(text: str) -> dict[str, str]:
    bodies: dict[str, str] = {}
    lines = text.splitlines()
    i = 0
    head = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*\(\)\s*\{")
    while i < len(lines):
        m = head.match(lines[i])
        if not m:
            i += 1
            continue
        j = i + 1
        while j < len(lines) and not lines[j].startswith("}"):
            j += 1
        bodies[m.group(1)] = "\n".join(lines[i + 1 : j])
        i = j + 1
    return bodies


BODIES = _function_bodies(UPSTREAM_TEXT)


def _max_positional(body: str) -> Optional[int]:
    """Highest ``$N``/``${N}`` read by ``body``; ``None`` when it forwards ``$@``/``$*``."""
    if re.search(r"\$\{?[@*]", body):
        return None
    nums = [int(n) for n in re.findall(r"\$\{?([1-9])\}?", body)]
    return max(nums, default=0)


def _menu_codes(body: str) -> set[str]:
    codes = set(re.findall(r"\"([A-Z][0-9]+)[ \"]", body))
    codes |= set(re.findall(r"^\s*([A-Z][0-9]+)\*?\)", body, flags=re.MULTILINE))
    return codes


# --------------------------------------------------------------------------
# Call extraction
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Call:
    task: str  # task label
    mode: str  # "nonint" or "batch"
    functions: tuple[str, ...]  # one for nonint, one or more for batch
    argc: Optional[int]  # arguments after the function (nonint only), None if unknown
    codes: tuple[str, ...]  # candidate menu codes passed
    source: str  # "argv", "jinja" or "shell"

    def label(self) -> str:
        return f"{self.task} [{self.source}] raspi-config {self.mode} {' '.join(self.functions)}"


def _split_top(text: str) -> list[str]:
    """Split the inside of a Jinja list literal on top-level commas."""
    items, depth, quote, cur = [], 0, None, []
    for ch in text:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "'\"":
            quote = ch
        elif ch in "[({":
            depth += 1
        elif ch in "])}":
            depth -= 1
        elif ch == "," and depth == 0:
            items.append("".join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    if "".join(cur).strip():
        items.append("".join(cur).strip())
    return items


def _literal(item: str) -> Optional[str]:
    m = re.fullmatch(r"'([^']*)'|\"([^\"]*)\"", item.strip())
    return (m.group(1) if m.group(1) is not None else m.group(2)) if m else None


def _mapping_codes(names: Iterable[str], scopes: list[dict]) -> set[str]:
    out: set[str] = set()
    for name in names:
        value = _lookup(name, scopes)
        if isinstance(value, dict):
            out |= {str(v) for v in value.values() if MENU_CODE_RE.match(str(v))}
    return out


def _make_call(task: str, items: list[str], literals: list[Optional[str]], source: str,
               scopes: list[dict]) -> Call:
    """``items``/``literals`` start after ``raspi-config``."""
    mode = literals[0] if literals else None
    rest_items, rest_lits = items[1:], literals[1:]
    if mode == "nonint" and rest_lits and rest_lits[0] == "batch":
        mode, rest_items, rest_lits = "batch", rest_items[1:], rest_lits[1:]
    if mode == "batch":
        fns = tuple(lit if lit is not None else f"<expr:{it}>" for it, lit in zip(rest_items, rest_lits))
        return Call(task, "batch", fns, None, (), source)
    fn = (rest_lits[0] if rest_lits and rest_lits[0] is not None
          else f"<expr:{rest_items[0] if rest_items else ''}>")
    args_items, args_lits = rest_items[1:], rest_lits[1:]
    codes = {lit for lit in args_lits if lit is not None and MENU_CODE_RE.match(lit)}
    for it, lit in zip(args_items, args_lits):
        if lit is None:
            # Quoted literals inside an expression ('B2' if x else 'B1') and
            # values of referenced mapping variables.
            codes |= {q for q in re.findall(r"'([^']*)'|\"[^\"]*\"", it) if MENU_CODE_RE.match(q)}
            codes |= _mapping_codes(JINJA_NAME_RE.findall(it), scopes)
    return Call(task, str(mode), (fn,), len(args_items), tuple(sorted(codes)), source)


def _jinja_calls(task: str, text: str, scopes: list[dict]) -> list[Call]:
    calls = []
    for m in re.finditer(r"\[\s*(['\"])raspi-config\1", text):
        start, depth, i, quote = m.start(), 0, m.start(), None
        while i < len(text):
            ch = text[i]
            if quote:
                quote = None if ch == quote else quote
            elif ch in "'\"":
                quote = ch
            elif ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        items = _split_top(text[start + 1 : i])[1:]  # drop 'raspi-config'
        calls.append(_make_call(task, items, [_literal(x) for x in items], "jinja", scopes))
    return calls


def _shell_calls(task: str, text: str) -> list[Call]:
    calls = []
    for m in SHELL_CALL_RE.finditer(text):
        words = [m.group(1)] + m.group(2).split()
        if not words[1:]:
            calls.append(Call(task, words[0], ("<missing>",), 0, (), "shell"))
            continue
        call = _make_call(task, words, list(words), "shell", [])
        if call.mode == "nonint":
            # Shell arguments after the function name are not tracked here.
            call = Call(task, call.mode, call.functions, None, (), "shell")
        calls.append(call)
    return calls


def _scopes(task: taskparser.ParsedTask) -> list[dict]:
    scopes: list[dict] = []
    if isinstance(task.raw.get("vars"), dict):
        scopes.append(task.raw["vars"])
    for block in reversed(task.block_chain):
        if isinstance(block.raw.get("vars"), dict):
            scopes.append(block.raw["vars"])
    scopes.append(ROLE_VARS)
    return scopes


def _lookup(name: str, scopes: list[dict]) -> Any:
    for scope in scopes:
        if name in scope:
            return scope[name]
    return None


def _strings(value: Any) -> list[str]:
    return [s for s in harness.flatten(value) if isinstance(s, str)]


def calls_of(task: taskparser.ParsedTask) -> list[Call]:
    if task.short_module not in EXEC_MODULES:
        return []
    label = task.label()
    scopes = _scopes(task)
    args = task.args
    calls: list[Call] = []
    argv = task.argv
    if isinstance(argv, list):
        words = [str(w) for w in argv]
        if "raspi-config" in words:
            items = words[words.index("raspi-config") + 1 :]
            lits = [None if "{{" in w else w for w in items]
            calls.append(_make_call(label, items, lits, "argv", scopes))
        texts = [w for w in words if "{{" in w]
    else:
        texts = []
    if isinstance(args, dict):
        for key in ("argv", "cmd", "_raw_params"):
            if isinstance(args.get(key), str):
                texts.append(args[key])
    elif isinstance(args, str):
        texts.append(args)

    seen: set[str] = set()
    queue = list(texts)
    while queue:
        text = str(queue.pop())
        if text in seen:
            continue
        seen.add(text)
        calls += _jinja_calls(label, text, scopes)
        calls += _shell_calls(label, text)
        # Follow referenced variables (scripts stored in task or block vars).
        for expr in re.findall(r"\{\{(.*?)\}\}", text, flags=re.DOTALL):
            for name in JINJA_NAME_RE.findall(expr):
                value = _lookup(name, scopes)
                if value is not None:
                    queue += _strings(value)
    return calls


ALL_CALLS: list[Call] = [c for t in ROLE.tasks for c in calls_of(t)]


# --------------------------------------------------------------------------
# Checks
# --------------------------------------------------------------------------


def call_violations(call: Call) -> list[str]:
    out: list[str] = []
    if call.mode not in ("nonint", "batch"):
        out.append(f"{call.label()}: unknown raspi-config mode {call.mode!r}")
        return out
    if not call.functions:
        out.append(f"{call.label()}: batch call lists no function")
    for fn in call.functions:
        if fn in FORBIDDEN:
            out.append(f"{call.label()}: calls removed/forbidden function {fn}")
        if not IDENT_RE.match(fn):
            out.append(f"{call.label()}: function name {fn!r} is not a literal identifier")
        elif fn not in UPSTREAM_FUNCTIONS:
            out.append(f"{call.label()}: {fn} is not defined in the pinned trixie Upstream_Script")
    if call.mode == "nonint" and call.functions and call.functions[0] in BODIES:
        fn = call.functions[0]
        body = BODIES[fn]
        limit = _max_positional(body)
        if call.argc is not None and limit is not None and call.argc > limit:
            out.append(f"{call.label()}: passes {call.argc} argument(s), {fn} reads at most ${limit}")
        allowed = _menu_codes(body)
        for code in call.codes:
            if code not in allowed:
                out.append(f"{call.label()}: code {code} is not a menu code of {fn} "
                           f"(fixture offers {sorted(allowed)})")
    return out


def _truthy(value: Any) -> bool:
    return value is True or str(value).strip().lower() in ("true", "yes", "1")


def task_violations(task: taskparser.ParsedTask) -> list[str]:
    out: list[str] = []
    module = task.module
    if module is None:
        out.append(f"{task.label()}: no module found")
        return out
    if module.count(".") < 2:
        out.append(f"{task.label()}: module {module!r} is not fully qualified")
    if task.short_module == "fail" and _truthy(task.ignore_errors):
        out.append(f"{task.label()}: combines fail with ignore_errors")
    if task.short_module in CHANGED_WHEN_MODULES and task.changed_when is None:
        out.append(f"{task.label()}: {task.short_module} task without changed_when")
    return out


def _task_files() -> list:
    base = harness.ROLE_ROOT / "tasks"
    return sorted(p for p in base.rglob("*") if p.suffix in (".yml", ".yaml"))


# --------------------------------------------------------------------------
# Sanity: the extractor sees the calls the role makes
# --------------------------------------------------------------------------


def test_fixture_is_pinned_trixie():
    header = UPSTREAM_TEXT.splitlines()[:8]
    assert any("trixie" in line for line in header)
    assert any(re.search(r"commit:\s+[0-9a-f]{40}", line) for line in header)
    assert {"nonint", "batch", "do_ssh", "get_ssh"} <= UPSTREAM_FUNCTIONS
    # Upstream also writes ``name () {`` (space before the parentheses).
    assert {"get_leds", "do_net_names"} <= UPSTREAM_FUNCTIONS


def test_extractor_finds_all_call_shapes():
    sources = {c.source for c in ALL_CALLS}
    assert {"argv", "jinja", "shell"} <= sources, sources
    assert any(c.mode == "batch" for c in ALL_CALLS)
    fns = {fn for c in ALL_CALLS for fn in c.functions}
    # One call of each shape the role is known to use.
    assert {"get_ssh", "do_ssh", "get_can_expand", "get_overlay_conf", "do_wayland"} <= fns, fns


def test_extractor_resolves_menu_codes():
    by_fn = {c.functions[0]: c for c in ALL_CALLS if c.mode == "nonint"}
    assert set(by_fn["do_boot_target"].codes) == {"B1", "B2"}
    assert set(by_fn["do_wayland"].codes) == {"W1", "W2"}


# --------------------------------------------------------------------------
# Property 19
# --------------------------------------------------------------------------


@given(call=strategies.sampled_items(ALL_CALLS))
def test_p19_call_uses_upstream_function(call: Call):
    """**Validates: Requirements 8.1, 8.2, 8.3**"""
    assert call_violations(call) == []


@given(task=strategies.sampled_items(ROLE.tasks))
def test_p19_task_shape(task: taskparser.ParsedTask):
    """**Validates: Requirements 8.1, 8.2, 8.3**"""
    assert task_violations(task) == []


def test_p19_all_calls_exhaustive():
    """**Validates: Requirements 8.1, 8.2, 8.3**"""
    problems = [v for c in ALL_CALLS for v in call_violations(c)]
    assert problems == [], "\n".join(problems)


def test_p19_all_tasks_exhaustive():
    """**Validates: Requirements 8.1, 8.2, 8.3**"""
    problems = [v for t in ROLE.tasks for v in task_violations(t)]
    assert problems == [], "\n".join(problems)


def test_p19_forbidden_names_absent_from_tasks():
    """**Validates: Requirements 8.2, 8.3**"""
    hits = []
    for path in _task_files():
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            m = FORBIDDEN_TEXT_RE.search(line)
            if m:
                hits.append(f"{path.name}:{n}: {m.group(1)}")
    assert hits == [], "\n".join(hits)
