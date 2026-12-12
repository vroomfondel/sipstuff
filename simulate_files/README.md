# PJSIP Stack – Asterisk + sipstuff Callee Clients

Podman setup with an Asterisk SIP server and three sipstuff callee clients
(live transcription, autoanswer TTS, realtime TTS + STT) that answer incoming calls.

## Architecture

```
  LAN (Softphone)                    Pod: pjsip-stack (hostNetwork)
  ┌──────────┐          ┌─────────────────────────────────────────────────┐
  │ Linphone │──SIP────>│  ┌───────────┐       ┌─────────────────────┐   │
  │ / Zoiper │   :5060  │  │ Asterisk  │──SIP──│ callee_live-        │   │
  │          │<──RTP────│  │ SIP-Server│       │   transcribe 1001   │   │
  │ Ext 1002 │  10000-  │  │           │       │ callee_autoanswer   │   │
  └──────────┘  10100   │  └───────────┘       │   1003              │   │
                        │                      │ callee_realtime-tts │   │
                        │                      │   1004              │   │
                        │                      └─────────────────────┘   │
                        └─────────────────────────────────────────────────┘
```

Asterisk runs via the `docker.io/andrius/asterisk:latest` image, the three clients via
the locally built `xomoxcc/sipstuff:latest` image (`make build`). Everything uses host
networking; the clients register at `127.0.0.1:5060` and bind local SIP ports 5062 (1001),
5063 (1003) and 5064 (1004).

### Containers

| Container (pod `pjsip-stack`)  | Ext  | Subcommand              | Function                                                                                          |
|--------------------------------|------|-------------------------|---------------------------------------------------------------------------------------------------|
| `asterisk`                     | –    | –                       | SIP server (configs mounted read-only from this directory)                                        |
| `pjsip-autoanswer-transcribe`  | 1001 | `callee_live-transcribe`| Answers, plays a TTS greeting, live-transcribes the caller, records WAVs to `/recordings`, writes a full transcription (`--transcribe`) after the call |
| `pjsip-autoanswer`             | 1003 | `callee_autoanswer`     | Answers after 1.0 s and plays a TTS announcement (`--mode tts`)                                   |
| `pjsip-realtime-tts`           | 1004 | `callee_realtime-tts`   | Answers after 1.0 s, speaks a greeting, `--interactive` live TTS from the console, STT with Parakeet |

Extension 1002 is not a container: it is the external softphone (or the `start_caller.sh` caller).

The pod (`pjsip-stack.yaml`) additionally runs the init container `phonon-model-fetch`,
which tries `sipstuff-cli tts "Test" -o /tmp/t.wav --tts-engine phonon` once to fill the
Hugging Face cache (see "Hugging Face Token / Phonon"). `docker-compose.yml` and the
standalone scripts have no such init container.

### Container Images

| Variant          | Image Tag                                                              |
|------------------|------------------------------------------------------------------------|
| Standard (CPU)   | `xomoxcc/sipstuff:latest`                                              |
| CUDA             | `xomoxcc/sipstuff:python-3.14-slim-trixie-pjsip_2.18-cuda-noopenvino` |
| OpenVINO         | `xomoxcc/sipstuff:python-3.14-slim-trixie-pjsip_2.18-nocuda-openvino` |
| CUDA + OpenVINO  | `xomoxcc/sipstuff:python-3.14-slim-trixie-pjsip_2.18-cuda-openvino`   |

## Standalone Scripts

| Script                          | Starts                                                                        |
|---------------------------------|-------------------------------------------------------------------------------|
| `start_asterisk.sh`             | Asterisk only (no GPU flags)                                                  |
| `start_callee.sh`               | `callee_live-transcribe` as 1001 (container `pjsip-autoanswer-transcribe`)    |
| `start_callee_autoanswer.sh`    | `callee_autoanswer` as 1003 (container `pjsip-autoanswer`)                    |
| `start_callee_realtime_tts.sh`  | `callee_realtime-tts` as 1004 (container `pjsip-realtime-tts`)                |
| `start_caller.sh`               | `sipstuff.cli call` from 1002 to 1001 with TTS text, recording, transcription and local audio playback (needs PulseAudio; lists sound devices first) |

All standalone client scripts pass `--tts-engine "${TTS_ENGINE}"` (environment variable, default
`phonon`: Phonon only, no Piper fallback; `auto` = Phonon with Piper fallback, `piper` = Piper only) and read the Piper model name from
`PIPER_MODEL` (default `de_DE-thorsten-high`). They mount `../sipstuff_data.local/`
(`piper-models`, `whisper-models`, `hf-cache`, and for 1001 `recordings_callee`; `start_caller.sh`
mounts the whole directory at `/data`) and create `hf-cache` if missing. With `HF_TOKEN` set in
your shell it is passed into the container and `hf-cache` is writable, so the Phonon model is
downloaded on first use. Without it the container runs with `HF_HUB_OFFLINE=1` (cache read-only), so with the default
`phonon` TTS fails unless the model is already cached (e.g. by `stack.sh start`'s init container).
`TTS_ENGINE=auto` falls back to Piper, `TTS_ENGINE=piper` is fully offline with the mounted Piper
models. `--piper-model` and `--tts-data-dir` are always passed (used for `auto`/`piper`).
Example: `TTS_ENGINE=piper ./start_callee.sh`.

The scripts that run STT (`start_callee.sh`, `start_callee_realtime_tts.sh`, `start_caller.sh`) read
`STT_BACKEND` (`parakeet` or `faster-whisper`). Default is `parakeet`: `--stt-backend parakeet` and no
Whisper model flags (the model defaults to `sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8`). With
`STT_BACKEND=faster-whisper` the scripts pass the former Whisper models (`large-v3` + live `base` for
1001, `base` for 1004; `start_caller.sh` uses the CLI default). Example:
`STT_BACKEND=faster-whisper ./start_callee.sh`.
`start_callee.sh`, `start_callee_autoanswer.sh`, `start_callee_realtime_tts.sh` and
`start_caller.sh` support GPU backends via command-line flags:

```bash
# Standard (CPU)
./start_callee.sh

# NVIDIA CUDA
./start_callee.sh --cuda

# Intel OpenVINO (GPU via /dev/dri/renderD128)
./start_callee.sh --openvino
```

Parakeet is CPU only. Rule for the STT scripts: `--cuda` / `--openvino` default `STT_BACKEND` to
`faster-whisper` (CUDA/OpenVINO then work as before, `--openvino` additionally passes
`--stt-backend openvino`); explicitly combining `STT_BACKEND=parakeet` with either flag aborts with an
error. Without GPU flags the default is `parakeet`.

With `--cuda` the container gets `--device nvidia.com/gpu=all` and the clients that
run STT (`start_callee.sh`, `start_callee_realtime_tts.sh`, `start_caller.sh`) get
`--stt-device cuda` (parakeet is rejected here, see above). With `--openvino`, `/dev/dri/renderD128` is mounted into the
container, group IDs 226, 993, 128 (render/video) are added and these clients get
`--stt-backend openvino`. `start_callee_autoanswer.sh` has no STT, so only the GPU
device flags and the image tag change there.

With `--cuda` or `--openvino` the matching image tag is selected automatically
(see table above).

### PulseAudio (Sound Output)

For local audio output (e.g. `--play-audio`), uncomment the `SND_DEVICE_FLAGS` PulseAudio
lines in the `start_callee*.sh` scripts (`start_caller.sh` has them enabled), or remove the
corresponding comments in `docker-compose.yml` / `pjsip-stack.yaml`.

## Quick Start

### 1. Build the sipstuff image (project root)

```bash
make build
```

### 2. Prepare data directories and download a Piper voice model

The stack mounts directories below `../sipstuff_data.local/` (relative to `simulate_files/`):
`piper-models`, `whisper-models`, `recordings_callee` and `hf-cache`.
The kube play definition requires them to exist (`stack.sh start` and the standalone scripts only
create `hf-cache`; for compose create all four).

```bash
mkdir -p ../sipstuff_data.local/{piper-models,whisper-models,recordings_callee,hf-cache}
wget -P ../sipstuff_data.local/piper-models/ \
  https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/thorsten/high/de_DE-thorsten-high.onnx
wget -P ../sipstuff_data.local/piper-models/ \
  https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/thorsten/high/de_DE-thorsten-high.onnx.json
```

`./stack.sh start` aborts if `de_DE-thorsten-high.onnx` or the Parakeet model
(`whisper-models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8/encoder.int8.onnx`) is missing.

The STT clients use Parakeet (NVIDIA Parakeet TDT 0.6B v3 int8 via `sherpa-onnx`, CPU only, language
auto-detected, so `--stt-language` is ignored). Its ~640 MB are fetched from Hugging Face (ungated, no
token) into `whisper-models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8/` on first use and are offline
afterwards. The standalone scripts mount `whisper-models` writable (first use downloads); the kube pod
and Compose mount it read-only, so run `./start_callee.sh` once (stop after the download) before
`./stack.sh start` or Compose. Whisper models (`--stt-backend faster-whisper`) are downloaded into the same directory on
first use. The image must contain `sherpa-onnx` (in `requirements.txt`): rebuild with `make build` if
the published `xomoxcc/sipstuff:latest` predates it.

### 3. Start the stack

**Option A – podman kube play (via stack.sh):**

```bash
./stack.sh start
```

`start` checks the Piper and Parakeet models, stores a Hugging Face token as podman secret if one is
available, runs `podman kube play pjsip-stack.yaml --replace` and waits for Asterisk on port 5060.

**Option B – podman-compose:**

```bash
podman-compose up -d
```

Compose uses `STT_BACKEND` (default `parakeet`; switch back with
`STT_BACKEND=faster-whisper STT_MODEL_1001=large-v3 STT_LIVE_MODEL_1001=base STT_MODEL_1004=base podman-compose up -d`,
the model variables default to the Parakeet model) and `TTS_ENGINE` (default `phonon`, no Piper fallback) and mounts `hf-cache`; see "Hugging Face Token /
Phonon" for the token and offline handling.

### 4. Test

Configure a softphone (Linphone, Zoiper, MicroSIP, ...):

| Setting   | Value                      |
|-----------|----------------------------|
| Server    | IP of your host            |
| Port      | 5060                       |
| User      | 1002                       |
| Password  | geheim1002                 |
| Transport | UDP                        |

Then call **1001**, **1003** or **1004** — the callee picks up after about 1 s and plays its announcement (1004 additionally accepts live TTS text on its console and transcribes the caller).

### 5. Stop the stack

```bash
# Option A
./stack.sh stop

# Option B
podman-compose down
```

## stack.sh Commands

| Command                | Description                                                        |
|------------------------|--------------------------------------------------------------------|
| `./stack.sh start`     | Pre-flight checks, HF secret, start pod (`podman kube play`)       |
| `./stack.sh stop`      | Remove pod (`podman kube down`) and the `hf-token` secret          |
| `./stack.sh logs`      | Follow logs of all containers (`podman pod logs -f pjsip-stack`)   |
| `./stack.sh logs asterisk` | Follow Asterisk logs only (`pjsip-stack-asterisk`)             |
| `./stack.sh logs transcribe` | Follow 1001 `callee_live-transcribe` (`pjsip-stack-pjsip-autoanswer-transcribe`; aliases `1001`, `tts`) |
| `./stack.sh logs autoanswer` | Follow 1003 `callee_autoanswer` (`pjsip-stack-pjsip-autoanswer`; alias `1003`) |
| `./stack.sh logs realtime` | Follow 1004 `callee_realtime-tts` (`pjsip-stack-pjsip-realtime-tts`; alias `1004`) |
| `./stack.sh logs init` | Follow the Phonon pre-fetch init container (`pjsip-stack-phonon-model-fetch`) |
| `./stack.sh status`    | Show pod and container status                                      |
| `./stack.sh exec`      | Open Asterisk CLI (`asterisk -rvvv`)                               |
| `./stack.sh exec transcribe\|autoanswer\|realtime` | Open a shell in that client container       |

## SIP Accounts

| Extension | Password    | Purpose                                                       |
|-----------|-------------|---------------------------------------------------------------|
| 1001      | geheim1001  | `callee_live-transcribe` client (auto-registered)             |
| 1002      | geheim1002  | External softphone for testing                                |
| 1003      | geheim1003  | `callee_autoanswer` TTS client (auto-registered)              |
| 1004      | geheim1004  | `callee_realtime-tts` client, interactive TTS + STT (auto-registered) |

Transport UDP/TCP on port 5060; codecs ulaw, alaw, g722; RTP ports 10000-10100.

## Special Numbers

| Number | Function                                          |
|--------|---------------------------------------------------|
| 1001   | Call live-transcribe client (answering machine, records and transcribes) |
| 1002   | Call external softphone                           |
| 1003   | Call autoanswer TTS client                        |
| 1004   | Call realtime TTS client (interactive, live STT)  |
| *99    | Echo test (hear yourself)                         |
| other  | Plays `ss-noservice` and hangs up                 |

## Configuration

### Changing SIP Credentials / TTS Text

SIP credentials, the Piper model and the TTS text are configured directly in
`pjsip-stack.yaml` (or `docker-compose.yml`). Edit the `args` section (YAML)
or `command` (Compose) accordingly. The standalone `start_*.sh` scripts take the
Piper model from `PIPER_MODEL` and the engine from `TTS_ENGINE`; Compose takes the engine from
`TTS_ENGINE`.

When changing SIP accounts, also update `pjsip.conf`.

### Adding SIP Accounts

Add new entries in `pjsip.conf` following the pattern of existing accounts
and add the corresponding dial rules in `extensions.conf`.

**Important:** Endpoint, Auth and AOR sections must share the same name
(e.g. all `[1001]` with different `type=`). Asterisk's PJSIP registration
extracts the username from the To header of the REGISTER request and looks
up an AOR section with that name. If the names don't match (e.g. AOR is
named `1001-aors` instead of `1001`), registration fails with
`AOR '' not found` / HTTP 404.

### Enabling a GPU Backend (docker-compose / kube play)

CUDA and OpenVINO configurations are prepared as comments in `docker-compose.yml`
and `pjsip-stack.yaml`. To enable:

1. Change the `image:` to the matching tag (see Container Images table)
2. Uncomment the corresponding GPU block
3. For OpenVINO, adjust group IDs to match your host system (`stat -c %g /dev/dri/renderD128`)

### Hugging Face Token / Phonon

The clients in `pjsip-stack.yaml` set no `--tts-engine` and therefore run with the CLI default
`auto`: Phonon, with Piper as fallback (1001 and 1003 pass `--piper-model`, 1004
`--piper-live-model`, all with `--tts-data-dir /piper-models`). The init container
`phonon-model-fetch` runs once with `--tts-engine phonon` to pre-fetch the Phonon model
(default `hf://gradium/phonon-40m-de`, gated on Hugging Face) into the `hf-cache` directory
(`HF_HOME=/hf-cache`). The clients mount it read-only with `HF_HUB_OFFLINE=1`.

`./stack.sh start` takes the token from `HF_TOKEN` or from `.hf-token.local` in the repo root
(a line `token: <value>`) and stores it as podman secret `hf-token` (removed again by `stop`).
Without token and cache the init container only logs that Phonon is unavailable and the
clients fall back to Piper.

`docker-compose.yml` and the standalone `start_*.sh` scripts have no init container, but use the
same `hf-cache` directory (`HF_HOME` points at it) and the engine from `TTS_ENGINE` (default
`phonon`: Phonon only, so without a cached model or a token TTS fails; `auto` adds the Piper
fallback, `piper` is fully offline). This differs from `pjsip-stack.yaml`, whose clients keep the
CLI default `auto`. Token and offline handling there:

| Way of running      | `HF_TOKEN` in your shell                                  | No token                          |
|---------------------|-----------------------------------------------------------|-----------------------------------|
| `start_*.sh`        | passed through, `hf-cache` writable: model downloaded on first use | `HF_HUB_OFFLINE=1`: works only from a filled cache (`phonon`), or falls back to Piper (`auto`) |
| `docker-compose.yml`| passed through (`HF_TOKEN=${HF_TOKEN:-}`), `hf-cache` writable | same                              |

Compose always sets `HF_HUB_OFFLINE=${HF_HUB_OFFLINE:-1}`, so to download the model once run
`HF_TOKEN=... HF_HUB_OFFLINE=0 podman-compose up -d`; later runs work offline from the cache.
The token is never written to a file by these scripts.

### Using a Different Piper Model

Available voices: https://rhasspy.github.io/piper-samples/

```bash
# Example: English voice
wget -P ../sipstuff_data.local/piper-models/ \
  https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/high/en_US-lessac-high.onnx
wget -P ../sipstuff_data.local/piper-models/ \
  https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/high/en_US-lessac-high.onnx.json
```

The Piper model only matters when Piper speaks: in `pjsip-stack.yaml` as fallback for
Phonon (or after adding `--tts-engine piper`), and in `docker-compose.yml` and the standalone
scripts whenever `TTS_ENGINE=piper` is set (or `auto` and Phonon is unavailable). Update the `--piper-live-model` value of the realtime TTS client in
`pjsip-stack.yaml`:

```yaml
- --piper-live-model
- en_US-lessac-high
```

## Troubleshooting

### Firewall

If Asterisk is not reachable from the LAN:

```bash
# Firewalld
sudo firewall-cmd --add-port=5060/udp --permanent
sudo firewall-cmd --add-port=5060/tcp --permanent
sudo firewall-cmd --add-port=10000-10100/udp --permanent
sudo firewall-cmd --reload

# UFW
sudo ufw allow 5060/udp
sudo ufw allow 5060/tcp
sudo ufw allow 10000:10100/udp
```

## File Structure

```
simulate_files/
├── stack.sh                       # Wrapper script (podman kube play, HF secret, logs/exec per container)
├── start_asterisk.sh              # Standalone: Asterisk container
├── start_callee.sh                # Standalone: live-transcribe container 1001 (--cuda / --openvino)
├── start_callee_autoanswer.sh     # Standalone: autoanswer TTS container 1003 (--cuda / --openvino)
├── start_callee_realtime_tts.sh   # Standalone: realtime TTS container 1004 (--cuda / --openvino)
├── start_caller.sh                # Standalone: caller 1002 -> 1001 (--cuda / --openvino)
├── pjsip-stack.yaml               # Pod definition (Kubernetes YAML)
├── docker-compose.yml             # Alternative: podman-compose
├── pjsip.conf                     # SIP accounts 1001-1004
├── extensions.conf                # Dial plan
├── rtp.conf                       # RTP port range
├── modules.conf                   # Asterisk modules
├── probe-test/                    # podman kube play probe experiments
└── README.md

../sipstuff_data.local/            # Git-ignored data directory (outside simulate_files/)
├── piper-models/                  # Piper voice models (download manually)
│   ├── de_DE-thorsten-high.onnx
│   └── de_DE-thorsten-high.onnx.json
├── whisper-models/                # STT models: Parakeet (sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8/), Whisper (downloaded on first use)
├── hf-cache/                      # Hugging Face cache for Phonon (kube play, compose, start_*.sh)
└── recordings_callee/             # WAVs/reports of the live-transcribe client
```
