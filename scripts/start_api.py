"""Start PostgreSQL in Docker and the local API on loopback, without access tokens."""

from __future__ import annotations

import errno
import math
import os
import socket
import subprocess
import sys
import time
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from getpass import GetPassWarning, getpass
from pathlib import Path
from urllib.parse import quote, urlsplit

try:
    from scripts.setup_api import PROJECT_ROOT, SetupError, _port, _read_values, validate_local
except ModuleNotFoundError:  # Direct invocation: python scripts/start_api.py
    from setup_api import PROJECT_ROOT, SetupError, _port, _read_values, validate_local


MODEL_KEYS = (
    "RCP_DEEPSEEK_API_KEY",
    "RCP_GEMMA_MEDITRON_API_KEY",
    "RCP_APERTUS_MEDITRON_API_KEY",
)


def local_environment(values, *, require_model_keys=True, root=PROJECT_ROOT):
    validate_local(values)
    if require_model_keys:
        for key in MODEL_KEYS:
            if not values.get(key) or values[key].startswith("replace-"):
                raise SetupError(f"Set {key} in .env.api before starting a real search API.")
    environment = {**os.environ, **values}
    user = quote(values.get("POSTGRES_USER", "global_health"), safe="")
    password = quote(values["POSTGRES_PASSWORD"], safe="")
    database = quote(values.get("POSTGRES_DB", "global_health"), safe="")
    port = _port(values.get("POSTGRES_PORT", "5432"))
    environment.update(
        API_AUTH_MODE="local",
        API_BIND_ADDRESS=values.get("API_BIND_ADDRESS", "127.0.0.1"),
        API_PORT=str(values.get("API_PORT", "8001")),
        POSTGRES_USER=values.get("POSTGRES_USER", "global_health"),
        POSTGRES_DB=values.get("POSTGRES_DB", "global_health"),
        POSTGRES_PORT=str(port),
        DATABASE_URL=f"postgresql://{user}:{password}@127.0.0.1:{port}/{database}",
    )
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(root), environment.get("PYTHONPATH", "")) if part
    )
    return environment


def _start_database(root, config, environment):
    compose = [
        "docker",
        "compose",
        "--env-file",
        str(config),
        "-f",
        str(root / "docker-compose.local.yml"),
    ]
    # No volume is removed, renamed or recreated by this launcher.
    subprocess.run([*compose, "up", "-d", "postgres"], cwd=root, env=environment, check=True)
    deadline = time.monotonic() + 60
    while True:
        probe = subprocess.run(
            [
                *compose,
                "exec",
                "-T",
                "postgres",
                "pg_isready",
                # The image initializes on a Unix socket before opening its TCP listener.
                "-h",
                "127.0.0.1",
                "-U",
                environment.get("POSTGRES_USER", "global_health"),
                "-d",
                environment.get("POSTGRES_DB", "global_health"),
            ],
            cwd=root,
            env=environment,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=5,
        )
        if probe.returncode == 0:
            break
        if time.monotonic() >= deadline:
            raise SetupError(
                "PostgreSQL is not ready. Inspect docker compose logs; data was preserved."
            )
        time.sleep(0.5)


def _api_command(root, application, *listen_args):
    return [
        sys.executable,
        "-m",
        "uvicorn",
        application,
        "--app-dir",
        str(root / "backend"),
        *listen_args,
        "--workers",
        "1",
        "--no-proxy-headers",
    ]


def start(root=PROJECT_ROOT, *, application="app.main:app"):
    config = root / ".env.api"
    environment = local_environment(_read_values(config), root=root)
    _start_database(root, config, environment)
    command = _api_command(
        root,
        application,
        "--host",
        environment["API_BIND_ADDRESS"],
        "--port",
        environment["API_PORT"],
    )
    print("Starting the local API. PostgreSQL stays running after Ctrl+C.", flush=True)
    os.execvpe(sys.executable, command, environment)


def _prompt_model_keys() -> dict[str, str]:
    keys = {}
    with warnings.catch_warnings():
        # getpass otherwise falls back to visible input when echo cannot be disabled.
        warnings.simplefilter("error", GetPassWarning)
        for name in MODEL_KEYS:
            try:
                value = getpass(f"{name}: ").strip()
            except (EOFError, GetPassWarning, OSError):
                raise SetupError("Enter the model keys in an interactive terminal.") from None
            if (
                not value
                or value.startswith("replace-")
                or any(not 33 <= ord(char) <= 126 for char in value)
            ):
                raise SetupError(f"{name} must be a nonempty ASCII token without spaces.")
            keys[name] = value
    return keys


@contextmanager
def managed_local_api(
    root: Path,
    base_url: str,
    *,
    processing: bool,
) -> Iterator[subprocess.Popen[bytes] | None]:
    """Own an API for this client invocation if its configured local address is free."""
    config = root / ".env.api"
    address = urlsplit(base_url)
    host, port = address.hostname, address.port
    if (
        os.name != "posix"
        or address.scheme != "http"
        or address.path
        or host not in {"127.0.0.1", "::1"}
        or not port
        or not (config.is_file() or config.is_symlink())
    ):
        yield None
        return

    family = socket.AF_INET6 if host == "::1" else socket.AF_INET
    with socket.socket(family) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind((host, port))
            listener.listen()
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            yield None
            return
        values = _read_values(config)
        if host != values.get("API_BIND_ADDRESS", "127.0.0.1") or str(port) != values.get(
            "API_PORT", "8001"
        ):
            listener.close()
            yield None
            return

        environment = local_environment(values, require_model_keys=False, root=root)
        for name in MODEL_KEYS:
            environment.pop(name, None)
        try:
            worker_shutdown = float(environment.get("WORKER_SHUTDOWN_TIMEOUT_SECONDS", "10"))
        except ValueError:
            worker_shutdown = math.nan
        if not math.isfinite(worker_shutdown) or not 0 < worker_shutdown <= 300:
            raise SetupError(
                "WORKER_SHUTDOWN_TIMEOUT_SECONDS must be between zero and 300 seconds."
            )
        keys = _prompt_model_keys() if processing else {}
        _start_database(root, config, environment)
        app = "app.main:app" if processing else "app.main:create_local_read_app"
        fd = listener.fileno()
        # The inherited listener guarantees that the client reaches the process it started.
        command = _api_command(
            root,
            app,
            "--fd",
            str(fd),
            "--no-access-log",
            "--timeout-graceful-shutdown",
            "5",
        )
        if not processing:
            command.append("--factory")
        process = None
        try:
            process = subprocess.Popen(
                command,
                cwd=root,
                env={**environment, **keys},
                pass_fds=(fd,),
                stdin=subprocess.DEVNULL,
            )
            del keys
            listener.close()
            yield process
        finally:
            if process is not None and process.poll() is None:
                _stop_local_api(process, timeout=worker_shutdown + 10)


def _stop_local_api(process, *, timeout):
    process.terminate()
    try:
        process.wait(timeout=timeout)
    except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
        process.kill()
        process.wait()
        if isinstance(exc, subprocess.TimeoutExpired):
            raise SetupError("The local API exceeded its shutdown deadline.") from None
        raise


def main():
    try:
        start()
    except (SetupError, OSError, subprocess.SubprocessError) as exc:
        detail = (
            str(exc)
            if isinstance(exc, SetupError)
            else "Local startup failed. Check Docker and run setup_api.py."
        )
        print(f"Error: {detail}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
