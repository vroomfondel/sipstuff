import pytest

from sipstuff.sipconfig import SipCalleeConfig, SipCallerConfig, SttConfig

_BASE = {"server": "pbx", "user": "u", "password": "p"}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SIP_STT_OPENVINO_DEVICE", "SIP_STT_LIVE_OPENVINO_DEVICE", "SIP_STT_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SIP_SERVER", "pbx")
    monkeypatch.setenv("SIP_USER", "u")
    monkeypatch.setenv("SIP_PASSWORD", "p")


def test_openvino_device_default() -> None:
    assert SttConfig().openvino_device == "CPU"


@pytest.mark.parametrize("cls", [SipCallerConfig, SipCalleeConfig])
def test_openvino_device_flat_override(cls: type[SipCallerConfig] | type[SipCalleeConfig]) -> None:
    cfg = cls.from_config(overrides={**_BASE, "stt_backend": "openvino", "stt_openvino_device": "GPU"})
    assert cfg.stt.openvino_device == "GPU"
    assert cfg.stt_live is not None
    assert cfg.stt_live.openvino_device == "GPU"


def test_openvino_device_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIP_STT_OPENVINO_DEVICE", "GPU.0")
    assert SipCallerConfig.from_config().stt.openvino_device == "GPU.0"
