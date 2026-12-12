# sipstuff/realtime — Real-Time TTS Streaming over SIP

This subpackage implements a PJSIP-based SIP client that auto-answers incoming calls and streams
TTS audio (Phonon by default, Piper as fallback or by choice) into them in real time, using a Producer-Consumer architecture.

The script registers at a SIP server, waits for inbound calls, accepts them automatically, and
immediately feeds synthesised speech into the call audio media — all without any sound hardware
(null audio device, headless-safe).

---

## Table of Contents

1. [Purpose](#purpose)
2. [Architecture](#architecture)
3. [Audio Parameters](#audio-parameters)
4. [Classes](#classes)
5. [Interactive Console Mode](#interactive-console-mode)
6. [CLI Arguments and Usage](#cli-arguments-and-usage)
7. [Environment Variables](#environment-variables)
8. [Dependencies](#dependencies)
9. [Module Structure](#module-structure)

---

## Purpose

- Register a SIP account and listen for incoming calls.
- On each incoming call, automatically answer after a configurable delay.
- Stream live TTS output (Phonon, Piper fallback; synthesised from arbitrary text) directly into the call audio in near-real time.
- Optionally accept live text input from the terminal during an active call (interactive mode).
- Run headlessly in containers — no real audio device required.

---

## Architecture

The core design separates synthesis (slow, I/O-bound) from audio delivery (hard real-time, called every 20 ms by PJSIP) through a shared thread-safe queue.

```
┌──────────────────────┐     Queue[bytes]     ┌──────────────────────┐     PJSIP media
│   LiveTTSProducer    │ ───── PCM chunks ──> │    TTSMediaPort      │ ──────────────> Call / Remote Party
│   (Producer Thread)  │                       │    (Consumer)        │
│                       │                       │                      │
│  text_queue (str)    │                       │  onFrameRequested()  │
│  → TTS engine (auto) │                       │  called every 20 ms  │
│  → resample to 16 kHz│                       │  pulls next chunk or │
│  → 20 ms PCM chunks  │                       │  sends silence       │
│  → audio_queue.put() │                       │                      │
└──────────────────────┘                       └──────────────────────┘
         ↑
         │ producer.speak("Hello!")
         │
  ┌───────────────────────────┐
  │  SipCallee                │  ← SipCalleeAccount.onIncomingCall() → auto-answer after delay
  │  SipCalleeRealtimeTtsCall │  ← on_media_active()  → wires TTSMediaPort to call
  └───────────────────────────┘
         ↑
  interactive_console()  (optional, separate thread)
  reads stdin → producer.speak()
```

**Data flow summary:**

1. `LiveTTSProducer.speak(text)` enqueues the text string into an internal `text_queue`.
2. The producer thread dequeues the text, synthesizes it with the engine selected by `--tts-engine` (`auto` = Phonon with Piper fallback, `phonon`, `piper`), resamples from the engine's native rate (Phonon 24 kHz, Piper typically 22050 Hz) to 16000 Hz, and slices the PCM data into 320-sample (20 ms) chunks, placing each into the shared `audio_queue`.
3. A sentinel value `b"__EOS__"` (End-of-Speech) is enqueued after each utterance.
4. PJSIP calls `TTSMediaPort.onFrameRequested()` every 20 ms; the port pops one chunk from the queue. If the queue is empty or the EOS marker is encountered, silence is returned instead.
5. The audio flows from `TTSMediaPort` into the active call via `startTransmit(aud_med)`.

---

## Audio Parameters

| Parameter         | Value             | Notes                                 |
|-------------------|-------------------|---------------------------------------|
| Clock rate        | 16000 Hz          | Matches PJSIP MediaPort configuration |
| Samples per frame | 320               | 20 ms at 16 kHz                       |
| Bits per sample   | 16                | S16_LE (signed 16-bit little-endian)  |
| Channels          | 1 (mono)          |                                       |
| Queue buffer      | 500 chunks max    | ~10 s of audio headroom               |
| Engine output rate| Phonon 24 kHz, Piper typically 22050 Hz | Resampled automatically to 16 kHz |

---

## Classes

### `LiveTTSProducer` and `TTSMediaPort`

`LiveTTSProducer` is engine-agnostic (`PiperTTSProducer` remains only as a backwards-compatible alias). These core classes have been extracted to `sipstuff/tts/live.py` for reuse across the package. See the [sipstuff/tts/ README section](../README.md#live-tts-streaming-ttslive) for full documentation.

This module imports them as:

```python
from sipstuff.tts.live import LiveTTSProducer, TTSMediaPort, interactive_console, CLOCK_RATE, BITS_PER_SAMPLE, CHANNEL_COUNT
```

---

### `SipCalleeRealtimeTtsCall`

**Role:** `SipCalleeCall` subclass (`sipstuff.sip_call`). Bridges the PJSIP call lifecycle to the TTS system by wiring a `TTSMediaPort` to the call's audio media. Optionally plays a WAV sequence first, live-transcribes the remote party (RX), records RX/TX audio and streams RX audio to a Unix socket or local sound device.

**Constructor parameters:**

| Parameter | Type | Description |
|---|---|---|
| `account` | `SipCalleeAccount` | Owning account |
| `call_id` | `int` | PJSIP call ID |
| `audio_queue` | `Queue[bytes]` | Shared PCM queue (keyword-only) |
| `tts_producer` | `LiveTTSProducer` | Producer used to speak the initial text (keyword-only) |
| `initial_text` | `str \| None` | Text spoken once media is active and after any WAV sequence; `None` skips TTS (keyword-only, default `None`) |
| `sequence` | `PlaybackSequence \| None` | WAV segments played before `initial_text` (keyword-only, default empty sequence) |
| `audio_buffer` | `VADAudioBuffer \| None` | VAD buffer for live RX transcription; `None` disables it (keyword-only) |
| `wav_recorder_rx` | `WavRecorder \| None` | Recorder for RX (remote) audio (keyword-only) |
| `wav_recorder_tx` | `WavRecorder \| None` | Recorder for TX (local) audio (keyword-only) |
| `audio` | `AudioDeviceConfig \| None` | Socket streaming / local playback settings; defaults to `AudioDeviceConfig()` (keyword-only) |
| `on_call_ended` | `Callable[[SipCalleeRealtimeTtsCall], None] \| None` | Callback run in a background thread after disconnect (keyword-only) |

**Attributes set by the caller (CLI):** `call_stt`, `call_tracking_id`; set by the call itself: `call_start_time`, `call_end_time`.

**Hooks and methods:**

| Method | Behaviour |
|---|---|
| `on_media_active(audio_media, media_idx)` | Optionally wires a `TranscriptionPort` (RX, when `audio_buffer` is set), a `RecordingPort` (TX, when `wav_recorder_tx` is set) and an `AudioStreamPort` (when `audio.socket_path` or `audio.play_audio` is set). Then creates a `TTSMediaPort`, initialises a `MediaFormatAudio` via `fmt.init(pj.PJMEDIA_FORMAT_PCM, CLOCK_RATE, CHANNEL_COUNT, 20000, BITS_PER_SAMPLE)` (never set fields manually — see note below) and calls `startTransmit` to feed TTS audio into the call. If a WAV sequence is configured it is played in a background thread first (then `initial_text` is spoken); otherwise `tts_producer.speak(initial_text)` is called directly. Ports are appended to `orphan_store` for safe PJSIP cleanup. |
| `_playback_sequence(media_idx)` | Non-daemon thread: registers with PJSIP, plays the sequence via `AudioPlayer`, cleans up TTS temp files, then speaks `initial_text` if the call is still connected. |
| `on_disconnected()` | Stops the player, closes the stream port and WAV recorders, and starts `on_call_ended` in a background thread. |

---

### `SipCalleeAccount` and `SipCallee`

SIP account registration and incoming call dispatch are handled by the shared callee framework: `SipCallee` (`sipstuff.sip_callee`, built from a `SipCalleeConfig`) creates a `SipCalleeAccount` (`sipstuff.sip_account`) that applies auto-answer and `answer_delay` and invokes the `call_factory` `(account, call_id) -> SipCalleeCall` for each incoming call. The `callee_realtime-tts` handler `cmd_callee_realtime_tts()` in `sipstuff/cli.py` starts the `LiveTTSProducer`, defines a `call_factory` that builds one `SipCalleeRealtimeTtsCall` per call (with its own VAD buffer, live STT thread and WAV recorders, sharing the producer, queue and pre-loaded STT model), optionally starts the `interactive_console` thread and runs `SipCallee.run()`.

### PJSIP Threading and MediaFormat Notes

**Thread registration:** Any daemon thread that calls PJSUA2 API functions (e.g. the delayed auto-answer thread, playback threads) must call `pj.Endpoint.instance().libRegisterThread("<name>")` before making any PJSIP calls. PJSIP callbacks (`onCallState`, `onCallMediaState`, `onFrameRequested`) run on pre-registered threads and do not need this.

**MediaFormatAudio:** Always initialise via `fmt.init(pj.PJMEDIA_FORMAT_PCM, clock_rate, channels, frame_time_usec, bits)`. Setting fields manually (`fmt.clockRate = ...`) does not set the internal `type`/`detail_type` discriminators and causes a `PJMEDIA_PIA_CCNT` assertion failure.

---

## Interactive Console Mode

When `--interactive` is passed, a separate daemon thread (`Console`) runs `interactive_console()` alongside the PJSIP event loop. It reads lines from stdin and forwards each to `tts_producer.speak()`, so text typed in the terminal is synthesised and streamed into the active call in near-real time.

```
=== Interactive Mode ===
Type text and press Enter to speak it into the call.
Commands: 'quit' = Exit

TTS> Hello, can you hear me?
TTS> Please hold while I transfer your call.
TTS> quit
```

Special commands accepted at the `TTS>` prompt:

| Input | Action |
|---|---|
| `quit` | Terminates the console loop |
| `exit` | Terminates the console loop |
| `q` | Terminates the console loop |
| `Ctrl+C` / EOF | Terminates the console loop |
| Any other text | Enqueued for TTS synthesis and playback |

Note: the console thread is a daemon thread; it does not block program shutdown.

---

## CLI Arguments and Usage

Run via the CLI subcommand (also accepts the shared NAT/logging, STT, VAD, recording and audio-stream options):

```bash
python -m sipstuff.cli callee_realtime-tts [OPTIONS]
```

### TTS Arguments

| Argument | Type | Default | Description |
|---|---|---|---|
| `--tts-text TEXT` | str | None | Text spoken immediately when a call is answered |
| `--interactive` | flag | off | Enable interactive console mode |
| `--tts-engine {auto,phonon,piper}` | str | `auto` | `auto` = Phonon with Piper fallback, `phonon` = Phonon only, `piper` = Piper only (env: `SIP_TTS_ENGINE`) |
| `--phonon-model MODEL` | str | `hf://gradium/phonon-40m-de` | Phonon model (gated on Hugging Face: needs `HF_TOKEN` or `hf auth login`) |
| `--phonon-voice VOICE` | str | `Anton` | Phonon voice |
| `--phonon-lang LANG` | str | `de` | Phonon text-normalisation language |
| `--phonon-voice-catalog REF` | str | ptts pin | Phonon voice catalog (`hf://owner/name[@rev]`, `voices.jsonl` or folder) |
| `--piper-live-model MODEL` | str | `de_DE-thorsten-high` | Piper voice model; optional, only used when Piper speaks (`--tts-engine piper` or as fallback) |
| `--tts-data-dir DIR` | str | `~/.local/share/piper-voices` | Piper voice model directory (Piper only) |
| `--tts-cuda` | flag | off | CUDA acceleration (Piper only) |

### SIP Connection Arguments

Shared with the other SIP subcommands. Flags may be given in a YAML config (`--config`) or via `SIP_*` environment variables.

| Argument | Env Var | Default | Description |
|---|---|---|---|
| `--server HOST`, `-s` | `SIP_SERVER` | - | SIP server hostname or IP |
| `--user USER`, `-u` | `SIP_USER` | - | SIP account username |
| `--password PASS` | `SIP_PASSWORD` | - | SIP account password |
| `--port PORT`, `-p` | `SIP_PORT` | `5060` | SIP server port |
| `--local-port PORT` | - | - | Local SIP bind port |

### Call Behaviour Arguments

| Argument | Default | Description |
|---|---|---|
| `--answer-delay SECONDS` | `1.0` | Seconds to wait before accepting an inbound call |
| `--no-auto-answer` | off | Disable automatic call answering |
| `--wav-file FILE` | None | WAV file played at call start, before `--tts-text` |
| `--play-delay SECONDS` | `0` | Seconds to wait before that playback |

### Recording, Transcription and Streaming Arguments

| Argument | Description |
|---|---|
| `--whisper-model` / `--stt-model`, `--stt-live-model`, `--stt-backend`, `--stt-device`, `--openvino-device`, `--stt-language`, `--stt-data-dir` | Live STT of the remote party (enabled when `--whisper-model` is given) |
| `--vad-silence-threshold`, `--vad-silence-trigger`, `--vad-max-chunk`, `--vad-min-chunk` | VAD tuning for live transcription |
| `--wav-output`, `--wav-output-tx`, `--wav-dir`, `--no-wav` | RX/TX call recording (on by default) |
| `--transcribe` | Transcribe the RX recording after the call and write a JSON report |
| `--audio-socket PATH`, `--play-audio`, `--audio-device DEV` | Stream RX audio to a Unix socket / local sound device |

### Usage Examples

```bash
# Play a fixed announcement on every incoming call (Piper only; omit the TTS flags for the Phonon default):
python -m sipstuff.cli callee_realtime-tts \
    --server 192.168.1.10 \
    --user 1001 \
    --password secret \
    --tts-text "Welcome! Please hold the line." \
    --tts-engine piper --piper-live-model de_DE-thorsten-high

# Interactive mode — type text while on a call:
python -m sipstuff.cli callee_realtime-tts \
    --server 192.168.1.10 \
    --user 1001 \
    --password secret \
    --interactive \
    --tts-engine piper --piper-live-model de_DE-thorsten-high

# Combination: play an initial greeting, then accept further input:
python -m sipstuff.cli callee_realtime-tts \
    --server 192.168.1.10 \
    --user 1001 \
    --password secret \
    --tts-text "Hello! I am ready." \
    --interactive \
    --tts-engine piper --piper-live-model de_DE-thorsten-high

# Slow-answer mode (3-second ring before pick-up):
python -m sipstuff.cli callee_realtime-tts \
    --server pbx.example.com \
    --user 2001 \
    --password hunter2 \
    --answer-delay 3.0 \
    --tts-text "Thank you for calling." \
    --tts-engine piper --piper-live-model en_US-lessac-high

# Using environment variables instead of CLI flags:
export SIP_SERVER=pbx.example.com
export SIP_USER=2001
export SIP_PASSWORD=hunter2
python -m sipstuff.cli callee_realtime-tts \
    --tts-text "Hello from env config." \
    --tts-engine piper --piper-live-model en_US-lessac-high
```

---

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `SIP_SERVER` | - | SIP server address (overridden by `--server`) |
| `SIP_USER` | - | SIP username (overridden by `--user`) |
| `SIP_PASSWORD` | - | SIP password (overridden by `--password`) |
| `SIP_PORT` | `5060` | SIP server port (overridden by `--port`) |
| `SIP_TTS_ENGINE` | `auto` | TTS engine (`auto`, `phonon`, `piper`; overridden by `--tts-engine`) |
| `HF_TOKEN` | - | Hugging Face token for the gated default Phonon model |

---

## Dependencies

### Runtime Dependencies

| Dependency | Import / Location | Role |
|---|---|---|
| `pjsua2` | `import pjsua2 as pj` | PJSIP Python SWIG bindings — SIP signalling, media ports, event loop |
| `ptts` | `pip install ptts` | Phonon TTS (default engine, 24 kHz), used by `LiveTTSProducer` in `sipstuff.tts.live` |
| `piper-tts` | `pip install piper-tts` | Piper TTS (fallback under `--tts-engine auto`, or `--tts-engine piper`) |
| `sipstuff.tts.live` | `from sipstuff.tts.live import LiveTTSProducer, TTSMediaPort, ...` | Live TTS producer-consumer classes and audio constants |
| `sipstuff.sip_callee` | `from sipstuff.sip_callee import SipCallee` | SIP callee endpoint: account creation, event loop |
| `sipstuff.sip_account` / `sipstuff.sip_call` | `SipCalleeAccount`, `SipCalleeCall` | Account with auto-answer and call factory; base incoming-call handler with `on_media_active` / `on_disconnected` hooks |
| `sipstuff.sipconfig` | `from sipstuff.sipconfig import AudioDeviceConfig, PlaybackSequence, SipCalleeConfig` | Config models (YAML, `SIP_*` env, CLI overrides) |
| `loguru` | `from loguru import logger` | Structured logging with class-name binding |

### Standard Library

`argparse`, `threading`, `queue`

### Build-time Note on `pjsua2`

`pjsua2` is not available on PyPI. It must be compiled from the PJSIP C source tree. The project's
`dist_scripts/install_pjsip.sh` script handles this, and the project Dockerfile builds it in the
`pjsip-builder` stage and copies the resulting `.so` files and Python bindings into the final image.

### TTS Models

The default Phonon model `hf://gradium/phonon-40m-de` is gated on Hugging Face and needs `HF_TOKEN` (or `hf auth login`). Piper is only needed with `--tts-engine piper` or as the `auto` fallback; its voice model (`.onnx` plus `.onnx.json`) is auto-downloaded to the data directory, or can be selected with `--piper-live-model` (with `--tts-data-dir` for a pre-provisioned directory).

---

## Module Structure

```
sipstuff/realtime/
├── __init__.py                  # Empty marker (py.typed present)
├── py.typed                     # PEP 561 marker for mypy
├── pjsip_realtime_tts.py        # SipCalleeRealtimeTtsCall (CLI wiring lives in cli.py: cmd_callee_realtime_tts)
└── README.md                    # This file
```

### Key Symbols in `pjsip_realtime_tts.py`

| Symbol | Kind | Description |
|---|---|---|
| `SipCalleeRealtimeTtsCall` | class | `SipCalleeCall` subclass — wires `TTSMediaPort` to call media, optional WAV sequence, RX transcription/recording/streaming, fires initial TTS |
| `SAMPLE_RATE` | int | `16000` — rate for the RX/TX media ports |

Argument parsing (`callee_realtime-tts` subparser), producer/queue setup and the `SipCallee` event loop live in `sipstuff/cli.py` (`cmd_callee_realtime_tts()`); `interactive_console()` is imported from `sipstuff.tts.live`.

### Key Symbols in `sipstuff/tts/live.py` (imported by this module)

| Symbol | Kind | Description |
|---|---|---|
| `LiveTTSProducer` | class | Producer thread (`PiperTTSProducer` is a backwards-compatible alias) — synthesises text → PCM chunks → queue |
| `TTSMediaPort` | class | PJSIP `AudioMediaPort` consumer — feeds queue chunks to call |
| `interactive_console()` | function | Reads stdin in a loop, calls `producer.speak()` — generic, shared by callee and caller |
| `CLOCK_RATE` | int | `16000` — audio sample rate |
| `SAMPLES_PER_FRAME` | int | `320` — samples per 20 ms PJSIP frame |
| `BITS_PER_SAMPLE` | int | `16` — S16_LE |
| `CHANNEL_COUNT` | int | `1` — mono |
