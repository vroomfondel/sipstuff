import os
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Protocol

import numpy as np
import numpy.typing as npt
from loguru import logger

PIPER_DATA_DIR = Path(os.getenv("PIPER_DATA_DIR", Path.home() / ".local" / "share" / "piper-voices"))

AudioArray = npt.NDArray[np.float32]

_HF_ENV_LOCK = threading.Lock()


class TtsError(Exception):
    """Raised when TTS generation fails."""


class TtsEngine(Protocol):
    name: str
    description: str

    def synth(self, text: str) -> tuple[AudioArray, int]: ...

    def stream(self, text: str) -> Iterator[tuple[AudioArray, int]]: ...


def _as_float32_mono(arr: npt.ArrayLike) -> AudioArray:
    out = np.asarray(arr, dtype=np.float32)
    if out.ndim > 1:
        out = out.reshape(-1)
    return out


VOICE_CATALOG_REPO_DIR = "models--gradium--phonon-voices"


def _hf_hub_cache() -> Path:
    if os.environ.get("HF_HUB_CACHE"):
        return Path(os.environ["HF_HUB_CACHE"])
    if os.environ.get("HF_HOME"):
        return Path(os.environ["HF_HOME"]) / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def find_cached_voice_catalog() -> Path | None:
    try:
        candidates = [
            p
            for p in (_hf_hub_cache() / VOICE_CATALOG_REPO_DIR / "snapshots").glob("*")
            if (p / "voices.jsonl").is_file()
        ]
        return max(candidates, key=lambda p: (p / "voices.jsonl").stat().st_mtime, default=None)
    except OSError:
        return None


class PhononEngine:
    name = "phonon"

    def __init__(self, model: str, voice: str | None, lang: str, voice_catalog: str | None = None):
        try:
            import ptts
        except ImportError as exc:
            raise TtsError(f"Phonon TTS package 'ptts' not available: {exc}") from exc
        log = logger.bind(classname="PhononEngine")

        def load(catalog: str | None) -> None:
            if catalog:
                self._tts = ptts.TTS(lang=lang, model=model, voice=voice, seed=1, voice_catalog=catalog)
            else:
                self._tts = ptts.TTS(lang=lang, model=model, voice=voice, seed=1)

        def load_offline() -> None:
            try:
                load(voice_catalog)
            except Exception as exc:
                local = find_cached_voice_catalog() if voice and not voice_catalog else None
                if local is None:
                    raise
                log.info(f"Phonon load failed offline ({exc}) — retrying with cached voice catalog {local}")
                load(str(local))
                log.info(f"Phonon voice catalog taken from local snapshot {local}")

        try:
            with _HF_ENV_LOCK:
                if model.startswith("hf://") and not os.environ.get("HF_HUB_OFFLINE"):
                    os.environ["HF_HUB_OFFLINE"] = "1"
                    try:
                        load_offline()
                    except Exception:
                        del os.environ["HF_HUB_OFFLINE"]
                        log.info(f"Phonon model '{model}' not in local cache — fetching from Hugging Face")
                        load(voice_catalog)
                    finally:
                        os.environ.pop("HF_HUB_OFFLINE", None)
                elif os.environ.get("HF_HUB_OFFLINE"):
                    load_offline()
                else:
                    load(voice_catalog)
        except Exception as exc:
            raise TtsError(f"Failed to load Phonon model '{model}': {exc}") from exc
        self._lock = threading.Lock()
        self._rate = int(self._tts.sample_rate)
        self.description = f"phonon {model} voice={voice or 'default'}"
        log.info(f"Phonon TTS loaded: {self.description} ({self._rate} Hz)")

    def synth(self, text: str) -> tuple[AudioArray, int]:
        try:
            with self._lock:
                audio = _as_float32_mono(self._tts.synth(text))
        except Exception as exc:
            raise TtsError(f"Phonon synthesis failed: {exc}") from exc
        return audio, self._rate

    def stream(self, text: str) -> Iterator[tuple[AudioArray, int]]:
        with self._lock:
            try:
                with self._tts.stream(text) as chunks:
                    for chunk in chunks:
                        yield _as_float32_mono(chunk), self._rate
            except Exception as exc:
                raise TtsError(f"Phonon synthesis failed: {exc}") from exc


def _ensure_piper_model(model: str, data_dir: Path) -> Path:
    model_path = data_dir / f"{model}.onnx"
    if model_path.exists():
        return model_path
    try:
        from piper.download_voices import download_voice
    except ImportError as exc:
        raise TtsError(f"piper-tts not available: {exc}") from exc

    logger.info(f"TTS: downloading Piper voice model '{model}' (first time only)...")
    try:
        download_voice(model, data_dir)
    except Exception as exc:
        raise TtsError(f"Failed to download voice model '{model}': {exc}") from exc
    if not model_path.exists():
        raise TtsError(f"Model download reported success but {model_path} not found")
    logger.info(f"TTS: model downloaded to {model_path}")
    return model_path


class PiperEngine:
    name = "piper"

    def __init__(self, model: str, data_dir: str | Path | None = None, use_cuda: bool = False):
        try:
            from piper import PiperVoice
        except ImportError as exc:
            raise TtsError(f"piper-tts not available: {exc}") from exc

        self.data_dir = Path(data_dir) if data_dir else PIPER_DATA_DIR
        if not self.data_dir.is_dir():
            self.data_dir.mkdir(parents=True, exist_ok=True)
        self.model_path = _ensure_piper_model(model, self.data_dir)

        if use_cuda:
            try:
                import onnxruntime  # type: ignore[import-untyped]

                providers = onnxruntime.get_available_providers()
                if "CUDAExecutionProvider" not in providers:
                    logger.warning(
                        "CUDA requested but CUDAExecutionProvider not available "
                        f"(providers: {providers}) — falling back to CPU"
                    )
            except ImportError:
                logger.warning("CUDA requested but onnxruntime not importable — falling back to CPU")

        try:
            self._voice = PiperVoice.load(str(self.model_path), use_cuda=use_cuda)
        except Exception as exc:
            raise TtsError(f"Failed to load piper voice model '{model}': {exc}") from exc

        self._lock = threading.Lock()
        self._rate = int(self._voice.config.sample_rate)
        self.description = f"piper {model}"
        logger.bind(classname="PiperEngine").info(
            f"Piper TTS model '{model}' loaded (device={'cuda' if use_cuda else 'cpu'})"
        )

    def synth(self, text: str) -> tuple[AudioArray, int]:
        parts: list[AudioArray] = []
        try:
            with self._lock:
                for chunk in self._voice.synthesize(text):
                    parts.append(self._to_float(chunk.audio_int16_bytes))
        except Exception as exc:
            raise TtsError(f"piper TTS synthesis failed: {exc}") from exc
        if not parts:
            raise TtsError("piper produced no output")
        return np.concatenate(parts), self._rate

    def stream(self, text: str) -> Iterator[tuple[AudioArray, int]]:
        with self._lock:
            try:
                for chunk in self._voice.synthesize(text):
                    yield self._to_float(chunk.audio_int16_bytes), self._rate
            except Exception as exc:
                raise TtsError(f"piper TTS synthesis failed: {exc}") from exc

    @staticmethod
    def _to_float(raw: bytes) -> AudioArray:
        return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0


class FallbackEngine:
    def __init__(self, primary: TtsEngine, fallback_factory: Callable[[], TtsEngine], fallback_label: str = "piper"):
        self._primary = primary
        self._factory = fallback_factory
        self._fallback: TtsEngine | None = None
        self._lock = threading.Lock()
        self._log = logger.bind(classname="FallbackEngine")
        self.name = primary.name
        self.description = f"{primary.description} (fallback: {fallback_label})"
        self.active: TtsEngine = primary

    def _get_fallback(self) -> TtsEngine:
        with self._lock:
            if self._fallback is None:
                self._fallback = self._factory()
            return self._fallback

    def synth(self, text: str) -> tuple[AudioArray, int]:
        try:
            return self._primary.synth(text)
        except Exception as exc:
            self._log.warning(f"{self._primary.name} synthesis failed ({exc}) — falling back")
        self.active = self._get_fallback()
        return self.active.synth(text)

    def stream(self, text: str) -> Iterator[tuple[AudioArray, int]]:
        primary_it = self._primary.stream(text)
        try:
            first = next(primary_it)
        except StopIteration:
            return
        except Exception as exc:
            self._log.warning(f"{self._primary.name} streaming failed before first chunk ({exc}) — falling back")
            self.active = self._get_fallback()
            yield from self.active.stream(text)
            return
        self.active = self._primary
        yield first
        yield from primary_it
