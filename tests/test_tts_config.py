import pytest

from sipstuff.sipconfig import SipCalleeConfig, SipCallerConfig, TtsConfig

_BASE = {"server": "pbx", "user": "u", "password": "p"}

_TTS_ENV = (
    "SIP_TTS_ENGINE",
    "SIP_TTS_PHONON_MODEL",
    "SIP_TTS_PHONON_VOICE",
    "SIP_TTS_PHONON_LANG",
    "SIP_TTS_PHONON_VOICE_CATALOG",
    "SIP_TTS_MODEL",
    "SIP_TTS_SAMPLE_RATE",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _TTS_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SIP_SERVER", "pbx")
    monkeypatch.setenv("SIP_USER", "u")
    monkeypatch.setenv("SIP_PASSWORD", "p")


class TestTtsConfigDefaults:
    def test_defaults(self) -> None:
        cfg = TtsConfig()
        assert cfg.engine == "auto"
        assert cfg.phonon_model == "hf://gradium/phonon-40m-de"
        assert cfg.phonon_voice == "Anton"
        assert cfg.phonon_lang == "de"
        assert cfg.model == "de_DE-thorsten-high"

    @pytest.mark.parametrize("engine", ["auto", "phonon", "piper"])
    def test_valid_engines(self, engine: str) -> None:
        assert TtsConfig(engine=engine).engine == engine

    @pytest.mark.parametrize("engine", ["espeak", "", "PIPER"])
    def test_invalid_engine_rejected(self, engine: str) -> None:
        with pytest.raises(Exception):
            TtsConfig(engine=engine)

    def test_voice_can_be_none(self) -> None:
        assert TtsConfig(phonon_voice=None).phonon_voice is None


class TestTtsEnv:
    def test_env_vars_map(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SIP_TTS_ENGINE", "phonon")
        monkeypatch.setenv("SIP_TTS_PHONON_MODEL", "hf://x/y")
        monkeypatch.setenv("SIP_TTS_PHONON_VOICE", "Berta")
        monkeypatch.setenv("SIP_TTS_PHONON_LANG", "en")
        cfg = SipCallerConfig.from_config()
        assert cfg.tts.engine == "phonon"
        assert cfg.tts.phonon_model == "hf://x/y"
        assert cfg.tts.phonon_voice == "Berta"
        assert cfg.tts.phonon_lang == "en"

    def test_env_vars_map_callee(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SIP_TTS_ENGINE", "piper")
        monkeypatch.setenv("SIP_TTS_PHONON_VOICE", "Berta")
        cfg = SipCalleeConfig.from_config()
        assert cfg.tts.engine == "piper"
        assert cfg.tts.phonon_voice == "Berta"

    def test_voice_catalog_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        assert SipCallerConfig.from_config().tts.phonon_voice_catalog is None
        monkeypatch.setenv("SIP_TTS_PHONON_VOICE_CATALOG", "/cat")
        assert SipCallerConfig.from_config().tts.phonon_voice_catalog == "/cat"

    def test_invalid_env_engine_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SIP_TTS_ENGINE", "bogus")
        with pytest.raises(Exception):
            SipCallerConfig.from_config()

    def test_defaults_without_env(self) -> None:
        cfg = SipCallerConfig.from_config()
        assert cfg.tts.engine == "auto"


class TestFlatOverrides:
    FLAT = {
        "tts_engine": "piper",
        "phonon_model": "hf://a/b",
        "phonon_voice": "Clara",
        "phonon_lang": "fr",
        "phonon_voice_catalog": "/cat",
        "piper_model": "en_US-x",
        "tts_sample_rate": 8000,
        "tts_cuda": True,
        "tts_data_dir": "/tmp/voices",
    }

    def _check(self, cfg: TtsConfig) -> None:
        assert cfg.engine == "piper"
        assert cfg.phonon_model == "hf://a/b"
        assert cfg.phonon_voice == "Clara"
        assert cfg.phonon_lang == "fr"
        assert cfg.phonon_voice_catalog == "/cat"
        assert cfg.model == "en_US-x"
        assert cfg.sample_rate == 8000
        assert cfg.use_cuda is True
        assert cfg.data_dir == "/tmp/voices"

    def test_caller_from_config(self) -> None:
        self._check(SipCallerConfig.from_config(overrides=dict(self.FLAT)).tts)

    def test_callee_from_config(self) -> None:
        self._check(SipCalleeConfig.from_config(overrides=dict(self.FLAT)).tts)

    def test_caller_direct(self) -> None:
        self._check(SipCallerConfig(**_BASE, **self.FLAT).tts)

    def test_callee_direct(self) -> None:
        self._check(SipCalleeConfig(**_BASE, **self.FLAT).tts)

    def test_caller_merges_into_nested_tts(self) -> None:
        cfg = SipCallerConfig(**_BASE, tts={"phonon_lang": "en", "model": "keep"}, tts_engine="phonon")
        assert cfg.tts.engine == "phonon"
        assert cfg.tts.phonon_lang == "en"
        assert cfg.tts.model == "keep"

    def test_callee_merges_into_nested_tts(self) -> None:
        cfg = SipCalleeConfig(**_BASE, tts={"phonon_lang": "en", "model": "keep"}, tts_engine="phonon")
        assert cfg.tts.engine == "phonon"
        assert cfg.tts.phonon_lang == "en"
        assert cfg.tts.model == "keep"

    def test_overrides_beat_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SIP_TTS_ENGINE", "phonon")
        cfg = SipCallerConfig.from_config(overrides={"tts_engine": "piper"})
        assert cfg.tts.engine == "piper"

    def test_overrides_merge_with_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SIP_TTS_PHONON_LANG", "en")
        cfg = SipCallerConfig.from_config(overrides={"tts_engine": "piper"})
        assert cfg.tts.engine == "piper"
        assert cfg.tts.phonon_lang == "en"


def test_flat_tts_keys_apply_when_call_is_nested() -> None:
    cfg = SipCallerConfig.model_validate(
        {"server": "p", "user": "u", "password": "p", "call": {"timeout": 5}, "tts_engine": "piper"}
    )
    assert cfg.tts.engine == "piper"
    assert cfg.call.timeout == 5


@pytest.mark.parametrize("cls", [SipCallerConfig, SipCalleeConfig])
def test_stt_live_inherits_data_dir(cls: type[SipCallerConfig] | type[SipCalleeConfig]) -> None:
    cfg = cls.from_config(
        overrides={
            "server": "p",
            "user": "u",
            "password": "p",
            "stt_data_dir": "/whisper",
            "stt_live_model": "base",
        }
    )
    assert cfg.stt_live is not None
    assert cfg.stt_live.model == "base"
    assert cfg.stt_live.data_dir == "/whisper"
