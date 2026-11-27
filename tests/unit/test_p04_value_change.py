"""Property 4: Change decision for value Options.

For any non-boolean Option with a single Change_Task (S4, S5, S9, D3, D6, D7,
I2, P1, L1 to L4, A7, A11), any Current_State value the Check_Task can produce,
and any accepted desired value, the Change_Task's ``when`` evaluates to true if
and only if the Current_State differs from the desired value by exact,
case-sensitive comparison.

The value Options are discovered in the parsed task files: every top-level
block of an Option file with exactly one Change_Task (a task registering
``raspi_config__change_*`` without an ``_enable`` / ``_disable`` suffix). Each
one is matched to a case generator below, written from the design's Option
tables and the Upstream_Script, not from the role's expressions. A generator
builds the registered Check_Task results (``stdout``, ``rc``, ``content``,
``stat``) for a Current_State, together with the desired Role_Variable value.
The test then renders, with Ansible's own templating engine and the block
``vars``:

* the block ``when`` with the Role_Variable set to ``""`` (Options that accept
  the Unmanaged_Value): false, so nothing of the Option runs;
* the Change_Task's effective ``when`` (enclosing blocks plus its own): true
  exactly when the Current_State differs from the desired state;
* the Change_Task's ``argv``: ``raspi-config nonint <function> <value>`` with
  the desired (mapped) value as one separate element.

A value Option added later that has no generator here is still tested when its
Change_Task has the plain shape ``(<check>.stdout | trim) != <variable>`` and
passes the variable as an argv element (``test_generic_value_option``). Any
other unknown value Option makes ``test_every_value_option_is_covered`` fail,
so it cannot go untested silently.

Options handled elsewhere (not by this file):

* S1 Wireless LAN: the decision is the match/no-match output of the no_log
  check script, not a value comparison (Properties 2 and 9, task 10.x tests).
* S3 Password: the decision is crypt verification of a secret, with the
  ``user`` module as Change_Task (Property 31 / secret handling tests).

A7 session-name mapping is tested in depth by ``test_p30_desktop_backend.py``
(Property 30); here A7 only uses the documented ``user-session=`` line format.

**Validates: Requirements 2.3, 2.4, 9.8, 10.3, 11.4, 12.3, 12.6, 12.7, 15.1, 15.2, 15.3, 15.4, 16.5, 16.6**
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import pytest
from hypothesis import given
from hypothesis import strategies as st

import harness
import strategies

# Files that hold Options (the others run checks, validation and messages).
OPTION_FILES = ("system.yml", "display.yml", "interface.yml", "performance.yml", "localization.yml", "advanced.yml")
CHANGE_PREFIX = "raspi_config__change_"

ROLE_VARS = harness.load_role_vars()
ENUMS: dict = ROLE_VARS.get("raspi_config__enums", {}) or {}
OVERCLOCK_PROFILES: dict = ROLE_VARS.get("raspi_config__overclock_profiles", {}) or {}

#: Single-Change_Task Options whose decision is not a value comparison.
NOT_VALUE_OPTIONS = {
    "raspi_config__change_wifi": "S1: match/no-match output of the no_log check script (Properties 2, 9)",
    "raspi_config__change_password": "S3: crypt verification of a secret, user module (secret handling tests)",
}

_JINJA = ("{{", "}}", "{%", "%}", "{#", "#}")


def no_jinja(s: str) -> bool:
    return not any(d in s for d in _JINJA)


def b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def case_variants(value: str) -> list[str]:
    """Case variants of ``value`` that differ from it (empty for caseless strings)."""
    out = {value.swapcase(), value.upper(), value.lower(), value.capitalize()}
    out.discard(value)
    return sorted(out)


def near(desired: str, other: st.SearchStrategy) -> st.SearchStrategy:
    """Current values: equal to ``desired``, a case variant of it, or another value."""
    options = [st.just(desired), other]
    variants = case_variants(desired)
    if variants:
        options.append(st.sampled_from(variants))
    return st.one_of(*options)


# --------------------------------------------------------------------------
# Cases
# --------------------------------------------------------------------------


@dataclass
class Case:
    """One generated host state and desired value."""

    inputs: dict  # Role_Variable, registered Check_Task results, gate facts
    current: Optional[str]  # Current_State in the desired-value domain (None = unset)
    desired: str  # desired state in the same domain
    argv_value: str  # value the Change_Task must pass to the function


@dataclass
class Spec:
    code: str
    variable: str
    function: str
    cases: Callable[[], st.SearchStrategy]
    #: True when the Option accepts ``""`` (block skipped for it).
    unmanaged: bool = False
    #: Extra inputs needed to render the block ``when`` with ``""``.
    skip_inputs: dict = field(default_factory=dict)


# S4 Hostname: get_hostname prints /etc/hostname with white space removed.
_HOST_CHARS = "abcdefxyzABCXYZ0189-._"


@st.composite
def s4_cases(draw) -> Case:
    desired = draw(strategies.hostnames().filter(
        lambda s: bool(re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?", s))))
    current = draw(near(desired, st.text(alphabet=_HOST_CHARS, max_size=20)))
    stdout = current + draw(st.sampled_from(["", "\n"]))
    return Case(
        inputs={"raspi_config_hostname": desired,
                "raspi_config__check_hostname": {"rc": 0, "stdout": stdout}},
        current=current, desired=desired, argv_value=desired,
    )


# S5 Boot: get_boot_cli prints 0 (console) or 1 (desktop); do_boot_target
# takes B1 (Console) or B2 (Desktop) in the Upstream_Script menu.
S5_STATE = {"0": "console", "1": "desktop"}
S5_CODE = {"console": "B1", "desktop": "B2"}


@st.composite
def s5_cases(draw) -> Case:
    desired = draw(st.sampled_from(sorted(S5_CODE)))
    out = draw(st.sampled_from(sorted(S5_STATE)))
    return Case(
        inputs={"raspi_config_boot_behavior": desired,
                "raspi_config__check_boot_behavior": {"rc": 0, "stdout": out + draw(st.sampled_from(["", "\n"]))}},
        current=S5_STATE[out], desired=desired, argv_value=S5_CODE[desired],
    )


# D3 VNC Resolution: get_vnc_resolution prints the WxH string ("" without file).
D3_ACCEPTED = [v for v in ENUMS.get("raspi_config_vnc_resolution", []) if v != ""]


@st.composite
def d3_cases(draw) -> Case:
    desired = draw(st.sampled_from(D3_ACCEPTED))
    other = st.one_of(st.sampled_from(D3_ACCEPTED + [""]),
                      st.text(alphabet="0123456789xX", max_size=10))
    current = draw(near(desired, other))
    return Case(
        inputs={"raspi_config_vnc_resolution": desired,
                "raspi_config__check_vnc_resolution": {"rc": 0, "stdout": current + draw(st.sampled_from(["", "\n"]))}},
        current=current, desired=desired, argv_value=desired,
    )


# P1 Overclock: get_config_var arm_freq prints the frequency, 0 when absent.
# Current profile = the key whose arm_freq matches; 0 -> None (design table).
def p1_profile(model: int, out: str) -> str:
    if out == "0":
        return "None"
    matches = [k for k, v in OVERCLOCK_PROFILES[model].items() if str(v) == out]
    assert len(matches) == 1, f"arm_freq {out} is ambiguous on Pi_Model {model}"
    return matches[0]


@st.composite
def p1_cases(draw) -> Case:
    model = draw(st.sampled_from(sorted(OVERCLOCK_PROFILES)))
    desired = draw(st.sampled_from(["None"] + sorted(OVERCLOCK_PROFILES[model])))
    out = draw(st.sampled_from(["0"] + sorted(str(v) for v in OVERCLOCK_PROFILES[model].values())))
    return Case(
        inputs={"raspi_config_overclock_settings": desired,
                "raspi_config__pi_model": model,
                "raspi_config__board_type": draw(strategies.board_types()),
                "raspi_config__check_overclock": {"rc": 0, "stdout": out + draw(st.sampled_from(["", "\n"]))}},
        current=p1_profile(model, out), desired=desired, argv_value=desired,
    )


# L1 Locale: LANG from /etc/default/locale, LANG=<v> or LANG="<v>"; absent -> none.
_LANG = st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=2, max_size=3)
_REGION = st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZ", min_size=2, max_size=2)
_CHARSET = st.sampled_from(["UTF-8", "ISO-8859-1", "ISO-8859-15", "EUC-JP", "utf8"])
locales = st.one_of(
    st.builds(lambda l, r, c: f"{l}_{r}.{c}", _LANG, _REGION, _CHARSET),
    st.builds(lambda l, r: f"{l}_{r}", _LANG, _REGION),
    st.sampled_from(["C.UTF-8", "C", "POSIX", "en_GB.UTF-8", "de_DE@euro"]),
)
_OTHER_KEYS = st.sampled_from(["LANGUAGE", "LC_ALL", "LC_CTYPE", "LANGX", "XLANG"])


@st.composite
def l1_cases(draw) -> Case:
    desired = draw(locales)
    current = draw(st.one_of(st.none(), st.just(""), near(desired, locales)))
    lines = [f"{draw(_OTHER_KEYS)}={draw(locales)}" for _ in range(draw(st.integers(0, 3)))]
    lines += ["# LANG=" + draw(locales)] if draw(st.booleans()) else []
    if current is not None:
        quoted = draw(st.booleans())
        lines.insert(draw(st.integers(0, len(lines))), f'LANG="{current}"' if quoted else f"LANG={current}")
    content = "\n".join(lines) + ("\n" if draw(st.booleans()) else "")
    return Case(
        inputs={"raspi_config_locale": desired,
                "raspi_config__check_locale": {"content": b64(content), "encoding": "base64"}},
        current=current, desired=desired, argv_value=desired,
    )


# L2 Time zone: /etc/localtime symlink target with the zoneinfo prefix removed,
# else the first line of /etc/timezone (C9).
_ZPART = st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_-+0123456789", min_size=1, max_size=10)
zones = st.one_of(
    st.builds(lambda a, b: f"{a}/{b}", _ZPART, _ZPART),
    st.builds(lambda a, b, c: f"{a}/{b}/{c}", _ZPART, _ZPART, _ZPART),
    st.sampled_from(["UTC", "Europe/London", "America/Argentina/Buenos_Aires", "Etc/GMT+5"]),
)


@st.composite
def l2_cases(draw) -> Case:
    desired = draw(zones)
    current = draw(near(desired, zones))
    if draw(st.booleans()):
        prefix = draw(st.sampled_from(["/usr/share/zoneinfo/", "../usr/share/zoneinfo/"]))
        localtime = {"stat": {"exists": True, "islnk": True, "lnk_target": prefix + current}}
        timezone = {"skipped": True, "changed": False}
    else:
        localtime = draw(st.sampled_from([{"stat": {"exists": False}},
                                          {"stat": {"exists": True, "islnk": False}}]))
        rest = "".join("\n" + draw(zones) for _ in range(draw(st.integers(0, 2))))
        timezone = {"content": b64(current + rest + "\n"), "encoding": "base64"}
    return Case(
        inputs={"raspi_config_time_zone": desired,
                "raspi_config__check_localtime": localtime,
                "raspi_config__check_timezone": timezone},
        current=current, desired=desired, argv_value=desired,
    )


# L4 WLAN country: rc 0 -> code; rc 1 with empty output -> unset (C9b).
countries = st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZ", min_size=2, max_size=2)


@st.composite
def l4_cases(draw) -> Case:
    desired = draw(countries)
    if draw(st.integers(0, 4)) == 0:
        result, current = {"rc": 1, "stdout": "", "stderr": ""}, None
    else:
        current = draw(near(desired, countries))
        result = {"rc": 0, "stdout": current + draw(st.sampled_from(["", "\n"])), "stderr": ""}
    return Case(
        inputs={"raspi_config_wifi_country": desired, "raspi_config__check_wifi_country": result},
        current=current, desired=desired, argv_value=desired,
    )


# A7 Wayland: do_wayland writes user-session=<name>; the name is rpd-x /
# rpd-labwc when either rpd session file exists, else LXDE-pi-x / LXDE-pi-labwc.
A7_RPD = ["/usr/share/xsessions/rpd-x.desktop", "/usr/share/wayland-sessions/rpd-labwc.desktop"]
A7_CODE = {"x11": "W1", "labwc": "W2"}
_A7_NAMES = ["rpd-x", "rpd-labwc", "LXDE-pi-x", "LXDE-pi-labwc", "RPD-X", "lxde-pi-labwc", "openbox"]


def a7_expected(backend: str, present: list[str]) -> str:
    rpd = any(p in present for p in A7_RPD)
    if backend == "x11":
        return "rpd-x" if rpd else "LXDE-pi-x"
    return "rpd-labwc" if rpd else "LXDE-pi-labwc"


@st.composite
def a7_cases(draw) -> Case:
    backend = draw(st.sampled_from(sorted(A7_CODE)))
    present = draw(st.lists(st.sampled_from(A7_RPD), unique=True))
    desired = a7_expected(backend, present)
    current = draw(st.one_of(st.none(), near(desired, st.sampled_from(_A7_NAMES))))
    lines = ["[Seat:*]", "greeter-session=pi-greeter"]
    if draw(st.booleans()):
        lines.append("#user-session=" + draw(st.sampled_from(_A7_NAMES)))
    if current is not None:
        lines.append("user-session=" + current)
    content = "\n".join(lines) + "\n"
    return Case(
        inputs={"raspi_config_desktop_backend": backend,
                "raspi_config__check_desktop_backend_lightdm": {"stat": {"exists": True}},
                "raspi_config__check_desktop_backend_sessions": {"files": [{"path": p} for p in present]},
                "raspi_config__check_desktop_backend": {"content": b64(content), "encoding": "base64"},
                "raspi_config__user_env": {"SUDO_USER": "pi", "SUDO_UID": "1000"}},
        current=current, desired=desired, argv_value=A7_CODE[backend],
    )


#: Change_Task register -> Spec.
SPECS: dict[str, Spec] = {
    "raspi_config__change_hostname": Spec("S4", "raspi_config_hostname", "do_hostname", s4_cases),
    "raspi_config__change_boot_behavior": Spec("S5", "raspi_config_boot_behavior", "do_boot_target", s5_cases),
    "raspi_config__change_vnc_resolution": Spec("D3", "raspi_config_vnc_resolution", "do_vnc_resolution",
                                                d3_cases, unmanaged=True),
    "raspi_config__change_overclock": Spec("P1", "raspi_config_overclock_settings", "do_overclock", p1_cases),
    "raspi_config__change_locale": Spec("L1", "raspi_config_locale", "do_change_locale", l1_cases, unmanaged=True),
    "raspi_config__change_time_zone": Spec("L2", "raspi_config_time_zone", "do_change_timezone", l2_cases,
                                           unmanaged=True),
    "raspi_config__change_wifi_country": Spec("L4", "raspi_config_wifi_country", "do_wifi_country", l4_cases,
                                              unmanaged=True),
    "raspi_config__change_desktop_backend": Spec(
        "A7", "raspi_config_desktop_backend", "do_wayland", a7_cases,
        skip_inputs={"raspi_config__check_desktop_backend_lightdm": {"stat": {"exists": True}}}),
}


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------


def _top_block(task):
    chain = task.block_chain
    return chain[0] if chain else None


def discover_value_changes(parsed_role) -> dict[str, Any]:
    """Change_Task register -> task, for blocks with exactly one value Change_Task."""
    by_block: dict[int, list] = {}
    for t in parsed_role.tasks:
        if t.file not in OPTION_FILES or not t.register or t.section != "block":
            continue
        if not str(t.register).startswith(CHANGE_PREFIX):
            continue
        top = _top_block(t)
        if top is None:
            continue
        by_block.setdefault(id(top), []).append(t)
    out: dict[str, Any] = {}
    for tasks in by_block.values():
        if len(tasks) != 1:
            continue
        reg = str(tasks[0].register)
        if reg.endswith(("_enable", "_disable")):
            continue
        out[reg] = tasks[0]
    return out


def block_vars(task) -> dict:
    merged: dict = {}
    for b in task.block_chain:
        merged.update(b.raw.get("vars") or {})
    merged.update(task.raw.get("vars") or {})
    return merged


_GENERIC_WHEN = re.compile(
    r"^\(?\s*(raspi_config__check_\w+)\.stdout\s*\|\s*trim\s*\)?\s*!=\s*\(?\s*(raspi_config_[a-z0-9_]+)(\s*\|\s*string)?\s*\)?$"
)


def generic_shape(task) -> Optional[tuple[str, str]]:
    """``(check register, variable)`` for a plain value Change_Task, else None."""
    if len(task.when) != 1:
        return None
    m = _GENERIC_WHEN.match(str(task.when[0]).strip())
    if not m:
        return None
    var = m.group(2)
    argv = task.argv
    text = argv if isinstance(argv, str) else " ".join(str(a) for a in (argv or []))
    if not re.search(rf"(?<![\w']){re.escape(var)}(\s*\|\s*string)?\s*\]", text):
        return None
    return m.group(1), var


@pytest.fixture(scope="module")
def value_changes(parsed_role) -> dict[str, Any]:
    found = discover_value_changes(parsed_role)
    assert found, "no value Option Change_Task found in tasks/"
    return found


# --------------------------------------------------------------------------
# Coverage
# --------------------------------------------------------------------------


def test_every_value_option_is_covered(value_changes) -> None:
    uncovered = [
        value_changes[r].label() for r in value_changes
        if r not in SPECS and r not in NOT_VALUE_OPTIONS and generic_shape(value_changes[r]) is None
    ]
    assert not uncovered, f"value Options without a Property 4 case generator: {uncovered}"


# --------------------------------------------------------------------------
# Property 4
# --------------------------------------------------------------------------


def _check(spec: Spec, task, case: Case, render_when, render_argv) -> None:
    inputs = {**block_vars(task), **case.inputs}
    runs = render_when(task, inputs)
    expected = case.current != case.desired
    assert runs is expected, (
        f"{spec.code}: Current_State {case.current!r}, desired {case.desired!r}: "
        f"Change_Task when is {runs}, expected {expected}"
    )
    argv = render_argv(task, inputs)
    assert argv == ["raspi-config", "nonint", spec.function, case.argv_value], f"{spec.code}: argv {argv!r}"


@pytest.mark.parametrize("register", sorted(SPECS), ids=lambda r: SPECS[r].code)
def test_value_option_spec_present(register, value_changes) -> None:
    if register not in value_changes:
        pytest.skip(f"{SPECS[register].code} not implemented in tasks/ yet")
    task = value_changes[register]
    text = task.argv if isinstance(task.argv, str) else str(task.argv)
    assert SPECS[register].variable in text or SPECS[register].variable in str(task.effective_when) \
        or SPECS[register].variable in str(block_vars(task)), task.label()


# Feature: raspi-config-role-completion, Property 4: Change decision for value Options
@pytest.mark.parametrize("register", sorted(SPECS), ids=lambda r: SPECS[r].code)
@harness.pbt_settings
@given(data=st.data())
def test_value_change_decision(register, value_changes, render_when, render_argv, data) -> None:
    """**Validates: Requirements 2.3, 2.4, 9.8, 10.3, 11.4, 12.3, 12.6, 12.7, 15.1, 15.2, 15.3, 15.4, 16.5, 16.6**"""
    if register not in value_changes:
        pytest.skip(f"{SPECS[register].code} not implemented in tasks/ yet")
    spec = SPECS[register]
    case = data.draw(spec.cases())
    _check(spec, value_changes[register], case, render_when, render_argv)


# Feature: raspi-config-role-completion, Property 4: Change decision for value Options
@pytest.mark.parametrize(
    "register", sorted(r for r, s in SPECS.items() if s.unmanaged), ids=lambda r: SPECS[r].code)
@harness.pbt_settings
@given(data=st.data())
def test_unmanaged_value_skips_the_block(register, value_changes, render_when, data) -> None:
    """**Validates: Requirements 15.1, 15.2, 15.4, 12.3**"""
    if register not in value_changes:
        pytest.skip(f"{SPECS[register].code} not implemented in tasks/ yet")
    spec = SPECS[register]
    task = value_changes[register]
    case = data.draw(spec.cases())
    inputs = {**block_vars(task), **case.inputs, **spec.skip_inputs, spec.variable: ""}
    top = _top_block(task)
    assert render_when(top, inputs) is False, f"{spec.code}: block runs with {spec.variable}=''"
    # A managed value keeps the block (and so the Change_Task decision) active.
    managed = {**block_vars(task), **case.inputs, **spec.skip_inputs}
    assert render_when(top, managed) is True, f"{spec.code}: block skipped for {case.desired!r}"


# Feature: raspi-config-role-completion, Property 4: Change decision for value Options
@harness.pbt_settings
@given(data=st.data())
def test_generic_value_option(parsed_role, data) -> None:
    """Value Options added later with the plain comparison shape.

    **Validates: Requirements 2.3, 2.4**
    """
    found = discover_value_changes(parsed_role)
    generic = {r: t for r, t in found.items()
               if r not in SPECS and r not in NOT_VALUE_OPTIONS and generic_shape(t)}
    if not generic:
        pytest.skip("no value Option beyond the ones with a dedicated generator")
    register = data.draw(st.sampled_from(sorted(generic)))
    task = generic[register]
    check_reg, var = generic_shape(task)
    accepted = [v for v in ENUMS.get(var, []) if isinstance(v, str) and v != ""]
    text = st.text(alphabet=st.characters(blacklist_categories=("Cs", "Cc", "Zs", "Zl", "Zp")),
                   min_size=1, max_size=12).filter(no_jinja)
    desired = data.draw(st.sampled_from(accepted) if accepted else text)
    current = data.draw(near(desired, text))
    inputs = {**block_vars(task), var: desired,
              check_reg: {"rc": 0, "stdout": current + data.draw(st.sampled_from(["", "\n"]))}}
    templar = harness.make_templar(harness.build_variables(inputs))
    assert harness.render_when(templar, task.when) is (current != desired), task.label()
    argv = harness.render_argv(templar, task)
    assert argv[-1] == desired and argv[:2] == ["raspi-config", "nonint"], f"{task.label()}: {argv!r}"
