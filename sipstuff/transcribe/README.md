# sipstuff/transcribe — Live Transcription of Incoming SIP Calls

Real-time transcription of incoming SIP calls using VAD-based audio chunking and Faster Whisper (or OpenVINO / NVIDIA Parakeet). `SipCalleeLiveTranscribeCall` is the call handler behind the `callee_live-transcribe` CLI subcommand: it taps the incoming audio stream on the PJSIP conference bridge via a `TranscriptionPort` and feeds detected speech segments to a background transcription thread. Optionally, a WAV file or TTS-synthesised announcement is played at the start of the call, and RX/TX audio is recorded to WAV files.

This subpackage contains no CLI of its own. The `callee_live-transcribe` handler `cmd_callee_live_transcribe()` in `sipstuff/cli.py` builds the per-call objects (`VADAudioBuffer`, `LiveTranscriptionThread`, `WavRecorder`s), passes them to this class through a call factory, and runs `SipCallee` (see `sipstuff/sip_callee.py`).

---

## File Overview

| File | Description |
|---|---|
| `pjsip_live_transcribe.py` | `SipCalleeLiveTranscribeCall(SipCalleeCall)` — callee-side call handler |
| `__init__.py` | Package marker (docstring only) |

Building blocks that now live elsewhere:

| Component | Module |
|---|---|
| `VADAudioBuffer`, `WavRecorder`, `mix_wav_files()`, `ensure_wav_16k_mono()`, `resample_linear()` | `sipstuff/audio.py` |
| `TranscriptionPort`, `RecordingPort`, `AudioStreamPort`, `AudioPlayer` | `sipstuff/sip_media.py` |
| `LiveTranscriptionThread` | `sipstuff/stt/live.py` |
| `load_stt_model()`, `transcribe_wav()`, `SttError` | `sipstuff/stt/stt.py` |
| `SipCalleeCall` (hooks `on_media_active` / `on_disconnected`) | `sipstuff/sip_call.py` |
| `SipCalleeAccount` | `sipstuff/sip_account.py` |
| `SipCallee` | `sipstuff/sip_callee.py` |
| `SipCalleeConfig`, `SttConfig`, `VadConfig`, `TtsConfig`, `PlaybackSequence` | `sipstuff/sipconfig.py` |

---

## Architecture

```
Incoming call (PJSUA2)
      │
      ▼ RX audio (remote party)
 TranscriptionPort ──► VADAudioBuffer ──► LiveTranscriptionThread (Whisper)
      │                                         │
      │                              logs timestamped transcripts
      ▼
 WavRecorder (rx)

 AudioPlayer (WAV/TTS announcement) ──► call audio media
      └──► RecordingPort ──► WavRecorder (tx)
```

An optional `AudioStreamPort` forwards the raw RX audio to a Unix domain socket and/or a local sounddevice output (`--audio-socket`, `--play-audio`).

---

## Classes

### `SipCalleeLiveTranscribeCall`

Subclass of `SipCalleeCall`. Created per incoming call by the call factory in `cmd_callee_live_transcribe()`; all media is wired in the `on_media_active` hook.

| Constructor parameter | Description |
|---|---|
| `account`, `call_id` | The `SipCalleeAccount` that accepted the call and the PJSUA2 call id |
| `audio_buffer` | `VADAudioBuffer` fed by the `TranscriptionPort` |
| `wav_recorder_rx` / `wav_recorder_tx` | Optional `WavRecorder`s for RX / TX audio |
| `sequence` | `PlaybackSequence` of WAV/TTS segments played at call start (empty = no playback) |
| `audio` | `AudioDeviceConfig` (socket path, local playback, audio device) |
| `on_call_ended` | Optional callback run in a background thread after disconnect (post-call report) |

| Method / attribute | Description |
|---|---|
| `on_media_active(audio_media, media_idx)` | Records `call_start_time`; creates and connects the `TranscriptionPort` (RX); creates the TX `RecordingPort` if a TX recorder is set; creates an `AudioStreamPort` if a socket path or local playback is configured; starts the playback thread if the sequence has segments |
| `_playback_sequence(media_idx)` | Thread that calls `libRegisterThread("playback")`, plays the sequence via `AudioPlayer` (the `RecordingPort` is an extra transmit target so the TX WAV captures the played audio), then cleans up TTS temp files |
| `on_disconnected()` | Records `call_end_time`, stops playback, closes the audio stream port and both `WavRecorder`s, then starts `on_call_ended` in a background thread |
| `call_tracking_id`, `call_stt`, `call_start_time`, `call_end_time` | Set by the factory / hooks and read by the post-call callback |

Media objects (`TranscriptionPort`, `RecordingPort`, `AudioStreamPort`, players) are appended to `orphan_store`, which delegates to the owning `SipCalleeAccount` and is only freed after endpoint shutdown to avoid "Remove port failed" PJSIP warnings.

---

### `VADAudioBuffer` (`sipstuff/audio.py`)

Thread-safe ring buffer with RMS-based Voice Activity Detection. Accumulates incoming PCM frames and signals when a complete speech chunk is ready for transcription.

**Flush conditions** (evaluated on every `add_frames()` call):

| Condition | Trigger |
|---|---|
| Silence after speech | `silence_counter >= silence_trigger_samples` and `len(buffer) >= min_samples` |
| Maximum duration | `len(buffer) >= max_samples` |

When a silence-triggered flush occurs, trailing silent samples are stripped from the chunk before it is queued, so Whisper receives clean speech boundaries.

| Key Method | Description |
|---|---|
| `add_frames(pcm_bytes)` | Convert S16-LE bytes to float32, run VAD, check flush |
| `get_chunk(timeout)` | Block until a chunk is ready; returns `(audio_array, start_sec, end_sec)` or `None` |
| `flush_remaining()` | Drain any buffered audio that did not yet hit a flush condition |

**Default VAD parameters** (CLI: `--vad-silence-threshold`, `--vad-silence-trigger`, `--vad-max-chunk`, `--vad-min-chunk`; mapped via `VadConfig.to_vad_buffer_kwargs()`):

| Parameter | Default | Description |
|---|---|---|
| `silence_threshold` | `0.01` | RMS below this value is classified as silence |
| `silence_trigger_sec` | `0.3` s | Consecutive silence required to end a chunk |
| `max_duration_sec` | `5.0` s | Hard maximum chunk length |
| `min_duration_sec` | `0.5` s | Discard chunks shorter than this |

---

### `TranscriptionPort` (`sipstuff/sip_media.py`)

Subclass of `pj.AudioMediaPort`. Connected to the call's audio media on the receive (RX) path to intercept audio from the remote party.

The port format is initialised via `fmt.init(pj.PJMEDIA_FORMAT_PCM, 16000, 1, 20000, 16)` — never by setting fields manually (see PJSIP pitfalls below).

On every `onFrameReceived()` callback (every ~20 ms):
1. Checks `frame.type == pj.PJMEDIA_FRAME_TYPE_AUDIO` (note: `PJMEDIA_FRAME_AUDIO` does not exist in the SWIG bindings).
2. Converts the SWIG `pj.MediaFrame.buf` to `bytes()` explicitly (required SWIG workaround).
3. Passes PCM data to `VADAudioBuffer.add_frames()`.
4. If a `WavRecorder` is attached, writes the same data there in parallel for an uncut recording.

---

### `RecordingPort` (`sipstuff/sip_media.py`)

Subclass of `pj.AudioMediaPort` that writes received frames to a `WavRecorder`. In this handler it is the TX recording target: the playback thread passes it to `AudioPlayer.play_sequence()` as an extra transmit target, so the TX WAV contains the announcement that was sent to the remote party.

---

### `LiveTranscriptionThread` (`sipstuff/stt/live.py`)

Background daemon thread that continuously dequeues audio chunks from `VADAudioBuffer` and transcribes them. One thread per call; the loaded STT model is shared between calls (`load_stt_model()` runs once at start-up).

| Constructor Parameter | Default | Description |
|---|---|---|
| `audio_buffer` | — | `VADAudioBuffer` to drain |
| `stt_config` | `SttConfig()` | Backend, model, device, language, compute type, data dir |
| `on_transcript` | `None` | Optional callback `(text, start_sec, end_sec)` |
| `beam_size` | `5` | Whisper beam size |
| `vad_filter` | `True` | Whisper-internal VAD filter as second-pass safety net |
| `vad_parameters` | `min_silence_duration_ms=200, speech_pad_ms=100` | Parameters for that filter |
| `call_start_time` | `datetime.now()` | Reference point for absolute timestamps in output |
| `model` | `None` | Pre-loaded model; if `None`, loaded in `run()` |

Transcription output is logged at INFO level in the format:

```
[HH:MM:SS.f–HH:MM:SS.f] (MM:SS.ff–MM:SS.ff)  transcribed text here
```

The first timestamp is wall-clock time; the second is relative call duration. Recognised segments are also collected in `segments` (used for the `live_transcript` field of the JSON report).

Compute type defaults to `int8` on CPU and `float16` on CUDA (`SttConfig.compute_type` overrides); with `--stt-backend openvino` a Hugging Face ASR pipeline on `--openvino-device` is used instead; with `--stt-backend parakeet` each chunk is decoded by a sherpa-onnx `OfflineRecognizer` (Parakeet TDT 0.6B v3 int8, CPU, language auto-detected, `--stt-language` ignored). After `stop()`, `flush_remaining()` is called to transcribe any leftover audio before the thread exits.

---

### `mix_wav_files(rx_path, tx_path, output_path, mode)` (`sipstuff/audio.py`)

Utility function that reads two WAV recordings, pads the shorter one with zeros, and writes a combined `"mono"` or `"stereo"` file. It is used by the `call` subcommand; `callee_live-transcribe` does not mix.

---

## PJSIP Pitfalls

### Thread Registration

Any `threading.Thread` that calls PJSUA2 API functions must call
`pj.Endpoint.instance().libRegisterThread("<name>")` **before** any PJSIP call.
This applies to `_playback_sequence()` (playback thread) and the delayed auto-answer
thread in `SipCalleeAccount`.  PJSIP callbacks (`onCallState`, `onCallMediaState`, `onFrameReceived`)
run on pre-registered threads and do not need this.

### MediaFormatAudio

Always use `fmt.init(pj.PJMEDIA_FORMAT_PCM, ...)` — never set fields manually
(`fmt.clockRate = ...`).  Manual assignment does not set the internal
`type`/`detail_type` discriminators, causing `PJMEDIA_PIA_CCNT` assertion
failures at runtime.

### Frame Type Constants

Use `pj.PJMEDIA_FRAME_TYPE_AUDIO` in `onFrameReceived()`.  The constant
`pj.PJMEDIA_FRAME_AUDIO` does not exist in the PJSUA2 SWIG bindings.

---

## VAD-Based Chunk Detection — Detailed Flow

```
onFrameReceived() called every ~20 ms
          │
          ▼
   Convert buf → bytes (SWIG)
          │
          ├──► WavRecorder.write_frames()   (uncut full recording)
          │
          └──► VADAudioBuffer.add_frames()
                    │
                    ▼
              Split into 10 ms windows (160 samples at 16 kHz)
              Compute RMS per window
                    │
                    ├── RMS < threshold → silence_counter += window_len
                    └── RMS ≥ threshold → silence_counter = 0, has_speech = True
                    │
                    ▼
              _check_flush():
                    │
                    ├── has_speech AND silence_counter ≥ trigger AND len ≥ min
                    │       → flush, trim trailing silence
                    │
                    └── len ≥ max_samples
                            → flush entire buffer
                    │
                    ▼
              chunk appended to ready_chunks
              chunk_ready Event set
                    │
                    ▼
         LiveTranscriptionThread get_chunk() unblocks
                    │
                    ▼
              STT backend transcribes chunk (faster-whisper: vad_filter=True)
                    │
                    ▼
              log timestamped transcript
```

---

## Dependencies

| Dependency | Role |
|---|---|
| `pjsua2` | PJSIP SWIG Python bindings — must be compiled from source (`dist_scripts/install_pjsip.sh` or the Dockerfile) |
| `faster_whisper` | CTranslate2-based Whisper inference (`pip install faster-whisper`) |
| `optimum-intel[openvino]` | Optional OpenVINO backend (`--stt-backend openvino`) |
| `sherpa-onnx` | Optional Parakeet backend (`--stt-backend parakeet`); model auto-downloaded into `--stt-data-dir` on first use |
| `numpy` | PCM-to-float32 conversion, RMS computation, WAV mixing |
| `loguru` | Structured logging throughout |
| `sipstuff.audio` | `VADAudioBuffer`, `WavRecorder`, `ensure_wav_16k_mono`, `resample_linear` |
| `sipstuff.sip_media` | `TranscriptionPort`, `RecordingPort`, `AudioStreamPort`, `AudioPlayer` |
| `sipstuff.stt` | `LiveTranscriptionThread`, `load_stt_model`, `transcribe_wav` |
| `sipstuff.tts.generate_wav` | TTS synthesis for `--tts-text` (called by `AudioPlayer`, engine per `TtsConfig`) |

---

## CLI Reference

The handler is run through the main CLI:

```
python -m sipstuff.cli callee_live-transcribe [OPTIONS]
# or, with the installed entry point:
sipstuff-cli callee_live-transcribe [OPTIONS]
```

Configuration is layered YAML (`--config`), `SIP_*` environment variables, then CLI flags (`SipCalleeConfig.from_config()`). The subcommand runs until interrupted and handles every incoming call with its own VAD buffer, transcription thread and recordings.

### SIP Connection Arguments

| Argument | Default | Description |
|---|---|---|
| `--config`, `-c PATH` | — | YAML config file |
| `--server`, `-s HOST` | — | PBX hostname or IP |
| `--port`, `-p PORT` | `5060` | SIP port |
| `--user`, `-u USER` | — | SIP extension / username |
| `--password PASS` | — | SIP password |
| `--transport {udp,tcp,tls}` | `udp` | SIP transport |
| `--srtp {disabled,optional,mandatory}` | `disabled` | SRTP encryption |
| `--local-port PORT` | — | Local SIP bind port |
| `--public-address IP` | — | Public IP advertised in SDP/Contact (NAT) |
| `--answer-delay SECS` | `1.0` | Seconds to wait before answering |
| `--no-auto-answer` | off | Do not auto-answer calls |

Further shared options (`--tls-verify`, `--rtp-port`, `--rtp-port-range`, `--no-rtp-randomize`, `--stun-servers`, `--ice`, `--turn-*`, `--keepalive`, `--verbose`, `--pjsip-log-level`) are documented in the top-level `README.md`.

### STT / Transcription Arguments

| Argument | Default | Description |
|---|---|---|
| `--stt-backend {faster-whisper,openvino,parakeet}` | `faster-whisper` | STT backend |
| `--stt-model MODEL` | `base` | Model size (`tiny`, `base`, `small`, `medium`, `large-v3`) or Hugging Face model ID (parakeet: local directory or `sherpa-onnx-*` name, default `sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8`); used for the post-call `--transcribe` |
| `--stt-live-model MODEL` | same as `--stt-model` | Model for live transcription |
| `--stt-device {cpu,cuda,openvino}` | `cpu` | Compute device |
| `--openvino-device DEV` | `CPU` | OpenVINO device, e.g. `GPU`, `GPU.0`, `AUTO` |
| `--stt-language LANG` | auto | Force language code, e.g. `de`, `en` |
| `--stt-data-dir DIR` | backend default | Model cache directory |

(`--whisper-model`, `--device`, `--language`, `--backend` remain as aliases.)

### VAD / Chunking Arguments

| Argument | Default | Description |
|---|---|---|
| `--vad-silence-threshold F` | `0.01` | RMS value below which audio is considered silence |
| `--vad-silence-trigger F` | `0.3` | Seconds of consecutive silence that ends a chunk |
| `--vad-max-chunk F` | `5.0` | Maximum chunk length in seconds |
| `--vad-min-chunk F` | `0.5` | Minimum chunk length; shorter chunks are discarded |

(`--silence-threshold`, `--silence-trigger`, `--max-chunk`, `--min-chunk` remain as aliases.)

### Recording Arguments

| Argument | Default | Description |
|---|---|---|
| `--wav-output PATH` | auto | Path for the RX WAV recording (reused, i.e. overwritten, by every call) |
| `--wav-output-tx PATH` | auto | Path for the TX WAV recording |
| `--wav-dir DIR` | `..` | Directory for auto-named WAV files |
| `--no-wav` | off | Disable WAV recording entirely |
| `--transcribe` | off | After the call, transcribe the full RX recording and write a JSON report next to it |

### Playback Arguments (call start announcement)

| Argument | Default | Description |
|---|---|---|
| `--wav-file PATH` | — | WAV file to play at call start (mutually exclusive with `--tts-text`) |
| `--tts-text TEXT` | — | Text to synthesise and play at call start |
| `--tts-engine {auto,phonon,piper}` | `auto` | `auto` = Phonon with Piper fallback; also `SIP_TTS_ENGINE` |
| `--phonon-model`, `--phonon-voice`, `--phonon-lang`, `--phonon-voice-catalog` | `hf://gradium/phonon-40m-de`, `Anton`, `de`, ptts pin | Phonon settings; the default model is gated on Hugging Face (`HF_TOKEN`) |
| `--piper-model NAME` | `de_DE-thorsten-high` | Piper voice (fallback / `--tts-engine piper`); resolved or downloaded in the data dir |
| `--tts-data-dir DIR` | — | Piper data directory (Piper only) |
| `--play-delay F` | `0.0` | Seconds to wait after connect before starting playback |

### Live Audio Streaming

| Argument | Default | Description |
|---|---|---|
| `--audio-socket PATH` | — | Unix domain socket path for raw PCM streaming (16 kHz, S16-LE, mono) |
| `--play-audio` | off | Play remote-party audio on the local sound device via sounddevice |
| `--audio-device DEV` | — | Sounddevice output device (index or name substring) for `--play-audio` |

---

## Usage Examples

**Minimal — transcribe remote party, auto-detect language:**

```bash
python -m sipstuff.cli callee_live-transcribe \
    --server pbx.example.com \
    --user 1001 \
    --password secret
```

**Force German, use a larger model, run on GPU:**

```bash
python -m sipstuff.cli callee_live-transcribe \
    --server pbx.example.com --user 1001 --password secret \
    --stt-model small \
    --stt-device cuda \
    --stt-language de
```

**Small live model, large model for the post-call transcript and JSON report:**

```bash
python -m sipstuff.cli callee_live-transcribe \
    --server pbx.example.com --user 1001 --password secret \
    --stt-live-model base --stt-model large-v3 --stt-language de \
    --wav-dir /tmp/recordings --transcribe
```

**Play a WAV announcement at call start:**

```bash
python -m sipstuff.cli callee_live-transcribe \
    --server pbx.example.com --user 1001 --password secret \
    --wav-file /path/to/announcement.wav \
    --play-delay 1.0
```

**Synthesise an announcement with TTS (Phonon by default):**

```bash
python -m sipstuff.cli callee_live-transcribe \
    --server pbx.example.com --user 1001 --password secret \
    --tts-text "Hello, please speak after the tone." \
    --tts-engine piper --piper-model en_US-lessac-high
```

**Stream live audio to an external process via Unix socket:**

```bash
# Terminal 1 — consume raw PCM
socat UNIX-LISTEN:/tmp/sip_audio.sock,fork - | ffmpeg -f s16le -ar 16000 -ac 1 -i - output.mp3

# Terminal 2 — start the transcriber
python -m sipstuff.cli callee_live-transcribe \
    --server pbx.example.com --user 1001 --password secret \
    --audio-socket /tmp/sip_audio.sock
```

**Tune VAD sensitivity for a noisy line:**

```bash
python -m sipstuff.cli callee_live-transcribe \
    --server pbx.example.com --user 1001 --password secret \
    --vad-silence-threshold 0.03 \
    --vad-silence-trigger 0.5 \
    --vad-max-chunk 8.0 \
    --vad-min-chunk 1.0
```

---

## Output Files

Auto-generated filenames follow the pattern `call_YYYYMMDD_HHMMSS_<suffix>` in `--wav-dir`:

| Suffix | Content |
|---|---|
| `_rx.wav` | Remote party audio (uncut, 16 kHz mono) |
| `_tx.wav` | Audio sent to the remote party, i.e. the played announcement (16 kHz mono) |
| `_rx.json` | Call report written when `--transcribe` is set (live segments, full transcript, STT/TTS metadata) |

---

## Headless / Container Operation

`SipCalleeCall` uses PJSIP's null audio device by default (`AudioDeviceConfig`), so no physical sound card is needed — suitable for container or CI environments. Playback of the remote audio on a local device is opt-in via `--play-audio`.
