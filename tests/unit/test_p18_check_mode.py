"""Property 18: Check_Tasks are read-only and Change_Tasks are inert in check mode.

For all Check_Tasks and Verify_Tasks, ``changed_when`` is ``false``, ``check_mode``
is ``false``, and the module is in a read-only allowlist (``command`` running a
``get_*`` function or a listed read-only binary, ``slurp``, ``stat``, ``find``,
``getent``, ``package_facts``). A Check_Task is registered before the first
Change_Task of each Option and is the only Check_Task of that Option. For all
Change_Tasks that use ``command``, the rendered ``argv`` equals
``raspi_config__noop_argv`` when ``ansible_check_mode`` is true and the real call
otherwise.

Tasks are classified by their registered names (design, "Registered variables"):
``raspi_config__check_*`` is a Check_Task, ``raspi_config__change_*`` a
Change_Task and ``raspi_config__verify_*`` a Verify_Task. The test covers
``preflight.yml`` and the six Submenu_Files. Preflight tasks are held to the
same read-only rule (Requirement 1.9).

Change_Tasks that use a module with native check-mode support are allowed by
Requirement 2.1 and are listed in ``NATIVE_CHECK_MODE``. They must not set
``check_mode: false``, so Ansible's own check mode keeps them from acting.

**Validates: Requirements 1.9, 2.1, 2.2, 2.6**
"""
from __future__ import annotations

import re
from typing import Any, Callable, Optional

import pytest
from hypothesis import given, strategies as st

import harness
import strategies
import taskparser

ROLE = taskparser.parse_role()
ROLE_VARS = harness.load_role_vars()
OPTIONS: dict = dict(ROLE_VARS.get("raspi_config__options") or {})
NOOP_ARGV = [str(a) for a in ROLE_VARS.get("raspi_config__noop_argv", [])]

PREFLIGHT_FILE = "preflight.yml"
SUBMENU_FILES = (
    "system.yml",
    "display.yml",
    "interface.yml",
    "performance.yml",
    "localization.yml",
    "advanced.yml",
)
SCOPE = (PREFLIGHT_FILE,) + SUBMENU_FILES

CHECK_PREFIX = "raspi_config__check_"
CHANGE_PREFIX = "raspi_config__change_"
VERIFY_PREFIX = "raspi_config__verify_"

#: Modules that only read from the Target_Host (design, Property 18).
READ_ONLY_MODULES = frozenset({"command", "shell", "slurp", "stat", "find", "getent", "package_facts", "setup"})

#: Modules that never touch the Target_Host (control flow and messages).
INERT_MODULES = frozenset({"assert", "fail", "debug", "set_fact", "meta"})

#: Change_Tasks with a module that supports check mode natively (Requirement 2.1).
#: Keyed by registered name; the value is the expected module.
NATIVE_CHECK_MODE: dict[str, str] = {
    # S3: ansible.builtin.user compares the password hash itself and honours check mode.
    "raspi_config__change_password": "ansible.builtin.user",
    # S6: installs lightdm when desktop auto login needs it; apt honours check mode.
    "raspi_config__install_lightdm": "ansible.builtin.apt",
}

#: Write operations that may not appear in a Check_Task shell script.
FORBIDDEN_SCRIPT = [
    (re.compile(r"\bdo_[a-z0-9_]+"), "calls a raspi-config do_* function"),
    (re.compile(r"(?<![0-9&<>])>{1,2}\s*(?!&)[^\s&]"), "redirects output to a file"),
    (re.compile(r"\b(rm|mv|cp|tee|dd|mkfs\S*|truncate|touch|install|ln|chmod|chown|growpart|resize2fs)\b"),
     "runs a command that writes files"),
    (re.compile(r"\bsed\s+-i"), "edits a file in place"),
    (re.compile(r"\bsystemctl\s+(?!is-active|is-enabled|show|status)\S+"), "changes a service"),
    (re.compile(r"\bnmcli\b(?![^\n|)]*\bconnection\s+show\b)"), "runs nmcli other than 'connection show'"),
    (re.compile(r"\bparted\b(?![^\n|)]*\bprint\b)"), "runs parted other than 'print'"),
    (re.compile(r"\bparted\b[^\n|)]*\b(resizepart|mkpart|rm|mklabel|set)\b"), "modifies a partition table"),
]

#: perl one-liner allowed in the S3 Check_Task: verifies a hash, writes nothing.
PERL_CRYPT_CHECK = re.compile(r"^exit\(crypt\(\$ENV\{\w+\}, \$ENV\{\w+\}\) eq \$ENV\{\w+\} \? 0 : 1\)$")


def _in_scope(task: taskparser.ParsedTask) -> bool:
    return task.file in SCOPE


def _kind(task: taskparser.ParsedTask) -> Optional[str]:
    reg = task.register or ""
    if reg.startswith(CHECK_PREFIX):
        return "check"
    if reg.startswith(CHANGE_PREFIX) or reg in NATIVE_CHECK_MODE:
        return "change"
    if reg.startswith(VERIFY_PREFIX):
        return "verify"
    return None


TASKS = [t for t in ROLE if _in_scope(t)]
CHECK_TASKS = [t for t in TASKS if _kind(t) == "check"]
VERIFY_TASKS = [t for t in TASKS if _kind(t) == "verify"]
CHANGE_TASKS = [t for t in TASKS if _kind(t) == "change"]
COMMAND_CHANGE_TASKS = [t for t in CHANGE_TASKS if t.register not in NATIVE_CHECK_MODE]
PREFLIGHT_TASKS = [t for t in TASKS if t.file == PREFLIGHT_FILE]


def _id(task: taskparser.ParsedTask) -> str:
    return f"{task.file}:{task.register or task.name}"


def _params(tasks: list) -> list:
    return [pytest.param(t, id=_id(t)) for t in tasks]


def _scoped_vars(task: taskparser.ParsedTask) -> dict:
    """``vars`` of the enclosing blocks and the task itself (inner wins)."""
    merged: dict = {}
    for block in task.block_chain:
        merged.update(block.raw.get("vars") or {})
    merged.update(task.raw.get("vars") or {})
    return merged


# --------------------------------------------------------------------------
# Read-only rules
# --------------------------------------------------------------------------


def _read_only_argv_problem(argv: Any) -> Optional[str]:
    """``None`` when ``argv`` is a read-only command, else the reason it is not."""
    if not isinstance(argv, (list, tuple)) or not argv:
        return f"argv must be a literal list so the command is known statically, got {argv!r}"
    words = [str(a) for a in argv]
    binary = words[0]
    if binary == "raspi-config":
        rest = words[1:]
        if rest[:1] == ["nonint"]:
            rest = rest[1:]
        if rest[:1] == ["batch"]:
            functions = rest[1:]
            if not functions:
                return "raspi-config batch without functions"
            bad = [f for f in functions if not f.startswith("get_")]
            return f"batch calls non-get functions {bad}" if bad else None
        if not rest or not rest[0].startswith("get_"):
            return f"raspi-config call is not a get_* function: {words}"
        return None
    if binary == "systemctl":
        return None if words[1:2] in (["is-active"], ["is-enabled"], ["show"], ["status"]) else \
            f"systemctl {words[1:2]} is not a read-only verb"
    if binary == "getent":
        return None
    if binary == "perl":
        if words[1:2] == ["-e"] and len(words) == 3 and PERL_CRYPT_CHECK.match(words[2]):
            return None
        return f"perl script is not the allowlisted crypt check: {words[1:]}"
    if binary == "sh" and words[1:] == ["-c", "command -v raspi-config"]:
        return None
    return f"binary {binary!r} is not in the read-only allowlist"


def _script_problems(script: str) -> list[str]:
    problems = [why for pattern, why in FORBIDDEN_SCRIPT if pattern.search(script)]
    for call in re.findall(r"raspi-config\s+([^\n)|;]*)", script):
        functions = [w for w in call.split() if w not in ("nonint", "batch")]
        if not functions or not all(f.startswith("get_") for f in functions):
            problems.append(f"raspi-config call is not get_*: {call.strip()!r}")
    return problems


def _shell_script(task: taskparser.ParsedTask) -> str:
    """The shell script text, with a ``{{ var }}`` reference resolved from scoped vars."""
    args = task.args
    raw = args.get("_raw_params") if isinstance(args, dict) else args
    raw = str(raw or "")
    match = re.fullmatch(r"\s*\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}\s*", raw)
    if match:
        scoped = _scoped_vars(task)
        assert match.group(1) in scoped, f"{task.label()}: script variable {match.group(1)} not found in block vars"
        return str(scoped[match.group(1)])
    return raw


def _assert_read_only(task: taskparser.ParsedTask) -> None:
    module = task.short_module
    assert module in READ_ONLY_MODULES, f"{task.label()}: module {task.module} is not read-only"
    if module == "command":
        problem = _read_only_argv_problem(task.argv)
        assert problem is None, f"{task.label()}: {problem}"
    elif module == "shell":
        problems = _script_problems(_shell_script(task))
        assert not problems, f"{task.label()}: shell script {problems}"
    assert not task.notify, f"{task.label()}: read-only task notifies {task.notify}"


@pytest.mark.parametrize("task", _params(CHECK_TASKS + VERIFY_TASKS))
def test_check_and_verify_tasks_are_read_only(task: taskparser.ParsedTask) -> None:
    """Check_Tasks and Verify_Tasks: read-only module, ``changed_when: false``, ``check_mode: false``."""
    _assert_read_only(task)
    assert task.changed_when is False, (
        f"{task.label()}: changed_when is {task.changed_when!r}, must be false (Requirement 2.2)"
    )
    assert task.check_mode is False, (
        f"{task.label()}: check_mode is {task.check_mode!r}, must be false so it runs in check mode (Requirement 2.6)"
    )


@pytest.mark.parametrize("task", _params(PREFLIGHT_TASKS))
def test_preflight_tasks_are_read_only(task: taskparser.ParsedTask) -> None:
    """Preflight makes no change and runs in check mode (Requirement 1.9)."""
    module = task.short_module
    assert module in READ_ONLY_MODULES | INERT_MODULES, f"{task.label()}: module {task.module} may change the host"
    if module in READ_ONLY_MODULES:
        _assert_read_only(task)
    if module in ("command", "shell"):
        assert task.changed_when is False, f"{task.label()}: changed_when must be false"
        assert task.check_mode is False, f"{task.label()}: check_mode must be false so it runs in check mode"
    else:
        assert task.check_mode is not True, f"{task.label()}: check_mode: true would hide the reading"


@pytest.mark.parametrize("task", _params([t for t in TASKS if t.file in SUBMENU_FILES]))
def test_every_submenu_task_is_classified(task: taskparser.ParsedTask) -> None:
    """Every Submenu_File task is a Check, Change or Verify task, or touches nothing."""
    if _kind(task) is not None:
        return
    assert task.short_module in INERT_MODULES, (
        f"{task.label()}: module {task.module} is not a Check/Change/Verify task and not inert; "
        "register it under the naming convention or list it in NATIVE_CHECK_MODE"
    )


# --------------------------------------------------------------------------
# Check_Task placement
# --------------------------------------------------------------------------


def _option_block(task: taskparser.ParsedTask) -> Optional[taskparser.ParsedBlock]:
    chain = task.block_chain
    return chain[0] if chain else None


@pytest.mark.parametrize("task", _params(COMMAND_CHANGE_TASKS))
def test_check_task_precedes_change_task(task: taskparser.ParsedTask) -> None:
    """The Option block reads state before its first Change_Task (Requirement 2.1)."""
    block = _option_block(task)
    assert block is not None, f"{task.label()}: Change_Task is not inside an Option block"
    changes = [t for t in block.tasks if _kind(t) == "change"]
    first_change = min(t.index for t in changes)
    checks = [t for t in block.tasks if _kind(t) == "check"]
    assert checks, f"{task.label()}: Option block {block.name!r} has no Check_Task"
    late = [_id(t) for t in checks if t.index > first_change]
    assert not late, f"Option block {block.name!r}: Check_Tasks {late} run after the first Change_Task"
    assert all(t.section == "block" for t in checks), f"Option block {block.name!r}: Check_Task outside 'block'"


def test_each_check_register_is_unique() -> None:
    """Each ``raspi_config__check_*`` name is registered by exactly one task."""
    seen: dict[str, list[str]] = {}
    for t in CHECK_TASKS:
        seen.setdefault(t.register, []).append(t.label())
    dupes = {k: v for k, v in seen.items() if len(v) > 1}
    assert not dupes, f"Check_Task names registered more than once: {dupes}"


# --------------------------------------------------------------------------
# Change_Tasks: static shape
# --------------------------------------------------------------------------


@pytest.mark.parametrize("task", _params(COMMAND_CHANGE_TASKS))
def test_command_change_task_shape(task: taskparser.ParsedTask) -> None:
    """``command`` with a templated argv, ``check_mode: false`` and ``changed_when: true``."""
    assert task.short_module == "command", f"{task.label()}: Change_Task uses {task.module}, expected command"
    assert isinstance(task.argv, str) and "raspi_config__noop_argv" in task.argv and "ansible_check_mode" in task.argv, (
        f"{task.label()}: argv must choose raspi_config__noop_argv under ansible_check_mode"
    )
    assert task.check_mode is False, (
        f"{task.label()}: check_mode must be false so the no-op argv reports changed (Requirement 2.6)"
    )
    assert task.changed_when is True, f"{task.label()}: changed_when must be true"


@pytest.mark.parametrize("register", sorted(NATIVE_CHECK_MODE))
def test_native_check_mode_exceptions(register: str) -> None:
    """Listed native-module Change_Tasks keep Ansible's own check mode."""
    found = [t for t in TASKS if t.register == register]
    if not found:
        pytest.skip(f"{register} is not implemented")
    for t in found:
        assert t.module == NATIVE_CHECK_MODE[register], f"{t.label()}: module {t.module}"
        assert t.check_mode is not False, f"{t.label()}: check_mode: false would make it act in check mode"


@pytest.mark.parametrize("task", _params(VERIFY_TASKS))
def test_verify_tasks_skip_in_check_mode(task: taskparser.ParsedTask) -> None:
    """Some own ``when`` condition of a Verify_Task is false in check mode."""
    mode_conditions = [c for c in task.when if "ansible_check_mode" in str(c)]
    assert mode_conditions, f"{task.label()}: Verify_Task has no ansible_check_mode condition"
    templar = harness.make_templar(harness.build_variables({"ansible_check_mode": True}))
    assert not harness.render_when(templar, mode_conditions), (
        f"{task.label()}: Verify_Task runs in check mode"
    )
    templar = harness.make_templar(harness.build_variables({"ansible_check_mode": False}))
    assert harness.render_when(templar, mode_conditions), f"{task.label()}: Verify_Task never runs outside check mode"


# --------------------------------------------------------------------------
# Change_Tasks: rendered argv
# --------------------------------------------------------------------------

#: Argument text: anything argv can carry, without template delimiters (the
#: harness marks inputs as trusted templates).
_TEXT = st.text(st.characters(blacklist_categories=("Cs",), blacklist_characters="{}"), max_size=24)

#: Per-variable input strategies for the values Change_Task argv templates read.
INPUTS: dict[str, st.SearchStrategy] = {
    "raspi_config_hostname": st.one_of(strategies.hostnames(), _TEXT),
    "raspi_config_wifi_ssid": st.one_of(strategies.ssids(), _TEXT).filter(lambda s: "{" not in s and "}" not in s),
    "raspi_config_wifi_password": st.one_of(strategies.psks(), _TEXT).filter(lambda s: "{" not in s and "}" not in s),
    "raspi_config_boot_behavior": st.one_of(st.sampled_from(["console", "desktop"]), _TEXT),
    "raspi_config_enable_console_autologin": st.booleans(),
    "raspi_config_vnc_resolution": st.one_of(
        st.sampled_from([v for v in (ROLE_VARS.get("raspi_config__enums") or {}).get("raspi_config_vnc_resolution", []) if v]
                        or ["1920x1080"]),
        _TEXT,
    ),
    "raspi_config_overclock_settings": st.one_of(st.sampled_from(["None", "Modest", "High", "Turbo"]), _TEXT),
    "raspi_config_gpio_fan_pin": st.integers(2, 27),
    "raspi_config_gpio_fan_temp": st.integers(60, 120),
    "raspi_config_locale": st.one_of(st.sampled_from(["en_GB.UTF-8", "de_DE.UTF-8", "C.UTF-8"]), _TEXT),
    "raspi_config_time_zone": st.one_of(st.sampled_from(["Europe/London", "America/New_York", "UTC"]), _TEXT),
    "raspi_config_wifi_country": st.one_of(st.sampled_from(["GB", "US", "DE"]), _TEXT),
    "raspi_config_desktop_backend": st.sampled_from(["x11", "labwc"]),
    # Registered and gathered state read by the S6 code expressions.
    "raspi_config__check_console_autologin_desktop": st.sampled_from(["0", "1", " 1\n"]).map(lambda s: {"stdout": s, "rc": 0}),
    "ansible_facts": st.sampled_from([{}, {"packages": {}}, {"packages": {"lightdm": [{"version": "1"}]}}]),
}


def _desktop_now(i: dict) -> int:
    """Current desktop auto login part as S6a computes it."""
    lightdm = "lightdm" in (i["ansible_facts"].get("packages") or {})
    true_output = str((OPTIONS.get("desktop_autologin") or {}).get("true_output", "0"))
    return 1 if lightdm and i["raspi_config__check_console_autologin_desktop"]["stdout"].strip() == true_output else 0


def _flag(value: str) -> Callable[[dict], list[str]]:
    return lambda i: [value]


#: Expected argv tail after ``raspi-config nonint`` in normal mode.
EXPECTED: dict[str, Callable[[dict], list[str]]] = {
    "raspi_config__change_wifi": lambda i: ["do_wifi_ssid_passphrase", str(i["raspi_config_wifi_ssid"]),
                                            str(i["raspi_config_wifi_password"])],
    "raspi_config__change_hostname": lambda i: ["do_hostname", str(i["raspi_config_hostname"])],
    "raspi_config__change_boot_behavior": lambda i: [
        "do_boot_target", "B2" if i["raspi_config_boot_behavior"] == "desktop" else "B1"],
    "raspi_config__change_console_autologin_enable": lambda i: ["do_autologin", str(1 + 2 * _desktop_now(i))],
    "raspi_config__change_console_autologin_disable": lambda i: ["do_autologin", str(0 + 2 * _desktop_now(i))],
    "raspi_config__change_desktop_autologin_enable": lambda i: [
        "do_autologin", str(int(i["raspi_config_enable_console_autologin"]) + 2)],
    "raspi_config__change_desktop_autologin_disable": lambda i: [
        "do_autologin", str(int(i["raspi_config_enable_console_autologin"]))],
    "raspi_config__change_vnc_resolution": lambda i: ["do_vnc_resolution", str(i["raspi_config_vnc_resolution"])],
    "raspi_config__change_overclock": lambda i: ["do_overclock", str(i["raspi_config_overclock_settings"])],
    "raspi_config__change_fan_enable": lambda i: ["do_fan", "0", str(i["raspi_config_gpio_fan_pin"]),
                                                  str(i["raspi_config_gpio_fan_temp"])],
    "raspi_config__change_fan_disable": lambda i: ["do_fan", "1"],
    "raspi_config__change_locale": lambda i: ["do_change_locale", str(i["raspi_config_locale"])],
    "raspi_config__change_time_zone": lambda i: ["do_change_timezone", str(i["raspi_config_time_zone"])],
    "raspi_config__change_wifi_country": lambda i: ["do_wifi_country", str(i["raspi_config_wifi_country"])],
    "raspi_config__change_expand_filesystem_enable": lambda i: ["do_expand_rootfs"],
    "raspi_config__change_desktop_backend": lambda i: [
        "do_wayland", {"x11": "W1", "labwc": "W2"}[i["raspi_config_desktop_backend"]]],
}

#: Boolean Options whose Change_Tasks call ``do_<fn> 0`` to enable and ``1`` to disable.
_BOOLEAN_FUNCTIONS = {
    "splash_screen": "do_boot_splash",
    "power_led": "do_leds",
    "screen_blanking": "do_blanking",
    "composite": "do_composite",
    "ssh": "do_ssh",
    "vnc": "do_vnc",
    "spi": "do_spi",
    "i2c": "do_i2c",
    "serial_console": "do_serial_cons",
    "serial_hardware": "do_serial_hw",
    "one_wire": "do_onewire",
    "overlayfs": "do_overlayfs",
    "net_names": "do_net_names",
}
for _opt, _fn in _BOOLEAN_FUNCTIONS.items():
    EXPECTED[f"{CHANGE_PREFIX}{_opt}_enable"] = (lambda fn: lambda i: [fn, "0"])(_fn)
    EXPECTED[f"{CHANGE_PREFIX}{_opt}_disable"] = (lambda fn: lambda i: [fn, "1"])(_fn)


_INPUT_STRATEGY = st.fixed_dictionaries(INPUTS)


@pytest.mark.parametrize("task", _params(COMMAND_CHANGE_TASKS))
@given(inputs=_INPUT_STRATEGY)
@harness.pbt_settings
def test_change_argv_is_noop_in_check_mode(task: taskparser.ParsedTask, inputs: dict) -> None:
    """Rendered argv is the no-op in check mode and the real ``do_*`` call otherwise."""
    variables = dict(_scoped_vars(task))
    variables.update(inputs)

    check = harness.render_argv(harness.make_templar(harness.build_variables(dict(variables, ansible_check_mode=True))),
                                task)
    assert NOOP_ARGV and check == NOOP_ARGV, f"{task.label()}: check-mode argv {check!r} != {NOOP_ARGV!r}"

    real = harness.render_argv(harness.make_templar(harness.build_variables(dict(variables, ansible_check_mode=False))),
                               task)
    assert real != NOOP_ARGV, f"{task.label()}: argv is the no-op outside check mode"
    assert real[:2] == ["raspi-config", "nonint"], f"{task.label()}: real argv {real!r}"
    assert len(real) >= 3 and real[2].startswith("do_"), f"{task.label()}: real argv {real!r} calls no do_* function"
    expected = EXPECTED.get(task.register)
    if expected is not None:
        assert real[2:] == expected(inputs), f"{task.label()}: real argv {real!r}, expected tail {expected(inputs)!r}"
