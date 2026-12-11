import asyncio
import contextlib
import re
import signal
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from urllib.parse import urlparse

import numpy as np
from loguru import logger
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.error import Error
from wyoming.event import Event
from wyoming.info import Attribution, Describe, Info, TtsProgram, TtsVoice
from wyoming.server import AsyncEventHandler, AsyncServer
from wyoming.tts import Synthesize, SynthesizeChunk, SynthesizeStart, SynthesizeStop, SynthesizeStopped

from sipstuff.audio import resample_linear
from sipstuff.sipconfig import TtsConfig
from sipstuff.tts.engines import AudioArray, TtsEngine, TtsError
from sipstuff.tts.tts import load_tts_model

DEFAULT_URI = "tcp://0.0.0.0:10200"
CHUNK_SECONDS = 0.1
SAMPLE_WIDTH = 2
CHANNELS = 1
DEFAULT_RATE = 24000
PROJECT_URL = "https://github.com/vroomfondel/sipstuff"

_CANDIDATE = re.compile(r"([.!?…:;]+)([\"'”“»«)\]]*)(\s+)|\n+")
_OPENERS = "(\"'„“»«["
_ABBREVIATIONS = frozenset(
    "bzw bspw bzgl ca dr prof inkl exkl zzgl ggf ggfs evtl str nr tel abb kap art abs vgl sog geb dipl ing hr fr "
    "mio mrd co inc mr mrs ms st vs jr sr".split()
)
_INITIALS = re.compile(r"[^\W\d_]\.")
_DOTTED_ABBREVIATION = re.compile(r"(?:\w{1,2}\.){2,}")
_ORDINAL_OR_DATE = re.compile(r"(?:\d+\.)+")


def _is_sentence_end(segment: str, following: str) -> bool:
    if following.islower():
        return False
    words = segment.split()
    word = words[-1].lstrip(_OPENERS).lower().rsplit("-", 1)[-1] if words else ""
    if not word.endswith("."):
        return True
    if word[:-1] in _ABBREVIATIONS:
        return False
    return not (_INITIALS.fullmatch(word) or _DOTTED_ABBREVIATION.fullmatch(word) or _ORDINAL_OR_DATE.fullmatch(word))


class SentenceSplitter:
    def __init__(self) -> None:
        self._buf = ""

    def add(self, text: str) -> list[str]:
        buf = self._buf + text
        sentences: list[str] = []
        start = 0
        pos = 0
        while (m := _CANDIDATE.search(buf, pos)) is not None:
            if m.group(1) is None:
                sentences.append(buf[start : m.start()])
                start = pos = m.end()
                continue
            if m.group(1)[-1] == "." and "\n" not in m.group(3):
                if m.end() >= len(buf):
                    break
                if not _is_sentence_end(buf[start : m.end(1)], buf[m.end()]):
                    pos = m.end()
                    continue
            sentences.append(buf[start : m.end(2)])
            start = pos = m.end()
        self._buf = buf[start:]
        return [p.strip() for p in sentences if p.strip()]

    def finish(self) -> str:
        rest = self._buf.strip()
        self._buf = ""
        return rest


def float_to_pcm16(audio: AudioArray) -> bytes:
    clipped = np.clip(np.asarray(audio, dtype=np.float32), -1.0, 1.0)
    return bytes((clipped * 32767.0).astype("<i2").tobytes())


def chunk_bytes(rate: int) -> int:
    return max(1, int(rate * CHUNK_SECONDS)) * SAMPLE_WIDTH * CHANNELS


def _voice_language(engine: TtsEngine, cfg: TtsConfig) -> str:
    if engine.name == "piper":
        return re.split(r"[_-]", cfg.model, maxsplit=1)[0] or cfg.phonon_lang
    return cfg.phonon_lang


def build_info(engine: TtsEngine, cfg: TtsConfig, version: str | None = None) -> Info:
    piper = engine.name == "piper"
    voice = TtsVoice(
        name=cfg.model if piper else (cfg.phonon_voice or "default"),
        description=engine.description,
        attribution=Attribution(
            name="Piper" if piper else "Gradium Phonon",
            url=("https://github.com/OHF-Voice/piper1-gpl" if piper else "https://huggingface.co/gradium"),
        ),
        installed=True,
        version=None,
        languages=[_voice_language(engine, cfg)],
    )
    program = TtsProgram(
        name="sipstuff",
        description=f"sipstuff TTS ({engine.name})",
        attribution=Attribution(name="sipstuff", url=PROJECT_URL),
        installed=True,
        version=version,
        voices=[voice],
        supports_synthesize_streaming=True,
    )
    return Info(tts=[program])


def load_engine(cfg: TtsConfig, warmup: bool = True) -> TtsEngine:
    engine = load_tts_model(cfg).engine
    if warmup:
        try:
            audio, rate = engine.synth("Test.")
            logger.info(f"TTS warm-up done: {len(audio)} samples at {rate} Hz")
        except TtsError as exc:
            logger.warning(f"TTS warm-up failed: {exc}")
    return engine


class WyomingTtsHandler(AsyncEventHandler):
    def __init__(
        self,
        engine: TtsEngine,
        info: Info,
        executor: ThreadPoolExecutor,
        synth_lock: asyncio.Lock,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        super().__init__(reader, writer)
        self._engine = engine
        self._info = info
        self._executor = executor
        self._synth_lock = synth_lock
        self._streaming = False
        self._splitter = SentenceSplitter()
        self._audio_started = False
        self._rate = DEFAULT_RATE

    async def handle_event(self, event: Event) -> bool:
        if Describe.is_type(event.type):
            await self.write_event(self._info.event())
            return True
        try:
            if Synthesize.is_type(event.type):
                if self._streaming:
                    return True
                await self._synthesize_once(Synthesize.from_event(event).text)
            elif SynthesizeStart.is_type(event.type):
                self._streaming = True
                self._splitter = SentenceSplitter()
            elif SynthesizeChunk.is_type(event.type):
                if self._streaming:
                    for sentence in self._splitter.add(SynthesizeChunk.from_event(event).text):
                        await self._speak(sentence)
            elif SynthesizeStop.is_type(event.type):
                if self._streaming:
                    rest = self._splitter.finish()
                    if rest:
                        await self._speak(rest)
                    await self._end_audio()
                    self._streaming = False
                    await self.write_event(SynthesizeStopped().event())
        except Exception as exc:
            logger.bind(classname="WyomingTtsHandler").error(f"Synthesis failed: {exc}")
            self._streaming = False
            self._audio_started = False
            with contextlib.suppress(Exception):
                await self.write_event(Error(text=str(exc), code=type(exc).__name__).event())
            return False
        return True

    async def _synthesize_once(self, text: str) -> None:
        splitter = SentenceSplitter()
        sentences = splitter.add(text)
        rest = splitter.finish()
        if rest:
            sentences.append(rest)
        for sentence in sentences:
            await self._speak(sentence)
        await self._end_audio(force_start=True)

    async def _speak(self, text: str) -> None:
        text = " ".join(text.split())
        if not any(ch.isalnum() for ch in text):
            return
        loop = asyncio.get_running_loop()
        async with self._synth_lock:
            stream = self._engine.stream(text)
            try:
                while True:
                    item = await loop.run_in_executor(self._executor, partial(next, stream, None))
                    if item is None:
                        break
                    audio, rate = item
                    await self._send_audio(audio, rate)
            finally:
                if isinstance(stream, Generator):
                    await loop.run_in_executor(self._executor, stream.close)

    async def _send_audio(self, audio: AudioArray, rate: int) -> None:
        if audio.size == 0:
            return
        if not self._audio_started:
            self._rate = rate
            await self._start_audio()
        elif rate != self._rate:
            audio = resample_linear(audio, rate, self._rate)
        pcm = float_to_pcm16(audio)
        size = chunk_bytes(self._rate)
        for offset in range(0, len(pcm), size):
            await self.write_event(
                AudioChunk(
                    audio=pcm[offset : offset + size], rate=self._rate, width=SAMPLE_WIDTH, channels=CHANNELS
                ).event()
            )

    async def _start_audio(self) -> None:
        await self.write_event(AudioStart(rate=self._rate, width=SAMPLE_WIDTH, channels=CHANNELS).event())
        self._audio_started = True

    async def _end_audio(self, force_start: bool = False) -> None:
        if not self._audio_started and force_start:
            await self._start_audio()
        if self._audio_started:
            await self.write_event(AudioStop().event())
            self._audio_started = False


async def serve(
    uri: str,
    engine: TtsEngine,
    cfg: TtsConfig,
    version: str | None = None,
    zeroconf: bool = False,
    ready: asyncio.Event | None = None,
    stop: asyncio.Event | None = None,
) -> None:
    server = AsyncServer.from_uri(uri)
    info = build_info(engine, cfg, version)
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wyoming-tts")
    synth_lock = asyncio.Lock()
    stop_event = stop or asyncio.Event()

    def factory(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> WyomingTtsHandler:
        return WyomingTtsHandler(engine, info, executor, synth_lock, reader, writer)

    zc = None
    if zeroconf:
        port = urlparse(uri).port
        if port is None:
            raise ValueError("--zeroconf requires a tcp:// URI with a port")
        try:
            from wyoming.zeroconf import HomeAssistantZeroconf
        except ImportError as exc:
            raise RuntimeError("--zeroconf needs the 'zeroconf' package (pip install zeroconf)") from exc
        zc = HomeAssistantZeroconf(port=port, name="sipstuff-tts")

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop_event.set)

    await server.start(factory)
    if zc is not None:
        await zc.register_server()
    logger.info(f"Wyoming TTS listening on {uri} ({engine.description}, version {version})")
    if ready is not None:
        ready.set()
    try:
        await stop_event.wait()
    finally:
        logger.info("Wyoming TTS shutting down")
        await server.stop()
        executor.shutdown(wait=False, cancel_futures=True)
