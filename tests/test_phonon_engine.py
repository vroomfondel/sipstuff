import os
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest

from sipstuff.tts import engines
from sipstuff.tts.engines import PhononEngine, TtsError, find_cached_voice_catalog


class FakePtts(ModuleType):
    def __init__(self, fail_without_catalog: bool = True, fail_always: bool = False) -> None:
        super().__init__("ptts")
        self.calls: list[dict[str, object]] = []
        self.offline_flags: list[str | None] = []
        self.fail_without_catalog = fail_without_catalog
        self.fail_always = fail_always
        self.TTS = self._tts

    def _tts(self, **kwargs: object) -> "FakePtts._Model":
        self.calls.append(kwargs)
        self.offline_flags.append(os.environ.get("HF_HUB_OFFLINE"))
        if self.fail_always or (self.fail_without_catalog and "voice_catalog" not in kwargs):
            raise LookupError("no voice 'Anton'")
        return self._Model()

    class _Model:
        sample_rate = 24000


def _snapshot(hub: Path, name: str, mtime: float, with_voices: bool = True) -> Path:
    snap = hub / engines.VOICE_CATALOG_REPO_DIR / "snapshots" / name
    snap.mkdir(parents=True)
    if with_voices:
        (snap / "voices.jsonl").write_text("{}\n")
    os.utime(snap / "voices.jsonl" if with_voices else snap, (mtime, mtime))
    return snap


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    monkeypatch.delenv("HF_HOME", raising=False)
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub"))
    return tmp_path / "hub"


def _install(monkeypatch: pytest.MonkeyPatch, fake: FakePtts) -> FakePtts:
    monkeypatch.setitem(sys.modules, "ptts", fake)
    return fake


class TestFindCachedVoiceCatalog:
    def test_none_without_cache(self, hub: Path) -> None:
        assert find_cached_voice_catalog() is None

    def test_newest_snapshot_wins(self, hub: Path) -> None:
        now = time.time()
        _snapshot(hub, "old", now - 100)
        new = _snapshot(hub, "new", now)
        _snapshot(hub, "newest-but-empty", now + 100, with_voices=False)
        assert find_cached_voice_catalog() == new

    def test_hf_home_used_without_hub_cache(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("HF_HUB_CACHE", raising=False)
        monkeypatch.setenv("HF_HOME", str(tmp_path))
        snap = _snapshot(tmp_path / "hub", "abc", time.time())
        assert find_cached_voice_catalog() == snap


class TestPhononEngineCatalog:
    def test_offline_failure_retries_with_cached_snapshot(self, hub: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        snap = _snapshot(hub, "abc", time.time())
        fake = _install(monkeypatch, FakePtts())
        eng = PhononEngine("hf://gradium/phonon-40m-de", "Anton", "de")
        assert len(fake.calls) == 2
        assert "voice_catalog" not in fake.calls[0]
        assert fake.calls[1]["voice_catalog"] == str(snap)
        assert fake.offline_flags == ["1", "1"]
        assert "HF_HUB_OFFLINE" not in os.environ
        assert eng.synth is not None

    def test_no_cached_catalog_goes_online_without_catalog_and_fails(
        self, hub: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake = _install(monkeypatch, FakePtts())
        with pytest.raises(TtsError, match="no voice 'Anton'"):
            PhononEngine("hf://gradium/phonon-40m-de", "Anton", "de")
        assert fake.offline_flags == ["1", None]
        assert all("voice_catalog" not in c for c in fake.calls)

    def test_online_attempt_never_uses_local_catalog(self, hub: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _snapshot(hub, "abc", time.time())
        fake = _install(monkeypatch, FakePtts(fail_always=True))
        with pytest.raises(TtsError):
            PhononEngine("hf://gradium/phonon-40m-de", "Anton", "de")
        assert fake.offline_flags == ["1", "1", None]
        assert "voice_catalog" not in fake.calls[2]

    def test_no_voice_no_fallback(self, hub: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _snapshot(hub, "abc", time.time())
        fake = _install(monkeypatch, FakePtts(fail_always=True))
        with pytest.raises(TtsError):
            PhononEngine("hf://gradium/phonon-40m-de", None, "de")
        assert fake.offline_flags == ["1", None]

    def test_explicit_catalog_is_passed_every_time(self, hub: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _snapshot(hub, "abc", time.time())
        fake = _install(monkeypatch, FakePtts())
        PhononEngine("hf://gradium/phonon-40m-de", "Anton", "de", voice_catalog="hf://x/y@rev")
        assert fake.calls == [
            {
                "lang": "de",
                "model": "hf://gradium/phonon-40m-de",
                "voice": "Anton",
                "seed": 1,
                "voice_catalog": "hf://x/y@rev",
            }
        ]

    def test_explicit_catalog_not_replaced_by_snapshot(self, hub: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _snapshot(hub, "abc", time.time())
        fake = _install(monkeypatch, FakePtts(fail_always=True))
        with pytest.raises(TtsError):
            PhononEngine("hf://gradium/phonon-40m-de", "Anton", "de", voice_catalog="/mine")
        assert {c["voice_catalog"] for c in fake.calls} == {"/mine"}

    def test_user_set_offline_uses_snapshot_fallback(self, hub: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        snap = _snapshot(hub, "abc", time.time())
        monkeypatch.setenv("HF_HUB_OFFLINE", "1")
        fake = _install(monkeypatch, FakePtts())
        PhononEngine("hf://gradium/phonon-40m-de", "Anton", "de")
        assert fake.calls[1]["voice_catalog"] == str(snap)
        assert os.environ["HF_HUB_OFFLINE"] == "1"

    def test_first_attempt_success_needs_no_catalog(self, hub: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _snapshot(hub, "abc", time.time())
        fake = _install(monkeypatch, FakePtts(fail_without_catalog=False))
        PhononEngine("hf://gradium/phonon-40m-de", "Anton", "de")
        assert len(fake.calls) == 1
