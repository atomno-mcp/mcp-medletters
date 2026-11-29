from __future__ import annotations

from unittest.mock import Mock

import pytest

from mcp_medletters import __version__, server
from mcp_medletters.config import PREFIX, Settings


@pytest.fixture(autouse=True)
def clear_config(monkeypatch):
    for suffix in ("BASE_URL", "API_KEY", "TIMEOUT", "LOG_LEVEL"):
        monkeypatch.delenv(f"{PREFIX}_{suffix}", raising=False)


class TestHelp:
    @pytest.mark.parametrize("flag", ["--help", "-h"])
    def test_help_without_server(self, flag, capsys, monkeypatch):
        run = Mock()
        monkeypatch.setattr(server.mcp, "run", run)
        with pytest.raises(SystemExit) as result:
            server.main([flag])
        assert result.value.code == 0
        assert "usage: " + server.PACKAGE in capsys.readouterr().out
        run.assert_not_called()


class TestVersion:
    @pytest.mark.parametrize("flag", ["--version", "-V"])
    def test_version_without_server(self, flag, capsys, monkeypatch):
        run = Mock()
        monkeypatch.setattr(server.mcp, "run", run)
        with pytest.raises(SystemExit) as result:
            server.main([flag])
        assert result.value.code == 0
        assert capsys.readouterr().out.strip() == f"{server.PACKAGE} {__version__}"
        run.assert_not_called()


class TestTransportValidation:
    @pytest.mark.parametrize("transport", ["stdio", "http", "sse", "streamable-http"])
    def test_supported_transport(self, transport, monkeypatch):
        run = Mock()
        monkeypatch.setattr(server.mcp, "run", run)
        assert server.main(["--transport", transport]) == 0
        options = (
            {}
            if transport == "stdio"
            else {
                "host": "127.0.0.1",
                "port": 8000,
                "host_origin_protection": True,
                "allowed_hosts": [],
                "allowed_origins": [],
            }
        )
        run.assert_called_once_with(transport=transport, show_banner=False, **options)

    @pytest.mark.parametrize("host", ["0.0.0.0", "192.0.2.1", "outbound.example.invalid"])
    def test_non_loopback_bind_is_rejected(self, host):
        with pytest.raises(SystemExit) as result:
            server.main(["--transport", "streamable-http", "--host", host])
        assert result.value.code == 2

    def test_unknown_transport(self):
        with pytest.raises(SystemExit) as result:
            server.main(["--transport", "invalid"])
        assert result.value.code == 2


class TestLogLevelValidation:
    def test_cli_overrides_env(self, monkeypatch):
        logger = Mock()
        monkeypatch.setenv(f"{PREFIX}_LOG_LEVEL", "not-valid")
        monkeypatch.setattr(server.logging, "basicConfig", logger)
        monkeypatch.setattr(server.mcp, "run", Mock())
        assert server.main(["--log-level", "debug"]) == 0
        logger.assert_called_once_with(level="DEBUG")

    def test_env_normalizes_case(self, monkeypatch):
        logger = Mock()
        monkeypatch.setenv(f"{PREFIX}_LOG_LEVEL", "info")
        monkeypatch.setattr(server.logging, "basicConfig", logger)
        monkeypatch.setattr(server.mcp, "run", Mock())
        assert server.main([]) == 0
        logger.assert_called_once_with(level="INFO")


class TestParserDefaults:
    def test_values(self):
        args = server._build_arg_parser().parse_args([])
        assert (args.transport, args.host, args.port) == ("stdio", "127.0.0.1", 8000)
        assert isinstance(args.port, int)


class TestInvalidEnvBailsOutCleanly:
    @pytest.mark.parametrize(
        ("suffix", "value"),
        [("LOG_LEVEL", "bad"), ("TIMEOUT", "nan"), ("BASE_URL", "https://unknown.invalid")],
    )
    def test_clean_exit(self, suffix, value, monkeypatch, capsys):
        monkeypatch.setenv(f"{PREFIX}_{suffix}", value)
        with pytest.raises(SystemExit) as result:
            server.main([])
        assert result.value.code == 2
        err = capsys.readouterr().err
        assert f"{PREFIX}_{suffix}" in err
        assert value not in err

    def test_bad_port(self, capsys):
        with pytest.raises(SystemExit) as result:
            server.main(["--port", "65536"])
        assert result.value.code == 2
        assert "--port must be from 1 to 65535" in capsys.readouterr().err


@pytest.mark.parametrize(
    "base", ["https://cabinet.atomno-data.ru", "http://127.0.0.1:8082", "http://[::1]:8082"]
)
def test_explicit_destinations(base, monkeypatch):
    monkeypatch.setenv(f"{PREFIX}_BASE_URL", base)
    assert Settings.from_env().base_url == base


@pytest.mark.parametrize(
    "base",
    [
        "https://cabinet.atomno-api.ru.attacker.invalid",
        "http://127.0.0.1:123/@x",
        "http://[::1]:99999",
    ],
)
def test_invalid_destinations(base, monkeypatch):
    monkeypatch.setenv(f"{PREFIX}_BASE_URL", base)
    with pytest.raises(ValueError, match="BASE_URL"):
        Settings.from_env()


def test_unsafe_key_is_not_logged(monkeypatch, capsys):
    monkeypatch.setenv(f"{PREFIX}_API_KEY", "a key with spaces")
    with pytest.raises(SystemExit):
        server.main([])
    err = capsys.readouterr().err
    assert f"{PREFIX}_API_KEY" in err and "a key with spaces" not in err
