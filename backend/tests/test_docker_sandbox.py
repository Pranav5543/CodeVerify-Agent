"""DockerSandbox security options, verified against a mocked Docker client (no daemon needed)."""

from __future__ import annotations

import sys
import types
from pathlib import Path
from unittest.mock import MagicMock


def test_docker_sandbox_isolation(tmp_path: Path, monkeypatch) -> None:
    client = MagicMock()
    container = MagicMock()
    container.exec_run.return_value = MagicMock(exit_code=0, output=(b"ok", b""))
    client.containers.run.return_value = container
    fake = types.ModuleType("docker")
    fake.from_env = lambda: client
    monkeypatch.setitem(sys.modules, "docker", fake)

    from app.sandbox.docker_sandbox import DockerSandbox

    sb = DockerSandbox(tmp_path, "img", memory="1g", cpus=0.5, pids_limit=100)
    res = sb.run(["python", "-c", "1"], timeout=30)
    assert res.ok and res.stdout == "ok"
    kwargs = client.containers.run.call_args.kwargs
    assert kwargs["network_mode"] == "none"
    assert kwargs["cap_drop"] == ["ALL"] and kwargs["security_opt"] == ["no-new-privileges"]
    assert kwargs["user"] == "1000:1000" and kwargs["mem_limit"] == "1g" and kwargs["pids_limit"] == 100
    assert kwargs["volumes"] == {str(tmp_path.resolve()): {"bind": "/workspace", "mode": "rw"}}
    cmd = container.exec_run.call_args.args[0]
    assert cmd[:3] == ["timeout", "--signal=KILL", "30"]

    # dependency install runs in a separate, short-lived container that does have network
    other = MagicMock()
    other.wait.return_value = {"StatusCode": 0}
    other.logs.return_value = b"installed"
    client.containers.run.return_value = other
    res = sb.run(["pip", "install", "x"], timeout=60, network=True)
    assert res.ok and client.containers.run.call_args.kwargs["network_mode"] == "bridge"
    other.remove.assert_called_once()
    sb.close()
    container.remove.assert_called_once_with(force=True)
