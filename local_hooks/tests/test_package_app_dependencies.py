import json
import os
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest

from local_hooks.package_app_dependencies import _should_package_pip_dependency_key

PRE_COMMIT_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


def test_package_wrapper_does_not_install_os_packages():
    wrapper = Path(PRE_COMMIT_DIR, "package_app_dependencies.sh").read_text()

    assert "yum install" not in wrapper
    assert "dnf install" not in wrapper


def test_package_wrapper_runs_local_hooks_with_python313():
    """The hook package must not be imported by the container's CPython 3.9."""
    wrapper = Path(PRE_COMMIT_DIR, "package_app_dependencies.sh").read_text()

    assert 'PACKAGER_PYTHON="${PY313_BIN}/python"' in wrapper
    assert 'SCRIPT=("$PACKAGER_PYTHON" -m local_hooks.package_app_dependencies)' in wrapper
    assert "\"$PACKAGER_PYTHON\" -c 'import local_hooks'" in wrapper
    assert 'PYTHONPATH="$HOOKS_PYTHONPATH" "$PACKAGER_PYTHON" -c "$check_dependency_key"' in wrapper


def test_package_wrapper_mounts_source_as_importable_local_hooks_package():
    """The source mount must retain the ``/srv/local_hooks`` package layout."""
    wrapper = Path(PRE_COMMIT_DIR, "package_app_dependencies.sh").read_text()

    assert '-v "$(dirname "$0")":/srv/local_hooks' in wrapper
    assert '-e "PYTHONPATH=/srv:/site-packages"' in wrapper
    assert '/bin/bash "/srv/local_hooks/$script_name"' in wrapper


def test_package_wrapper_respects_explicit_python_runtime(tmp_path):
    wrapper = Path(PRE_COMMIT_DIR, "package_app_dependencies.sh").read_text()
    legacy_app_dir = os.path.join(PRE_COMMIT_DIR, "tests/data/py3-app")
    python313_app_dir = tmp_path / "python313-app"
    python313_app_dir.mkdir()
    (python313_app_dir / "app.json").write_text('{"python_version": "3.13"}\n')

    assert _should_package_pip_dependency_key(legacy_app_dir, "pip39_dependencies")
    assert _should_package_pip_dependency_key(legacy_app_dir, "pip313_dependencies")
    assert not _should_package_pip_dependency_key(python313_app_dir, "pip39_dependencies")
    assert _should_package_pip_dependency_key(python313_app_dir, "pip313_dependencies")
    assert 'package_dependencies "$py39_deps"' in wrapper
    assert 'package_dependencies "$py313_deps"' in wrapper


@pytest.fixture(
    scope="function",
    params=[
        "tests/data/py3-app",
        "tests/data/pure-python-py3-app",
    ],
)
def app_dir(request):
    def backup_files():
        if os.path.exists(wheels_dir):
            shutil.copytree(wheels_dir, wheels_dir_copy)
        shutil.copy(app_json, app_json_copy)

    def restore_files():
        shutil.rmtree(wheels_dir, ignore_errors=True)
        if os.path.exists(wheels_dir_copy) and not os.path.exists(wheels_dir):
            os.rename(wheels_dir_copy, wheels_dir)

        os.remove(app_json)
        os.rename(app_json_copy, app_json)

    app_dir = request.param
    backup_uid = uuid4().hex

    wheels_dir = os.path.join(app_dir, "wheels")
    wheels_dir_copy = os.path.join(app_dir, f"wheels-copy-{backup_uid}")

    app_json = os.path.join(app_dir, "app.json")
    app_json_copy = os.path.join(app_dir, f"app_json_copy_{backup_uid}.txt")

    backup_files()
    request.addfinalizer(restore_files)

    return app_dir


def test_app_with_pip_dependencies(app_dir):
    app_json = os.path.join(app_dir, "app.json")
    expected_app_json = os.path.join(app_dir, "expected_app_json.out")
    expected_app_json_2 = os.path.join(app_dir, "expected_app_json_2.out")

    result = subprocess.run(
        [os.path.join(PRE_COMMIT_DIR, "package_app_dependencies.sh")],
        cwd=app_dir,
        capture_output=True,
    )
    print(result.stderr.decode())
    assert result.returncode == 0

    actual = json.loads(Path(app_json).read_text())
    expected = [json.loads(Path(expected_app_json).read_text())]
    if Path(expected_app_json_2).exists():
        expected.append(json.loads(Path(expected_app_json_2).read_text()))

    for key in ("pip39_dependencies", "pip313_dependencies"):
        for wheel in actual[key]["wheel"]:
            assert Path(app_dir, wheel["input_file"]).is_file()
            arm_path = wheel.pop("input_file_aarch64", None)
            if wheel["input_file"].endswith("-none-any.whl"):
                assert arm_path is None
            else:
                assert arm_path is not None
                assert arm_path.endswith("_aarch64.whl")
                assert Path(app_dir, arm_path).is_file()
    assert actual in expected


@pytest.mark.parametrize("resolver_exit_code", [0, 1])
def test_packager_preserves_existing_arm_override(tmp_path, monkeypatch, resolver_exit_code):
    from local_hooks import package_app_dependencies as packager

    metadata = tmp_path / "fixture.json"
    key = "pip313_dependencies"
    intel = "fixturedep-1.0-cp313-cp313-manylinux_2_28_x86_64.whl"
    arm = "fixturedep-1.0-cp313-cp313-manylinux_2_28_aarch64.whl"
    intel_path = f"wheels/py313/{intel}"
    arm_path = f"wheels/py313/{arm}"
    record = {"module": "fixturedep", "input_file": intel_path, "input_file_aarch64": arm_path}
    manifest = {"python_version": "3.13", key: {"wheel": [record]}}
    metadata.write_text(json.dumps(manifest))
    (tmp_path / "requirements.txt").write_text("fixturedep\n")
    (tmp_path / "wheels" / "py313").mkdir(parents=True)
    (tmp_path / intel_path).touch()
    (tmp_path / arm_path).touch()
    before = metadata.read_bytes()
    monkeypatch.setattr("sys.argv", ["package-app-dependencies", str(tmp_path), "pip", key])

    def resolve(command, *, check, env):
        constraint = Path(command[command.index("--constraint") + 1])
        assert constraint.read_text() == "fixturedep==1.0\n"
        assert check
        if resolver_exit_code:
            raise subprocess.CalledProcessError(resolver_exit_code, command)
        target = Path(command[command.index("-w") + 1])
        (target / intel).touch()
        return subprocess.CompletedProcess(command, resolver_exit_code)

    monkeypatch.setattr(packager.subprocess, "run", resolve)
    assert packager.main() == (1 if resolver_exit_code else None)
    if resolver_exit_code:
        assert metadata.read_bytes() == before
    assert json.loads(metadata.read_text()) == manifest
    assert (tmp_path / intel_path).is_file()
    assert (tmp_path / arm_path).is_file()


@pytest.mark.parametrize("arm_version", ["2.0", "1.0"])
def test_install_linux_wheels_updates_a_pair_or_keeps_the_previous_package(tmp_path, arm_version):
    from local_hooks.package_app_dependencies import install_linux_wheels

    key = "pip313_dependencies"
    app_dir = tmp_path / "app"
    wheels = app_dir / "wheels" / "py313"
    wheels.mkdir(parents=True)
    old_x86 = "fixturedep-1.0-cp313-cp313-manylinux_2_28_x86_64.whl"
    old_arm = "fixturedep-1.0-cp313-cp313-manylinux_2_28_aarch64.whl"
    (wheels / old_x86).touch()
    (wheels / old_arm).touch()
    old_entry = {
        "module": "fixturedep",
        "input_file": f"wheels/py313/{old_x86}",
        "input_file_aarch64": f"wheels/py313/{old_arm}",
    }
    metadata = app_dir / "app.json"
    before = json.dumps({"python_version": "3.13", key: {"wheel": [old_entry]}})
    metadata.write_text(before)

    output = tmp_path / "builds"
    new_x86 = "fixturedep-2.0-cp313-cp313-manylinux_2_28_x86_64.whl"
    new_arm = f"fixturedep-{arm_version}-cp313-cp313-manylinux_2_28_aarch64.whl"
    for architecture, name in [("x86_64", new_x86), ("aarch64", new_arm)]:
        stage = output / architecture / key
        stage.mkdir(parents=True)
        (stage / name).touch()
        (stage / "puredep-1.0-py3-none-any.whl").touch()

    if arm_version != "2.0":
        with pytest.raises(ValueError, match="different versions of fixturedep"):
            install_linux_wheels(app_dir, output)
        assert metadata.read_text() == before
        assert sorted(path.name for path in wheels.iterdir()) == sorted([old_x86, old_arm])
        return

    install_linux_wheels(app_dir, output)
    assert json.loads(metadata.read_text())[key]["wheel"] == [
        {
            "module": "fixturedep",
            "input_file": f"wheels/py313/{new_x86}",
            "input_file_aarch64": f"wheels/py313/{new_arm}",
        },
        {"module": "puredep", "input_file": "wheels/py3/puredep-1.0-py3-none-any.whl"},
    ]
    assert sorted(path.name for path in wheels.iterdir()) == sorted([new_x86, new_arm])
    first_run = metadata.read_bytes()
    install_linux_wheels(app_dir, output)
    assert metadata.read_bytes() == first_run


def test_linux_install_preserves_generic_group_without_creating_empty_runtime(tmp_path):
    from local_hooks import package_app_dependencies as packager

    app_dir = tmp_path / "app"
    wheel_dir = app_dir / "wheels"
    wheel_dir.mkdir(parents=True)
    wheel = "demo-1.0-py2.py3-none-any.whl"
    contents = b"fixture wheel bytes"
    (wheel_dir / wheel).write_bytes(contents)
    entry = {"module": "demo", "input_file": f"wheels/{wheel}"}
    manifest = {
        "python_version": "3",
        "pip_dependencies": {"wheel": [entry]},
        "pip39_dependencies": {"wheel": [entry]},
    }
    manifest_path = app_dir / "app.json"
    manifest_path.write_text(json.dumps(manifest))
    output = tmp_path / "output"
    for arch in ("x86_64", "aarch64"):
        for runtime in ("pip39_dependencies", "pip313_dependencies"):
            (output / arch / runtime).mkdir(parents=True)
        (output / arch / "pip39_dependencies" / wheel).write_bytes(contents)

    packager.install_linux_wheels(str(app_dir), output)
    first = manifest_path.read_bytes()
    packager.install_linux_wheels(str(app_dir), output)
    assert manifest_path.read_bytes() == first
    assert json.loads(first) == manifest
    assert list(wheel_dir.rglob("*.whl")) == [wheel_dir / wheel]
