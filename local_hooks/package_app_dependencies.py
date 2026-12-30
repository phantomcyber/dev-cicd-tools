"""
Builds wheel files for the dependencies of an app, specified in requirements.txt, into the wheels/
folder of the app repo, and updates the app's JSON config specifying any generated wheels as pip
dependencies.

NOTE: If running this script with the --repair_wheels flag, make sure the script is executed from
a manylinux container for the target architecture https://github.com/pypa/manylinux
"""

import argparse
import filecmp
import itertools
import json
import logging
import os
import pathlib
import random
import re
import shutil
import string
import subprocess
import sys
from collections import namedtuple
from enum import Enum, unique

from packaging.utils import canonicalize_name, parse_wheel_filename

logging.basicConfig(
    level=logging.INFO,
    format="{levelname:8} - {message}",
    style="{",
)
logger = logging.getLogger()

PLATFORM = "manylinux_2_28_x86_64"
REPAIRED_WHEELS_REL_PATH = "repaired-wheels"

WHEEL_PATTERN = re.compile(
    r"^(?P<distribution>([A-Z0-9][A-Z0-9._-]*[A-Z0-9]))-([A-Z0-9]+\.?)+-"
    r"(?P<python_version>[A-Z0-9]+\.?[A-Z0-9]+)-.+-"
    r"(?P<platform>.+)\.whl$",
    re.IGNORECASE,
)

# We don't want to include these wheels in bundled app packages, because SOAR already makes them available.
# Note that hyphens and underscores are synonymous when specifying a Python package in requirements.txt.
# However, wheel filenames will always use underscores, because hyphens are illegal in a package path.
# Thus, we will use the underscore convention in this list.
IGNORED_WHEELS = [
    "beautifulsoup4",
    "soupsieve",
    "parse",
    "python_dateutil",
    "six",
    "requests",
    "certifi",
    "charset_normalizer",
    "idna",
    "urllib3",
    "xmltodict",
]

Wheel = namedtuple("Wheel", ["file_name", "distribution", "python_version", "platform"])
AppJsonWheelEntry = namedtuple(
    "AppJsonWheel", ["module", "input_file", "input_file_aarch64"], defaults=[None]
)


@unique
class PipDependency(Enum):
    """
    Pip dependency keys in app JSON.
    """

    ANY = "pip_dependencies"
    PYTHON3 = "pip3_dependencies"
    PYTHON3_13 = "pip313_dependencies"
    PYTHON3_9 = "pip39_dependencies"


@unique
class CPythonTag(Enum):
    """
    Cpython wheel tags and associated properties.

    NOTE: Definition order matters!
    """

    PY39 = ("py39", r"cp39")
    PY313 = ("py313", r"cp313")
    PY2_PY3 = ("py2.py3", r"py2\.py3", "shared")
    PY36 = ("py36", r"cp36")
    PY3 = ("py3", r"cp3\d{0,2}")

    def __init__(self, tag, pattern, wheels_dir=None):
        self._tag = tag
        self._pattern = re.compile(pattern)
        self._wheels_dir = wheels_dir if wheels_dir is not None else tag

    @property
    def tag(self):
        return self._tag

    @property
    def pattern(self):
        return self._pattern

    @property
    def wheels_dir(self):
        return self._wheels_dir


AppJson = namedtuple("AppJson", ["file_name", "content"])
APP_JSON_INDENT = 4


def _subprocess_env_without_pythonpath():
    """Return a child-process environment without PYTHONPATH leakage."""

    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    return env


def _load_app_json(app_dir):
    json_files = [
        f
        for f in os.listdir(app_dir)
        if not f.endswith(".postman_collection.json") and f.endswith(".json")
    ]

    if len(json_files) != 1:
        error_msg = f"Expected a single json file in {app_dir} but got {json_files}"
        logger.error(error_msg)
        raise ValueError(error_msg)

    with open(os.path.join(app_dir, json_files[0])) as f:
        return AppJson(json_files[0], json.load(f))


def _should_package_pip_dependency_key(app_dir, pip_dependencies_key):
    """Return whether a runtime-specific dependency section should be packaged.

    Generic Python 3 apps retain the historical behavior of building both
    supported runtime sections, even when one is not yet present in the
    manifest. An app that explicitly declares a single supported runtime only
    builds the corresponding dependency section.
    """

    app_json = _load_app_json(app_dir).content
    if pip_dependencies_key in app_json:
        return True

    python_version = str(app_json.get("python_version", "3"))
    runtime_dependency_keys = {
        "3.9": PipDependency.PYTHON3_9.value,
        "3.13": PipDependency.PYTHON3_13.value,
    }
    return runtime_dependency_keys.get(python_version, pip_dependencies_key) == pip_dependencies_key


def _repair_wheels(wheels_to_check, all_wheels, wheels_dir, platform=PLATFORM):
    """
    Uses auditwheel to 1) check for platform wheels depending on external binary dependencies
    and 2) bundle external binary dependencies into the platform wheels in necessary. Repaired
    wheels are placed in a sub dir of wheels_dir by auditwheel, which we then use to replace
    the original wheels at the root level of wheels_dir.

    https://github.com/pypa/auditwheel
    """
    if subprocess.run(["auditwheel", "-V"]).returncode != 0:
        logger.warning(
            "auditwheel is not installed or is not supported on the given platform. "
            "Skipping wheel repairs."
        )
        return

    repaired_wheels_dir = os.path.join(wheels_dir, REPAIRED_WHEELS_REL_PATH)

    for whl in wheels_to_check:
        logger.info("Checking %s", whl)
        whl_path = os.path.join(wheels_dir, whl.file_name)
        if subprocess.run(["auditwheel", "show", whl_path]).returncode != 0:
            logger.info("Skipping non-platform wheel %s", whl)
        else:
            repair_result = subprocess.run(
                ["auditwheel", "repair", whl_path, "--plat", platform, "-w", repaired_wheels_dir]
            )
            if repair_result.returncode != 0:
                logger.warning("Failed to repair platform wheel %s", whl)
                continue

            # original wheel will be replaced by repaired wheels written to repaired-wheels/
            os.remove(whl_path)
            all_wheels.remove(whl)

    if os.path.exists(repaired_wheels_dir):
        for whl in os.listdir(repaired_wheels_dir):
            shutil.copyfile(os.path.join(repaired_wheels_dir, whl), os.path.join(wheels_dir, whl))
            match = WHEEL_PATTERN.match(whl)
            all_wheels.add(
                Wheel(
                    whl,
                    match.group("distribution"),
                    match.group("python_version"),
                    match.group("platform"),
                )
            )
        shutil.rmtree(repaired_wheels_dir)


def _remove_platform_wheels(all_built_wheels, new_wheels_dir, existing_app_json_wheel_entries):
    """
    Removes all platform wheels in :param: all_built_wheels from :param: new_wheels_dir

    If there's an existing wheel specified in the app json for a dependency that we just built
    a platform wheel for, then we'll assume the existing wheel is compatible for Phantom and
    return it to indicate that the wheel should not be deleted.
    """
    existing_wheels = {w.module: w for w in existing_app_json_wheel_entries}
    existing_wheels_entries_to_keep = []
    for whl in list(all_built_wheels):
        if whl.platform != "any":
            logger.info("Removing platform wheel %s", whl.file_name)
            all_built_wheels.remove(whl)
            os.remove(os.path.join(new_wheels_dir, whl.file_name))

            # Check if the app already has a wheel packaged for the given dependency
            # to avoid deleting it
            if whl.distribution in existing_wheels:
                existing_whl_path = existing_wheels[whl.distribution].input_file
                logger.info(
                    "Existing wheel for %s to be retained: %s", whl.distribution, existing_whl_path
                )
                existing_wheels_entries_to_keep.append(
                    AppJsonWheelEntry(whl.distribution, existing_whl_path)
                )

    return existing_wheels_entries_to_keep


def _update_app_json(app_json, pip_dependencies_key, wheel_entries, app_dir):
    """
    Updates the app's JSON config to specify that the wheels under the
    repo's wheel/ folder be installed as dependencies.

    https://docs.splunk.com/Documentation/Phantom/4.10.7/DevelopApps/Metadata#Specifying_pip_dependencies
    """
    app_json.content[pip_dependencies_key] = {
        "wheel": [_wheel_record(entry) for entry in sorted(wheel_entries, key=lambda w: w.module)]
    }
    _write_app_json(app_json, app_dir)


def _wheel_record(entry):
    record = {"module": entry.module, "input_file": entry.input_file}
    if entry.input_file_aarch64:
        record["input_file_aarch64"] = entry.input_file_aarch64
    return record


def _write_app_json(app_json, app_dir):
    with open(os.path.join(app_dir, app_json.file_name), "w") as out:
        json.dump(app_json.content, out, indent=APP_JSON_INDENT)
        out.write("\n")


def _parse_pip_dependency_wheels(app_json, pip_dependency_key):
    pip_dependencies = app_json.content.get(pip_dependency_key, {"wheel": []})
    return [
        AppJsonWheelEntry(w["module"], w["input_file"], w.get("input_file_aarch64"))
        for w in pip_dependencies.get("wheel", [])
    ]


def _architecture_constraints(wheel_entries):
    constraints = []
    for entry in wheel_entries:
        if entry.input_file_aarch64 is None:
            continue
        name, version, _, _ = parse_wheel_filename(pathlib.PurePosixPath(entry.input_file).name)
        arm_name, arm_version, _, arm_tags = parse_wheel_filename(
            pathlib.PurePosixPath(entry.input_file_aarch64).name
        )
        if name != canonicalize_name(entry.module) or (name, version) != (arm_name, arm_version):
            raise ValueError(
                f"Default and ARM64 wheels must match the name and version of {entry.module}"
            )
        if not all(
            tag.platform.startswith("manylinux") and tag.platform.endswith("_aarch64")
            for tag in arm_tags
        ):
            raise ValueError(f"Expected a manylinux aarch64 wheel for {entry.module}")
        constraints.append(f"{name}=={version}\n")
    return "".join(constraints)


def _copy_new_wheels(new_wheels, new_wheels_dir, app_dir, existing_paths=()):
    """
    Copies new wheels to the wheels/ directory of the app dir.
    """
    new_wheel_paths = []

    def copy_wheel(wheel_name, dst_path):
        src_fp = os.path.join(new_wheels_dir, wheel_name)
        new_wheel_paths.append(os.path.join("wheels", dst_path))
        full_dst_path = os.path.join(app_dir, new_wheel_paths[-1])
        if not os.path.exists(full_dst_path):
            logger.info("Writing new wheel %s --> %s", wheel_name, new_wheel_paths[-1])
            shutil.copyfile(src_fp, full_dst_path)
        else:
            logger.info(
                "Found wheel %s to already exist in %s",
                wheel_name,
                os.path.dirname(new_wheel_paths[-1]),
            )

    # Make sure to write the new wheels under appropriate wheels/(py39|py313) sub paths
    for path in iter(cp_tag.wheels_dir for cp_tag in CPythonTag):
        pathlib.Path(os.path.join(app_dir, "wheels", path)).mkdir(parents=True, exist_ok=True)

    for whl in new_wheels:
        if whl.platform == "any":
            source = pathlib.Path(new_wheels_dir, whl.file_name)
            existing = next(
                (
                    path
                    for path in sorted(existing_paths)
                    if pathlib.Path(path).name == whl.file_name
                    and pathlib.Path(app_dir, path)
                    .resolve()
                    .is_relative_to(pathlib.Path(app_dir).resolve())
                    and pathlib.Path(app_dir, path).is_file()
                    and filecmp.cmp(source, pathlib.Path(app_dir, path), shallow=False)
                ),
                None,
            )
            if existing is not None:
                new_wheel_paths.append(existing)
                continue
        for cp_tag in CPythonTag:
            if whl.python_version == cp_tag.tag or cp_tag.pattern.match(whl.python_version):
                sub_path = os.path.join(cp_tag.wheels_dir, whl.file_name)
                break
        else:
            raise ValueError(
                f"{whl.file_name} has an unexpected python version tag: {whl.python_version}"
            )

        copy_wheel(whl.file_name, sub_path)

    return new_wheel_paths


def _remove_unreferenced_wheel_paths(
    app_dir, existing_wheel_paths, new_wheel_paths, wheel_entries_for_other_py_versions
):
    """
    Removes wheels from the app directory that will no longer be referenced by in app JSON.
    """
    all_referenced_wheel_paths = set(new_wheel_paths) | _wheel_paths(
        wheel_entries_for_other_py_versions
    )
    for path in existing_wheel_paths:
        if path not in all_referenced_wheel_paths:
            logger.info("Removing unreferenced wheel under path %s", path)
            path = os.path.join(app_dir, path)
            if not os.path.exists(path):
                logger.warning("%s does not exist!", path)
                continue
            os.remove(os.path.join(app_dir, path))


def _wheel_paths(entries):
    return {
        path for entry in entries for path in (entry.input_file, entry.input_file_aarch64) if path
    }


def _read_wheels(directory):
    wheels = set()
    for path in pathlib.Path(directory).glob("*.whl"):
        match = WHEEL_PATTERN.fullmatch(path.name)
        if not match:
            raise ValueError(f"Unexpected wheel filename: {path.name}")
        wheel = Wheel(path.name, match["distribution"], match["python_version"], match["platform"])
        if wheel.distribution not in IGNORED_WHEELS:
            wheels.add(wheel)
    return wheels


def _build_wheels(app_dir, pip_path, output, constraints):
    wheel_dirs = [
        value
        for directory in sorted(pathlib.Path(app_dir, "wheels").glob("*/"))
        if directory.is_dir()
        for value in ("-f", str(directory))
    ]
    constraint_file = pathlib.Path(output, "constraints.txt")
    command = [pip_path, "wheel", "-w", output, "-r", f"{app_dir}/requirements.txt", *wheel_dirs]
    if constraints:
        constraint_file.write_text(constraints)
        command.extend(["--constraint", constraint_file])
    try:
        subprocess.run(command, check=True, env=_subprocess_env_without_pythonpath())
    finally:
        constraint_file.unlink(missing_ok=True)
    return _read_wheels(output)


def _wheel_version(wheel):
    return parse_wheel_filename(wheel.file_name)[1]


def _stage_linux_wheels(args):
    output = args.wheel_output
    output.mkdir(parents=True)
    constraints = ""
    if args.match_wheels:
        constraints = "".join(
            f"{wheel.distribution}=={_wheel_version(wheel)}\n"
            for wheel in sorted(_read_wheels(args.match_wheels))
        )
    try:
        wheels = _build_wheels(args.app_dir, args.pip_path, output, constraints)
    except subprocess.CalledProcessError as error:
        logger.error("Failed to build %s wheels for %s", args.platform, args.pip_dependencies_key)
        return error.returncode

    # Reuse bundled platform wheels, including manually built dependencies.
    entries = _parse_pip_dependency_wheels(_load_app_json(args.app_dir), args.pip_dependencies_key)
    bundled = {pathlib.Path(path).name for path in _wheel_paths(entries)}
    new_native_wheels = {w for w in wheels if w.platform != "any" and w.file_name not in bundled}
    _repair_wheels(new_native_wheels, wheels, output, args.platform)

    # A wheel built from source must be repaired before it can be used on SOAR.
    for wheel in wheels:
        if wheel.platform != "any" and not all(
            tag.platform.startswith("manylinux")
            and tag.platform.endswith(args.platform.removeprefix("manylinux_2_28"))
            for tag in parse_wheel_filename(wheel.file_name)[3]
        ):
            raise ValueError(f"{wheel.file_name} is not a {args.platform} wheel")
    return 0


def _linux_wheel_pairs(x86_dir, arm_dir):
    if not x86_dir.is_dir() or not arm_dir.is_dir():
        raise ValueError(f"Expected both x86_64 and ARM64 builds for {x86_dir.name}")
    x86 = {canonicalize_name(w.distribution): w for w in _read_wheels(x86_dir)}
    arm = {canonicalize_name(w.distribution): w for w in _read_wheels(arm_dir)}
    if x86.keys() != arm.keys():
        names = ", ".join(sorted(x86.keys() ^ arm.keys()))
        raise ValueError(f"SOAR needs a default and ARM64 wheel for each dependency: {names}")
    for name, x86_wheel in sorted(x86.items()):
        arm_wheel = arm[name]
        if _wheel_version(x86_wheel) != _wheel_version(arm_wheel):
            raise ValueError(f"x86_64 and ARM64 resolved different versions of {name}")
        yield x86_wheel, arm_wheel


def install_linux_wheels(app_dir, output):
    """Write both architectures to the manifest after both builds succeed."""
    app_json = _load_app_json(app_dir)
    output = pathlib.Path(output)
    previous_paths = _wheel_paths(
        entry
        for key in PipDependency
        for entry in _parse_pip_dependency_wheels(app_json, key.value)
    )
    builds = []
    for key in (PipDependency.PYTHON3_9.value, PipDependency.PYTHON3_13.value):
        if _should_package_pip_dependency_key(app_dir, key):
            x86_dir, arm_dir = output / "x86_64" / key, output / "aarch64" / key
            builds.append((key, x86_dir, arm_dir, list(_linux_wheel_pairs(x86_dir, arm_dir))))

    for key, x86_dir, arm_dir, pairs in builds:
        if not pairs and key not in app_json.content:
            continue
        x86_wheels = [x86 for x86, _ in pairs]
        x86_paths = _copy_new_wheels(x86_wheels, x86_dir, app_dir, previous_paths)
        arm_overrides = [
            arm for x86, arm in pairs if x86.platform != "any" or arm.platform != "any"
        ]
        arm_paths = dict(
            zip(arm_overrides, _copy_new_wheels(arm_overrides, arm_dir, app_dir), strict=True)
        )
        entries = [
            AppJsonWheelEntry(x86.distribution, path, arm_paths.get(arm))
            for (x86, arm), path in zip(pairs, x86_paths, strict=True)
        ]
        app_json.content[key] = {"wheel": [_wheel_record(entry) for entry in entries]}

    _write_app_json(app_json, app_dir)
    retained_paths = _wheel_paths(
        entry
        for key in PipDependency
        for entry in _parse_pip_dependency_wheels(app_json, key.value)
    )
    _remove_unreferenced_wheel_paths(app_dir, previous_paths, retained_paths, ())


def main():
    """
    Main entrypoint.
    """
    args = parse_args()

    app_dir, pip_path, repair_wheels, pip_dependencies_key = (
        args.app_dir,
        args.pip_path,
        args.repair_wheels,
        args.pip_dependencies_key,
    )

    if args.wheel_output:
        return _stage_linux_wheels(args)

    wheels_dir, requirements_file = f"{app_dir}/wheels", f"{app_dir}/requirements.txt"
    pathlib.Path(wheels_dir).mkdir(exist_ok=True)
    logger.info(
        "Building wheels for %s from %s into %s",
        pip_dependencies_key,
        requirements_file,
        wheels_dir,
    )

    temp_dir = os.path.join(app_dir, "".join(random.choices(string.digits, k=10)))
    os.mkdir(temp_dir)

    try:
        app_json = _load_app_json(app_dir)
        existing_entries = _parse_pip_dependency_wheels(app_json, pip_dependencies_key)
        constraints = _architecture_constraints(existing_entries)
        all_built_wheels = _build_wheels(app_dir, pip_path, temp_dir, constraints)
        existing_wheel_paths = {wheel.input_file for wheel in existing_entries}

        updated_app_json_wheel_entries = []

        if repair_wheels:
            logger.info("Repairing new platform wheels...")
            wheels_to_repair, existing_wheel_file_names = (
                [],
                set(os.path.basename(p) for p in existing_wheel_paths),
            )
            for wheel in all_built_wheels:
                if wheel.file_name not in existing_wheel_file_names:
                    wheels_to_repair.append(wheel)

            _repair_wheels(wheels_to_repair, all_built_wheels, temp_dir)
        else:
            logger.warning("New platform wheels will not be repaired but removed.")
            # Remove any platform wheels for dependencies that we just built, but check for any
            # existing wheels for these given dependencies - we won't replace them
            existing_platform_wheel_entries = _remove_platform_wheels(
                all_built_wheels, temp_dir, existing_entries
            )

            # Ensure the entries in the app JSON for the existing wheels don't get overwritten
            updated_app_json_wheel_entries.extend(existing_platform_wheel_entries)
            existing_wheel_paths -= set(w.input_file for w in existing_platform_wheel_entries)

        # Add the newly built wheels and remove the wheels no longer needed from the wheels folder
        new_wheel_paths = _copy_new_wheels(all_built_wheels, temp_dir, app_dir)

        wheels_for_other_py_versions = list(
            itertools.chain.from_iterable(
                _parse_pip_dependency_wheels(app_json, pip_dep.value)
                for pip_dep in PipDependency
                if pip_dep.value != pip_dependencies_key
            )
        )

        _remove_unreferenced_wheel_paths(
            app_dir=app_dir,
            new_wheel_paths=new_wheel_paths,
            existing_wheel_paths=existing_wheel_paths,
            wheel_entries_for_other_py_versions=wheels_for_other_py_versions,
        )

        logger.info("Updating app json with latest dependencies...")
        for pair in zip(all_built_wheels, new_wheel_paths):
            updated_app_json_wheel_entries.append(AppJsonWheelEntry(pair[0].distribution, pair[1]))
        overrides = {entry.module: entry.input_file_aarch64 for entry in existing_entries}
        updated_entries = [
            entry._replace(input_file_aarch64=overrides.get(entry.module))
            for entry in updated_app_json_wheel_entries
        ]
        _update_app_json(app_json, pip_dependencies_key, updated_entries, app_dir)
    except subprocess.CalledProcessError:
        return 1 if constraints else None
    except Exception:
        logger.exception("Unexpected error")
        return 1
    finally:
        shutil.rmtree(temp_dir)


def parse_args():
    help_str = " ".join(line.strip() for line in (__doc__.strip() or "").splitlines())
    parser = argparse.ArgumentParser(description=help_str)
    parser.add_argument("app_dir", help="Path to the target app directory")
    parser.add_argument("pip_path", help="Path to the pip installation to use")
    parser.add_argument(
        "pip_dependencies_key",
        choices=[pip_dep.value for pip_dep in PipDependency],
        help="Key in the app JSON specifying pip dependencies",
    )
    parser.add_argument(
        "--repair-wheels",
        action="store_true",
        help="Whether to repair platform wheels with auditwheel",
    )
    parser.add_argument("--platform", default=PLATFORM, help="Platform to pass to auditwheel")
    parser.add_argument(
        "--wheel-output", type=pathlib.Path, help="Stage wheels without updating the app"
    )
    parser.add_argument("--match-wheels", type=pathlib.Path, help="Resolve at these wheel versions")
    return parser.parse_args()


if __name__ == "__main__":
    sys.exit(main())
