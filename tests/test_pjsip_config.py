import pytest

from sipstuff.sipconfig import SipCalleeConfig, SipCallerConfig, SipEndpointConfig

_BASE = {"server": "pbx", "user": "u", "password": "p"}
_CLASSES = [SipEndpointConfig, SipCallerConfig, SipCalleeConfig]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PJSIP_LOG_LEVEL", raising=False)
    monkeypatch.delenv("PJSIP_CONSOLE_LEVEL", raising=False)


@pytest.mark.parametrize("cls", _CLASSES)
class TestPjsipLogLevel:
    def test_default(self, cls: type[SipEndpointConfig]) -> None:
        assert cls.from_config(overrides=dict(_BASE)).pjsip.log_level == 3

    def test_override_applied(self, cls: type[SipEndpointConfig]) -> None:
        cfg = cls.from_config(overrides={**_BASE, "pjsip_log_level": 5})
        assert cfg.pjsip.log_level == 5

    def test_override_beats_env(self, cls: type[SipEndpointConfig], monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PJSIP_LOG_LEVEL", "1")
        cfg = cls.from_config(overrides={**_BASE, "pjsip_log_level": 5})
        assert cfg.pjsip.log_level == 5

    def test_env_without_override(self, cls: type[SipEndpointConfig], monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PJSIP_LOG_LEVEL", "2")
        assert cls.from_config(overrides=dict(_BASE)).pjsip.log_level == 2

    def test_override_zero(self, cls: type[SipEndpointConfig]) -> None:
        cfg = cls.from_config(overrides={**_BASE, "pjsip_log_level": 0})
        assert cfg.pjsip.log_level == 0
