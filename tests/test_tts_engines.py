import math
import queue
import time
import wave
from collections.abc import Callable, Iterator
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from sipstuff.audio import resample_linear
from sipstuff.sipconfig import TtsConfig
from sipstuff.tts import tts as tts_mod
from sipstuff.tts.engines import AudioArray, FallbackEngine, TtsEngine, TtsError
from sipstuff.tts.live import SAMPLES_PER_FRAME, LiveTTSProducer
from sipstuff.tts.tts import clear_tts_cache, generate_wav, load_tts_model, synthesize_audio


def _tone(n: int, amp: float = 0.5) -> AudioArray:
    return (np.sin(np.linspace(0, 40, n)) * amp).astype(np.float32)


class FakeEngine:
    def __init__(
        self,
        name: str = "fake",
        rate: int = 24000,
        samples: int = 2400,
        chunk_sizes: list[int] | None = None,
        fail_synth: bool = False,
        fail_stream_at: int | None = None,
    ):
        self.name = name
        self.description = f"fake {name}"
        self.rate = rate
        self.samples = samples
        self.chunk_sizes = [samples] if chunk_sizes is None else chunk_sizes
        self.fail_synth = fail_synth
        self.fail_stream_at = fail_stream_at
        self.synth_calls = 0
        self.stream_calls = 0

    def synth(self, text: str) -> tuple[AudioArray, int]:
        self.synth_calls += 1
        if self.fail_synth:
            raise TtsError(f"{self.name} synth boom")
        return _tone(self.samples), self.rate

    def stream(self, text: str) -> Iterator[tuple[AudioArray, int]]:
        self.stream_calls += 1
        for i, size in enumerate(self.chunk_sizes):
            if self.fail_stream_at == i:
                raise TtsError(f"{self.name} stream boom")
            yield _tone(size), self.rate
        if self.fail_stream_at == len(self.chunk_sizes):
            raise TtsError(f"{self.name} stream boom")


class FakePiper(FakeEngine):
    instances: list["FakePiper"] = []

    def __init__(self, model: str, data_dir: str | Path | None = None, use_cuda: bool = False):
        super().__init__(name="piper", rate=22050, samples=2205)
        self.model_path = Path("/nonexistent") / f"{model}.onnx"
        self.data_dir = Path("/nonexistent")
        FakePiper.instances.append(self)


class FakePhonon(FakeEngine):
    instances: list["FakePhonon"] = []
    fail_load = False
    fail_synth_default = False

    def __init__(self, model: str, voice: str | None, lang: str, voice_catalog: str | None = None):
        if FakePhonon.fail_load:
            raise TtsError("phonon load boom")
        super().__init__(name="phonon", rate=24000, samples=2400, fail_synth=FakePhonon.fail_synth_default)
        FakePhonon.instances.append(self)


@pytest.fixture(autouse=True)
def _patched_engines(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    FakePiper.instances = []
    FakePhonon.instances = []
    FakePhonon.fail_load = False
    FakePhonon.fail_synth_default = False
    monkeypatch.setattr(tts_mod, "PiperEngine", FakePiper)
    monkeypatch.setattr(tts_mod, "PhononEngine", FakePhonon)
    clear_tts_cache()
    yield
    clear_tts_cache()


class TestFallbackEngine:
    def _make(self, primary: FakeEngine) -> tuple[FallbackEngine, FakeEngine, list[int]]:
        fallback = FakeEngine(name="fb", rate=16000, samples=1600, chunk_sizes=[100, 200])
        built: list[int] = []

        def factory() -> TtsEngine:
            built.append(1)
            return fallback

        return FallbackEngine(primary, factory), fallback, built

    def test_metadata(self) -> None:
        eng, _, _ = self._make(FakeEngine(name="main"))
        assert eng.name == "main"
        assert "fake main" in eng.description
        assert "fallback" in eng.description

    def test_primary_success_does_not_build_fallback(self) -> None:
        primary = FakeEngine(name="main")
        eng, _, built = self._make(primary)
        audio, rate = eng.synth("hi")
        assert rate == 24000 and len(audio) == 2400
        assert built == []
        assert [c for c in eng.stream("hi")]
        assert built == []

    def test_synth_failure_uses_fallback_once(self) -> None:
        eng, fallback, built = self._make(FakeEngine(name="main", fail_synth=True))
        for _ in range(3):
            audio, rate = eng.synth("hi")
            assert rate == 16000 and len(audio) == 1600
        assert len(built) == 1
        assert fallback.synth_calls == 3

    def test_stream_falls_back_before_first_chunk(self) -> None:
        eng, _, built = self._make(FakeEngine(name="main", chunk_sizes=[10], fail_stream_at=0))
        chunks = list(eng.stream("hi"))
        assert [len(a) for a, _ in chunks] == [100, 200]
        assert {r for _, r in chunks} == {16000}
        assert len(built) == 1

    def test_stream_reraises_after_first_chunk(self) -> None:
        eng, _, built = self._make(FakeEngine(name="main", chunk_sizes=[10, 20], fail_stream_at=1))
        it = eng.stream("hi")
        first, _ = next(it)
        assert len(first) == 10
        with pytest.raises(TtsError, match="stream boom"):
            next(it)
        assert built == []

    def test_empty_primary_stream_yields_nothing(self) -> None:
        eng, _, built = self._make(FakeEngine(name="main", chunk_sizes=[]))
        assert list(eng.stream("hi")) == []
        assert built == []


class TestLoadTtsModel:
    def test_piper_never_touches_phonon(self) -> None:
        info = load_tts_model(TtsConfig(engine="piper"))
        assert info.engine.name == "piper"
        assert FakePhonon.instances == []
        assert info.model_path is not None

    def test_phonon_load_failure_raises(self) -> None:
        FakePhonon.fail_load = True
        with pytest.raises(TtsError, match="phonon load boom"):
            load_tts_model(TtsConfig(engine="phonon"))
        assert FakePiper.instances == []

    def test_phonon_success(self) -> None:
        info = load_tts_model(TtsConfig(engine="phonon"))
        assert info.engine is FakePhonon.instances[0]
        assert FakePiper.instances == []

    def test_auto_phonon_load_failure_uses_piper(self) -> None:
        FakePhonon.fail_load = True
        info = load_tts_model(TtsConfig(engine="auto"))
        assert info.engine.name == "piper"
        audio, rate = info.engine.synth("hi")
        assert rate == 22050 and len(audio) == 2205

    def test_auto_phonon_synth_failure_still_yields_audio(self) -> None:
        FakePhonon.fail_synth_default = True
        audio, rate = synthesize_audio("hallo", tts_config=TtsConfig(engine="auto"))
        assert rate == 22050
        assert len(audio) == 2205
        assert len(FakePiper.instances) == 1

    def test_auto_phonon_ok_does_not_build_piper(self) -> None:
        audio, rate = synthesize_audio("hallo", tts_config=TtsConfig(engine="auto"))
        assert rate == 24000
        assert FakePiper.instances == []

    def test_auto_wraps_in_fallback_engine(self) -> None:
        info = load_tts_model(TtsConfig(engine="auto"))
        assert isinstance(info.engine, FallbackEngine)

    def test_cached_for_equal_configs(self) -> None:
        a = load_tts_model(TtsConfig(engine="auto"))
        b = load_tts_model(TtsConfig(engine="auto"))
        assert a is b
        assert len(FakePhonon.instances) == 1

    def test_sample_rate_does_not_change_cache_key(self) -> None:
        a = load_tts_model(TtsConfig(engine="piper", sample_rate=8000))
        b = load_tts_model(TtsConfig(engine="piper", sample_rate=16000))
        assert a is b

    @pytest.mark.parametrize(
        "other",
        [
            {"engine": "phonon"},
            {"phonon_voice": "Berta"},
            {"phonon_lang": "en"},
            {"phonon_voice_catalog": "/cat"},
            {"phonon_model": "hf://x/y"},
            {"model": "other-model"},
            {"use_cuda": True},
            {"data_dir": "/somewhere"},
        ],
    )
    def test_different_configs_differ(self, other: dict[str, object]) -> None:
        a = load_tts_model(TtsConfig(engine="auto"))
        b = load_tts_model(TtsConfig(engine="auto").model_copy(update=other))
        assert a is not b

    def test_clear_cache_reloads(self) -> None:
        a = load_tts_model(TtsConfig(engine="piper"))
        clear_tts_cache()
        assert load_tts_model(TtsConfig(engine="piper")) is not a


class TestSynthesis:
    def test_resamples_to_requested_rate(self) -> None:
        audio, rate = synthesize_audio("hallo", tts_config=TtsConfig(engine="phonon", sample_rate=16000))
        assert rate == 16000
        assert len(audio) == 1600
        assert audio.dtype == np.float32

    def test_native_rate_when_zero(self) -> None:
        audio, rate = synthesize_audio("hallo", tts_config=TtsConfig(engine="phonon"))
        assert rate == 24000 and len(audio) == 2400

    def test_explicit_rate_overrides_config(self) -> None:
        audio, rate = synthesize_audio(
            "hallo", sample_rate=8000, tts_config=TtsConfig(engine="phonon", sample_rate=16000)
        )
        assert rate == 8000
        assert len(audio) == 800

    def test_empty_text_raises(self) -> None:
        with pytest.raises(TtsError):
            synthesize_audio("   ", tts_config=TtsConfig(engine="phonon"))
        with pytest.raises(TtsError):
            generate_wav("", tts_config=TtsConfig(engine="phonon"))

    def test_empty_engine_output_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(FakePhonon, "synth", lambda self, text: (np.zeros(0, dtype=np.float32), 24000))
        with pytest.raises(TtsError, match="no output"):
            synthesize_audio("hallo", tts_config=TtsConfig(engine="phonon"))

    def test_generate_wav_format(self, tmp_path: Path) -> None:
        out = tmp_path / "o.wav"
        path = generate_wav("hallo", output_path=out, tts_config=TtsConfig(engine="phonon", sample_rate=16000))
        assert path == out
        with wave.open(str(out), "rb") as w:
            assert w.getnchannels() == 1
            assert w.getsampwidth() == 2
            assert w.getframerate() == 16000
            assert w.getnframes() == 1600
        assert sf.info(str(out)).subtype == "PCM_16"

    def test_generate_wav_explicit_rate_overrides(self, tmp_path: Path) -> None:
        out = generate_wav(
            "hallo",
            output_path=tmp_path / "o.wav",
            sample_rate=8000,
            tts_config=TtsConfig(engine="phonon", sample_rate=16000),
        )
        with wave.open(str(out), "rb") as w:
            assert w.getframerate() == 8000
            assert w.getnframes() == 800

    def test_generate_wav_temp_file(self) -> None:
        out = generate_wav("hallo", tts_config=TtsConfig(engine="phonon"))
        try:
            assert out.exists() and out.suffix == ".wav"
        finally:
            out.unlink()

    def test_legacy_signature_uses_piper_path(self) -> None:
        audio, rate = synthesize_audio("hallo", sample_rate=16000)
        assert rate == 16000
        assert len(audio) == int(2400 * 16000 / 24000)


def _collect(q: "queue.Queue[bytes]", timeout: float = 5.0) -> list[bytes]:
    items: list[bytes] = []
    while True:
        item = q.get(timeout=timeout)
        items.append(item)
        if item == b"__EOS__":
            return items


@pytest.fixture
def producer_factory(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Callable[[FakeEngine], tuple[LiveTTSProducer, "queue.Queue[bytes]"]]]:
    started: list[LiveTTSProducer] = []

    def make(engine: FakeEngine) -> tuple[LiveTTSProducer, "queue.Queue[bytes]"]:
        info = tts_mod.TtsModelInfo(engine=engine)
        monkeypatch.setattr(tts_mod, "load_tts_model", lambda cfg: info)
        q: "queue.Queue[bytes]" = queue.Queue()
        prod = LiveTTSProducer(TtsConfig(engine="phonon"), q)
        prod.start()
        started.append(prod)
        return prod, q

    yield make
    for p in started:
        p.stop()


class TestLiveProducer:
    def test_frames_are_exact_and_eos_last(
        self, producer_factory: Callable[[FakeEngine], tuple[LiveTTSProducer, "queue.Queue[bytes]"]]
    ) -> None:
        sizes = [1001, 2503, 777, 1]
        prod, q = producer_factory(FakeEngine(rate=24000, chunk_sizes=sizes))
        prod.speak("hallo")
        items = _collect(q)
        assert items[-1] == b"__EOS__"
        frames = items[:-1]
        assert frames and all(len(f) == SAMPLES_PER_FRAME * 2 for f in frames)
        total = sum(len(resample_linear(_tone(n), 24000, 16000)) for n in sizes)
        assert len(frames) == math.ceil(total / SAMPLES_PER_FRAME)
        assert b"__EOS__" not in frames

    def test_native_rate_exact_multiple(
        self, producer_factory: Callable[[FakeEngine], tuple[LiveTTSProducer, "queue.Queue[bytes]"]]
    ) -> None:
        prod, q = producer_factory(FakeEngine(rate=16000, chunk_sizes=[320, 640]))
        prod.speak("hallo")
        items = _collect(q)
        assert len(items) == 4

    def test_blank_text_ignored(
        self, producer_factory: Callable[[FakeEngine], tuple[LiveTTSProducer, "queue.Queue[bytes]"]]
    ) -> None:
        prod, q = producer_factory(FakeEngine(rate=16000, chunk_sizes=[320]))
        prod.speak("   ")
        prod.speak("x")
        items = _collect(q)
        assert len(items) == 2
        assert q.empty()

    def test_failing_utterance_does_not_kill_thread(
        self, producer_factory: Callable[[FakeEngine], tuple[LiveTTSProducer, "queue.Queue[bytes]"]]
    ) -> None:
        engine = FakeEngine(rate=16000, chunk_sizes=[320], fail_stream_at=0)
        prod, q = producer_factory(engine)
        prod.speak("bad")
        assert _collect(q) == [b"__EOS__"]
        assert engine.stream_calls == 1
        engine.fail_stream_at = None
        prod.speak("good")
        items = _collect(q)
        assert items[-1] == b"__EOS__"
        assert len(items) == 2
        assert engine.stream_calls == 2
