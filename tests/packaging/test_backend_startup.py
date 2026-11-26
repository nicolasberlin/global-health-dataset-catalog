"""Start the installed backend with real services and no optional client files."""

from __future__ import annotations

from textwrap import dedent

from tests.packaging.support import (
    INSTALLED_IMPORT_PROBE,
    build_backend_wheel,
    disposable_postgres,
    run_installed_backend,
)

SERVER_PROBE = INSTALLED_IMPORT_PROBE + dedent("""
    import signal
    import subprocess
    import time
    from urllib.error import URLError
    from urllib.request import urlopen

    log_path = Path("/tmp/backend-server.log")
    with log_path.open("w") as log:
        server = subprocess.Popen(
            [
                sys.executable, "-I", "-m", "uvicorn", "app.main:app",
                "--host", "127.0.0.1", "--port", "8001", "--lifespan", "on",
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 45
            last_error = "No HTTP response received"
            while time.monotonic() < deadline:
                assert server.poll() is None, "Uvicorn exited before becoming ready"
                try:
                    with urlopen("http://127.0.0.1:8001/ready", timeout=3) as response:
                        if response.status == 200:
                            break
                except (URLError, TimeoutError) as error:
                    last_error = repr(error)
                time.sleep(0.2)
            else:
                raise AssertionError(f"Backend did not become ready: {last_error}")

            # Observe several real worker-poll cycles after startup.
            for _ in range(6):
                assert server.poll() is None, "Uvicorn exited after startup"
                for path in ("/health", "/ready"):
                    with urlopen("http://127.0.0.1:8001" + path, timeout=3) as response:
                        assert response.status == 200, (path, response.status)
                time.sleep(0.5)
            assert server.poll() is None, "Uvicorn exited before the observation window ended"
            print("Installed server remained healthy and ready without optional tools")
        except BaseException:
            log.flush()
            print(log_path.read_text(), file=sys.stderr)
            raise
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)
        # The test requested SIGTERM; Uvicorn may preserve that signal as its exit status.
        assert server.returncode in (0, -signal.SIGTERM), (
            server.returncode, log_path.read_text()
        )
""")



def test_installed_server_starts_without_frontend_or_search_lab(tmp_path):
    docker, wheel = build_backend_wheel(tmp_path)
    with disposable_postgres(docker, tmp_path) as network:
        run_installed_backend(
            docker,
            wheel,
            SERVER_PROBE,
            cwd=tmp_path,
            network=network,
            environment={
                "DATABASE_URL": "postgresql://packaging:packaging-test-only@postgres:5432/packaging",
                "API_AUTH_MODE": "local",
                "API_CORS_ORIGINS": "",
                # Readiness validates configuration without contacting model providers.
                "RCP_DEEPSEEK_API_KEY": "packaging-test-only",
                "RCP_GEMMA_MEDITRON_API_KEY": "packaging-test-only",
                "RCP_APERTUS_MEDITRON_API_KEY": "packaging-test-only",
                "SEARCH_MAX_CONCURRENCY": "1",
                "CLASSIFICATION_MAX_CONCURRENCY": "1",
                "COLLECTION_MAX_CONCURRENCY": "1",
                "WORKER_SHUTDOWN_TIMEOUT_SECONDS": "5",
            },
        )
