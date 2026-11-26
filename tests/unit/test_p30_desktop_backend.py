"""Property 30: Desktop backend session names.

For any desired backend in {``x11``, ``labwc``}, any presence of the ``rpd-x``
and ``rpd-labwc`` session files, and any ``lightdm.conf`` content, the expected
session name equals the name ``do_wayland`` writes under the same file
presence. The Change_Task runs if and only if the ``user-session`` value is
missing or differs from that name.

The test reads the raw ``vars`` of the A7 block in ``tasks/advanced.yml``
(located by its tag, not by position) and the ``when`` / ``failed_when`` values
of its tasks, and renders them with Ansible's own templating engine. The
oracles below are written from the upstream ``do_wayland`` function and from
the LightDM key file format, not from the role's expressions.

**Validates: Requirements 16.5**
"""

from __future__ import annotations

import base64
import re

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

import harness

ADVANCED_FILE = "advanced.yml"
BASE_TAG = "raspi_config:advanced:desktop_backend"
LIGHTDM_CONF = "/etc/lightdm/lightdm.conf"
KEY = "user-session"

RPD_X = "/usr/share/xsessions/rpd-x.desktop"
RPD_LABWC = "/usr/share/wayland-sessions/rpd-labwc.desktop"
# Files the A7 ``find`` can return: both patterns are searched in both dirs.
FINDABLE = (
    RPD_X,
    RPD_LABWC,
    "/usr/share/wayland-sessions/rpd-x.desktop",
    "/usr/share/xsessions/rpd-labwc.desktop",
)

backends = st.sampled_from(["x11", "labwc"])
session_files = st.lists(st.sampled_from(FINDABLE), unique=True, max_size=len(FINDABLE))


# --------------------------------------------------------------------------
# Oracles
# --------------------------------------------------------------------------


def expected_session(backend: str, present: list[str]) -> str:
    """The name ``do_wayland`` writes: ``-f`` test on the two rpd files only."""
    rpd = RPD_X in present or RPD_LABWC in present
    if backend == "x11":
        return "rpd-x" if rpd else "LXDE-pi-x"
    return "rpd-labwc" if rpd else "LXDE-pi-labwc"


def expected_code(backend: str) -> str:
    """``do_wayland``'s ``case "$RET"``: ``W1*`` is X11, ``W2*`` is Labwc."""
    return {"x11": "W1", "labwc": "W2"}[backend]


def documented_user_session(content: str) -> str:
    """Value of the line that starts with ``user-session=`` (the format
    ``do_wayland`` writes), with the white space LightDM ignores around the
    value removed; ``""`` when absent."""
    for line in content.split("\n"):
        if line.startswith(KEY + "="):
            return line[len(KEY) + 1 :].strip()
    return ""


def lightdm_effective_line(content: str) -> tuple[str, str] | None:
    """``(leading white space, value)`` of the ``user-session`` assignment
    LightDM uses from a single ``[Seat:*]`` group (GKeyFile rules): leading
    whitespace of a line is skipped, ``#`` lines are comments, white space
    around ``=`` is ignored, and the last assignment of a key wins. ``None``
    when the key is absent."""
    found = None
    for line in content.split("\n"):
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#") or stripped.startswith("["):
            continue
        if "=" not in stripped:
            continue
        key, _, rest = stripped.partition("=")
        if key.rstrip() == KEY:
            found = (line[: len(line) - len(stripped)], rest.strip())
    return found


def lightdm_user_session(content: str) -> str:
    """Value LightDM reads for ``user-session``; ``""`` when absent."""
    found = lightdm_effective_line(content)
    return found[1] if found else ""


def apply_do_wayland(content: str, name: str) -> str:
    """``sed -e "s/^#\\?user-session.*/user-session=$NAME/"`` from ``do_wayland``."""
    return re.sub(r"(?m)^#?user-session.*", f"{KEY}={name}", content)


# --------------------------------------------------------------------------
# Generators for lightdm.conf content
# --------------------------------------------------------------------------

_NAMES = ["rpd-x", "rpd-labwc", "LXDE-pi-x", "LXDE-pi-labwc", "openbox", "lightdm-xsession", ""]
_ASCII = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.:/"
values = st.one_of(
    st.sampled_from(_NAMES),
    st.text(alphabet=_ASCII + " ", max_size=16),
)
trailing = st.sampled_from(["", " ", "\t", "  ", " \t"])
noise_text = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\n\r"),
    max_size=12,
)


@st.composite
def noise_lines(draw) -> str:
    """Lines that are not an uncommented ``user-session=`` assignment."""
    kind = draw(
        st.sampled_from(
            ["commented", "commented_space", "commented_bare", "lookalike", "other", "blank", "group"]
        )
    )
    v = draw(values)
    if kind == "commented":
        return f"#{KEY}={v}"
    if kind == "commented_space":
        return f"# {KEY}={v}"
    if kind == "commented_bare":
        return f"#{KEY}"
    if kind == "lookalike":
        key = draw(st.sampled_from(["autologin-session", "greeter-session", "user-session-x", "xuser-session", "fallback-session"]))
        return f"{key}={v}"
    if kind == "other":
        return f"{draw(st.sampled_from(['greeter-hide-users', 'autologin-user', 'display-setup-script']))}={draw(noise_text)}"
    if kind == "blank":
        return draw(st.sampled_from(["", " ", "\t", "   "]))
    return draw(st.sampled_from(["[LightDM]", "[Seat:*]", "[XDMCPServer]"]))


@st.composite
def documented_confs(draw) -> str:
    """lightdm.conf with at most one ``user-session=`` line in the format
    ``do_wayland`` writes, plus comments, look-alike keys, blank lines, white
    space and either line ending."""
    eol = draw(st.sampled_from(["\n", "\r\n"]))
    lines = draw(st.lists(noise_lines(), max_size=8))
    if draw(st.booleans()):
        at = draw(st.integers(0, len(lines)))
        lines.insert(at, f"{KEY}={draw(values)}{draw(trailing)}")
    final_eol = draw(st.booleans()) and bool(lines)
    return eol.join(lines) + (eol if final_eol else "")


@st.composite
def keyfile_confs(draw) -> str:
    """A valid ``[Seat:*]`` key file that LightDM accepts, with any number of
    ``user-session`` assignments, leading white space, and white space around
    ``=``."""
    lines = ["[Seat:*]"]
    body = draw(st.lists(st.one_of(noise_lines().filter(lambda l: not l.startswith("[")), st.just(None)), max_size=8))
    for item in body:
        if item is None:
            lead = draw(st.sampled_from(["", " ", "\t"]))
            before = draw(st.sampled_from(["", " ", "\t"]))
            after = draw(st.sampled_from(["", " ", "\t"]))
            v = draw(st.sampled_from(_NAMES[:-1]))
            lines.append(f"{lead}{KEY}{before}={after}{v}{draw(trailing)}")
        else:
            lines.append(item)
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# Locating the A7 tasks
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def a7_top(parsed_role):
    tasks = [
        t
        for t in parsed_role.by_file(ADVANCED_FILE)
        if t.block is None and BASE_TAG in t.tags
    ]
    stat = [t for t in tasks if t.register == "raspi_config__check_desktop_backend_lightdm"]
    assert len(stat) == 1, "expected one A7 stat of lightdm.conf"
    assert stat[0].short_module == "stat"
    assert stat[0].args.get("path") == LIGHTDM_CONF
    message = [t for t in tasks if t.short_module == "debug" and t.index > stat[0].index]
    assert len(message) == 1, "expected one A7 skip message task after the stat"
    return {"stat": stat[0], "message": message[0]}


@pytest.fixture(scope="module")
def a7_tasks(parsed_role):
    tasks = [
        t
        for t in parsed_role.by_file(ADVANCED_FILE)
        if t.block is not None and BASE_TAG in t.block.tags
    ]
    assert tasks, f"no block tagged {BASE_TAG!r} in tasks/{ADVANCED_FILE}"
    assert len({id(t.block) for t in tasks}) == 1, "expected exactly one A7 block"
    return tasks


@pytest.fixture(scope="module")
def a7_block_vars(a7_tasks) -> dict:
    raw_vars = a7_tasks[0].block.raw.get("vars") or {}
    for name in (
        "raspi_config__desktop_backend_codes",
        "raspi_config__desktop_backend_rpd_files",
        "raspi_config__session_names",
        "raspi_config__desktop_backend_expected",
        "raspi_config__user_session_regex",
        "raspi_config__user_session_line",
        "raspi_config__current_user_session",
    ):
        assert name in raw_vars, f"A7 block vars lack {name}"
    return dict(raw_vars)


def _by_register(tasks, register: str):
    found = [t for t in tasks if t.register == register and t.section == "block"]
    assert len(found) == 1, f"expected one A7 task registering {register}"
    return found[0]


def _editable_check(tasks):
    change = _by_register(tasks, "raspi_config__change_desktop_backend")
    found = [t for t in tasks if t.section == "block" and t.short_module == "fail" and t.index < change.index]
    assert len(found) == 1, "expected one A7 fail task before the Change_Task"
    return found[0]


@pytest.fixture(scope="module")
def a7(a7_tasks):
    return {
        "read": _by_register(a7_tasks, "raspi_config__check_desktop_backend"),
        "sessions": _by_register(a7_tasks, "raspi_config__check_desktop_backend_sessions"),
        "editable": _editable_check(a7_tasks),
        "change": _by_register(a7_tasks, "raspi_config__change_desktop_backend"),
        "verify": _by_register(a7_tasks, "raspi_config__verify_desktop_backend"),
        "rescue": [t for t in a7_tasks if t.section == "rescue"],
    }


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _inputs(block_vars: dict, backend: str, content: str | None, present: list[str],
            exists: bool = True, **extra) -> dict:
    inputs = {
        **block_vars,
        "raspi_config_desktop_backend": backend,
        "raspi_config__check_desktop_backend_lightdm": {"stat": {"exists": exists}},
        "raspi_config__check_desktop_backend_sessions": {"files": [{"path": p} for p in present]},
        "raspi_config__user_env": {"SUDO_USER": "pi", "SUDO_UID": "1000"},
        **extra,
    }
    if content is not None:
        inputs["raspi_config__check_desktop_backend"] = {"content": _b64(content)}
    return inputs


# --------------------------------------------------------------------------
# Structure
# --------------------------------------------------------------------------


def test_oracle_session_names_match_upstream_do_wayland(upstream_script) -> None:
    body = upstream_script[upstream_script.index("do_wayland() {"):]
    body = body[: body.index("\n}\n")]
    assert f"[ -f {RPD_X} ] || [ -f {RPD_LABWC} ]" in body
    for var, rpd, lxde in (("XSESSION", "rpd-x", "LXDE-pi-x"), ("WSESSION", "rpd-labwc", "LXDE-pi-labwc")):
        assert re.findall(rf"^\s*{var}=(\S+)$", body, re.M) == [rpd, lxde]
    assert 's/^#\\\\?user-session.*/user-session=$XSESSION/' in body
    assert 's/^#\\\\?user-session.*/user-session=$WSESSION/' in body


def test_read_tasks_target_lightdm_conf_and_session_dirs(a7) -> None:
    assert a7["read"].short_module == "slurp" and a7["read"].args["src"] == LIGHTDM_CONF
    assert a7["verify"].short_module == "slurp" and a7["verify"].args["src"] == LIGHTDM_CONF
    find = a7["sessions"]
    assert find.short_module == "find"
    assert set(find.args["paths"]) == {"/usr/share/xsessions", "/usr/share/wayland-sessions"}
    assert set(find.args["patterns"]) == {"rpd-x.desktop", "rpd-labwc.desktop"}


def test_change_task_runs_as_user_and_notifies_reboot(a7, role_variables, render_argv, a7_block_vars) -> None:
    change = a7["change"]
    assert str(change.environment).replace(" ", "") == "{{raspi_config__user_env}}"
    assert "Reboot" in change.notify
    inputs = _inputs(a7_block_vars, "x11", "", [], ansible_check_mode=True)
    assert render_argv(change, inputs) == [str(x) for x in role_variables["raspi_config__noop_argv"]]
    assert a7["rescue"], "A7 block has no rescue section"


# --------------------------------------------------------------------------
# Skip when lightdm.conf is absent (Requirement 16.10)
# --------------------------------------------------------------------------


# Feature: raspi-config-role-completion, Property 30: Desktop backend session names
@harness.pbt_settings
@given(backend=backends, exists=st.booleans(), present=session_files)
def test_skip_message_runs_exactly_when_lightdm_conf_is_absent(
    a7_top, a7, a7_block_vars, render_when, backend, exists, present
) -> None:
    """**Validates: Requirements 16.5**"""
    # A7 has no Unmanaged_Value, so every accepted value is managed.
    inputs = _inputs(a7_block_vars, backend, None, present, exists=exists)
    assert render_when(a7_top["stat"], inputs) is True
    assert render_when(a7_top["message"], inputs) is (not exists)
    if not exists:
        for task in (a7["read"], a7["sessions"], a7["change"], a7["verify"]):
            assert render_when(task, inputs) is False, task.label()


# --------------------------------------------------------------------------
# Property 30
# --------------------------------------------------------------------------


def _check_decision(a7, block_vars, render_expression, render_when, render_argv,
                    backend, content, present, current) -> None:
    inputs = _inputs(block_vars, backend, content, present)
    want = expected_session(backend, present)

    assert render_expression("raspi_config__desktop_backend_expected", inputs) == want
    assert render_expression("raspi_config__current_user_session", inputs) == current

    runs = render_when(a7["change"], inputs)
    assert runs is (current != want)
    assert render_argv(a7["change"], inputs) == ["raspi-config", "nonint", "do_wayland", expected_code(backend)]

    # Verify_Task: runs after a change, and fails unless do_wayland's edit
    # left the expected name in the file.
    after = apply_do_wayland(content, want)
    verify_inputs = {
        **inputs,
        "ansible_check_mode": False,
        "raspi_config__change_desktop_backend": {"changed": True} if runs else {"changed": False, "skipped": True},
        "raspi_config__verify_desktop_backend": {"content": _b64(after)},
    }
    assert render_when(a7["verify"], verify_inputs) is runs
    assert render_when(a7["verify"].failed_when, verify_inputs) is (documented_user_session(after) != want)


# Feature: raspi-config-role-completion, Property 30: Desktop backend session names
@harness.pbt_settings
@given(backend=backends, content=documented_confs(), present=session_files)
@example(backend="labwc", content="", present=[])
@example(backend="labwc", content="[Seat:*]\n#user-session=rpd-labwc\n", present=[RPD_LABWC])
@example(backend="x11", content="[Seat:*]\r\nuser-session=rpd-x \r\n", present=[RPD_X])
@example(backend="x11", content="user-session=LXDE-pi-x", present=["/usr/share/wayland-sessions/rpd-x.desktop"])
def test_desktop_backend_session_names(
    a7, a7_block_vars, render_expression, render_when, render_argv, backend, content, present
) -> None:
    """**Validates: Requirements 16.5**"""
    _check_decision(a7, a7_block_vars, render_expression, render_when, render_argv,
                    backend, content, present, documented_user_session(content))


# Feature: raspi-config-role-completion, Property 30: Desktop backend session names
@harness.pbt_settings
@given(backend=backends, content=keyfile_confs(), present=session_files)
@example(backend="labwc", content="[Seat:*]\nuser-session= LXDE-pi-labwc\n", present=[])
@example(backend="labwc", content="[Seat:*]\n user-session=rpd-x\n", present=[RPD_LABWC])
@example(backend="x11", content="[Seat:*]\nuser-session=rpd-labwc\nuser-session = LXDE-pi-labwc\n", present=[RPD_X])
def test_desktop_backend_follows_lightdm_key_file_rules(
    a7, a7_block_vars, render_when, backend, content, present
) -> None:
    """Any lightdm.conf content: the Change_Task runs iff the value LightDM
    reads for ``user-session`` is missing or differs from the expected name.

    When that differing line is indented, ``do_wayland``'s sed cannot edit it,
    so the pre-change fail task fires. Otherwise, when LightDM reads a value,
    ``do_wayland``'s edit makes LightDM read the expected name (also with
    several assignments) and the Verify_Task passes.

    **Validates: Requirements 16.5**
    """
    inputs = _inputs(a7_block_vars, backend, content, present)
    want = expected_session(backend, present)
    effective = lightdm_effective_line(content)
    differs = lightdm_user_session(content) != want
    indented = effective is not None and effective[0] != ""
    assert render_when(a7["change"], inputs) is differs
    assert render_when(a7["editable"], inputs) is (differs and indented)

    if differs and not indented:
        after = apply_do_wayland(content, want)
        if effective is not None:
            assert lightdm_user_session(after) == want
        verify_inputs = {
            **inputs,
            "ansible_check_mode": False,
            "raspi_config__change_desktop_backend": {"changed": True},
            "raspi_config__verify_desktop_backend": {"content": _b64(after)},
        }
        assert render_when(a7["verify"].failed_when, verify_inputs) is (lightdm_user_session(after) != want)
