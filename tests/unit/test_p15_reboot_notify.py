"""Property 15: Reboot notification matches the reboot list.

For all tasks under ``tasks/``, a task notifies ``Reboot`` if and only if it is a
Change_Task of an Option whose ``reboot`` flag in ``raspi_config__options`` (or the
reboot list for non-boolean Options) is true. The reboot list equals the list in the
design's Reboot handling section. No Check_Task, Verify_Task, or validation task
notifies any handler.

A Change_Task is a task whose ``register`` starts with ``raspi_config__change_``
(design: Registered variable conventions).
The tasks are a fixed, finite set, so every one is checked by parametrization
instead of being sampled. Its Option is the TASK_NAME of the base
tag ``raspi_config:<submenu>:<TASK_NAME>`` that the task inherits from its block.

**Validates: Requirements 7.1, 7.8, 13.2**
"""
from __future__ import annotations

import re

import pytest
import harness
import taskparser

SUBMENU_FILES = (
    "system.yml",
    "display.yml",
    "interface.yml",
    "performance.yml",
    "localization.yml",
    "advanced.yml",
)
#: Files whose tasks check or validate and never change the Target_Host.
VALIDATION_FILES = ("preflight.yml", "validate.yml", "deprecations.yml")

#: The design's reboot list (section "Reboot handling"), as TASK_NAMEs.
DESIGN_REBOOT_LIST = frozenset(
    {
        "hostname",  # S4
        "boot_behavior",  # S5
        "console_autologin",  # S6
        "desktop_autologin",  # S6
        "screen_blanking",  # D2
        "vnc_resolution",  # D3
        "composite",  # D4
        "hdmi_4kp60",  # D5
        "serial_console",  # I6 (both parts)
        "serial_hardware",  # I6
        "one_wire",  # I7
        "overclock",  # P1
        "overlayfs",  # P2
        "fan",  # P3
        "expand_filesystem",  # A1
        "net_names",  # A2
        "proxy",  # A3
        "beta_access",  # A6
        "desktop_backend",  # A7
        "pcie_speed",  # A8
        "link_local_fallback",  # A13
    }
)

OPTIONS: dict = harness.load_role_vars().get("raspi_config__options") or {}
ROLE = taskparser.parse_role()
SUBMENU_TASKS = [t for t in ROLE.tasks if t.file in SUBMENU_FILES]
VALIDATION_TASKS = [t for t in ROLE.tasks if t.file in VALIDATION_FILES]


def _is_change_task(task: taskparser.ParsedTask) -> bool:
    return str(task.register or "").startswith("raspi_config__change_")


def _option_key(task: taskparser.ParsedTask) -> str | None:
    """TASK_NAME from the base tag ``raspi_config:<submenu>:<TASK_NAME>``."""
    pattern = re.compile(rf"^raspi_config:{re.escape(task.tag_prefix_file)}:([a-z0-9_]+)$")
    names = {m.group(1) for tag in task.effective_tags if (m := pattern.match(tag))}
    assert len(names) <= 1, f"{task.label()}: several base tags {sorted(names)}"
    return next(iter(names), None)


def _should_reboot(key: str) -> bool:
    """``reboot`` flag of a boolean Option, else membership of the design's list."""
    if key in OPTIONS:
        return bool(OPTIONS[key].get("reboot"))
    return key in DESIGN_REBOOT_LIST


CHANGE_TASKS = [t for t in SUBMENU_TASKS if _is_change_task(t)]
OTHER_SUBMENU_TASKS = [t for t in SUBMENU_TASKS if not _is_change_task(t)]


# --------------------------------------------------------------------------
# The reboot list in vars/main.yml agrees with the design
# --------------------------------------------------------------------------


@pytest.mark.parametrize("key", sorted(OPTIONS))
def test_options_reboot_flag_matches_design_list(key: str) -> None:
    assert bool(OPTIONS[key].get("reboot")) == (key in DESIGN_REBOOT_LIST), (
        f"raspi_config__options.{key}.reboot disagrees with the design's reboot list"
    )


def test_usb_current_is_not_on_the_reboot_list() -> None:
    # Conflict C3: do_usb_current never sets ASK_TO_REBOOT.
    assert "usb_current" not in DESIGN_REBOOT_LIST
    assert OPTIONS["usb_current"]["reboot"] is False


def test_change_tasks_are_discovered() -> None:
    assert CHANGE_TASKS, "no Change_Task found in the Submenu_Files"


# --------------------------------------------------------------------------
# Property 15
# --------------------------------------------------------------------------


@pytest.mark.parametrize("task", CHANGE_TASKS, ids=lambda t: t.label())
def test_change_task_notifies_reboot_iff_option_is_on_reboot_list(task) -> None:
    key = _option_key(task)
    assert key is not None, f"{task.label()}: Change_Task without a base tag"
    expected = _should_reboot(key)
    notifies = "Reboot" in task.notify
    assert notifies == expected, (
        f"{task.label()} (Option {key}): notify={list(task.notify)}, "
        f"expected {'Reboot' if expected else 'no Reboot'}"
    )
    # A Change_Task notifies nothing other than Reboot.
    assert set(task.notify) <= {"Reboot"}, f"{task.label()}: notify={list(task.notify)}"


@pytest.mark.parametrize("task", OTHER_SUBMENU_TASKS, ids=lambda t: t.label())
def test_check_verify_rescue_and_message_tasks_notify_nothing(task) -> None:
    assert not task.notify, f"{task.label()} is not a Change_Task but notifies {list(task.notify)}"


@pytest.mark.parametrize("task", VALIDATION_TASKS, ids=lambda t: t.label())
def test_validation_tasks_notify_nothing(task) -> None:
    assert not task.notify, f"{task.label()} notifies {list(task.notify)}"


def test_only_submenu_change_tasks_notify_reboot() -> None:
    offenders = [
        t.label()
        for t in ROLE.tasks
        if "Reboot" in t.notify and not (t.file in SUBMENU_FILES and _is_change_task(t))
    ]
    assert not offenders, f"tasks that notify Reboot but are not Change_Tasks: {offenders}"


def test_blocks_do_not_notify() -> None:
    offenders = [f"{b.file}:{b.line} {b.name}" for b in ROLE.blocks if "notify" in b.raw]
    assert not offenders, f"blocks with notify: {offenders}"
