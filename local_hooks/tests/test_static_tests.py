import logging
import os
import shutil
import subprocess
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from jsonschema.validators import Draft202012Validator
from pathlib import Path

from local_hooks.app_tests.json_tests import JSONTests
from local_hooks.app_tests.utils.app_parser import AppParser

PRE_COMMIT_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))

logging.getLogger().setLevel(logging.INFO)


def test_app_parser_discovers_files_under_hidden_parent(tmp_path: Path):
    app_dir = tmp_path / ".workspace" / "connector"
    connector = app_dir / "connector.py"
    helper = app_dir / "helpers" / "helper.py"
    cached = app_dir / ".cache" / "generated.py"
    hidden_file = app_dir / ".local.py"

    for path in (connector, helper, cached, hidden_file):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    assert {Path(path) for path in AppParser(app_dir).filepaths} == {
        connector.resolve(),
        helper.resolve(),
    }


def test_python_version_array_is_rewritten_for_splunkbase(tmp_path: Path):
    app_json_path = tmp_path / "app.json"
    app_json_path.write_text(json.dumps({"python_version": ["3.9", "3.13"]}) + "\n")
    suite = JSONTests.__new__(JSONTests)
    suite._parser = AppParser(tmp_path)
    suite._app_json = suite._parser.app_json

    result = suite.check_python_version_format()

    assert result["success"] is False
    assert result["fixed"] is True
    assert json.loads(app_json_path.read_text())["python_version"] == "3.9, 3.13"


def test_python_version_string_is_unchanged(tmp_path: Path):
    app_json_path = tmp_path / "app.json"
    app_json_path.write_text(json.dumps({"python_version": "3.9, 3.13"}) + "\n")
    suite = JSONTests.__new__(JSONTests)
    suite._parser = AppParser(tmp_path)
    suite._app_json = suite._parser.app_json

    result = suite.check_python_version_format()

    assert result["success"] is True
    assert app_json_path.read_text() == '{"python_version": "3.9, 3.13"}\n'


def test_python_script_is_valid_asset_configuration_type():
    schema_path = Path(__file__).parents[1] / "app_tests" / "app_schema.json"
    app_schema = json.loads(schema_path.read_text())
    configuration_schema = app_schema["properties"]["configuration"]

    errors = Draft202012Validator(configuration_schema).iter_errors(
        {"parser": {"data_type": "python_script"}}
    )

    assert list(errors) == []


def copy_app_dir(request: pytest.FixtureRequest) -> Path:
    app_dir = Path(request.param)  # type: ignore
    app_dir_copy = Path(f"{app_dir}_copy")

    shutil.copytree(app_dir, app_dir_copy)

    def remove_test_dir_copy():
        shutil.rmtree(app_dir_copy, ignore_errors=True)

    request.addfinalizer(remove_test_dir_copy)

    return app_dir_copy


@pytest.fixture(scope="function")
def app_dir(request: pytest.FixtureRequest) -> Path:
    return copy_app_dir(request)


@pytest.fixture(scope="function")
def sdk_app_dir(request: pytest.FixtureRequest) -> Path:
    return copy_app_dir(request)


@pytest.mark.parametrize(
    "app_dir",
    ["tests/data/static_tests/app_dir"],
    indirect=["app_dir"],
)
def test_static_tests(app_dir: Path):
    expected_dir = Path("tests/data/static_tests/expected")
    expected_files = ["statictests.json", "__init__.py"]

    result = subprocess.run(
        ["static-tests", "."],
        cwd=app_dir,
        capture_output=True,
    )
    print(result.stderr.decode())
    assert result.returncode == 10

    for filename in expected_files:
        actual_path = app_dir / filename
        expected_path = expected_dir / filename

        assert actual_path.exists(), f"Missing expected file {filename}"
        assert actual_path.read_text() == expected_path.read_text()


@pytest.mark.parametrize(
    "sdk_app_dir",
    ["tests/data/static_tests/sdk_app_dir"],
    indirect=["sdk_app_dir"],
)
@patch("local_hooks.app_tests.utils.app_parser.load_sdk_apps_environment")
@patch("local_hooks.app_tests.utils.app_parser.generate_sdk_app_manifest")
def test_static_tests_sdkfied_app(mock_generate_manifest, mock_load_env, sdk_app_dir: Path):
    sdk_manifest_path = Path("tests/data/static_tests/sdk_app_dir/sdk_app_manifest.json")
    with open(sdk_manifest_path) as f:
        sdk_manifest_data = json.load(f)

    # Mock the helper functions
    mock_load_env.return_value = None
    mock_generate_manifest.return_value = sdk_manifest_data

    # Import and run static tests directly instead of subprocess
    from local_hooks.static_tests import main
    import sys

    # Save original args and cwd
    original_argv = sys.argv
    original_cwd = os.getcwd()

    try:
        sys.argv = ["static-tests", "."]
        os.chdir(sdk_app_dir)
        exit_code = main()

    finally:
        sys.argv = original_argv
        os.chdir(original_cwd)

    assert exit_code == 4


def test_pip313_dependencies_allows_empty_generated_wheel_set(tmp_path: Path):
    """SOAR-provided requirements do not need redundant bundled wheels."""
    (tmp_path / "requirements.txt").write_text("beautifulsoup4==4.12.2\n")
    suite = JSONTests.__new__(JSONTests)
    suite._app_code_dir = tmp_path
    suite._parser = SimpleNamespace(uv_lock_filepath=None)
    suite._app_json = {"pip313_dependencies": {"wheel": []}}

    result = suite.check_pip313_dependencies()

    assert result["success"] is True


def test_pip313_dependencies_still_requires_generated_key(tmp_path: Path):
    (tmp_path / "requirements.txt").write_text("beautifulsoup4==4.12.2\n")
    suite = JSONTests.__new__(JSONTests)
    suite._app_code_dir = tmp_path
    suite._parser = SimpleNamespace(uv_lock_filepath=None)
    suite._app_json = {}

    result = suite.check_pip313_dependencies()

    assert result["success"] is False
    assert result["message"] == (
        "App json must contain 'pip313_dependencies' key when requirements.txt exists"
    )


def test_connector_template_placeholder_skips_registry_checks(tmp_path: Path):
    suite = JSONTests.__new__(JSONTests)
    suite._app_code_dir = tmp_path / "connector-template"
    suite._app_json = {
        "appid": "ffffffff-ffff-4fff-afff-ffffffffffff",
        "name": "Example App Name",
        "package_name": "phantom_template",
    }

    with patch("local_hooks.app_tests.json_tests.requests.get") as mock_get:
        name_result = suite.check_valid_app_name_and_guid()
        package_result = suite.check_app_package_name()

    assert name_result["success"] is True
    assert package_result["success"] is True
    mock_get.assert_not_called()


def test_connector_template_exemption_requires_exact_placeholder(tmp_path: Path):
    suite = JSONTests.__new__(JSONTests)
    suite._app_code_dir = tmp_path / "connector-template"
    suite._app_json = {
        "appid": "ffffffff-ffff-4fff-afff-ffffffffffff",
        "name": "A Real App",
        "package_name": "phantom_template",
    }

    assert suite._is_connector_template_placeholder() is False


@pytest.mark.parametrize("secret_data_type", ["password", "encrypted"])
def test_action_param_prefixes_does_not_publish_secret_parameters(secret_data_type):
    suite = JSONTests.__new__(JSONTests)
    suite._parser = SimpleNamespace(
        uv_lock_filepath=None,
        app_json_name="app.json",
        update_app_json=Mock(),
    )
    suite._app_json = {
        "actions": [
            {
                "action": "run query",
                "parameters": {
                    "credentials": {"data_type": secret_data_type},
                    "query": {"data_type": "string"},
                },
                "output": [
                    {
                        "data_path": "action_result.parameter.query",
                        "data_type": "string",
                    }
                ],
            }
        ]
    }

    result = suite.check_action_param_prefixes()

    assert result["success"] is True
    suite._parser.update_app_json.assert_not_called()


@pytest.mark.parametrize("secret_data_type", ["password", "encrypted"])
def test_action_param_prefixes_removes_secret_parameter_outputs(secret_data_type):
    suite = JSONTests.__new__(JSONTests)
    suite._parser = SimpleNamespace(
        uv_lock_filepath=None,
        app_json_name="app.json",
        update_app_json=Mock(),
    )
    suite._app_json = {
        "actions": [
            {
                "action": "run query",
                "parameters": {"credentials": {"data_type": secret_data_type}},
                "output": [
                    {
                        "data_path": "action_result.parameter.credentials",
                        "data_type": secret_data_type,
                    }
                ],
            }
        ]
    }

    result = suite.check_action_param_prefixes()

    assert result["success"] is False
    assert suite._app_json["actions"][0]["output"] == []
    suite._parser.update_app_json.assert_called_once_with(suite._app_json)
