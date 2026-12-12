import sys
import types
from pathlib import Path

import numpy as np
import pytest

from sipstuff.sipconfig import PARAKEET_DEFAULT_MODEL, SipCalleeConfig, SipCallerConfig, SttConfig
from sipstuff.stt import stt as stt_mod
from sipstuff.stt.stt import SttError

_BASE = {"server": "pbx", "user": "u", "password": "p"}


class _FakeResult:
    def __init__(self, text: str) -> None:
        self.text = text


class _FakeStream:
    def __init__(self) -> None:
        self.samples = np.zeros(0, dtype=np.float32)
        self.result = _FakeResult("")

    def accept_waveform(self, rate: int, samples: np.ndarray) -> None:
        assert rate == 16000
        assert samples.dtype == np.float32
        self.samples = samples


class _FakeRecognizer:
    created: list[dict[str, object]] = []

    def __init__(self, **kwargs: object) -> None:
        self.kwargs = kwargs
        self.durations: list[float] = []
        _FakeRecognizer.created.append(kwargs)

    @classmethod
    def from_transducer(cls, **kwargs: object) -> "_FakeRecognizer":
        return cls(**kwargs)

    def create_stream(self) -> _FakeStream:
        return _FakeStream()

    def decode_stream(self, stream: _FakeStream) -> None:
        self.durations.append(len(stream.samples) / 16000)
        stream.result = _FakeResult(" hallo welt " if len(stream.samples) > 8000 else "")


def _model_dir(root: Path, name: str = "m") -> Path:
    d = root / name
    d.mkdir(parents=True)
    for f in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"):
        (d / f).write_bytes(b"x")
    return d


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SIP_STT_BACKEND", "SIP_STT_MODEL", "SIP_STT_LIVE_BACKEND", "SIP_STT_LIVE_MODEL", "SIP_STT_DATA_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SIP_SERVER", "pbx")
    monkeypatch.setenv("SIP_USER", "u")
    monkeypatch.setenv("SIP_PASSWORD", "p")
    stt_mod.clear_stt_cache()
    _FakeRecognizer.created.clear()
    monkeypatch.setattr(stt_mod, "_PARAKEET_LANGUAGE_LOGGED", False)


@pytest.fixture
def fake_sherpa(monkeypatch: pytest.MonkeyPatch) -> type[_FakeRecognizer]:
    mod = types.SimpleNamespace(OfflineRecognizer=_FakeRecognizer)
    monkeypatch.setattr(stt_mod, "sherpa_onnx", mod)
    monkeypatch.setattr(stt_mod, "PARAKEET_AVAILABLE", True)
    return _FakeRecognizer


def test_defaults_unchanged_for_other_backends() -> None:
    assert SttConfig().model == "base"
    assert SttConfig(backend="openvino").model == "base"
    assert SttConfig(backend="faster-whisper", model="small").model == "small"


def test_parakeet_default_model_not_whisper_base() -> None:
    assert SttConfig(backend="parakeet").model == PARAKEET_DEFAULT_MODEL


def test_parakeet_explicit_model_kept() -> None:
    assert SttConfig(backend="parakeet", model="/some/dir").model == "/some/dir"
    assert SttConfig(backend="parakeet", model="base").model == "base"


@pytest.mark.parametrize("cls", [SipCallerConfig, SipCalleeConfig])
def test_flat_override_inherits_to_live(cls: type[SipCallerConfig] | type[SipCalleeConfig]) -> None:
    cfg = cls.from_config(overrides={**_BASE, "stt_backend": "parakeet"})
    assert cfg.stt.model == PARAKEET_DEFAULT_MODEL
    assert cfg.stt_live is not None
    assert cfg.stt_live.backend == "parakeet"
    assert cfg.stt_live.model == PARAKEET_DEFAULT_MODEL


def test_env_backend_and_live_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIP_STT_BACKEND", "parakeet")
    cfg = SipCallerConfig.from_config()
    assert cfg.stt.backend == "parakeet"
    assert cfg.stt.model == PARAKEET_DEFAULT_MODEL
    assert cfg.stt_live is not None and cfg.stt_live.model == PARAKEET_DEFAULT_MODEL


def test_mixed_file_whisper_live_parakeet(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIP_STT_MODEL", "small")
    monkeypatch.setenv("SIP_STT_LIVE_BACKEND", "parakeet")
    cfg = SipCalleeConfig.from_config()
    assert cfg.stt.backend == "faster-whisper" and cfg.stt.model == "small"
    assert cfg.stt_live is not None
    assert cfg.stt_live.backend == "parakeet"
    assert cfg.stt_live.model == PARAKEET_DEFAULT_MODEL


def test_mixed_file_parakeet_live_whisper(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIP_STT_BACKEND", "parakeet")
    monkeypatch.setenv("SIP_STT_LIVE_BACKEND", "faster-whisper")
    cfg = SipCalleeConfig.from_config()
    assert cfg.stt.model == PARAKEET_DEFAULT_MODEL
    assert cfg.stt_live is not None
    assert cfg.stt_live.backend == "faster-whisper"
    assert cfg.stt_live.model == "base"


def test_explicit_model_survives_with_parakeet() -> None:
    cfg = SipCallerConfig.from_config(overrides={**_BASE, "stt_backend": "parakeet", "stt_model": "/models/pk"})
    assert cfg.stt.model == "/models/pk"


def test_cli_callee_args_to_config(monkeypatch: pytest.MonkeyPatch) -> None:
    from sipstuff import cli

    monkeypatch.setattr(sys, "argv", ["sipstuff", "callee_live-transcribe", "--stt-backend", "parakeet"])
    overrides = cli._build_callee_overrides(cli.parse_args())
    cfg = SipCalleeConfig.from_config(overrides={**_BASE, **overrides})
    assert cfg.stt.backend == "parakeet"
    assert cfg.stt.model == PARAKEET_DEFAULT_MODEL


def test_cli_callee_default_keeps_env_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    from sipstuff import cli

    monkeypatch.setenv("SIP_STT_BACKEND", "parakeet")
    monkeypatch.setattr(sys, "argv", ["sipstuff", "callee_live-transcribe"])
    overrides = cli._build_callee_overrides(cli.parse_args())
    cfg = SipCalleeConfig.from_config(overrides={**_BASE, **overrides})
    assert cfg.stt.backend == "parakeet"
    assert cfg.stt.model == PARAKEET_DEFAULT_MODEL


def test_cli_stt_subcommand_accepts_parakeet(monkeypatch: pytest.MonkeyPatch) -> None:
    from sipstuff import cli

    monkeypatch.setattr(sys, "argv", ["sipstuff", "stt", "x.wav", "--backend", "parakeet"])
    args = cli.parse_args()
    assert args.backend == "parakeet" and args.model is None


def test_missing_package_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(stt_mod, "PARAKEET_AVAILABLE", False)
    wav = tmp_path / "a.wav"
    _write_wav(wav, 16000, 1.0)
    with pytest.raises(SttError, match="sherpa-onnx"):
        stt_mod.transcribe_wav(wav, backend="parakeet", data_dir=tmp_path)


def test_cuda_rejected(fake_sherpa: type[_FakeRecognizer], tmp_path: Path) -> None:
    wav = tmp_path / "a.wav"
    _write_wav(wav, 16000, 1.0)
    with pytest.raises(SttError, match="CPU only"):
        stt_mod.transcribe_wav(wav, backend="parakeet", device="cuda", data_dir=tmp_path)
    with pytest.raises(SttError, match="CPU only"):
        stt_mod.load_stt_model(SttConfig(backend="parakeet", device="cuda", data_dir=str(tmp_path)))
    assert not fake_sherpa.created


def _write_wav(path: Path, rate: int, seconds: float) -> None:
    import soundfile as sf

    t = np.arange(int(rate * seconds), dtype=np.float32) / rate
    sf.write(str(path), (0.1 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), rate)


def test_transcribe_wav_dispatch_local_dir(fake_sherpa: type[_FakeRecognizer], tmp_path: Path) -> None:
    model_dir = _model_dir(tmp_path, "local-model")
    wav = tmp_path / "a.wav"
    _write_wav(wav, 8000, 2.0)
    text, meta = stt_mod.transcribe_wav(wav, model=str(model_dir), language="de", backend="parakeet")
    assert text == "hallo welt"
    assert meta["language"] is None
    assert meta["language_probability"] is None
    assert meta["audio_duration"] == 2.0
    assert meta["segments"] == [{"start": 0.0, "end": 2.0, "text": "hallo welt"}]
    kwargs = fake_sherpa.created[0]
    assert kwargs["model_type"] == "nemo_transducer"
    assert kwargs["provider"] == "cpu"
    assert str(kwargs["encoder"]).endswith("encoder.int8.onnx")
    assert str(kwargs["tokens"]).endswith("tokens.txt")


def test_transcribe_wav_default_model_found_in_data_dir(fake_sherpa: type[_FakeRecognizer], tmp_path: Path) -> None:
    _model_dir(tmp_path, PARAKEET_DEFAULT_MODEL)
    wav = tmp_path / "a.wav"
    _write_wav(wav, 16000, 1.5)
    text, _ = stt_mod.transcribe_wav(wav, backend="parakeet", data_dir=tmp_path)
    assert text == "hallo welt"


def test_download_when_missing(
    fake_sherpa: type[_FakeRecognizer], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, object]] = []

    def fake_snapshot_download(**kwargs: object) -> str:
        calls.append(kwargs)
        target = Path(str(kwargs["local_dir"]))
        for f in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"):
            (target / f).write_bytes(b"x")
        return str(kwargs["local_dir"])

    import huggingface_hub

    monkeypatch.setattr(huggingface_hub, "snapshot_download", fake_snapshot_download)
    stt_mod.load_stt_model(SttConfig(backend="parakeet", data_dir=str(tmp_path)))
    assert calls[0]["repo_id"] == f"csukuangfj/{PARAKEET_DEFAULT_MODEL}"
    assert calls[0]["local_dir"] == str(tmp_path / PARAKEET_DEFAULT_MODEL)
    assert calls[0]["revision"]

    stt_mod.clear_stt_cache()
    stt_mod.load_stt_model(SttConfig(backend="parakeet", data_dir=str(tmp_path)))
    assert len(calls) == 1


def test_whisper_name_rejected_for_parakeet(fake_sherpa: type[_FakeRecognizer], tmp_path: Path) -> None:
    with pytest.raises(SttError, match="Unknown parakeet model"):
        stt_mod.load_stt_model(SttConfig(backend="parakeet", model="base", data_dir=str(tmp_path)))


def test_incomplete_local_dir_rejected(fake_sherpa: type[_FakeRecognizer], tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    with pytest.raises(SttError, match="lacks"):
        stt_mod.load_stt_model(SttConfig(backend="parakeet", model=str(tmp_path / "empty")))


def test_long_audio_is_chunked_at_quiet_points(fake_sherpa: type[_FakeRecognizer], tmp_path: Path) -> None:
    model_dir = _model_dir(tmp_path, "m")
    rate = 16000
    audio = 0.1 * np.sin(2 * np.pi * 220 * np.arange(100 * rate, dtype=np.float32) / rate)
    audio[int(35 * rate) : int(36 * rate)] = 0.0
    import soundfile as sf

    wav = tmp_path / "long.wav"
    sf.write(str(wav), audio.astype(np.float32), rate)
    _, meta = stt_mod.transcribe_wav(wav, model=str(model_dir), backend="parakeet")
    segments = meta["segments"]
    assert len(segments) == 3
    assert 35.0 <= segments[0]["end"] <= 36.0
    assert all(s["end"] - s["start"] <= 40.0 for s in segments)
    assert segments[-1]["end"] == pytest.approx(100.0, abs=0.01)


def test_live_thread_dispatch(fake_sherpa: type[_FakeRecognizer], tmp_path: Path) -> None:
    from unittest.mock import MagicMock

    from sipstuff.stt.live import LiveTranscriptionThread

    cfg = SttConfig(backend="parakeet", model=str(_model_dir(tmp_path)))
    recognizer = stt_mod.load_stt_model(cfg)
    seen: list[tuple[str, float, float]] = []
    thread = LiveTranscriptionThread(
        MagicMock(), stt_config=cfg, model=recognizer, on_transcript=lambda t, s, e: seen.append((t, s, e))
    )
    chunk = np.full(16000, 0.1, dtype=np.float32)
    assert thread._transcribe_parakeet(chunk) == ["hallo welt"]
    thread._transcribe(chunk, 1.0, 2.0)
    assert seen == [("hallo welt", 1.0, 2.0)]
    assert thread.segments[0]["text"] == "hallo welt"


def test_live_thread_missing_package(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import MagicMock

    from sipstuff.stt import live

    monkeypatch.setattr(live, "PARAKEET_AVAILABLE", False)
    with pytest.raises(ImportError, match="sherpa-onnx"):
        live.LiveTranscriptionThread(MagicMock(), stt_config=SttConfig(backend="parakeet"))
