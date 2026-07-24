"""本机启动入口与环境变量配置契约。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _read_config(extra_env: dict[str, str | None]) -> dict:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    for key, value in extra_env.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    output = subprocess.check_output(
        [
            sys.executable,
            "-c",
            "import json; from backend.app import config; "
            "print(json.dumps({'host': config.HOST, 'port': config.PORT}))",
        ],
        cwd=PROJECT_ROOT,
        env=env,
        text=True,
        encoding="utf-8",
    )
    return json.loads(output)


def test_service_defaults_to_loopback_and_standard_port():
    assert _read_config({"JDO_HOST": None, "JDO_PORT": None}) == {
        "host": "127.0.0.1",
        "port": 8770,
    }


def test_service_honors_host_and_port_environment_overrides():
    assert _read_config({"JDO_HOST": "0.0.0.0", "JDO_PORT": "9876"}) == {
        "host": "0.0.0.0",
        "port": 9876,
    }


def test_start_batch_uses_the_same_environment_contract_and_never_auto_installs():
    path = PROJECT_ROOT / "start.bat"
    raw = path.read_bytes()
    source = raw.decode("utf-8")

    # cmd.exe 对 LF-only 的标签/代码块解析不可靠；仓库属性也明确要求 CRLF。
    assert raw.count(b"\n") == raw.count(b"\r\n")

    assert 'if not defined JDO_HOST set "JDO_HOST=127.0.0.1"' in source
    assert 'if not defined JDO_PORT set "JDO_PORT=8770"' in source
    assert '--host "%JDO_HOST%" --port "%JDO_PORT%"' in source
    assert "--host 0.0.0.0" not in source
    assert 'import fastapi, uvicorn, multipart, openpyxl' in source
    assert "本脚本不会自动联网下载或安装任何依赖" in source

    executable_lines = [
        line.strip().lower()
        for line in source.splitlines()
        if line.strip()
        and not line.lstrip().lower().startswith(("rem ", "echo "))
    ]
    assert not any("pip install" in line for line in executable_lines)
