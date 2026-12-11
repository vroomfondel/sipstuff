import asyncio
import socket
import time
from collections.abc import Awaitable, Callable, Iterator

import numpy as np
import pytest

pytest.importorskip("wyoming")

from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.client import AsyncTcpClient
from wyoming.error import Error
from wyoming.event import Event
from wyoming.info import Describe, Info
from wyoming.tts import Synthesize, SynthesizeChunk, SynthesizeStart, SynthesizeStop, SynthesizeStopped

from sipstuff.sipconfig import TtsConfig
from sipstuff.tts.engines import AudioArray, TtsEngine
from sipstuff.tts.wyoming_server import SentenceSplitter, build_info, chunk_bytes, float_to_pcm16, serve
from tests.test_tts_engines import FakeEngine

CFG = TtsConfig(engine="phonon", phonon_voice="Anton", phonon_lang="de")


class SentenceEngine(FakeEngine):
    def __init__(self, rate: int = 24000, samples: int = 4800, chunk_sizes: list[int] | None = None):
        super().__init__(rate=rate, samples=samples, chunk_sizes=chunk_sizes)
        self.texts: list[str] = []

    def stream(self, text: str) -> Iterator[tuple[AudioArray, int]]:
        self.texts.append(text)
        return super().stream(text)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def _with_server(engine: TtsEngine, scenario: Callable[[int], Awaitable[None]]) -> None:
    port = _free_port()
    ready, stop = asyncio.Event(), asyncio.Event()
    task = asyncio.create_task(serve(f"tcp://127.0.0.1:{port}", engine, CFG, ready=ready, stop=stop))
    await asyncio.wait_for(ready.wait(), 5)
    try:
        await asyncio.wait_for(scenario(port), 10)
    finally:
        stop.set()
        await asyncio.wait_for(task, 5)


async def _read_until(client: AsyncTcpClient, end: Callable[[Event], bool]) -> list[Event]:
    events: list[Event] = []
    while (event := await client.read_event()) is not None:
        events.append(event)
        if end(event):
            break
    return events


def _types(events: list[Event]) -> list[str]:
    return [e.type for e in events]


def test_sentence_splitter() -> None:
    sp = SentenceSplitter()
    assert sp.add("Hallo Welt. Wie ge") == ["Hallo Welt."]
    assert sp.add("ht es? Gut") == ["Wie geht es?"]
    assert sp.add(" 3.5 Grad") == []
    assert sp.finish() == "Gut 3.5 Grad"
    assert sp.finish() == ""


SPLIT_CASES: list[tuple[str, list[str]]] = [
    ("Hallo Welt. Wie geht es? Gut!", ["Hallo Welt.", "Wie geht es?", "Gut!"]),
    ("Das ist z. B. ein Test. Ende.", ["Das ist z. B. ein Test.", "Ende."]),
    ("Das ist z.B. ein Test. Ende.", ["Das ist z.B. ein Test.", "Ende."]),
    ("Er kommt, d. h. bald. Gut.", ["Er kommt, d. h. bald.", "Gut."]),
    ("Das gilt u. a. für Hunde. Ja.", ["Das gilt u. a. für Hunde.", "Ja."]),
    ("Das gilt bzw. galt immer. Ja.", ["Das gilt bzw. galt immer.", "Ja."]),
    ("Es sind ca. 20 Leute da. Ja.", ["Es sind ca. 20 Leute da.", "Ja."]),
    ("Siehe Nr. 5 im Plan. Ja.", ["Siehe Nr. 5 im Plan.", "Ja."]),
    ("Dr. Müller und Prof. Meier kommen. Ja.", ["Dr. Müller und Prof. Meier kommen.", "Ja."]),
    ("Äpfel, Birnen usw. sind da. Ja.", ["Äpfel, Birnen usw. sind da.", "Ja."]),
    ("Es gibt Äpfel usw. Danach geht es los.", ["Es gibt Äpfel usw.", "Danach geht es los."]),
    ("Preis inkl. Steuer, ggf. mehr, evtl. weniger. Ja.", ["Preis inkl. Steuer, ggf. mehr, evtl. weniger.", "Ja."]),
    ("Wir wohnen in der Haupt-Str. 5 in Berlin. Ja.", ["Wir wohnen in der Haupt-Str. 5 in Berlin.", "Ja."]),
    ("Um 7.30 Uhr geht es los. Ja.", ["Um 7.30 Uhr geht es los.", "Ja."]),
    ("Am 3. Mai und am 12. Dezember ist frei. Ja.", ["Am 3. Mai und am 12. Dezember ist frei.", "Ja."]),
    ("Heute ist der 3.5. Das ist frei.", ["Heute ist der 3.5. Das ist frei."]),
    ("Plan A. B. Schmidt kommt. Ja.", ["Plan A. B. Schmidt kommt.", "Ja."]),
    ("Pi ist ungefähr 3.5 oder 3.14 genau. Ja.", ["Pi ist ungefähr 3.5 oder 3.14 genau.", "Ja."]),
    ("Mr. Smith and Mrs. Jones met. Fine.", ["Mr. Smith and Mrs. Jones met.", "Fine."]),
    ("Some fruit, e.g. apples, i.e. red ones. Fine.", ["Some fruit, e.g. apples, i.e. red ones.", "Fine."]),
    ("Wirklich?! Ja... Dann los; gleich: jetzt!", ["Wirklich?!", "Ja...", "Dann los;", "gleich:", "jetzt!"]),
    ('Er sagte: "Ja." Danach ging er.', ["Er sagte:", '"Ja."', "Danach ging er."]),
    ("Zeile eins\nZeile zwei.\n\nZeile drei", ["Zeile eins", "Zeile zwei.", "Zeile drei"]),
    ("Hmm... vielleicht. Ja.", ["Hmm... vielleicht.", "Ja."]),
]


def _split_fed(text: str, size: int) -> list[str]:
    sp = SentenceSplitter()
    out: list[str] = []
    for i in range(0, len(text), size):
        out += sp.add(text[i : i + size])
    if rest := sp.finish():
        out.append(rest)
    return out


@pytest.mark.parametrize(("text", "expected"), SPLIT_CASES)
@pytest.mark.parametrize("size", [1, 2, 3, 5, 1000])
def test_sentence_splitter_cases_any_chunking(text: str, expected: list[str], size: int) -> None:
    assert _split_fed(text, size) == expected


def test_sentence_splitter_waits_for_char_after_abbreviation() -> None:
    sp = SentenceSplitter()
    assert sp.add("Das ist z. ") == []
    assert sp.add("B. ein Test. ") == []
    assert sp.add("Neu") == ["Das ist z. B. ein Test."]
    assert sp.finish() == "Neu"


def test_sentence_splitter_real_end_spoken_once_next_char_arrives() -> None:
    sp = SentenceSplitter()
    assert sp.add("Fertig. ") == []
    assert sp.add("D") == ["Fertig."]


def test_float_to_pcm16_clips_and_scales() -> None:
    pcm = np.frombuffer(float_to_pcm16(np.array([0.0, 0.5, -0.5, 2.0, -3.0], dtype=np.float32)), dtype="<i2")
    assert pcm.tolist() == [0, 16383, -16383, 32767, -32767]


def test_chunk_bytes_is_100ms() -> None:
    assert chunk_bytes(24000) == 4800
    assert chunk_bytes(22050) == 4410


def test_build_info() -> None:
    info = build_info(FakeEngine(name="phonon"), CFG)
    assert len(info.tts) == 1
    program = info.tts[0]
    assert program.supports_synthesize_streaming is True
    assert len(program.voices) == 1
    assert program.voices[0].name == "Anton"
    assert program.voices[0].languages == ["de"]
    piper = build_info(FakeEngine(name="piper"), TtsConfig(engine="piper", model="en_US-lessac-high"))
    assert piper.tts[0].voices[0].name == "en_US-lessac-high"
    assert piper.tts[0].voices[0].languages == ["en"]


def test_describe_returns_info() -> None:
    async def scenario(port: int) -> None:
        async with AsyncTcpClient("127.0.0.1", port) as client:
            await client.write_event(Describe().event())
            event = await client.read_event()
            assert event is not None and Info.is_type(event.type)
            info = Info.from_event(event)
            assert info.tts[0].supports_synthesize_streaming is True

    asyncio.run(_with_server(SentenceEngine(), scenario))


def test_synthesize_event_sequence_and_pcm() -> None:
    engine = SentenceEngine(samples=12000)

    async def scenario(port: int) -> None:
        async with AsyncTcpClient("127.0.0.1", port) as client:
            await client.write_event(Synthesize(text="Hallo Welt").event())
            events = await _read_until(client, lambda e: AudioStop.is_type(e.type))
        assert _types(events)[0] == "audio-start"
        assert _types(events)[-1] == "audio-stop"
        start = AudioStart.from_event(events[0])
        assert (start.rate, start.width, start.channels) == (24000, 2, 1)
        chunks = [AudioChunk.from_event(e) for e in events[1:-1]]
        assert [len(c.audio) for c in chunks] == [4800, 4800, 4800, 4800, 4800][: len(chunks)]
        assert sum(len(c.audio) for c in chunks) == 12000 * 2
        assert all(len(c.audio) <= chunk_bytes(24000) for c in chunks)
        assert len(chunks) == 5

    asyncio.run(_with_server(engine, scenario))


def test_synthesize_multiple_sentences_single_audio_session() -> None:
    engine = SentenceEngine(samples=2400)

    async def scenario(port: int) -> None:
        async with AsyncTcpClient("127.0.0.1", port) as client:
            await client.write_event(Synthesize(text="Erster Satz. Zweiter Satz!").event())
            events = await _read_until(client, lambda e: AudioStop.is_type(e.type))
        assert _types(events).count("audio-start") == 1
        assert _types(events).count("audio-stop") == 1
        assert engine.texts == ["Erster Satz.", "Zweiter Satz!"]

    asyncio.run(_with_server(engine, scenario))


def test_streaming_speaks_sentences_before_stop_and_ignores_synthesize() -> None:
    engine = SentenceEngine(samples=2400)

    async def scenario(port: int) -> None:
        async with AsyncTcpClient("127.0.0.1", port) as client:
            await client.write_event(SynthesizeStart().event())
            await client.write_event(SynthesizeChunk(text="Hallo Welt. Das ist").event())
            first = await _read_until(client, lambda e: AudioChunk.is_type(e.type))
            assert _types(first) == ["audio-start", "audio-chunk"]
            assert engine.texts == ["Hallo Welt."]
            await client.write_event(SynthesizeChunk(text=" ein Test").event())
            await client.write_event(Synthesize(text="Hallo Welt. Das ist ein Test").event())
            await client.write_event(SynthesizeStop().event())
            rest = await _read_until(client, lambda e: SynthesizeStopped.is_type(e.type))
        assert engine.texts == ["Hallo Welt.", "Das ist ein Test"]
        assert _types(rest)[-2:] == ["audio-stop", "synthesize-stopped"]
        assert _types(rest).count("audio-start") == 0
        assert _types(first + rest).count("audio-start") == 1

    asyncio.run(_with_server(engine, scenario))


def test_streaming_sentence_audio_sent_before_next_chunk_arrives() -> None:
    engine = SentenceEngine(samples=2400)

    async def scenario(port: int) -> None:
        async with AsyncTcpClient("127.0.0.1", port) as client:
            await client.write_event(SynthesizeStart().event())
            for part in ("Eins. ", "Zwei. ", "Drei"):
                await client.write_event(SynthesizeChunk(text=part).event())
            await client.write_event(SynthesizeStop().event())
            events = await _read_until(client, lambda e: SynthesizeStopped.is_type(e.type))
        assert engine.texts == ["Eins.", "Zwei.", "Drei"]
        assert _types(events).count("audio-chunk") == 3

    asyncio.run(_with_server(engine, scenario))


def test_second_request_on_same_connection() -> None:
    engine = SentenceEngine(samples=2400)

    async def scenario(port: int) -> None:
        async with AsyncTcpClient("127.0.0.1", port) as client:
            for _ in range(2):
                await client.write_event(Synthesize(text="Hallo.").event())
                events = await _read_until(client, lambda e: AudioStop.is_type(e.type))
                assert _types(events) == ["audio-start", "audio-chunk", "audio-stop"]

    asyncio.run(_with_server(engine, scenario))


def test_empty_synthesize_yields_start_stop() -> None:
    async def scenario(port: int) -> None:
        async with AsyncTcpClient("127.0.0.1", port) as client:
            await client.write_event(Synthesize(text="  ").event())
            events = await _read_until(client, lambda e: AudioStop.is_type(e.type))
            assert _types(events) == ["audio-start", "audio-stop"]

    asyncio.run(_with_server(SentenceEngine(), scenario))


def test_engine_failure_sends_error() -> None:
    engine = SentenceEngine()
    engine.fail_stream_at = 0

    async def scenario(port: int) -> None:
        async with AsyncTcpClient("127.0.0.1", port) as client:
            await client.write_event(Synthesize(text="Hallo.").event())
            event = await client.read_event()
            assert event is not None and Error.is_type(event.type)
            assert "boom" in Error.from_event(event).text

    asyncio.run(_with_server(engine, scenario))


def test_concurrent_connections_are_serialised() -> None:
    class Tracking(SentenceEngine):
        active = 0
        peak = 0

        def stream(self, text: str) -> Iterator[tuple[AudioArray, int]]:
            Tracking.active += 1
            Tracking.peak = max(Tracking.peak, Tracking.active)
            try:
                for item in super().stream(text):
                    time.sleep(0.01)
                    yield item
            finally:
                Tracking.active -= 1

    engine = Tracking(chunk_sizes=[2400, 2400, 2400])

    async def one(port: int) -> list[Event]:
        async with AsyncTcpClient("127.0.0.1", port) as client:
            await client.write_event(Synthesize(text="Hallo.").event())
            return await _read_until(client, lambda e: AudioStop.is_type(e.type))

    async def scenario(port: int) -> None:
        results = await asyncio.gather(one(port), one(port), one(port))
        assert all(_types(r)[0] == "audio-start" and _types(r)[-1] == "audio-stop" for r in results)
        assert all(_types(r).count("audio-chunk") == 3 for r in results)

    asyncio.run(_with_server(engine, scenario))
    assert len(engine.texts) == 3
    assert Tracking.peak == 1
