import json
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

import pytest

from local_hooks import generate_notice


def test_local_hooks_declares_uv_runtime_dependency():
    try:
        requirements = distribution("local-hooks").requires or []
    except PackageNotFoundError:
        pytest.fail("local-hooks distribution metadata is unavailable")

    assert any(requirement.startswith("uv>=") for requirement in requirements)


def license_rows(*names: str) -> str:
    return json.dumps(
        [
            {
                "Name": name,
                "License": "MIT",
                "LicenseText": "Permission granted.",
                "NoticeText": "UNKNOWN",
                "URL": f"https://example.test/{name}",
                "Version": "1.0.0",
            }
            for name in names
        ]
    )


def completed(command: list[str], stdout: str = "", returncode: int = 0):
    return subprocess.CompletedProcess(command, returncode, stdout=stdout, stderr="")


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            "git+https://github.com/phantomcyber/convert-outlook-msg-file.git@0.1.0 "
            "#outlookmsgfile=0.1.0",
            "convert-outlook-msg-file",
        ),
        (
            "outlookmsgfile @ "
            "git+https://github.com/phantomcyber/convert-outlook-msg-file.git@0.1.0",
            "outlookmsgfile",
        ),
        (
            "git+https://github.com/example/project.git@1.0#egg=Example_Project",
            "example-project",
        ),
        ("lxml==5.4.0", "lxml"),
        ("Requests>=2.32 # runtime HTTP client", "requests"),
        ("", None),
        ("# comment", None),
        ("--no-index", None),
        ("--find-links wheels", None),
    ],
)
def test_get_requirement_name(line: str, expected):
    assert generate_notice.get_requirement_name(line) == expected


def test_get_package_dependencies_allows_missing_requirements(tmp_path: Path):
    assert generate_notice.get_package_dependencies(tmp_path / "requirements.txt") == []


def test_get_python_license_info_prefers_uvx(monkeypatch, tmp_path: Path):
    requirements_path = tmp_path / "requirements.txt"
    requirements_path.write_text("demo-package==1.0.0\n")
    commands = []

    monkeypatch.setattr(
        generate_notice.shutil,
        "which",
        lambda command: "/usr/bin/uvx" if command == "uvx" else None,
    )

    def fake_run(command: list[str]):
        commands.append(command)
        return completed(command, license_rows("demo-package"))

    monkeypatch.setattr(generate_notice, "run_command", fake_run)

    rows = list(generate_notice.get_python_license_info(["demo-package"], requirements_path))

    assert [row.package_name for row in rows] == ["demo-package"]
    assert commands == [
        [
            "uvx",
            "--with-requirements",
            str(requirements_path),
            "pip-licenses",
            "--format=json",
            "--with-license-file",
            "--no-license-path",
            "--with-urls",
            "--with-notice-file",
            "--packages",
            "demo-package",
        ]
    ]


def test_get_python_license_info_can_use_uv_tool_run(monkeypatch, tmp_path: Path):
    requirements_path = tmp_path / "requirements.txt"
    requirements_path.write_text("demo-package==1.0.0\n")
    commands = []

    monkeypatch.setattr(
        generate_notice.shutil,
        "which",
        lambda command: "/usr/bin/uv" if command == "uv" else None,
    )

    def fake_run(command: list[str]):
        commands.append(command)
        return completed(command, license_rows("demo-package"))

    monkeypatch.setattr(generate_notice, "run_command", fake_run)

    rows = list(generate_notice.get_python_license_info(["demo-package"], requirements_path))

    assert [row.package_name for row in rows] == ["demo-package"]
    assert commands[0][:4] == ["uv", "tool", "run", "--with-requirements"]


def test_get_python_license_info_falls_back_to_current_python_pip(monkeypatch, tmp_path: Path):
    requirements_path = tmp_path / "requirements.txt"
    requirements_path.write_text("demo-package==1.0.0\n")
    commands = []

    monkeypatch.setattr(generate_notice.shutil, "which", lambda command: None)

    def fake_run(command: list[str]):
        commands.append(command)
        if command == [sys.executable, "-m", "pip", "--version"]:
            return completed(command, "pip 1.0\n")
        if command[:4] == [sys.executable, "-m", "pip", "install"]:
            return completed(command)
        if command[:3] == [sys.executable, "-m", "piplicenses"]:
            return completed(command, license_rows("demo-package"))
        raise AssertionError(f"Unexpected command: {command}")

    monkeypatch.setattr(generate_notice, "run_command", fake_run)

    rows = list(generate_notice.get_python_license_info(["demo-package"], requirements_path))

    assert [row.package_name for row in rows] == ["demo-package"]
    assert commands == [
        [sys.executable, "-m", "pip", "--version"],
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "pip-licenses",
            "-r",
            str(requirements_path),
        ],
        [
            sys.executable,
            "-m",
            "piplicenses",
            "--format=json",
            "--with-license-file",
            "--no-license-path",
            "--with-urls",
            "--with-notice-file",
            "--packages",
            "demo-package",
        ],
    ]


def test_pip_fallback_uses_bundled_connector_wheels(monkeypatch, tmp_path: Path):
    requirements_path = tmp_path / "requirements.txt"
    requirements_path.write_text("demo-package==1.0.0\n")
    wheel_root = tmp_path / "wheels"
    wheel_directories = [
        wheel_root / "py3",
        wheel_root / f"py{sys.version_info.major}{sys.version_info.minor}",
        wheel_root / "shared",
    ]
    for wheel_directory in wheel_directories:
        wheel_directory.mkdir(parents=True, exist_ok=True)

    commands = []
    monkeypatch.setattr(generate_notice.shutil, "which", lambda _command: None)

    def fake_run(command: list[str]):
        commands.append(command)
        if command == [sys.executable, "-m", "pip", "--version"]:
            return completed(command, "pip 1.0\n")
        if command[:4] == [sys.executable, "-m", "pip", "install"]:
            return completed(command)
        if command[:3] == [sys.executable, "-m", "piplicenses"]:
            return completed(command, license_rows("demo-package"))
        raise AssertionError(f"Unexpected command: {command}")

    monkeypatch.setattr(generate_notice, "run_command", fake_run)

    rows = list(generate_notice.get_python_license_info(["demo-package"], requirements_path))

    assert [row.package_name for row in rows] == ["demo-package"]
    assert commands[1] == [
        sys.executable,
        "-m",
        "pip",
        "install",
        "pip-licenses",
        "--find-links",
        str(wheel_directories[0]),
        "--find-links",
        str(wheel_directories[1]),
        "--find-links",
        str(wheel_directories[2]),
        "-r",
        str(requirements_path),
    ]


def test_get_python_license_info_fails_without_uv_or_pip(monkeypatch, tmp_path: Path):
    requirements_path = tmp_path / "requirements.txt"
    requirements_path.write_text("demo-package==1.0.0\n")

    monkeypatch.setattr(generate_notice.shutil, "which", lambda command: None)
    monkeypatch.setattr(
        generate_notice,
        "run_command",
        lambda command: completed(command, returncode=1),
    )

    with pytest.raises(RuntimeError, match="pip is not importable"):
        list(generate_notice.get_python_license_info(["demo-package"], requirements_path))


def test_get_python_license_info_fails_when_license_rows_are_missing(monkeypatch, tmp_path: Path):
    requirements_path = tmp_path / "requirements.txt"
    requirements_path.write_text("demo-package==1.0.0\n")

    monkeypatch.setattr(
        generate_notice.shutil,
        "which",
        lambda command: "/usr/bin/uvx" if command == "uvx" else None,
    )
    monkeypatch.setattr(
        generate_notice,
        "run_command",
        lambda command: completed(command, "[]"),
    )

    with pytest.raises(RuntimeError, match="demo-package"):
        list(generate_notice.get_python_license_info(["demo-package"], requirements_path))


def test_notice_cleanup_is_idempotent(tmp_path: Path):
    notice_path = tmp_path / "NOTICE"
    notice_path.write_text("first line  \nlast line\n\n")

    for _ in range(2):
        generate_notice.remove_trailing_whitespace(notice_path)
        generate_notice.remove_trailing_blank_lines(notice_path)
        assert notice_path.read_bytes() == b"first line\nlast line\n"


def test_notice_is_unchanged_when_license_collection_fails(monkeypatch, tmp_path: Path):
    manifest = {
        "name": "Example",
        "license": "Copyright (c) 2026 Splunk Inc.",
    }
    (tmp_path / "example.json").write_text(json.dumps(manifest))
    (tmp_path / "requirements.txt").write_text("demo-package==1.0.0\n")
    notice_path = tmp_path / "NOTICE"
    notice_path.write_text("existing notice\n")
    monkeypatch.setattr(
        generate_notice,
        "get_python_license_info",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("license failure")),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["generate_notice.py", str(tmp_path)],
    )

    with pytest.raises(RuntimeError, match="license failure"):
        generate_notice.main()

    assert notice_path.read_text() == "existing notice\n"


def test_notice_reads_all_selected_wheel_members_without_installing(monkeypatch, tmp_path):
    from zipfile import ZipFile

    wheels = tmp_path / "wheels"
    wheels.mkdir()
    names = [
        "demo-1.0-cp39-cp39-manylinux2014_x86_64.whl",
        "demo-1.0-cp39-cp39-manylinux2014_aarch64.whl",
    ]
    for name, platform_text in zip(
        names, ("x86 dependency terms.", "ARM dependency terms."), strict=True
    ):
        with ZipFile(wheels / name, "w") as archive:
            archive.writestr(
                "demo-1.0.dist-info/METADATA", "Name: demo\nVersion: 1.0\nLicense-Expression: MIT\n"
            )
            archive.writestr("demo-1.0.dist-info/licenses/LICENSE", "Shared license grant.")
            archive.writestr("demo-1.0.dist-info/licenses/LICENSE-THIRD-PARTY", platform_text)
            archive.writestr("demo-1.0.dist-info/licenses/NOTICE", "Shared distribution notice.")
            archive.writestr("demo-1.0.dist-info/licenses/BSD.txt", "Named license file.")
    (tmp_path / "app.json").write_text(
        json.dumps(
            {
                "name": "Synthetic app",
                "license": "MIT",
                "pip39_dependencies": {
                    "wheel": [
                        {
                            "input_file": f"wheels/{names[0]}",
                            "input_file_aarch64": f"wheels/{names[1]}",
                        }
                    ]
                },
            }
        )
    )
    (tmp_path / "requirements.txt").write_text('demo==1.0 ; python_version == "3.9"\n')
    (tmp_path / "notice.d").mkdir()
    (tmp_path / "notice.d" / "Synthetic native input.txt").write_text("Reviewable native notice.")
    monkeypatch.setattr(sys, "argv", ["generate-notice", str(tmp_path)])

    def no_install(*args, **kwargs):
        pytest.fail("The exact bundled wheels already supply the package metadata")

    monkeypatch.setattr(generate_notice, "get_python_license_info", no_install)
    generate_notice.main()
    notice = tmp_path / "NOTICE"
    first = notice.read_text()
    generate_notice.main()
    assert notice.read_text() == first
    assert first.count("Shared license grant.") == 1
    assert first.count("Shared distribution notice.") == 1
    assert first.count("Named license file.") == 1
    assert "x86 dependency terms." in first
    assert "ARM dependency terms." in first
    assert "Reviewable native notice." in first


def test_notice_is_unchanged_when_license_collection_is_empty(monkeypatch, tmp_path: Path):
    manifest = {
        "name": "Example",
        "license": "Copyright (c) 2026 Splunk Inc.",
    }
    (tmp_path / "example.json").write_text(json.dumps(manifest))
    (tmp_path / "requirements.txt").write_text("demo-package==1.0.0\n")
    notice_path = tmp_path / "NOTICE"
    notice_path.write_text("existing notice\n")
    monkeypatch.setattr(generate_notice, "get_python_license_info", lambda **_kwargs: iter(()))
    monkeypatch.setattr(sys, "argv", ["generate_notice.py", str(tmp_path)])

    with pytest.raises(RuntimeError, match="Unable to collect license metadata"):
        generate_notice.main()

    assert notice_path.read_text() == "existing notice\n"
