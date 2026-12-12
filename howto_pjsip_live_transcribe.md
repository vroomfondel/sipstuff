# HowTo: Live-Transkription mit `callee_live-transcribe`

## Was macht der Subcommand?

`callee_live-transcribe` registriert sich an einer PBX, nimmt **eingehende** SIP-Anrufe automatisch an und transkribiert die Gegenseite **in Echtzeit** mit [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (alternativ OpenVINO oder NVIDIA Parakeet). Optional wird vorher eine Ansage (WAV oder TTS) abgespielt, die Gespräche werden als WAV aufgenommen und nach dem Anruf lässt sich die komplette Aufnahme noch einmal transkribieren (JSON-Report).

Der Call-Handler (`SipCalleeLiveTranscribeCall`) liegt in `sipstuff/transcribe/pjsip_live_transcribe.py`; die Verdrahtung (Pro-Call-Puffer, STT-Thread, Aufnahme) steht in `cmd_callee_live_transcribe()` in `sipstuff/cli.py`.


## Voraussetzungen

### Python-Pakete

`sipstuff` installieren (siehe `make install` bzw. `README.md`); für die Transkription wird zusätzlich faster-whisper benötigt:

```bash
pip install faster-whisper
```

Für das OpenVINO-Backend (`--stt-backend openvino`): `pip install optimum-intel[openvino]` (im Docker-Image per Build-Arg `INSTALL_OPENVINO=true`).

Für das Parakeet-Backend (`--stt-backend parakeet`, NVIDIA Parakeet TDT 0.6B v3 int8 über `sherpa-onnx`, nur CPU): `pip install sipstuff[parakeet]` bzw. `pip install sherpa-onnx` (im Docker-Image enthalten). Das Modell (~670 MB, `sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8`) wird beim ersten Start von Hugging Face in `--stt-data-dir` (Unterverzeichnis `sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8`) geladen und läuft danach komplett offline. Ohne `--stt-model` wird automatisch dieses Modell verwendet; `--stt-model` darf auch ein lokales Modellverzeichnis sein. Die Sprache wird automatisch erkannt, `--stt-language` wird ignoriert.

### PJSUA2 Python-Bindings

`pjsua2` ist nicht per pip installierbar, sondern muss aus den PJSIP-C-Quellen gebaut werden (`dist_scripts/install_pjsip.sh` oder das Dockerfile), sodass `import pjsua2` funktioniert. Siehe auch die [PJSIP-Dokumentation](https://docs.pjsip.org/).


## Schnellstart

Minimaler Aufruf – registriert sich an der PBX, wartet auf Anrufe und transkribiert die Gegenseite:

```bash
python -m sipstuff.cli callee_live-transcribe \
  --server pbx.example.com --user 1001 --password geheim
```

(Alternativ `sipstuff-cli callee_live-transcribe ...`.) Der Subcommand läuft, bis er mit `Ctrl+C` beendet wird; jeder eingehende Anruf wird nach `--answer-delay` angenommen und die Transkription live im Log ausgegeben. Eine PBX-Test-Umgebung beschreibt `howto_pjsip_simulate.md`.


## Konfiguration

### SIP-Zugangsdaten

Per CLI, per YAML-Datei (`--config`) oder per `SIP_*`-Umgebungsvariablen (Reihenfolge: YAML, Umgebung, CLI):

```bash
python -m sipstuff.cli callee_live-transcribe \
  --server pbx.example.com \
  --port 5060 \
  --user 1001 \
  --password geheim \
  --local-port 5070
```

Hinter NAT helfen `--public-address` (öffentliche IP für SDP/Contact), `--stun-servers`, `--ice` und die `--turn-*`-Optionen.

### Whisper-Modell

```bash
# Modelle z.B.: tiny, base, small, medium, large-v3
python -m sipstuff.cli callee_live-transcribe ... \
  --stt-model small \
  --stt-device cuda \
  --stt-language de
```

| Modell      | Genauigkeit | Geschwindigkeit | VRAM (ca.) |
|-------------|-------------|-----------------|------------|
| `tiny`      | gering      | sehr schnell    | ~1 GB      |
| `base`      | okay        | schnell         | ~1 GB      |
| `small`     | gut         | mittel          | ~2 GB      |
| `medium`    | sehr gut    | langsam         | ~5 GB      |
| `large-v3`  | am besten   | am langsamsten  | ~10 GB     |

Ohne `--stt-language` erkennt Whisper die Sprache automatisch. Für deutsche Gespräche empfiehlt sich `--stt-language de`, da es Fehlerkennungen vermeidet.

Mit `--stt-live-model` lässt sich für die Live-Transkription ein kleineres Modell wählen (z.B. `base`), während `--stt-model` für die vollständige Nachtranskription (`--transcribe`) gilt. Das Live-Modell wird einmal beim Start geladen und von allen Anrufen geteilt. Mit `--stt-data-dir` wird das Modell-Cache-Verzeichnis festgelegt.

Backend und Gerät: `--stt-backend {faster-whisper,openvino,parakeet}`, `--stt-device {cpu,cuda,openvino}` und für OpenVINO `--openvino-device` (`CPU`, `GPU`, `GPU.0`, `AUTO`).

### VAD / Chunking-Parameter

Die Voice Activity Detection steuert, wann ein Audio-Chunk zur Transkription geschickt wird:

```bash
python -m sipstuff.cli callee_live-transcribe ... \
  --vad-silence-threshold 0.01 \
  --vad-silence-trigger 0.3 \
  --vad-max-chunk 5.0 \
  --vad-min-chunk 0.5
```

| Parameter                  | Default | Beschreibung                                                |
|----------------------------|---------|-------------------------------------------------------------|
| `--vad-silence-threshold`  | `0.01`  | RMS-Wert unter dem ein Frame als "Stille" gilt              |
| `--vad-silence-trigger`    | `0.3`   | Sekunden Stille nach Sprache → Chunk wird transkribiert     |
| `--vad-max-chunk`          | `5.0`   | Harte Obergrenze: spätestens nach X Sek. transkribieren     |
| `--vad-min-chunk`          | `0.5`   | Chunks kürzer als X Sek. werden verworfen (Micro-Chunks)    |

Die älteren Namen `--silence-threshold`, `--silence-trigger`, `--max-chunk` und `--min-chunk` funktionieren weiterhin als Aliase.


## Ansage zu Gesprächsbeginn

Optional wird nach der Annahme eine Ansage in den Anruf gespielt (WAV und TTS schließen sich gegenseitig aus):

```bash
# WAV-Datei
python -m sipstuff.cli callee_live-transcribe ... --wav-file ansage.wav --play-delay 0.5

# TTS (Standard-Engine Phonon, Piper als Fallback)
python -m sipstuff.cli callee_live-transcribe ... --tts-text "Bitte hinterlassen Sie eine Nachricht."
```

`--play-delay` ist die Wartezeit in Sekunden vor der Wiedergabe. Die TTS-Engine wählt `--tts-engine {auto,phonon,piper}` (bzw. `SIP_TTS_ENGINE`); Standard `auto` = Phonon (`ptts`, Modell `hf://gradium/phonon-40m-de`, Stimme `Anton`) mit Piper als Fallback. Das Modell `phonon-40m-de` ist auf Hugging Face gesperrt (gated): Zugriff anfordern und `HF_TOKEN` setzen (oder `hf auth login`). Phonon-Einstellungen: `--phonon-model`, `--phonon-voice`, `--phonon-lang`, `--phonon-voice-catalog`. Nur für Piper gelten `--piper-model` (Modellname, Standard `de_DE-thorsten-high`; wird im Datenverzeichnis aufgelöst bzw. heruntergeladen) und `--tts-data-dir`. Details: `README.md`.


## Audio-Aufnahme

Standardmäßig werden pro Anruf zwei WAV-Dateien (16 kHz, mono) in `--wav-dir` geschrieben (Standard: `..`, also das übergeordnete Verzeichnis):

```
call_<YYYYMMDD_HHMMSS>_rx.wav   # Gegenseite (RX)
call_<YYYYMMDD_HHMMSS>_tx.wav   # gesendetes Audio (TX), z.B. die abgespielte Ansage
```

### Optionen

```bash
# Eigenen Dateinamen / Verzeichnis wählen
--wav-output /pfad/zur/rx.wav      # nur RX-Pfad (wird bei jedem Anruf überschrieben)
--wav-output-tx /pfad/zur/tx.wav   # nur TX-Pfad
--wav-dir /pfad/zum/verzeichnis/

# Gar keine WAV-Aufnahme
--no-wav
```

### Nachtranskription und JSON-Report

Mit `--transcribe` wird nach dem Anruf die komplette RX-Aufnahme mit `--stt-model` transkribiert und ein JSON-Report (Zeitstempel, Dauer, Live-Segmente, Transkript, STT-/TTS-Metadaten) neben die RX-WAV geschrieben (`call_..._rx.json`). Das setzt eine RX-Aufnahme voraus, also nicht zusammen mit `--no-wav`.

### Live-Audio abgreifen

```bash
--audio-socket /tmp/audio.sock   # rohes PCM (16 kHz, S16_LE, mono) an einen Unix-Socket
--play-audio                     # Gegenseite lokal über sounddevice abspielen
--audio-device NAME_ODER_INDEX   # Ausgabegerät für --play-audio
```


## Konsolenausgabe

Während des Calls erscheinen transkribierte Segmente mit Zeitcodes im Log:

```
[14:30:02.3–14:30:05.1] (00:02.30–00:05.10)  Hallo, hier ist Herr Müller.
[14:30:06.0–14:30:09.8] (00:06.00–00:09.80)  Ich rufe wegen der Rechnung an.
```

Die erste Klammer zeigt die absolute Uhrzeit, die zweite die relative Position seit Call-Start.


## Wie die Transkriptions-Pipeline funktioniert

Pro eingehendem Anruf entsteht ein eigener `VADAudioBuffer` samt Transkriptions-Thread; das STT-Modell wird nur einmal beim Start geladen. Die Verarbeitung läuft als Producer-Consumer-Pattern über drei Stufen:

1. **Audio-Empfang:** PJSIP liefert alle 20ms einen PCM-Frame über den `TranscriptionPort` (`sipstuff/sip_media.py`). Dieser schiebt die Bytes in den `VADAudioBuffer` und parallel in den RX-`WavRecorder`.

2. **VAD-Chunking:** Der `VADAudioBuffer` (`sipstuff/audio.py`) analysiert jedes 10ms-Fenster per RMS. Erkennt er nach Sprache eine Pause (Standard 300ms Stille) oder erreicht das Maximum (Standard 5s), schneidet er einen Chunk ab und signalisiert per `threading.Event`.

3. **Transkription:** Der `LiveTranscriptionThread` (`sipstuff/stt/live.py`) läuft als Daemon-Thread und wartet in einer Schleife auf fertige Chunks. Pro Chunk wird das Modell (faster-whisper, OpenVINO oder Parakeet) aufgerufen; bei faster-whisper mit `beam_size=5` und aktivem Whisper-VAD-Filter. Beim Auflegen werden restliche Audiodaten noch geflusht.

Der TX-Teil (`RecordingPort`) schreibt das gesendete Audio, also die abgespielte Ansage, in die TX-WAV. Beim Auflegen (`on_disconnected`) werden Audio-Stream und WAV-Recorder geschlossen und danach der Report-Callback für `--transcribe` gestartet.


## Vollständige Optionsübersicht

```
python -m sipstuff.cli callee_live-transcribe --help
```

| Option                     | Default                 | Beschreibung                                       |
|----------------------------|-------------------------|----------------------------------------------------|
| `--config`, `-c`           | *(leer)*                | YAML-Konfigurationsdatei                           |
| `--server`, `-s`           | *(Config/Env)*          | PBX-Hostname oder -IP                              |
| `--port`, `-p`             | `5060`                  | SIP-Port                                           |
| `--user`, `-u`             | *(Config/Env)*          | SIP-Benutzername / Extension                       |
| `--password`               | *(Config/Env)*          | SIP-Passwort                                       |
| `--transport`              | `udp`                   | `udp`, `tcp` oder `tls`                            |
| `--srtp`                   | `disabled`              | `disabled`, `optional` oder `mandatory`            |
| `--local-port`             | *(auto)*                | Lokaler SIP-Bind-Port                              |
| `--public-address`         | *(leer)*                | Öffentliche IP für SDP/Contact (NAT)               |
| `--answer-delay`           | `1.0`                   | Sekunden bis zur Annahme                           |
| `--no-auto-answer`         | `false`                 | Anrufe nicht automatisch annehmen                  |
| `--stt-backend`            | `faster-whisper`        | `faster-whisper`, `openvino` oder `parakeet`       |
| `--stt-model`              | `base`                  | Whisper-Modellgröße oder HF-Modell-ID              |
| `--stt-live-model`         | *(wie `--stt-model`)*   | Eigenes Modell für die Live-Transkription          |
| `--stt-device`             | `cpu`                   | `cpu`, `cuda` oder `openvino`                      |
| `--openvino-device`        | `CPU`                   | OpenVINO-Gerät (`CPU`, `GPU`, `GPU.0`, `AUTO`)     |
| `--stt-language`           | *(auto)*                | Sprache erzwingen (z.B. `de`, `en`)                |
| `--stt-data-dir`           | *(Backend-Default)*     | Modell-Cache-Verzeichnis                           |
| `--vad-silence-threshold`  | `0.01`                  | RMS-Schwellwert für Stille                         |
| `--vad-silence-trigger`    | `0.3`                   | Sek. Stille bis Transkription                      |
| `--vad-max-chunk`          | `5.0`                   | Max. Chunk-Dauer in Sekunden                       |
| `--vad-min-chunk`          | `0.5`                   | Min. Chunk-Dauer in Sekunden                       |
| `--wav-output`             | *(auto)*                | Eigener Pfad für RX-WAV                            |
| `--wav-output-tx`          | *(auto)*                | Eigener Pfad für TX-WAV                            |
| `--wav-dir`                | `..`                    | Verzeichnis für WAV-Dateien                        |
| `--no-wav`                 | `false`                 | Keine WAV-Aufnahme                                 |
| `--transcribe`             | `false`                 | Nachtranskription der RX-Aufnahme + JSON-Report    |
| `--wav-file`               | *(leer)*                | WAV-Ansage zu Gesprächsbeginn                      |
| `--tts-text`               | *(leer)*                | TTS-Ansage zu Gesprächsbeginn                      |
| `--tts-engine`             | `auto`                  | `auto`, `phonon` oder `piper`                      |
| `--phonon-model` / `--phonon-voice` / `--phonon-lang` / `--phonon-voice-catalog` | `hf://gradium/phonon-40m-de` / `Anton` / `de` / *(ptts-Pin)* | Phonon-Einstellungen |
| `--piper-model`            | `de_DE-thorsten-high`   | Piper-Modell (Fallback bzw. `--tts-engine piper`)  |
| `--tts-data-dir`           | *(Default)*             | Piper-Datenverzeichnis (nur Piper)                 |
| `--play-delay`             | `0.0`                   | Sekunden Wartezeit vor der Ansage                  |
| `--audio-socket`           | *(leer)*                | Unix-Socket für Live-PCM (16 kHz, S16_LE, mono)    |
| `--play-audio`             | `false`                 | Gegenseite lokal über sounddevice abspielen        |
| `--audio-device`           | *(Default)*             | Ausgabegerät für `--play-audio`                    |
| `--verbose`, `-v`          | `false`                 | DEBUG-Logging                                      |
| `--pjsip-log-level`        | `3`                     | PJSIP-Log-Verbosität (0-6)                         |

Weitere Netzwerk-/Transportoptionen (`--tls-verify`, `--rtp-port`, `--rtp-port-range`, `--no-rtp-randomize`, `--stun-servers`, `--ice`, `--turn-*`, `--keepalive`) entsprechen den anderen Subcommands, siehe `README.md`.
