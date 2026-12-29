#!/usr/bin/env bash
set -euo pipefail

APP_DIR=$(pwd)
PY39_BIN="/opt/python/cp39-cp39/bin"
PY313_BIN="/opt/python/cp313-cp313/bin"

if [[ "${1:-}" != "--build-linux-wheels" ]]; then
	if ! docker info &>/dev/null; then
		echo 'Please ensure Docker is installed and running on your machine'
		exit 1
	fi

	OUTPUT=$(mktemp -d "${TMPDIR:-/tmp}/soar-wheels.XXXXXX")
	trap 'rm -rf "$OUTPUT"' EXIT
	script_name=$(basename "$0")
	PY_SITE=$(python -c 'import site; print(site.getsitepackages()[0])')

	build_linux_wheels() {
		local platform="$1"
		local architecture="$2"
		docker run --rm --platform "linux/$platform" --user "$(id -u):$(id -g)" \
			-v "$APP_DIR":/src \
			-v "$OUTPUT":/output \
			-v "$(dirname "$0")":/srv/local_hooks \
			-v "$PY_SITE":/site-packages \
			-e "HOME=/tmp" \
			-e "PYTHONPATH=/srv:/site-packages" \
			-w /src \
			"quay.io/pypa/manylinux_2_28_$architecture" \
			/bin/bash "/srv/local_hooks/$script_name" --build-linux-wheels "$architecture"
	}

	build_linux_wheels amd64 x86_64
	build_linux_wheels arm64 aarch64
	python -c 'import sys; from local_hooks.package_app_dependencies import install_linux_wheels; install_linux_wheels(*sys.argv[1:])' "$APP_DIR" "$OUTPUT"
	exit
fi

architecture="$2"

export PATH="$PY39_BIN:$PY313_BIN:$PATH"

HOOKS_PYTHONPATH="${PYTHONPATH:-}"
PACKAGER_PYTHON="${PY313_BIN}/python"

# Sanity check: We can import local_hooks, right? If not, try the source mount path used by
# the Docker wrapper.
if ! "$PACKAGER_PYTHON" -c 'import local_hooks'; then
	HOOKS_PYTHONPATH="/srv:${HOOKS_PYTHONPATH}"
	export PYTHONPATH="$HOOKS_PYTHONPATH"
	"$PACKAGER_PYTHON" -c 'import local_hooks'
fi

# The mounted pre-commit site-packages may contain host pip code from a newer Python version.
# Limit that path to local_hooks imports so container pip3.9/pip3.13 use their own interpreter-local pip.
unset PYTHONPATH

py39_deps='pip39_dependencies'
py313_deps='pip313_dependencies'
SCRIPT=("$PACKAGER_PYTHON" -m local_hooks.package_app_dependencies)

# Restore the hook import path only for the packager itself; child pip processes clear it again.
run_packager() {
	if [[ -n "${HOOKS_PYTHONPATH:-}" ]]; then
		PYTHONPATH="$HOOKS_PYTHONPATH" "${SCRIPT[@]}" "$@"
	else
		"${SCRIPT[@]}" "$@"
	fi
}

has_pip_dependency_key() {
	local dependency_key="$1"
	local check_dependency_key
	check_dependency_key='from local_hooks.package_app_dependencies import _should_package_pip_dependency_key; import sys; sys.exit(not _should_package_pip_dependency_key(".", sys.argv[1]))'

	if [[ -n "${HOOKS_PYTHONPATH:-}" ]]; then
		PYTHONPATH="$HOOKS_PYTHONPATH" "$PACKAGER_PYTHON" -c "$check_dependency_key" "$dependency_key"
	else
		"$PACKAGER_PYTHON" -c "$check_dependency_key" "$dependency_key"
	fi
}

package_dependencies() {
	local dependency_key="$1"
	local pip_path="$2"

	if ! has_pip_dependency_key "$dependency_key"; then
		echo "Skipping $dependency_key because it is not declared in the app manifest"
		return
	fi

	local output="/output/$architecture/$dependency_key"
	local -a match_wheels=()
	if [[ "$architecture" == aarch64 ]]; then
		match_wheels=(--match-wheels "/output/x86_64/$dependency_key")
	fi
	run_packager . "$pip_path" "$dependency_key" --repair-wheels \
		--platform "manylinux_2_28_$architecture" --wheel-output "$output" "${match_wheels[@]}"
}

package_dependencies "$py39_deps" "$(which pip3.9)"
package_dependencies "$py313_deps" "$(which pip3.13)"

exit $?
