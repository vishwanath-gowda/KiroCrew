"""``supervisor_interpreter`` under a Python started through the dynamic loader.

A packaged runtime or a bundled Python starts it as
``ld-linux-x86-64.so.2 --library-path ... real/python3.12``, so ``/proc/self/exe`` is
the loader; the supervisor must then run ``sys.executable`` (the wrapper), never the
loader with Python's flags.
"""

from __future__ import annotations


import sys

import pytest

from kiro_crew import supervised_tree as st


@pytest.mark.parametrize(
    "target",
    ["/lib64/ld-linux-x86-64.so.2", "/lib/ld-linux-aarch64.so.1", "/lib/ld-musl-x86_64.so.1"],
)
def test_a_loader_program_falls_back_to_sys_executable(
    monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    monkeypatch.setattr(st.sys, "platform", "linux")
    monkeypatch.setattr(st.os.path, "exists", lambda p: True)
    monkeypatch.setattr(st.os, "readlink", lambda p: target)
    assert st.supervisor_interpreter() == sys.executable
    assert st.running_interpreter_path() == sys.executable


def test_a_python_program_keeps_proc_self_exe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(st.sys, "platform", "linux")
    monkeypatch.setattr(st.os.path, "exists", lambda p: True)
    monkeypatch.setattr(st.os, "readlink", lambda p: "/usr/bin/python3.12")
    assert st.supervisor_interpreter() == "/proc/self/exe"


def test_an_unreadable_link_keeps_proc_self_exe(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(p: str) -> str:
        raise OSError("no")

    monkeypatch.setattr(st.sys, "platform", "linux")
    monkeypatch.setattr(st.os.path, "exists", lambda p: True)
    monkeypatch.setattr(st.os, "readlink", refuse)
    assert st.supervisor_interpreter() == "/proc/self/exe"
