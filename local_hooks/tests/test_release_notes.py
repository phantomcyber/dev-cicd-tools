from pathlib import Path
import subprocess

import pytest

from local_hooks.release_notes import check_release_notes


def write_release_notes(app_dir: Path, content: str) -> None:
    release_notes_dir = app_dir / "release_notes"
    release_notes_dir.mkdir()
    (release_notes_dir / "unreleased.md").write_text(content)


@pytest.mark.parametrize(
    "content",
    [
        "**Unreleased**\n* Updated dependencies.\n",
        "**Unreleased**\n\n* Updated dependencies.\n",
        "**Unreleased**\n\n* Updated `urllib3`.\n* Fixed request handling.\n",
    ],
)
def test_release_notes_accepts_top_level_bullets(tmp_path: Path, content: str):
    write_release_notes(tmp_path, content)

    check_release_notes(str(tmp_path))


@pytest.mark.parametrize(
    "content",
    [
        "",
        "**Unreleased**\n",
        "# Breaking Changes\n\n# Features\n\n# Bug Fixes\n",
        "# Breaking Changes\n\n# Features\n* Add a search action.\n\n# Bug Fixes\n* Fix pagination.\n",
    ],
)
def test_release_notes_accepts_both_formats_without_rewriting(tmp_path: Path, content: str):
    write_release_notes(tmp_path, content)

    check_release_notes(str(tmp_path))

    assert (tmp_path / "release_notes/unreleased.md").read_text() == content


def test_release_notes_command_accepts_canonical_content(tmp_path: Path):
    write_release_notes(tmp_path, "**Unreleased**\n\n* Updated dependencies.\n")

    result = subprocess.run(["release-notes", "."], cwd=tmp_path, capture_output=True)

    assert result.returncode == 0


@pytest.mark.parametrize(
    ("content", "error"),
    [
        ("**Unreleased**\n\n* Parent note.\n    * Nested note.\n", "top-level"),
        ("**Unreleased**\n\n* - Updated dependency.\n", "repeated list markers"),
        (
            "**Unreleased**\n\n* Updated first dependency.\n\n* Updated second dependency.\n",
            "top-level",
        ),
        ("**Unreleased**\n\nUpdated dependencies.\n", "top-level"),
        ("**Unreleased**\n\n* \n", "top-level"),
        ("# Features\n* - Nested entry.\n", "repeated list markers"),
        ("# Bug Fixes\nUnclassified text.\n", "top-level"),
        ("# Other\n* Unexpected heading.\n", "structured release heading"),
    ],
)
def test_release_notes_rejects_noncanonical_content(tmp_path: Path, content: str, error: str):
    write_release_notes(tmp_path, content)

    with pytest.raises(ValueError, match=error):
        check_release_notes(str(tmp_path))


def test_missing_release_notes_file_is_left_absent(tmp_path: Path):
    check_release_notes(str(tmp_path))

    assert not (tmp_path / "release_notes").exists()
