from pathlib import Path
import re

UNRELEASED_MD_HEADER = "**Unreleased**"
STRUCTURED_HEADINGS = {"# Breaking Changes", "# Features", "# Bug Fixes"}
RELEASE_NOTE_PATTERN = re.compile(r"^\* (?P<note>\S.*)$")
NESTED_LIST_MARKER_PATTERN = re.compile(r"^(?:[*+-]|\d+[.)])(?:\s|$)")


def check_release_notes(app_directory: str):
    release_notes_path = Path(app_directory) / "release_notes/unreleased.md"
    if not release_notes_path.exists():
        return

    release_notes = list(
        enumerate(release_notes_path.read_text(encoding="utf-8-sig").splitlines(), start=1)
    )
    substantive_lines = [(number, line) for number, line in release_notes if line.strip()]
    if not substantive_lines:
        return

    header = substantive_lines[0][1].rstrip()
    if header == UNRELEASED_MD_HEADER:
        if len(substantive_lines) == 1:
            return
        note_lines = release_notes[substantive_lines[0][0] :]
        if not note_lines[0][1].strip():
            note_lines = note_lines[1:]
    elif header in STRUCTURED_HEADINGS:
        note_lines = [
            (number, line)
            for number, line in substantive_lines
            if line.rstrip() not in STRUCTURED_HEADINGS
        ]
    else:
        raise ValueError(
            f"Release notes must start with '{UNRELEASED_MD_HEADER}' or a structured release heading."
        )

    for line_number, note in note_lines:
        match = RELEASE_NOTE_PATTERN.match(note)
        if not match:
            raise ValueError(
                f"Incorrectly formatted release note on line {line_number}: {note!r}. "
                "Expected a non-empty top-level '* ' list entry."
            )

        if NESTED_LIST_MARKER_PATTERN.match(match.group("note")):
            raise ValueError(
                f"Incorrectly formatted release note on line {line_number}: {note!r}. "
                "Nested or repeated list markers are not allowed."
            )


def main():
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("directory")

    args = parser.parse_args()
    exit(check_release_notes(args.directory))


if __name__ == "__main__":
    main()
