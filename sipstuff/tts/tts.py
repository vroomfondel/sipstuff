"""Text-to-speech WAV generation (Phonon by default, Piper as fallback).

Generates WAV files or in-memory audio from text suitable for SIP playback.
Engine selection is controlled by ``TtsConfig.engine``: ``auto`` tries Phonon
and falls back to Piper when Phonon cannot be loaded or fails during synthesis.
Piper voice models are auto-downloaded on first use into a persistent cache
directory (default: ``~/.local/share/piper-voices``, override with the
``PIPER_DATA_DIR`` environment variable).

Environment Variables:
    PIPER_DATA_DIR: Directory for downloaded Piper voice models
        (default: ``~/.local/share/piper-voices``).
"""

import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import numpy.typing as npt
import soundfile as sf
from loguru import logger

from sipstuff.audio import resample_linear
from sipstuff.sipconfig import TtsConfig
from sipstuff.tts.engines import (
    PIPER_DATA_DIR,
    FallbackEngine,
    PhononEngine,
    PiperEngine,
    TtsEngine,
    TtsError,
)

__all__ = [
    "TtsError",
    "TtsModelInfo",
    "active_tts_engine",
    "clear_tts_cache",
    "generate_wav",
    "load_tts_model",
    "synthesize_audio",
]


@dataclass(frozen=True)
class TtsModelInfo:
    """Resolved TTS engine info returned by ``load_tts_model()``."""

    engine: TtsEngine
    use_cuda: bool = False
    model_path: Path | None = None
    data_dir: Path | None = None


_CacheKey = tuple[str, str, str | None, str, str | None, str, str, bool]
_TTS_CACHE: dict[_CacheKey, TtsModelInfo] = {}
_TTS_CACHE_LOCK = threading.Lock()


def _legacy_config(model: str, sample_rate: int, data_dir: str | Path | None, use_cuda: bool) -> TtsConfig:
    return TtsConfig(
        model=model, sample_rate=sample_rate, data_dir=str(data_dir) if data_dir else None, use_cuda=use_cuda
    )


def _resolve_config(
    model: str, sample_rate: int, data_dir: str | Path | None, use_cuda: bool, tts_config: TtsConfig | None
) -> TtsConfig:
    if tts_config is None:
        return _legacy_config(model, sample_rate, data_dir, use_cuda)
    if sample_rate > 0:
        return tts_config.model_copy(update={"sample_rate": sample_rate})
    return tts_config


def _synth_resampled(text: str, cfg: TtsConfig) -> tuple[npt.NDArray[np.float32], int]:
    info = load_tts_model(cfg)
    audio, rate = info.engine.synth(text)
    if audio.size == 0:
        raise TtsError(f"{info.engine.name} produced no output")
    if cfg.sample_rate > 0 and cfg.sample_rate != rate:
        audio = resample_linear(audio, rate, cfg.sample_rate)
        rate = cfg.sample_rate
    logger.info(f"TTS: {info.engine.description} produced {len(audio)} samples at {rate} Hz")
    return audio, rate


def generate_wav(
    text: str,
    model: str = "de_DE-thorsten-high",
    output_path: str | Path | None = None,
    sample_rate: int = 0,
    data_dir: str | Path | None = None,
    use_cuda: bool = False,
    *,
    tts_config: TtsConfig | None = None,
) -> Path:
    """Generate a mono 16-bit WAV file from text.

    Args:
        text: Text to synthesize.
        model: Piper model name (legacy; ignored when ``tts_config`` is given).
        output_path: Output WAV path. None = auto-generated temp file.
        sample_rate: Resample to this rate (0 = keep engine native rate; non-zero overrides
            ``tts_config.sample_rate``). Use 8000 for narrowband SIP or 16000 for wideband.
        data_dir: Piper voice model directory (legacy; ignored when ``tts_config`` is given).
        use_cuda: Piper CUDA flag (legacy; ignored when ``tts_config`` is given).
        tts_config: Full TTS configuration including engine selection.

    Returns:
        Path to the generated WAV file.

    Raises:
        TtsError: If the text is empty or synthesis fails.
    """
    if not text.strip():
        raise TtsError("Empty text provided for TTS")

    cfg = _resolve_config(model, sample_rate, data_dir, use_cuda, tts_config)
    audio, rate = _synth_resampled(text, cfg)

    if output_path is None:
        fd, tmp = tempfile.mkstemp(suffix=".wav", prefix="sipstuff_tts_")
        os.close(fd)
        output_path = Path(tmp)
    else:
        output_path = Path(output_path)

    try:
        sf.write(output_path, audio, rate, subtype="PCM_16")
    except Exception as exc:
        raise TtsError(f"Failed to write WAV: {exc}") from exc

    logger.info(f"TTS: generated {output_path} ({output_path.stat().st_size} bytes)")
    return output_path


def synthesize_audio(
    text: str,
    model: str = "de_DE-thorsten-high",
    sample_rate: int = 0,
    data_dir: str | Path | None = None,
    use_cuda: bool = False,
    *,
    tts_config: TtsConfig | None = None,
) -> tuple[npt.NDArray[np.float32], int]:
    """Synthesize text to a numpy float32 audio array in memory.

    Args:
        text: Text to synthesize.
        model: Piper model name (legacy; ignored when ``tts_config`` is given).
        sample_rate: Resample to this rate (0 = keep engine native rate; non-zero overrides
            ``tts_config.sample_rate``).
        data_dir: Piper voice model directory (legacy; ignored when ``tts_config`` is given).
        use_cuda: Piper CUDA flag (legacy; ignored when ``tts_config`` is given).
        tts_config: Full TTS configuration including engine selection.

    Returns:
        A 2-tuple ``(audio, rate)`` where *audio* is a 1-D float32 numpy
        array (normalised to -1.0 ... 1.0) and *rate* is the effective
        sample rate in Hz.

    Raises:
        TtsError: If synthesis fails or the text is empty.
    """
    if not text.strip():
        raise TtsError("Empty text provided for TTS")
    return _synth_resampled(text, _resolve_config(model, sample_rate, data_dir, use_cuda, tts_config))


def _piper_info(cfg: TtsConfig) -> TtsModelInfo:
    engine = PiperEngine(cfg.model, cfg.data_dir, cfg.use_cuda)
    return TtsModelInfo(engine=engine, use_cuda=cfg.use_cuda, model_path=engine.model_path, data_dir=engine.data_dir)


def _cache_key(cfg: TtsConfig) -> _CacheKey:
    data_dir = Path(cfg.data_dir) if cfg.data_dir else PIPER_DATA_DIR
    return (
        cfg.engine,
        cfg.phonon_model,
        cfg.phonon_voice,
        cfg.phonon_lang,
        cfg.phonon_voice_catalog,
        cfg.model,
        str(data_dir),
        cfg.use_cuda,
    )


def active_tts_engine(cfg: TtsConfig) -> TtsEngine | None:
    """Return the engine that last synthesized for ``cfg``, or None if it was never loaded."""
    with _TTS_CACHE_LOCK:
        info = _TTS_CACHE.get(_cache_key(cfg))
    if info is None:
        return None
    engine = info.engine
    return engine.active if isinstance(engine, FallbackEngine) else engine


def load_tts_model(cfg: TtsConfig) -> TtsModelInfo:
    """Load the configured TTS engine and return info (cached).

    Cached by all engine-relevant config fields.  With ``engine="auto"`` a
    Phonon load failure logs a warning and returns Piper; a successful Phonon
    load is wrapped so that synthesis-time failures also fall back to Piper.

    Args:
        cfg: TTS configuration.

    Returns:
        A :class:`TtsModelInfo` with the loaded engine.

    Raises:
        TtsError: If the selected engine cannot be loaded (``auto`` raises
            only when the Piper fallback fails as well).
    """
    key = _cache_key(cfg)

    with _TTS_CACHE_LOCK:
        if key in _TTS_CACHE:
            return _TTS_CACHE[key]

    if cfg.engine == "piper":
        info = _piper_info(cfg)
    elif cfg.engine == "phonon":
        info = TtsModelInfo(
            engine=PhononEngine(cfg.phonon_model, cfg.phonon_voice, cfg.phonon_lang, cfg.phonon_voice_catalog)
        )
    else:
        try:
            phonon = PhononEngine(cfg.phonon_model, cfg.phonon_voice, cfg.phonon_lang, cfg.phonon_voice_catalog)
        except TtsError as exc:
            logger.warning(f"TTS: Phonon unavailable ({exc}) — falling back to Piper '{cfg.model}'")
            info = _piper_info(cfg)
        else:
            info = TtsModelInfo(engine=FallbackEngine(phonon, lambda: _piper_info(cfg).engine), use_cuda=cfg.use_cuda)

    with _TTS_CACHE_LOCK:
        return _TTS_CACHE.setdefault(key, info)


def clear_tts_cache() -> None:
    """Clear cached TTS engines, forcing re-loading on next use."""
    with _TTS_CACHE_LOCK:
        _TTS_CACHE.clear()
