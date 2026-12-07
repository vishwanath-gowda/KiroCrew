"""A credential the view's own escaping or byte reading would hide is still masked.

The CSV cells view writes a newline inside a quoted field as the two characters
``\\n``, a workbook cell and an archive member's name are escaped the same way, and
the hex view reads bytes as Latin-1. Each would split or change a credential before
the pass after it runs. The owner's own view with a composed policy keeps that
policy's own patterns only, so the core detectors never refuse it.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from push_guard_helpers import _fixture_git_env

from kiro_crew.dashboard.file_diff import engine, formats_stream
from kiro_crew.security import redact
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not available")

#: Opaque: it matches no token shape, only the ``Authorization: Bearer`` context.
_TOKEN = "q7Zk2Lm9Xp4Rt8Vw3Ny6Hb1Cd5Fg0Js"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=_fixture_git_env(),
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init")
    _git(root, "config", "user.email", "t@example.test")
    _git(root, "config", "user.name", "T")
    return root


def _commit(repo: Path, name: str, data: bytes) -> Path:
    f = repo / name
    f.write_bytes(data)
    _git(repo, "add", name)
    _git(repo, "commit", "-m", "c")
    return f


def _served(s: dict) -> str:
    return repr(s) + repr(engine.hunks_page(s["diff_id"], 0, 50))


def test_a_csv_credential_across_a_newline_inside_a_quoted_field_is_masked(repo: Path) -> None:
    f = _commit(repo, "a.csv", b"id,note\n")
    f.write_text(f'id,note\n1,"Authorization: Bearer\n{_TOKEN}"\n', encoding="utf-8")

    s = engine.compute(engine.DiffRequest(path=str(f), view="cells", redactor=redact))

    assert s.get("reason") is None and s["view"] == "cells", s
    assert s["redacted"] is True
    assert _TOKEN not in _served(s)


@pytest.mark.parametrize("redactor", [None, redact], ids=["owner-view", "credential-pass"])
@pytest.mark.parametrize(
    "name, view, old, new",
    [
        # A Latin-1 file: e-acute becomes e-grave.
        ("a.txt", None, b"caf\xe9\nsame\n", b"caf\xe8\nsame\n"),
        # The byte, and the four characters that spell its escape.
        ("b.txt", None, b"caf\xe9\nsame\n", b"caf\\xe9\nsame\n"),
        ("c.csv", "cells", b"name,city\ncaf\xe9,x\n", b"name,city\ncaf\xe8,x\n"),
        ("d.csv", "cells", b'name,city\n"caf\xe9\nq",x\n', b'name,city\n"caf\xe8\nq",x\n'),
    ],
)
def test_two_sides_that_differ_only_in_a_byte_that_is_not_utf8_show_the_change(
    repo: Path, redactor, name, view, old, new
) -> None:
    f = _commit(repo, name, old)
    f.write_bytes(new)

    s = engine.compute(
        engine.DiffRequest(path=str(f), redactor=redactor, **({"view": view} if view else {}))
    )

    assert s.get("reason") is None and s["status"] == "modified", s
    assert s["stats"] == {"additions": 1, "deletions": 1, "hunks": 1}
    # No inline pair: the viewer would diff it from text in which both bytes read alike.
    assert s.get("small") is None
    page = engine.hunks_page(s["diff_id"], 0, 10)
    assert page is not None and len(page["hunks"]) == 1
    assert "\n-" in page["hunks"][0]["patch"] and "\n+" in page["hunks"][0]["patch"]


@pytest.mark.parametrize(
    "name, view, line",
    [
        ("a.txt", None, b"note \xe9%s end\n"),
        ("b.txt", None, b"\xe9password=%s\n"),
        ("c.txt", None, b"\xff\xfeAuthorization: Bearer %s\xe9\n"),
        ("d.csv", "cells", b"id,note\n1,\xe9%s\n"),
        ("e.csv", "cells", b'id,note\n1,"\xe9password=%s"\n'),
    ],
)
def test_a_credential_beside_a_byte_that_is_not_utf8_is_masked(
    repo: Path, name, view, line
) -> None:
    token = github_classic(seed=7)
    f = _commit(repo, name, b"old\n" if view is None else b"id,note\n")
    f.write_bytes(line % token.encode())
    args = {"view": view} if view else {}

    seen = engine.compute(engine.DiffRequest(path=str(f), redactor=None, **args))
    assert token in _served(seen)  # the owner's own view holds it: the case is live

    s = engine.compute(engine.DiffRequest(path=str(f), redactor=redact, **args))
    assert s.get("reason") is None and s["redacted"] is True, s
    assert token not in _served(s)
    assert "[REDACTED" in _served(s)


@pytest.mark.parametrize(
    "name, view, line",
    [
        ("a.log", None, b"GET https://shop.example/s?stra\xdfe+nr=%d 200\n"),
        ("b.csv", "cells", b"https://shop.example/s?stra\xdfe%%20nr=%d,200\n"),
    ],
)
def test_a_url_key_holding_a_byte_that_is_not_utf8_does_not_fail_the_credential_pass(
    repo: Path, name, view, line
) -> None:
    # A Latin-1 access log. The credential pass decodes a URL's keys; a key
    # holding such a byte must not make it give up on the whole side.
    filler = b"".join(b"line %d\n" % i for i in range(200))
    f = _commit(repo, name, filler + line % 5 + filler)
    f.write_bytes(filler + line % 6 + filler)

    s = engine.compute(
        engine.DiffRequest(path=str(f), redactor=redact, **({"view": view} if view else {}))
    )

    assert s.get("reason") is None and s["status"] == "modified", s
    assert s["stats"] == {"additions": 1, "deletions": 1, "hunks": 1}
    assert "redaction unavailable" not in _served(s)


def test_a_workbook_cell_holding_a_newline_credential_is_masked(repo: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    book.active["A1"] = "x"
    f = repo / "a.xlsx"
    book.save(f)
    _git(repo, "add", "a.xlsx")
    _git(repo, "commit", "-m", "c")
    book.active["A1"] = f"Authorization: Bearer\n{_TOKEN}"
    book.save(f)

    s = engine.compute(engine.DiffRequest(path=str(f), view="cells", redactor=redact))

    assert s.get("reason") is None and s["view"] == "cells", s
    assert _TOKEN not in _served(s)


def test_a_hex_view_refuses_a_utf8_credential_the_byte_pass_cannot_read(repo: Path) -> None:
    head = b"\x00\x01\x02BIN" + bytes(range(7, 40))
    f = _commit(repo, "a.db", head + b"\n")
    hidden = f"Authorization: Bea\u200brer {_TOKEN}".encode()
    f.write_bytes(head + hidden + b"\n")

    s = engine.compute(engine.DiffRequest(path=str(f), view="hex", redactor=redact))

    assert (s["status"], s.get("reason"), s.get("reason_detail")) == (
        "error",
        "unsupported",
        "wide_credential_detected",
    ), s


def test_a_hex_side_over_the_dump_cap_is_too_large_before_any_credential_pass(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Past the cap the answer is the same whatever the bytes hold. A pass over
    # them first only spends the deadline, and the reader then sees a timeout
    # with a retry that times out again instead of the download.
    monkeypatch.setattr(formats_stream, "HEX_MAX_BYTES", 64)
    head = b"\x00\x01\x02BIN" + bytes(range(7, 40))
    f = _commit(repo, "a.db", head + b"\n")
    f.write_bytes(head + bytes(200) + b"\n")
    seen: list[str] = []

    def counting(text: str) -> str:
        seen.append(text)
        return redact(text)

    s = engine.compute(engine.DiffRequest(path=str(f), view="hex", redactor=counting))

    assert (s["status"], s.get("reason")) == ("error", "too_large"), s
    assert seen == []


def test_a_hex_view_of_binary_bytes_with_a_masked_ascii_token_still_shows(repo: Path) -> None:
    # Non-ASCII bytes beside a credential the byte pass does mask are no refusal.
    head = b"\x00\x01\x02BIN\xc3\xa9\xff" + bytes(range(7, 40))
    f = _commit(repo, "a.db", head + b"\n")
    f.write_bytes(head + f"Authorization: Bearer {_TOKEN}".encode() + b"\n")

    s = engine.compute(engine.DiffRequest(path=str(f), view="hex", redactor=redact))

    assert s.get("reason") is None and s["redacted"] is True, s


def test_an_archive_member_name_holding_a_newline_credential_is_masked(repo: Path) -> None:
    import zipfile

    f = repo / "a.zip"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("readme.txt", "x")
    _git(repo, "add", "a.zip")
    _git(repo, "commit", "-m", "c")
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("readme.txt", "x")
        z.writestr(f"Authorization: Bearer\n{_TOKEN}", "y")

    s = engine.compute(engine.DiffRequest(path=str(f), view="listing", redactor=redact))

    assert s.get("reason") is None and s["view"] == "listing", s
    assert _TOKEN not in _served(s)


def test_a_refusal_detail_quoting_a_repository_key_is_redacted(repo: Path) -> None:
    # A filter driver named with a token: the refusal quotes the key it found.
    token = github_classic(seed=931)
    f = _commit(repo, "a.txt", b"one\n")
    _git(repo, "config", f"filter.{token}.clean", "cat")
    f.write_bytes(b"two\n")

    shown = engine.compute(engine.DiffRequest(path=str(f), redactor=redact))

    assert shown.get("reason") == "unsafe_repo_driver", shown
    assert token not in repr(shown)
    owner = engine.compute(engine.DiffRequest(path=str(f)))
    assert owner.get("reason") == "unsafe_repo_driver"


def _owner_view_pass(text: str) -> str:
    """A composed policy's owner-view pass with no pattern of its own."""
    return text


_owner_view_pass.redaction_mode = engine.REDACTION_OWNER_VIEW  # type: ignore[attr-defined]


def test_the_owner_view_pass_never_refuses_media_for_the_core_detectors(repo: Path) -> None:
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><desc>a</desc></svg>\n'
    f = _commit(repo, "a.svg", svg)
    f.write_bytes(
        b'<svg xmlns="http://www.w3.org/2000/svg"><desc>Authorization: Bearer '
        + _TOKEN.encode()
        + b"</desc></svg>\n"
    )

    owner = engine.compute(engine.DiffRequest(path=str(f), redactor=_owner_view_pass))
    assert owner["view"] == "media" and owner.get("reason") is None, owner
    others = engine.compute(engine.DiffRequest(path=str(f), redactor=redact))
    assert others.get("reason_detail") == "media_credential_detected", others
