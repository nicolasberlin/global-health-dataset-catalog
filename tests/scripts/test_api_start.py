"""The local launcher starts only the existing database and a loopback API."""

import os
import socket
import subprocess
import warnings
from getpass import GetPassWarning
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import start_api
from scripts.setup_api import SetupError


def values():
    return {
        "API_AUTH_MODE": "local",
        "API_BIND_ADDRESS": "127.0.0.1",
        "API_PORT": "8123",
        "POSTGRES_PASSWORD": "keep-this-database-password",
        "RCP_DEEPSEEK_API_KEY": "synthetic",
        "RCP_GEMMA_MEDITRON_API_KEY": "synthetic",
        "RCP_APERTUS_MEDITRON_API_KEY": "synthetic",
    }


def test_launcher_waits_for_existing_database_and_executes_one_local_worker(tmp_path, monkeypatch):
    (tmp_path / ".env.api").write_text("".join(f"{k}={v}\n" for k, v in values().items()))
    calls, executed = [], []

    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(start_api.subprocess, "run", run)
    monkeypatch.setattr(start_api.os, "execvpe", lambda *args: executed.append(args))
    start_api.start(tmp_path)
    assert calls[0][-3:] == ["up", "-d", "postgres"]
    assert "pg_isready" in calls[1]
    assert calls[1][calls[1].index("-h") + 1] == "127.0.0.1"
    _, command, environment = executed[0]
    assert command[-3:] == ["--workers", "1", "--no-proxy-headers"]
    assert command[command.index("--host") + 1] == "127.0.0.1"
    assert command[command.index("--port") + 1] == "8123"
    assert environment["DATABASE_URL"].endswith("@127.0.0.1:5432/global_health")
    assert not any("down" in command or "-v" in command for command in calls)


@pytest.mark.parametrize(
    "change",
    [
        {"API_AUTH_MODE": "public"},
        {"API_BIND_ADDRESS": "0.0.0.0"},
        {"RCP_DEEPSEEK_API_KEY": "replace-me"},
    ],
)
def test_unsafe_or_incomplete_config_never_starts_a_service(change):
    with pytest.raises(SetupError):
        start_api.local_environment({**values(), **change})


def test_database_failure_never_starts_uvicorn(tmp_path, monkeypatch):
    (tmp_path / ".env.api").write_text("".join(f"{k}={v}\n" for k, v in values().items()))

    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, ["docker", "compose"])

    monkeypatch.setattr(start_api.subprocess, "run", fail)
    monkeypatch.setattr(start_api.os, "execvpe", lambda *args: pytest.fail("must not launch API"))
    with pytest.raises(subprocess.CalledProcessError):
        start_api.start(tmp_path)


def test_local_database_defaults_do_not_leak_from_another_shell_configuration(monkeypatch):
    monkeypatch.setenv("POSTGRES_USER", "another-project")
    monkeypatch.setenv("POSTGRES_DB", "another-database")
    monkeypatch.setenv("POSTGRES_PORT", "6543")
    environment = start_api.local_environment(values())
    assert environment["POSTGRES_USER"] == "global_health"
    assert environment["POSTGRES_DB"] == "global_health"
    assert environment["POSTGRES_PORT"] == "5432"
    assert "another-project" not in environment["DATABASE_URL"]


def test_default_api_address_cannot_be_overridden_by_inherited_shell_values(monkeypatch):
    configuration = values()
    configuration.pop("API_PORT")
    configuration.pop("API_BIND_ADDRESS")
    monkeypatch.setenv("API_PORT", "8002")
    monkeypatch.setenv("API_BIND_ADDRESS", "0.0.0.0")
    environment = start_api.local_environment(configuration)
    assert environment["API_PORT"] == "8001"
    assert environment["API_BIND_ADDRESS"] == "127.0.0.1"


@pytest.fixture
def managed_config(tmp_path):
    if os.name != "posix":
        pytest.skip("The CLI-managed API passes a listener through a POSIX descriptor.")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = tmp_path / ".env.api"
    config.write_text(
        f"POSTGRES_PASSWORD=test-password\nAPI_PORT={port}\nRCP_DEEPSEEK_API_KEY=old-file-key\n",
    )
    return config, port


@pytest.mark.parametrize("processing", [True, False])
def test_managed_api_keeps_model_keys_out_of_docker_and_files(
    managed_config,
    monkeypatch,
    capsys,
    processing,
):
    config, port = managed_config
    original = config.read_bytes()
    typed = {name: f"typed-test-secret-{i}" for i, name in enumerate(start_api.MODEL_KEYS)}
    prompt = Mock(side_effect=lambda label: typed[label.removesuffix(": ")])
    database = Mock()
    process = Mock()
    process.poll.return_value = None
    launch = Mock(return_value=process)
    monkeypatch.setenv("RCP_GEMMA_MEDITRON_API_KEY", "old-shell-key")
    monkeypatch.setattr(start_api, "getpass", prompt)
    monkeypatch.setattr(start_api, "_start_database", database)
    monkeypatch.setattr(start_api.subprocess, "Popen", launch)

    with start_api.managed_local_api(
        config.parent,
        f"http://127.0.0.1:{port}",
        processing=processing,
    ) as running:
        assert running is process

    command = launch.call_args.args[0]
    environment = launch.call_args.kwargs["env"]
    model_keys = {name: environment[name] for name in start_api.MODEL_KEYS if name in environment}
    assert model_keys == (typed if processing else {})
    assert prompt.call_count == (len(typed) if processing else 0)
    assert ("app.main:app" if processing else "app.main:create_local_read_app") in command
    assert "--no-proxy-headers" in command
    assert all(name not in database.call_args.args[2] for name in typed)
    assert all(value not in " ".join(command) for value in typed.values())
    assert config.read_bytes() == original
    stdout, stderr = capsys.readouterr()
    assert all(value not in stdout + stderr for value in typed.values())
    process.terminate.assert_called_once()
    process.wait.assert_called_once()


@pytest.mark.parametrize("input_mode", ["echo", "eof", "invalid"])
def test_unusable_model_key_stops_before_starting_services(
    managed_config,
    monkeypatch,
    input_mode,
):
    config, port = managed_config

    def unavailable(label):
        if input_mode == "echo":
            warnings.warn("Cannot turn off echo", GetPassWarning, stacklevel=2)
            pytest.fail("GetPassWarning must interrupt before visible input")
        if input_mode == "eof":
            raise EOFError
        return "invalid test secret"

    monkeypatch.setattr(start_api, "getpass", unavailable)
    monkeypatch.setattr(
        start_api,
        "_start_database",
        lambda *args: pytest.fail("must not start Docker"),
    )
    with (
        pytest.raises(SetupError) as error,
        start_api.managed_local_api(config.parent, f"http://127.0.0.1:{port}", processing=True),
    ):
        pytest.fail("must not start an API")
    assert "invalid test secret" not in str(error.value)


def test_managed_api_reuses_an_existing_listener(tmp_path, monkeypatch):
    monkeypatch.setattr(
        start_api,
        "getpass",
        lambda *args: pytest.fail("must not ask for keys"),
    )
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        port = occupied.getsockname()[1]
        (tmp_path / ".env.api").write_text(f"API_PORT={port}\n")
        with start_api.managed_local_api(
            tmp_path,
            f"http://127.0.0.1:{port}",
            processing=True,
        ) as process:
            assert process is None


def test_local_api_is_reaped_if_graceful_shutdown_times_out():
    process = Mock()
    process.wait.side_effect = [subprocess.TimeoutExpired("uvicorn", 1), -9]
    with pytest.raises(SetupError, match="shutdown deadline"):
        start_api._stop_local_api(process, timeout=1)
    process.terminate.assert_called_once()
    process.kill.assert_called_once()
    assert process.wait.call_count == 2
