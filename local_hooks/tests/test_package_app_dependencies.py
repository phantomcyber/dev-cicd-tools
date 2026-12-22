import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from uuid import uuid4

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
    assert '/bin/bash -c "/srv/local_hooks/$script_name"' in wrapper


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


@pytest.mark.parametrize(
    "flags", [[], ["-d", "./Dockerfile.wheels"], ["-i", "quay.io/pypa/manylinux2014_x86_64"]]
)
def test_app_with_pip_dependencies(flags, app_dir):
    app_json = os.path.join(app_dir, "app.json")
    expected_app_json = os.path.join(app_dir, "expected_app_json.out")
    expected_app_json_2 = os.path.join(app_dir, "expected_app_json_2.out")

    result = subprocess.run(
        [os.path.join(PRE_COMMIT_DIR, "package_app_dependencies.sh"), *flags],
        cwd=app_dir,
        capture_output=True,
    )
    print(result.stderr.decode())
    assert result.returncode == 0

    if os.path.exists(expected_app_json_2):
        with (
            open(app_json) as actual_f,
            open(expected_app_json) as expected_f,
            open(expected_app_json_2) as expected_f_2,
        ):
            actual = json.load(actual_f)
            expected = json.load(expected_f)
            expected_2 = json.load(expected_f_2)
            print(f"Actual: {actual}")
            print(f"Expected: {expected}")
            print(f"Expected 2: {expected_2}")

        assert actual == expected or actual == expected_2
    else:
        with open(app_json) as actual_f, open(expected_app_json) as expected_f:
            actual = json.load(actual_f)
            expected = json.load(expected_f)

        assert actual == expected

    # Check that all wheel files exist for pip39_dependencies
    if "pip39_dependencies" in actual:
        for whl in actual["pip39_dependencies"]["wheel"]:
            assert os.path.exists(os.path.join(app_dir, whl["input_file"]))

    # Check that all wheel files exist for pip313_dependencies
    if "pip313_dependencies" in actual:
        for whl in actual["pip313_dependencies"]["wheel"]:
            assert os.path.exists(os.path.join(app_dir, whl["input_file"]))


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

    def resolve(command, *, env):
        constraint = Path(command[command.index("--constraint") + 1])
        assert constraint.read_text() == "fixturedep==1.0\n"
        if resolver_exit_code == 0:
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
