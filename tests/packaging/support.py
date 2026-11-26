"""Build and install standalone backend artifacts for the packaging contracts."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path, PurePosixPath
from textwrap import dedent
from uuid import uuid4
from zipfile import ZipFile

from tests.helpers.postgres import _run
from tests.helpers.postgres import disposable_postgres as disposable_postgres

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PYTHON_IMAGE = "python:3.11-slim"
EXCLUDED_DIRECTORIES = {"interface_web", "frontend", "search_lab"}

INSTALLED_IMPORT_PROBE = dedent("""
    import importlib.util
    import os
    from pathlib import Path
    import sys

    assert sys.prefix != sys.base_prefix, "Expected a fresh virtual environment"
    assert not os.environ.get("PYTHONPATH"), "PYTHONPATH must not expose sources"

    for name in ("interface_web", "search_lab", "frontend"):
        assert importlib.util.find_spec(name) is None, f"Unexpected package: {name}"

    from app.main import create_app
    import app.main as main

    assert callable(create_app)
    installed_file = Path(main.__file__).resolve()
    assert installed_file.is_relative_to(Path(sys.prefix).resolve()), installed_file
    assert not any(
        name == optional or name.startswith(optional + ".")
        for name in sys.modules
        for optional in ("interface_web", "search_lab", "frontend")
    ), "The installed API loaded an optional client module"
    print(f"Installed API import succeeded: {installed_file}")
""")


def _run_container(docker, *arguments, cwd, stdin=None):
    name = f"backend-package-test-{uuid4().hex}"
    try:
        return _run(docker, "run", "--rm", "--name", name, *arguments, cwd=cwd, stdin=stdin)
    except BaseException as exception:
        # --rm handles normal exits; a timed-out client may leave its container running.
        try:
            subprocess.run(
                [docker, "rm", "--force", name],
                capture_output=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as cleanup_error:
            exception.add_note(f"Container cleanup also failed: {cleanup_error}")
        raise


def build_backend_wheel(tmp_path):
    docker = shutil.which("docker")
    assert docker is not None, "Docker is required for the backend packaging contract"
    _run(docker, "version", "--format", "{{.Server.Version}}", cwd=tmp_path, timeout=30)

    source = tmp_path / "source"
    wheels = tmp_path / "wheels"
    source.mkdir()
    wheels.mkdir()

    files = _run(
        "git",
        "ls-files",
        "--cached",
        "--others",
        "--exclude-standard",
        "-z",
        cwd=PROJECT_ROOT,
        timeout=30,
    ).stdout.split("\0")

    # Copy current checkout contents, including uncommitted files, without UI tools.
    # Do not choose Python packages here: the packaging metadata must do that.
    for filename in filter(None, files):
        relative = Path(filename)
        if EXCLUDED_DIRECTORIES.intersection(relative.parts):
            continue
        original = PROJECT_ROOT / relative
        if not original.is_file():
            continue
        destination = source / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(original, destination, follow_symlinks=False)

    # The builder cannot access the original repository or excluded tools.
    _run_container(
        docker,
        "--mount",
        f"type=bind,source={source},target=/source",
        "--mount",
        f"type=bind,source={wheels},target=/wheels",
        PYTHON_IMAGE,
        "python",
        "-I",
        "-m",
        "pip",
        "--isolated",
        "wheel",
        "--no-deps",
        "--wheel-dir",
        "/wheels",
        "/source",
        cwd=tmp_path,
    )

    built_wheels = list(wheels.glob("*.whl"))
    assert len(built_wheels) == 1, built_wheels
    wheel = built_wheels[0]

    with ZipFile(wheel) as archive:
        forbidden = [
            name
            for name in archive.namelist()
            if EXCLUDED_DIRECTORIES.intersection(PurePosixPath(name).parts)
        ]
    assert not forbidden, f"Optional tool files were bundled into the wheel: {forbidden}"

    return docker, wheel


def run_installed_backend(docker, wheel, probe, *, cwd, network=None, environment=None):
    arguments = ["-i", "--workdir", "/tmp"]
    if network is not None:
        arguments += ["--network", network]
    for name, value in (environment or {}).items():
        arguments += ["--env", f"{name}={value}"]
    return _run_container(
        docker,
        *arguments,
        "--mount",
        f"type=bind,source={wheel},target=/{wheel.name},readonly",
        PYTHON_IMAGE,
        "sh",
        "-ec",
        dedent("""
            python -I -m venv --without-pip /runtime
            python -I -m pip --isolated --python /runtime install /*.whl
            python -I -m pip --isolated --python /runtime check
            exec /runtime/bin/python -I -
        """),
        cwd=cwd,
        stdin=probe,
    )
