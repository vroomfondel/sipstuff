# autoanswer — SIP Auto-Answering with WAV/TTS Playback

This subpackage provides the call handler behind the `callee_autoanswer` CLI subcommand. The subcommand registers with a SIP server, waits for incoming calls, answers them automatically, and plays back a configurable audio sequence (WAV files and/or TTS announcements) before hanging up.

It contains no CLI of its own: `cmd_callee_autoanswer()` in `sipstuff/cli.py` assembles the playback sequence and runs `SipCallee` (`sipstuff/sip_callee.py`) with a call factory that creates `SipCalleeAutoAnswerCall` instances.

---

## Purpose

`pjsip_autoanswer_tts_n_wav.py` defines `SipCalleeAutoAnswerCall`, which together with `SipCallee` / `SipCalleeAccount` implements a headless SIP endpoint that:

1. Registers a SIP account with a configurable server using PJSUA2.
2. Listens indefinitely for incoming calls.
3. Automatically answers each call (with a configurable delay).
4. Plays an ordered sequence of WAV segments into the call audio stream.
5. Hangs up after the full sequence has been played.

Audio content can come from three sources, which can be freely combined:

- A **start WAV** played at the beginning of the call (`--start-wav`).
- A **content segment**: a WAV supplied directly (`--mode wav`) or synthesised on the fly from text (`--mode tts`).
- An **end WAV** played just before hanging up (`--end-wav`).

The server uses a **null audio device** (no physical microphone or speaker required) by default, making it suitable for headless and container deployments.

---

## Architecture Overview

```
cmd_callee_autoanswer()            (sipstuff/cli.py)
  |
  +-- SipCalleeConfig.from_config()          YAML -> SIP_* env -> CLI overrides
  |
  +-- ensure_wav_16k_mono()                  Normalise start/content/end WAVs to 16 kHz / mono / 16-bit
  |    (from sipstuff.audio)
  |
  +-- PlaybackSequence([WavPlayConfig | TtsPlayConfig ...])
  |                                          Ordered segments with per-segment pause_before
  |
  +-- SipCallee(config, call_factory=...)    Endpoint lifecycle, SipCalleeAccount, auto-answer
  |     +-- callee.run()                     Blocks until Ctrl+C
  |
  +-- call_factory -> SipCalleeAutoAnswerCall(acc, call_id, sequence=sequence)
```

TTS segments are not synthesised up front: `AudioPlayer` generates each TTS WAV via `generate_wav()` when its segment is reached.

### Call flow

```
Incoming INVITE
      |
SipCalleeAccount.onIncomingCall()
      |-- call_factory -> SipCalleeAutoAnswerCall
      |-- sleeps answer_delay seconds (daemon thread)
      +-- libRegisterThread     <- required for PJSIP calls from new threads
      +-- call.answer(200 OK)
              |
        SipCalleeCall.onCallMediaState()
              |-- calls on_media_active(audio_media, media_idx)
              |
        SipCalleeAutoAnswerCall.on_media_active()
              |-- segments present: starts _playback_then_hangup() in a thread
              +-- no segments: connects the capture device to the call (pass-through)
                        |
                  libRegisterThread("playback")  <- required for PJSIP calls from new threads
                  AudioPlayer.play_sequence()
                        |-- for each segment:
                        |     sleep pause_before
                        |     (TTS) generate WAV
                        |     create AudioMediaPlayer
                        |     startTransmit to call audio media
                        |     wait for WAV duration (or disconnect)
                  AudioPlayer.cleanup_tts()
                  SipCalleeAutoAnswerCall.hangup() after last segment
```

---

## Classes

### `SipCalleeAutoAnswerCall` (`pjsip_autoanswer_tts_n_wav.py`)

Subclass of `SipCalleeCall` (`sipstuff/sip_call.py`). Handles per-call orchestration of audio playback through the `SipCalleeCall` hooks.

| Method | Description |
|---|---|
| `__init__(account, call_id, *, sequence)` | Stores the `PlaybackSequence` to play for this call. |
| `on_media_active(audio_media, media_idx)` | If the sequence has segments, starts `_playback_then_hangup()` in a non-daemon thread. Otherwise connects the capture device to the call (normal call behaviour, no playback). |
| `_playback_then_hangup(media_idx)` | Calls `libRegisterThread("playback")`, creates an `AudioPlayer`, drives the full sequence, removes TTS temp files, then hangs up the call if it is still connected. Thread registration is required because this runs in its own thread, not a PJSIP callback thread. |
| `on_disconnected()` | Hook called from `onCallState` on disconnect; calls `AudioPlayer.stop_all()` so in-progress playback and TTS temp files are cleaned up. |

Connection and disconnection events (`connected_event`, `disconnected_event`) come from the `SipCall` base class.

### `SipCalleeAccount` (`sipstuff/sip_account.py`)

Created internally by `SipCallee`. Handles SIP registration and incoming-call dispatch: `onIncomingCall()` creates the call object via the call factory and, if `auto_answer` is enabled, schedules `call.answer()` after `answer_delay` seconds in a daemon thread. That thread calls `pj.Endpoint.instance().libRegisterThread(...)` before any PJSIP API call — required because PJSIP asserts thread registration. Shared `orphan_store` holds media objects until endpoint shutdown.

### `PlaybackSequence` and segment types (`sipstuff/sipconfig.py`)

Pydantic models. `PlaybackSequence.segments` is an ordered list of:

| Type | Fields | Description |
|---|---|---|
| `WavPlayConfig` | `wav_path`, `pause_before` (default `0.0`) | Plays a WAV file. |
| `TtsPlayConfig` | `tts_text`, `tts_config` (`TtsConfig` or `None`), `pause_before` | Synthesises the text when its turn comes. |
| `PauseConfig` | `duration` | Silent pause. |

An empty list means no audio is played.

### `AudioPlayer` (`sipstuff/sip_media.py`)

Manages sequential playback of a `PlaybackSequence` into a live PJSUA2 call.

| Method | Description |
|---|---|
| `__init__(sequence, default_tts_config=None)` | Stores the sequence; initialises the internal player list and TTS temp-file list. |
| `play_sequence(call, media_idx, disconnected, extra_targets=None)` | Iterates over segments, honouring pauses and a `threading.Event` that signals early call termination. Creates one `pj.AudioMediaPlayer` per segment and transmits audio into the call's conference bridge slot (plus any `extra_targets`). |
| `cleanup_tts()` | Removes temporary TTS WAV files. |
| `stop_all()` | Stops and clears all active `AudioMediaPlayer` instances and removes TTS temp files (called on disconnect). |

`AudioPlayer` creates a new `pj.AudioMediaPlayer` for each segment with `PJMEDIA_FILE_NO_LOOP` so the file plays exactly once. It waits for the WAV duration plus 100 ms, then moves on to the next segment. If the `disconnected` event fires at any point, playback is aborted immediately.

---

## TTS Integration

In `--mode tts`, the sequence contains a `TtsPlayConfig`. When `AudioPlayer` reaches it, it calls `generate_wav()` from `sipstuff/tts/tts.py` with the segment's `TtsConfig` (sample rate 16 kHz). The engine is selected by `--tts-engine {auto,phonon,piper}` (or `SIP_TTS_ENGINE`):

- `auto` (default): Phonon (`ptts`, default model `hf://gradium/phonon-40m-de`, voice `Anton`, language `de`) with Piper as fallback.
- `phonon`: Phonon only.
- `piper`: Piper only.

The default Phonon model is gated on Hugging Face: accept its terms and provide `HF_TOKEN` (or run `hf auth login`). Without access, `auto` falls back to Piper. See the top-level `README.md` for licensing and offline use.

Piper models are given by **name** (`--piper-model`, default `de_DE-thorsten-high`) and are resolved or downloaded in the Piper data directory (`--tts-data-dir`); there is no need to pass `.onnx` paths. `--piper-model`, `--tts-data-dir` and `--tts-cuda` only affect Piper (as engine or fallback).

---

## Dependencies

| Dependency | Source | Role |
|---|---|---|
| `pjsua2` | Built from PJSIP C source (`dist_scripts/install_pjsip.sh`) | SIP stack, audio media, call control |
| `ptts` | `pip install ptts` | Phonon TTS engine (default; `--mode tts`) |
| `piper-tts` | `pip install piper-tts` | Piper TTS engine (fallback / `--tts-engine piper`) |
| `loguru` | `pip install loguru` | Structured logging |
| `sipstuff.audio` | This repo | `ensure_wav_16k_mono`, `resample_linear` (used internally by `ensure_wav_16k_mono`) |
| `sipstuff.sip_media` | This repo | `AudioPlayer` |
| `numpy` | `pip install numpy` | Used by `resample_linear` for WAV resampling |

`pjsua2` is not pip-installable. It must be compiled from the PJSIP C source. See the project-level `dist_scripts/install_pjsip.sh` or the Dockerfile for build instructions.

---

## Configuration

Settings are layered by `SipCalleeConfig.from_config()` (later wins): YAML file (`--config`), `SIP_*` environment variables (`SIP_SERVER`, `SIP_PORT`, `SIP_USER`, `SIP_PASSWORD`, `SIP_TRANSPORT`, `SIP_TTS_ENGINE`, ...; full map in `SipEndpointConfig.from_config()`), then CLI flags. `--answer-delay` and `--no-auto-answer` map to `SipCalleeConfig.answer_delay` / `auto_answer`.

PJSIP log verbosity: `--pjsip-log-level 0-6` or the `PJSIP_LOG_LEVEL` / `PJSIP_CONSOLE_LEVEL` environment variables.

---

## CLI Arguments

Run through the main CLI:

```bash
python -m sipstuff.cli callee_autoanswer [OPTIONS]
# or, with the installed entry point:
sipstuff-cli callee_autoanswer [OPTIONS]
```

### Audio mode

| Argument | Choices | Default | Description |
|---|---|---|---|
| `--mode` | `none`, `wav`, `tts` | `none` | Select audio playback mode. `none` answers without playing content audio; `wav` plays a WAV file; `tts` synthesises speech. |

### WAV mode options (`--mode wav`)

| Argument | Default | Description |
|---|---|---|
| `--wav-file PATH` | — | Path to the WAV file to play (required for `--mode wav`). |

### TTS mode options (`--mode tts`)

| Argument | Default | Description |
|---|---|---|
| `--tts-text TEXT` | — | Text to synthesise and play (required for `--mode tts`). |
| `--tts-engine {auto,phonon,piper}` | `auto` | `auto` = Phonon with Piper fallback. |
| `--phonon-model`, `--phonon-voice`, `--phonon-lang`, `--phonon-voice-catalog` | `hf://gradium/phonon-40m-de`, `Anton`, `de`, ptts pin | Phonon settings. |
| `--piper-model NAME` | `de_DE-thorsten-high` | Piper voice model name (fallback / `--tts-engine piper`). |
| `--tts-data-dir DIR` | — | Piper data directory (Piper only). |
| `--tts-cuda` | off | CUDA acceleration (Piper only). |

### Sequence options

These arguments allow building a multi-segment playback sequence around the main content audio.

| Argument | Type | Default | Description |
|---|---|---|---|
| `--start-wav PATH` | str | — | WAV file to play before the content segment. |
| `--end-wav PATH` | str | — | WAV file to play after the content segment (before hangup). |
| `--pause-before-start SECS` | float | `0.0` | Pause before the start WAV (seconds). |
| `--pause-before-content SECS` | float | `0.0` | Pause before the content WAV/TTS (seconds). |
| `--pause-before-end SECS` | float | `0.0` | Pause before the end WAV (seconds). |

### SIP connection options

| Argument | Env var | Default | Description |
|---|---|---|---|
| `--config`, `-c PATH` | — | — | YAML config file. |
| `--server`, `-s HOST` | `SIP_SERVER` | — | PBX hostname or IP. |
| `--port`, `-p PORT` | `SIP_PORT` | `5060` | SIP port. |
| `--user`, `-u USER` | `SIP_USER` | — | SIP extension / username. |
| `--password PASS` | `SIP_PASSWORD` | — | SIP password. |
| `--transport {udp,tcp,tls}` | `SIP_TRANSPORT` | `udp` | SIP transport. |
| `--srtp {disabled,optional,mandatory}` | `SIP_SRTP` | `disabled` | SRTP encryption. |
| `--local-port PORT` | — | — | Local SIP bind port. |
| `--public-address IP` | — | — | Public IP advertised in SDP/Contact (NAT). |
| `--verbose`, `-v` | — | — | DEBUG logging. |
| `--pjsip-log-level 0-6` | `PJSIP_LOG_LEVEL` | `3` | PJSIP log verbosity. |

Further shared options (`--tls-verify`, `--rtp-port`, `--rtp-port-range`, `--no-rtp-randomize`, `--stun-servers`, `--ice`, `--turn-*`, `--keepalive`) are documented in the top-level `README.md`.

### Answer control

| Argument | Default | Description |
|---|---|---|
| `--answer-delay SECS` | `1.0` | Seconds to wait after receiving the INVITE before sending 200 OK. |
| `--no-auto-answer` | — | Disable automatic call answering (calls will ring but not be picked up). |

---

## Usage Examples

### Answer calls without playing audio

```bash
python -m sipstuff.cli callee_autoanswer \
    --server 192.168.1.100 \
    --user 1001 \
    --password secret
```

### Play a WAV file on every incoming call

```bash
python -m sipstuff.cli callee_autoanswer \
    --server 192.168.1.100 \
    --user 1001 \
    --password secret \
    --mode wav \
    --wav-file /path/to/announcement.wav
```

### Synthesise and play a TTS announcement

```bash
python -m sipstuff.cli callee_autoanswer \
    --server 192.168.1.100 \
    --user 1001 \
    --password secret \
    --mode tts \
    --tts-text "Welcome. Please leave a message after the beep."
```

### Force Piper with a named voice

```bash
python -m sipstuff.cli callee_autoanswer \
    --server 192.168.1.100 --user 1001 --password secret \
    --mode tts \
    --tts-text "Willkommen." \
    --tts-engine piper --piper-model de_DE-thorsten-high
```

### Use environment variables for credentials

```bash
export SIP_SERVER="192.168.1.100"
export SIP_USER="1001"
export SIP_PASSWORD="secret"

python -m sipstuff.cli callee_autoanswer \
    --mode tts \
    --tts-text "Guten Tag, bitte hinterlassen Sie eine Nachricht."
```

### Play a greeting, a TTS message, and a farewell WAV in sequence

```bash
python -m sipstuff.cli callee_autoanswer \
    --server 192.168.1.100 \
    --user 1001 \
    --password secret \
    --mode tts \
    --tts-text "Bitte hinterlassen Sie Ihre Nachricht nach dem Signalton." \
    --start-wav ./greeting.wav \
    --end-wav ./beep.wav \
    --pause-before-start 0.5 \
    --pause-before-content 0.3 \
    --pause-before-end 0.2
```

This builds the following `PlaybackSequence`:

```
[WavPlayConfig(wav_path="greeting_16k.wav", pause_before=0.5),
 TtsPlayConfig(tts_text="Bitte hinterlassen ...", pause_before=0.3),
 WavPlayConfig(wav_path="beep_16k.wav", pause_before=0.2)]
```

### Adjust answer delay and log verbosity

```bash
python -m sipstuff.cli callee_autoanswer \
    --server 192.168.1.100 \
    --user 1001 \
    --password secret \
    --answer-delay 2.0 \
    --pjsip-log-level 5 \
    --mode wav \
    --wav-file announcement.wav
```

---

## WAV Format Normalisation

User-supplied WAV files (`--wav-file`, `--start-wav`, `--end-wav`) are converted to **16 kHz, mono, 16-bit PCM** before being passed to PJSUA2, using `ensure_wav_16k_mono()` from `sipstuff.audio`. If the input file already matches this format it is used as-is; otherwise a `_16k.wav` sibling file is written next to the original. TTS output is generated directly at 16 kHz.

The conversion pipeline handles:

- 8-bit, 16-bit, and 32-bit integer PCM.
- Stereo-to-mono downmix (channel averaging).
- Multi-channel to mono (first channel only).
- Sample-rate conversion via linear interpolation (`sipstuff.audio.resample_linear`).

---

## Null Audio Device

By default the endpoint activates PJSIP's built-in null audio device (`AudioDeviceConfig.use_null_audio`, applied via `audDevManager().setNullDev()`). No physical sound card is required, and the process can run inside a Docker container or on a headless server without audio hardware.

Outgoing audio (WAV playback) is injected directly into the call's conference bridge slot via `pj.AudioMediaPlayer.startTransmit(call.getAudioMedia(media_idx))`.

---

## Lifecycle and Shutdown

`SipCallee` is a context manager built on `SipEndpoint` (create -> init -> start -> destroy); `callee.run()` blocks until `Ctrl+C`. On exit the context manager shuts down the account and destroys the PJSUA2 endpoint. Media objects registered in the account's shared `orphan_store` are only freed after the endpoint is shut down, which avoids "Remove port failed" warnings.
