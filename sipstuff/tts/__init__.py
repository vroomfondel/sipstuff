"""Text-to-speech generation (Phonon default, Piper fallback; file generation and live streaming)."""

from sipstuff.tts.live import (
    BITS_PER_SAMPLE,
    CHANNEL_COUNT,
    CLOCK_RATE,
    SAMPLES_PER_FRAME,
    LiveTTSProducer,
    PiperTTSProducer,
    TTSMediaPort,
)
from sipstuff.tts.tts import TtsError, TtsModelInfo, clear_tts_cache, generate_wav, load_tts_model, synthesize_audio

__all__ = [
    "BITS_PER_SAMPLE",
    "CHANNEL_COUNT",
    "CLOCK_RATE",
    "LiveTTSProducer",
    "PiperTTSProducer",
    "SAMPLES_PER_FRAME",
    "TTSMediaPort",
    "TtsError",
    "TtsModelInfo",
    "clear_tts_cache",
    "generate_wav",
    "load_tts_model",
    "synthesize_audio",
]
