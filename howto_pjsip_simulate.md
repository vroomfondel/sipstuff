# TODO: PJSIP Telefonate simulieren

Zusammenfassung der Konversation zur Einrichtung einer PJSIP-Testumgebung mit Asterisk, Python und TTS (Phonon/Piper).

---

## 1. Testaufbau-Optionen (Überblick)

Es wurden mehrere Möglichkeiten besprochen, Python-basierte PJSIP-Telefonate zu simulieren:

| Ansatz | Beschreibung |
|--------|-------------|
| **PJSUA2 + Asterisk** | Zwei Python-Clients registrieren sich an einem lokalen SIP-Server |
| **Peer-to-Peer** | Zwei PJSUA2-Instanzen rufen sich direkt an (ohne Registrar) |
| **unittest.mock** | PJSUA2-Objekte mocken für Unit-Tests ohne SIP-Infra |
| **SIPp** | SIP-Traffic-Generator für Lasttests und Protokoll-Konformität |
| **Docker-Compose** | Asterisk + Caller + Callee als reproduzierbares Setup |

**Empfehlung:** Asterisk in Docker + PJSUA2-Python-Clients für Integrationstests, Mocking für Unit-Tests, SIPp für Lasttests.

---

## 2. Subcommand 1: Einfacher Auto-Answer Client

**Aufruf:** `python -m sipstuff.cli callee_autoanswer` (oder `sipstuff-cli callee_autoanswer`), Standard `--mode none`

Funktionalität:
- Registriert sich via PJSUA2 an einem SIP-Server
- Wartet in einer Event-Loop auf eingehende Anrufe
- Nimmt Anrufe automatisch nach konfigurierbarer Verzögerung an (`--answer-delay`, Standard 1.0 s; `--no-auto-answer` deaktiviert das)
- Unterstützt Null-Audio-Device für headless Betrieb

Konfiguration über CLI-Flags (`--server`, `--port`, `--user`, `--password`, `--config` für eine YAML-Datei) oder Umgebungsvariablen (`SIP_SERVER`, `SIP_PORT`, `SIP_USER`, `SIP_PASSWORD`).

---

## 3. Subcommand 2: Auto-Answer mit WAV + TTS

**Aufruf:** `python -m sipstuff.cli callee_autoanswer --mode {none,wav,tts}`

Erweiterung um Audio-Wiedergabe in den Call:

- `--mode wav` mit `--wav-file`: Spielt eine WAV-Datei ab (automatische Konvertierung auf 16kHz Mono 16-bit)
- `--mode tts` mit `--tts-text`: Synthetisiert Text mit der über `--tts-engine {auto,phonon,piper}` gewählten Engine in eine WAV-Datei, dann Wiedergabe
- Optional: `--start-wav` / `--end-wav` (Start- bzw. Abschluss-Ansage vor dem Auflegen) und `--pause-before-start` / `--pause-before-content` / `--pause-before-end`
- Nutzt `AudioMediaPlayer` von PJSUA2 zum Einspeisen in den Call-Audio-Stream

TTS-Engine:
- `--tts-engine auto` (Standard): Phonon, bei Fehlern Piper-Fallback. Das Standardmodell `hf://gradium/phonon-40m-de` ist auf Hugging Face gated und braucht `HF_TOKEN`; Modell/Stimme/Sprache über `--phonon-model`, `--phonon-voice`, `--phonon-lang`
- `--tts-engine piper`: nur Piper. `--piper-model` erwartet einen Modellnamen (Standard `de_DE-thorsten-high`), keinen `.onnx`-Pfad. Gesucht wird `<Datenverzeichnis>/<Name>.onnx`, fehlt die Datei, wird die Stimme dort automatisch heruntergeladen. Datenverzeichnis: `--tts-data-dir` (Standard: `$PIPER_DATA_DIR` bzw. `~/.local/share/piper-voices`); `--tts-cuda` aktiviert CUDA (nur Piper)

Beispiel (SIP-Zugangsdaten wie `--server`/`--user`/`--password` jeweils ergänzen):
```bash
python -m sipstuff.cli callee_autoanswer --mode tts \
    --tts-text "Willkommen!" \
    --tts-engine piper \
    --piper-model de_DE-thorsten-high \
    --tts-data-dir ./piper-models
```

---

## 4. Subcommand 3: Echtzeit-TTS mit Producer-Consumer Pattern

**Aufruf:** `python -m sipstuff.cli callee_realtime-tts` (Call-Handler: `sipstuff/realtime/pjsip_realtime_tts.py`)

Architektur:
```
┌─────────────────┐   text_queue   ┌──────────────────┐   audio_queue   ┌──────────────┐
│  Konsole /      │───(Strings)───>│  LiveTTSProducer  │───(PCM-Chunks)─>│ TTSMediaPort │──> Call
│  Anruf-Trigger  │                │  (eigener Thread) │                 │ (Consumer)   │
└─────────────────┘                └──────────────────┘                 └──────────────┘
```

Kernkomponenten:

- **LiveTTSProducer** (eigener Thread, engine-agnostisch; `PiperTTSProducer` ist nur noch ein Alias): Nimmt Text-Aufträge über `text_queue` entgegen, synthetisiert mit der über `--tts-engine` gewählten Engine (`auto` = Phonon mit Piper-Fallback, `phonon`, `piper`), resampled auf 16kHz, zerlegt in 20ms-Chunks, schreibt PCM-Bytes in `audio_queue`
- **TTSMediaPort** (Custom `AudioMediaPort`): PJSIP ruft alle 20ms `onFrameRequested()` auf – liest nächsten Chunk aus Queue oder liefert Stille
- **Queue mit Backpressure**: `maxsize=500` (~10s Buffer)
- **`speak()` ist non-blocking**: Jederzeit neuen Text einspeisen möglich

Drei Modi (SIP-Zugangsdaten wie `--server`/`--user`/`--password` jeweils ergänzen; ohne `--tts-engine piper` greift der Phonon-Standard, dessen Modell `hf://gradium/phonon-40m-de` gated ist und `HF_TOKEN` braucht):
```bash
# Feste Ansage
python -m sipstuff.cli callee_realtime-tts --tts-text "Willkommen!" --tts-engine piper --piper-live-model de_DE-thorsten-high

# Interaktiv (Text per Konsole eingeben → live gesprochen)
python -m sipstuff.cli callee_realtime-tts --interactive --tts-engine piper --piper-live-model de_DE-thorsten-high

# Beides kombiniert
python -m sipstuff.cli callee_realtime-tts --tts-text "Hallo!" --interactive --tts-engine piper --piper-live-model de_DE-thorsten-high
```

---

## 5. Subcommand 4: Live-Transcribe

**Aufruf:** `python -m sipstuff.cli callee_live-transcribe` (Call-Handler: `sipstuff/transcribe/pjsip_live_transcribe.py`), im Stack der Client an Extension 1001

Funktionalität:
- Nimmt eingehende Anrufe automatisch an (`--answer-delay`, Standard 1.0 s; `--no-auto-answer` deaktiviert das)
- Spielt optional eine Ansage ab (`--tts-text` oder `--wav-file`) und transkribiert die Gegenseite live mit Whisper (`--stt-live-model`, z.B. `base` für schnellen Start)
- Speichert die Aufnahme nach `--wav-dir`; mit `--transcribe` wird nach dem Anruf die komplette Aufnahme mit `--stt-model` transkribiert und ein JSON-Report neben die WAV-Datei geschrieben

Beispiel (SIP-Zugangsdaten wie `--server`/`--user`/`--password` jeweils ergänzen):
```bash
python -m sipstuff.cli callee_live-transcribe \
    --tts-text "Bitte hinterlassen Sie eine Nachricht." \
    --tts-engine piper --piper-model de_DE-thorsten-high --tts-data-dir ./piper-models \
    --stt-model large-v3 --stt-live-model base --stt-language de \
    --wav-dir ./recordings --transcribe
```

Details zum Live-Transkriptions-Ablauf: siehe `howto_pjsip_live_transcribe.md`.

---

## 6. Podman Kube Play Stack

**Verzeichnis:** `simulate_files/`

Komplettes Deployment mit `podman kube play` (alternativ `docker-compose.yml` mit `podman-compose`):

### Architektur
```
  LAN (Softphone)                    Pod: pjsip-stack
  ┌──────────┐          ┌──────────────────────────────────────────┐
  │ Linphone │──SIP────>│  ┌───────────┐       ┌──────────────┐   │
  │ / Zoiper │   :5060  │  │ Asterisk  │──SIP──│ sipstuff-    │   │
  │          │<──RTP────│  │ SIP-Server│       │ Clients      │   │
  │ Ext 1002 │  10000-  │  │           │       │ Ext 1001,    │   │
  └──────────┘  10100   │  └───────────┘       │ 1003, 1004   │   │
                        │                      └──────────────┘   │
                        └──────────────────────────────────────────┘
```

### Dateien

| Datei | Zweck |
|-------|-------|
| `pjsip-stack.yaml` | Podman Kube Play Definition (Pod mit Asterisk, 3 sipstuff-Clients und einem Init-Container für das Phonon-Modell, hostNetwork) |
| `docker-compose.yml` | Alternative zu `kube play` (`podman-compose`) |
| `stack.sh` | Wrapper: `start`, `stop`, `logs`, `status`, `exec` |
| `pjsip.conf` | SIP-Accounts (1001=Live-Transcribe, 1002=Softphone, 1003=Autoanswer, 1004=Realtime-TTS) |
| `extensions.conf` | Wählplan (1001–1004, *99=Echo-Test) |
| `rtp.conf` | RTP Ports 10000–10100 |
| `modules.conf` | chan_sip deaktiviert, nur PJSIP |
| `start_callee.sh`, `start_callee_autoanswer.sh`, `start_callee_realtime_tts.sh`, `start_caller.sh` | Einzelne Container standalone starten (optional `--cuda` / `--openvino`) |

Asterisk läuft über das Image `docker.io/andrius/asterisk:latest`, die Clients über `xomoxcc/sipstuff:latest` (lokal per `make build`). STT läuft in der Simulation mit Parakeet (`--stt-backend parakeet`, sherpa-onnx, nur CPU, Sprache automatisch; Modell `sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8` ~640 MB in `sipstuff_data.local/whisper-models`, beim ersten Start von Hugging Face geladen); in `start_*.sh` und `docker-compose.yml` zurück zu Whisper über `STT_BACKEND=faster-whisper` (`--cuda`/`--openvino` der Skripte setzen das implizit). Details: `simulate_files/README.md`. Die Clients starten alle als `sipstuff-cli <subcommand>`; in `pjsip-stack.yaml` ohne `--tts-engine` (Standard `auto`: Phonon aus dem HF-Cache, sonst Piper-Fallback), in `docker-compose.yml` und den `start_*.sh`-Skripten über `TTS_ENGINE` (Standard `phonon` ohne Piper-Fallback, gleicher HF-Cache `hf-cache`; `auto` = Phonon mit Piper-Fallback, `piper` = nur Piper).

### SIP-Accounts

| Extension | Passwort | Zweck |
|-----------|----------|-------|
| 1001 | geheim1001 | `callee_live-transcribe`-Client (auto-registriert) |
| 1002 | geheim1002 | Externes Softphone |
| 1003 | geheim1003 | `callee_autoanswer`-Client (TTS-Ansage, auto-registriert) |
| 1004 | geheim1004 | `callee_realtime-tts`-Client (interaktiv, auto-registriert) |

### Schnellstart

```bash
cd simulate_files

# 1. Piper-Modell herunterladen (stack.sh start prüft die Datei vorab)
mkdir -p ../sipstuff_data.local/piper-models
wget -P ../sipstuff_data.local/piper-models/ https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/thorsten/high/de_DE-thorsten-high.onnx
wget -P ../sipstuff_data.local/piper-models/ https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/thorsten/high/de_DE-thorsten-high.onnx.json

# 2. Image bauen (im Repo-Root)
make build

# 3. Stack starten
./stack.sh start

# 4. Testen: Softphone mit 1002/geheim1002 registrieren, dann 1001, 1003 oder 1004 anrufen

# 5. Stack stoppen
./stack.sh stop
```

Optional für Phonon: `HF_TOKEN` setzen oder `.hf-token.local` im Repo-Root anlegen (`stack.sh start` hinterlegt es als podman secret für den Init-Container, der das gated Modell in den HF-Cache lädt); ohne Token und Cache bleibt es bei Piper.

### Firewall (falls nötig)

```bash
sudo firewall-cmd --add-port=5060/udp --permanent
sudo firewall-cmd --add-port=5060/tcp --permanent
sudo firewall-cmd --add-port=10000-10100/udp --permanent
sudo firewall-cmd --reload
```

### Debugging

```bash
# Logs
./stack.sh logs            # alle Container
./stack.sh logs asterisk
podman logs pjsip-stack-asterisk

# Asterisk CLI
./stack.sh exec            # entspricht: podman exec -it pjsip-stack-asterisk asterisk -rvvv
# > pjsip show endpoints
# > pjsip show registrations
# > core show channels
```

---

## Abhängigkeiten

| Paket | Zweck |
|-------|-------|
| `pjsua2` | Python-Bindings für PJSIP |
| `ptts` (Phonon) | Standard-TTS-Engine (Modell `hf://gradium/phonon-40m-de` gated, `HF_TOKEN` nötig) |
| `piper-tts` | Offline Text-to-Speech (Fallback bzw. `--tts-engine piper`) |
| `onnxruntime` | Runtime für Piper-Modelle |
| Piper-Modell | Name z.B. `de_DE-thorsten-high` (deutsche Stimme), wird als `.onnx` im `--tts-data-dir` abgelegt |
| Podman | Container-Runtime |
| Asterisk | SIP-Server |

---

## Offene Punkte / Nächste Schritte

- [ ] Piper-Modell herunterladen und testen (ggf. Phonon-Modell mit `HF_TOKEN`)
- [ ] Container-Image bauen (`make build`)
- [ ] Stack starten und mit Softphone testen
- [ ] Ggf. STT (Speech-to-Text) ergänzen für bidirektionale Kommunikation
- [ ] Ggf. weitere SIP-Accounts anlegen
- [ ] TTS-Ansagetext finalisieren
- [ ] Firewall-Regeln auf dem Host konfigurieren
