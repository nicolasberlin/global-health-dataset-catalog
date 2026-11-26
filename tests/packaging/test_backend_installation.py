"""The backend wheel installs and imports without optional client components."""

from tests.packaging.support import (
    INSTALLED_IMPORT_PROBE,
    build_backend_wheel,
    run_installed_backend,
)


def test_backend_installs_and_imports_without_frontend_or_search_lab(tmp_path):
    docker, wheel = build_backend_wheel(tmp_path)
    run_installed_backend(docker, wheel, INSTALLED_IMPORT_PROBE, cwd=tmp_path)
