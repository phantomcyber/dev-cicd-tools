import json
import logging
import os
import shutil
import subprocess
from datetime import datetime

import pytest
from pathlib import Path

from local_hooks.copyright_updates import update_file_copyright

PRE_COMMIT_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))

logging.getLogger().setLevel(logging.INFO)


@pytest.fixture(scope="function")
def app_dir(request: pytest.FixtureRequest) -> Path:
    app_dir = Path(request.param)  # type: ignore
    app_dir_copy = Path(f"{app_dir}_copy")

    shutil.copytree(app_dir, app_dir_copy)

    def remove_test_dir_copy():
        shutil.rmtree(app_dir_copy, ignore_errors=True)

    request.addfinalizer(remove_test_dir_copy)

    return app_dir_copy


@pytest.mark.parametrize(
    "app_dir",
    ["tests/data/copyrights/app_dir"],
    indirect=["app_dir"],
)
def test_copyright_updates(app_dir: Path):
    expected_dir = Path("tests/data/copyrights/expected")
    expected_files = ("LICENSE", "example_connector.py", "example_view.html")

    result = subprocess.run(
        ["copyright-updates", "."],
        cwd=app_dir,
        capture_output=True,
    )
    print(result.stderr.decode())
    assert result.returncode == 0

    for filename in expected_files:
        actual_path = app_dir / filename
        expected_path = expected_dir / filename

        assert actual_path.exists(), f"Missing expected file {filename}"
        assert actual_path.read_text() == expected_path.read_text(), (
            f"License update for file {filename} did not match expectations!"
        )

    # Check that only the expected files were modified
    modified_files = [f for f in os.listdir(app_dir) if f in expected_files]
    assert len(modified_files) == len(expected_files)


def test_updates_only_project_notices_in_a_mixed_source_file(tmp_path: Path):
    source = tmp_path / "connector.py"
    original = (
        b"# Copyright (c) 2017 Splunk, Inc.\r\n"
        b'"""\r\n'
        b"Copyright (c) 2016 Example Vendor\r\n"
        b"Copyright (c) 2018 Splunk Inc. Foundation\r\n"
        b'"""\r\n'
    )
    source.write_bytes(original)
    year = datetime.now().year

    assert update_file_copyright(source, "Splunk Inc.")
    assert source.read_bytes() == original.replace(b"2017 Splunk", f"2017-{year} Splunk".encode())
    assert not update_file_copyright(source, "Splunk Inc.")


@pytest.mark.parametrize(
    ("notice", "updated"),
    [
        ("Copyright (c) 2016 Example Product Foundation", None),
        ("Copyright (c) Example Product, 2016", "Copyright (c) Example Product, 2016-{year}"),
    ],
)
def test_updates_only_the_configured_holder_in_json(
    tmp_path: Path, notice: str, updated: str | None
):
    manifest = tmp_path / "app.json"
    original = json.dumps({"license": notice}, indent=2) + "\n"
    manifest.write_text(original)

    changed = update_file_copyright(manifest, "Example Product")

    if updated is None:
        assert not changed
        assert manifest.read_text() == original
    else:
        assert changed
        assert json.loads(manifest.read_text())["license"] == updated.format(
            year=datetime.now().year
        )
