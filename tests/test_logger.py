# Copyright 2026 Cisco Systems, Inc. and its affiliates
#
# SPDX-License-Identifier: Apache-2.0

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

PROJECT_DIR = Path(__file__).resolve().parent.parent


def _run_logging(code: str, **settings: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    for name in (
        "LOG_FILE",
        "LOG_FILE_FORMAT",
        "LOG_FILE_MAX_BYTES",
        "LOG_FILE_BACKUP_COUNT",
        "LOG_COLORS",
    ):
        env.pop(name, None)
    env.update(settings)
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=PROJECT_DIR,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_logging_without_file_keeps_console_output():
    result = _run_logging(
        'from logger import logger; logger.info("tool invoked", ise_api="/ers/config")'
    )

    assert result.returncode == 0
    assert "tool invoked" in result.stderr
    assert "/ers/config" in result.stderr
    assert "\x1b[" not in result.stderr


@pytest.mark.parametrize("file_format", [None, "jsonl"])
def test_file_contains_json_events_and_stderr_stays_human_readable(
    tmp_path, file_format
):
    tracefile = tmp_path / "audit.jsonl"
    settings = {"LOG_FILE": str(tracefile)}
    if file_format is not None:
        settings["LOG_FILE_FORMAT"] = file_format
    result = _run_logging(
        "import logging; from pathlib import Path; from logger import logger; "
        'logger.info("tool invoked", ise_api="/ers/config", path=Path("/tmp")); '
        'logging.getLogger("external").warning("other warning")',
        **settings,
    )

    assert result.returncode == 0, result.stderr
    assert "tool invoked" in result.stderr
    assert "\x1b[" not in result.stderr
    assert result.stderr.splitlines()[-1] == "other warning"
    events = [json.loads(line) for line in tracefile.read_text().splitlines()]
    assert len(events) == 2
    assert events[0]["event"] == "tool invoked"
    assert events[0]["ise_api"] == "/ers/config"
    assert events[0]["path"] == "/tmp"
    assert events[0]["level"] == "info"
    assert events[0]["logger"] == "ise-mcp-server"
    assert events[0]["filename"] == "<string>"
    assert isinstance(events[0]["lineno"], int)
    assert events[0]["timestamp"].endswith("Z")
    assert events[1]["event"] == "other warning"
    assert events[1]["logger"] == "external"


def test_text_file_contains_human_readable_events_without_ansi(tmp_path):
    tracefile = tmp_path / "audit.log"
    result = _run_logging(
        "import logging; from logger import logger; "
        'logger.info("tool invoked", ise_api="/ers/config"); '
        'logging.getLogger("external").warning("other warning")',
        LOG_FILE=str(tracefile),
        LOG_FILE_FORMAT="text",
        LOG_COLORS="true",
    )

    assert result.returncode == 0, result.stderr
    assert "\x1b[" in result.stderr
    assert result.stderr.splitlines()[-1] == "other warning"
    lines = tracefile.read_text().splitlines()
    assert len(lines) == 2
    assert "tool invoked" in lines[0]
    assert "ise_api=/ers/config" in lines[0]
    timestamp, message = lines[1].split(maxsplit=1)
    assert datetime.fromisoformat(timestamp).tzinfo == UTC
    assert "[warning" in message
    assert "[external]" in message
    assert "other warning" in message
    assert "\x1b[" not in tracefile.read_text()


@pytest.mark.parametrize("fastmcp_log_enabled", ["true", "false"])
def test_fastmcp_events_are_written_once_to_stderr_and_file(
    tmp_path, fastmcp_log_enabled
):
    tracefile = tmp_path / "audit.jsonl"
    result = _run_logging(
        "import logging; import logger; import fastmcp; "
        'logging.getLogger("fastmcp.server").error("tool call failed")',
        LOG_FILE=str(tracefile),
        FASTMCP_LOG_ENABLED=fastmcp_log_enabled,
        FASTMCP_LOG_LEVEL="INFO",
        FASTMCP_ENABLE_RICH_LOGGING="false",
    )

    assert result.returncode == 0, result.stderr
    assert result.stderr.count("tool call failed") == 1
    event = json.loads(tracefile.read_text())
    assert event["logger"] == "fastmcp.server"
    assert event["level"] == "error"
    assert event["event"] == "tool call failed"


def test_uvicorn_access_events_are_written_at_info(tmp_path):
    tracefile = tmp_path / "audit.jsonl"
    result = _run_logging(
        "import logging; import logger; import uvicorn; "
        'uvicorn.Config("server:ise_mcp_server", log_config=None); '
        'logging.getLogger("uvicorn.access").info("POST /mcp HTTP/1.1 200")',
        LOG_FILE=str(tracefile),
        DEBUG_MCP="false",
    )

    assert result.returncode == 0, result.stderr
    assert result.stderr.strip() == "POST /mcp HTTP/1.1 200"
    event = json.loads(tracefile.read_text())
    assert event["logger"] == "uvicorn.access"
    assert event["level"] == "info"
    assert event["event"] == "POST /mcp HTTP/1.1 200"


def test_setup_logging_removes_previous_fastmcp_file_handler(tmp_path):
    first_file = tmp_path / "first.jsonl"
    second_file = tmp_path / "second.jsonl"
    result = _run_logging(
        """
import logging
import os

import logger
import fastmcp

fastmcp_logger = logging.getLogger("fastmcp.server")
fastmcp_logger.error("first event")
os.environ["LOG_FILE"] = os.environ["SECOND_LOG_FILE"]
logger.setup_logging()
fastmcp_logger.error("second event")
del os.environ["LOG_FILE"]
logger.setup_logging()
fastmcp_logger.error("console only")
""",
        LOG_FILE=str(first_file),
        SECOND_LOG_FILE=str(second_file),
        FASTMCP_LOG_ENABLED="true",
        FASTMCP_LOG_LEVEL="INFO",
        FASTMCP_ENABLE_RICH_LOGGING="false",
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(first_file.read_text())["event"] == "first event"
    assert json.loads(second_file.read_text())["event"] == "second event"
    assert result.stderr.count("console only") == 1


@pytest.mark.parametrize("file_format", ["jsonl", "text"])
def test_file_rotation_honors_backup_count(tmp_path, file_format):
    tracefile = tmp_path / "audit.log"
    result = _run_logging(
        "from logger import logger; "
        '[logger.info("tool invoked", index=i) for i in range(30)]',
        LOG_FILE=str(tracefile),
        LOG_FILE_FORMAT=file_format,
        LOG_FILE_MAX_BYTES="350",
        LOG_FILE_BACKUP_COUNT="2",
    )

    assert result.returncode == 0, result.stderr
    assert tracefile.exists()
    assert (tmp_path / "audit.log.1").exists()
    assert (tmp_path / "audit.log.2").exists()
    assert not (tmp_path / "audit.log.3").exists()
    for path in tmp_path.iterdir():
        for line in path.read_text().splitlines():
            if file_format == "jsonl":
                assert json.loads(line)["event"] == "tool invoked"
            else:
                assert "tool invoked" in line


@pytest.mark.parametrize("file_format", ["jsonl", "text"])
def test_foreign_exception_is_preserved_in_stderr_and_file(tmp_path, file_format):
    tracefile = tmp_path / "audit.log"
    result = _run_logging(
        "import logging; import logger; "
        'error = RuntimeError("boom"); '
        'logging.getLogger("external").error("failed", exc_info=(type(error), error, error.__traceback__))',
        LOG_FILE=str(tracefile),
        LOG_FILE_FORMAT=file_format,
    )

    assert result.returncode == 0, result.stderr
    assert "failed\nRuntimeError: boom" in result.stderr
    if file_format == "jsonl":
        event = json.loads(tracefile.read_text().splitlines()[0])
        assert event["event"] == "failed"
        assert "RuntimeError: boom" in event["exception"]
    else:
        text = tracefile.read_text()
        assert "failed" in text
        assert text.count("RuntimeError: boom") == 1


def test_invalid_rotation_settings_fail_at_startup(tmp_path):
    tracefile = tmp_path / "audit.jsonl"
    result = _run_logging(
        "import logger",
        LOG_FILE=str(tracefile),
        LOG_FILE_BACKUP_COUNT="0",
    )

    assert result.returncode != 0
    assert "LOG_FILE_BACKUP_COUNT must be a positive integer" in result.stderr
    assert not tracefile.exists()


def test_invalid_file_format_fails_at_startup(tmp_path):
    tracefile = tmp_path / "audit.log"
    result = _run_logging(
        "import logger",
        LOG_FILE=str(tracefile),
        LOG_FILE_FORMAT="csv",
    )

    assert result.returncode != 0
    assert "LOG_FILE_FORMAT must be 'jsonl' or 'text'" in result.stderr
    assert not tracefile.exists()
