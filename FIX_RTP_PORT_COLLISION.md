# Fix: RTP-Port-Kollision bei parallelen Calls auf demselben Node

**Status:** in `sipstuff` umgesetzt (2026-09-23). Operator-Pass-Through optional, siehe unten.

## Problem

Am 2026-09-23 liefen zwei `sipcall-*`-Jobs gleichzeitig auf Node `thinkcentre1`
(K3s, `hostNetwork: true`, `nodeSelector: mayplacecalls=true`). Der zweite Job
loggte:

```
2026-09-23 12:44:18.659 | ERROR | sip_endpoint::pjsip:write:66 - RTP socket bind() at 192.168.153.4:4000 error: Address already in use
```

Pod: `sipcall-20260923-1044-7wuu-67757`, Namespace `sipstuff`.

**Root Cause:** `sipstuff` hat den RTP-Port nirgends konfiguriert.
`acfg.mediaConfig.transportConfig` (`sipstuff/sip_account.py`) bekam nur
`.boundAddress` und optional `.publicAddress`; `.port`/`.portRange`/
`.randomizePort` blieben auf pjsip-Default: `port=4000`, `port_range=0`,
`randomize_port=false` (`pjsua_core.c`, `DEFAULT_RTP_PORT=4000`). Weil alle
Jobs wegen `hostNetwork: true` denselben Netzwerk-Namespace teilen, startet
**jeder** Prozess bei 4000 und konkurriert um dieselben Ports.

**Nicht ursächlich für den Job-Fehler:** `create_rtp_rtcp_sock()`
(`pjsip/src/pjsua-lib/pjsua_media.c`, `RTP_RETRY=100`, Schrittweite `+2`)
bindet bei Kollision automatisch den nächsten Port — auch ohne `port_range`
(die Range-Grenze greift nur bei `port_range > 0`). Im Log-Fall gab es genau
einen `ERROR` bei 4000, danach lief der Call normal (`CALLING` → `EARLY 183` →
`CONNECTING 200`). Der Pod endete mit `exitCode: 139` wegen eines
**separaten** Bugs, siehe „Recording-Absturz“ unten.

Zeilennummern in pjsip beziehen sich auf 2.14.1; gebaut wird standardmäßig
2.16 (`dist_scripts/install_pjsip.sh`), dort können sie abweichen.

**Warum die RTP-Port-Situation trotzdem ein Problem war:**

1. Kein Config-Knopf für RTP-Port/-Range (nur `local_port` für SIP-Signaling).
2. Alle Prozesse starten bei 4000 → jede weitere parallele Instanz erzeugt
   eine Retry-Kaskade. Gemessen (5 parallele Prozesse, Default-Verhalten):
   **23** `RTP socket bind()`-Fehler, belegte Ports lückenlos 4000–4019.
3. Der Fallback ist auf 100 Versuche begrenzt (4000–4198 ohne Range). Bei ~99
   gleichzeitigen RTP-Sessions pro Node schlägt die Transport-Erstellung
   endgültig fehl (`"Unable to create RTP/RTCP socket"`).
4. Jede Kollision erzeugte ein `ERROR`-Log für einen harmlosen Zustand — das
   hat live zu einer falschen Verdachtsrichtung geführt.

## Korrekturen gegenüber der ersten Fassung dieses Dokuments

- **`randomizePort` ist in pjsua2 exponiert** (`pjsua2/siptypes.hpp`,
  `TransportConfig.randomizePort`; lokal gegen die installierten Bindings
  verifiziert). Der Zufallsgenerator wird in `pjsua_create()` pro Prozess aus
  Hostname, IP, `gettimeofday` (µs) und PID geseedet — auch bei
  `hostNetwork` mit identischem Hostname/IP unterscheiden sich parallele Jobs
  über die Zeitkomponente. Ein Port-Würfeln im Operator ist daher **nicht**
  nötig.
- **`portRange` allein hilft nicht.** Ohne Randomisierung startet jeder
  Prozess weiterhin bei `rtp_port`; die Range steuert nur den Wrap-Around.
  Die Variante „Einfach: `rtp_port_range=400`“ hätte weder die
  `ERROR`-Logs noch die Retry-Kaskade verhindert (max. 100 Versuche ab
  `rtp_port`, die Range wird nie ausgeschöpft).
- **`rtp_port_range=100` als Default wäre eine Verschlechterung** gewesen:
  Das Fenster `[port, port+range]` umfasst dann nur 51 Portpaare statt der
  heutigen 100 (4000–4198). Default ist deshalb **200**.
- **`--local-port` existiert nur bei den `callee_*`-Subcommands**, nicht bei
  `call` — genau dem Subcommand aus dem Vorfall. Die neuen RTP-Flags hängen
  deshalb an `_add_sip_connection_args()` und gelten für alle
  SIP-Subcommands.
- **Alternative `rtp_port=0`** (vom OS vergebener Ephemeral-Port) war nicht
  erwähnt: vermeidet RTP-Kollisionen vollständig, RTCP-Kollisionen auf
  Port+1 fängt pjsips Retry ab. Nachteil: Ports im Ephemeral-Bereich
  (32768+), relevant nur bei Firewall-Regeln. Per Config wählbar, nicht Default.

## Umsetzung (sipstuff)

| Datei | Änderung |
|---|---|
| `sipstuff/sipconfig.py` | `SipConfig.rtp_port` (4000, `0` = OS-vergeben), `rtp_port_range` (200), `rtp_randomize_port` (`True`); Validator `rtp_port + rtp_port_range <= 65535`; Env `SIP_RTP_PORT`, `SIP_RTP_PORT_RANGE`, `SIP_RTP_RANDOMIZE_PORT`; Flat-Keys und Override-Routing |
| `sipstuff/cli.py` | `--rtp-port`, `--rtp-port-range`, `--no-rtp-randomize` in `_add_sip_connection_args()` (alle SIP-Subcommands inkl. `call`) + `_build_sip_overrides()` |
| `sipstuff/sip_account.py` | `transportConfig.port`/`.portRange`/`.randomizePort` aus `config.sip` |
| `sipstuff/sip_endpoint.py` | `_PjLogWriter.write()` stuft `RTP socket bind()`-Fehler auf `WARNING` herab (pjsip versucht selbst den nächsten Port; fatal ist erst `Unable to create RTP/RTCP socket`, das bleibt `ERROR`) |
| `tests/test_sipstuff.py` | Defaults, Validator, Env-Vars, Overrides |
| `README.md`, `sipstuff/README.md` | Config-/Env-/CLI-Tabellen, YAML-Beispiel |

**Verhaltensänderung Einzel-Call:** Der RTP-Port liegt jetzt zufällig
(gerade) in 4000–4200 statt fest bei 4000. Für Firewall-Regeln ist das
Fenster 4000–4201 (inkl. RTCP) relevant; `--no-rtp-randomize` stellt das alte
Startverhalten wieder her.

**Messung** (5 parallele pjsua2-Prozesse auf einem Host, je ein Call):

| Modus | `RTP socket bind()`-Fehler |
|---|---|
| alt (pjsip-Default, Start immer 4000) | 23 |
| neu (`4000/200/randomize`), 3 Läufe | 0, 2, 0 |

Kollisionen werden selten, aber nicht unmöglich — es gibt weiterhin keine
echte Port-Reservierung zwischen Prozessen. Die verbleibenden Einzelfälle
löst pjsips Retry auf, sie erscheinen jetzt als `WARNING`.

## Operator (`sipstuff-k8s-operator`) — optional

Mit `rtp_randomize_port=True` als Default braucht der Operator **keine**
Änderung, damit parallele Jobs entzerrt werden. Nur falls RTP-Port/-Range pro
Deployment einstellbar sein sollen: `SIP_RTP_PORT` / `SIP_RTP_PORT_RANGE` /
`SIP_RTP_RANDOMIZE_PORT` analog zum `sip_fields`-Muster in `job_builder.py`
als Env-Var in den `V1Job` durchreichen.

Echte Exklusivität (Node-lokale Port-Reservierung per ConfigMap/Lease oder
Concurrency-Limit pro Node) ist weiterhin nicht vorgesehen und bei
Größenordnungen deutlich unter ~100 parallelen Calls pro Node auch nicht
nötig. Falls auf den `mayplacecalls`-Nodes später Firewall-Regeln kommen, muss
dort 4000–4201/udp (bzw. das konfigurierte Fenster) freigegeben sein
(Ansible, außerhalb dieses Repos).

## Recording-Absturz (mit behoben)

Der eigentliche Grund für `exitCode 139`: `--record jigasi_reverse_test.wav`
war ein relativer Pfad, cwd `/app` ist nicht schreibbar → `createRecorder()`
wirft `Permission denied`. In `SipCallerCall.start_recording()` wurde
`self.audio_recorder` **vor** `createRecorder()` gesetzt; nach der Exception
blieb ein Recorder ohne Conference-Slot stehen. Der nächste
`start_recording()`-Aufruf übersprang die Erzeugung und rief `startTransmit()`
darauf auf → `pjsua_conf_connect2: Assertion 'source >= 0 && sink >= 0'`.

**Fix:** Objekt erst nach erfolgreichem `createRecorder()`/`createPlayer()`
zuweisen — in `start_recording()`, `start_tx_recording()` (gleiches Muster bei
`--record-tx`) und `play_wav()`. Bewusst **nicht** per `= None` im
`except`-Zweig, weil das bei einem Fehler in `startTransmit()` einen gültigen,
bereits im Bridge hängenden Recorder am Orphan-Pattern vorbei freigeben würde.

Offen (Operator-Seite): relative `--record`-Pfade in `job_builder.py`
ablehnen oder auf das Recording-Volume (`/data/recordings/...`) präfixen.

## Akzeptanzkriterien

1. ✅ Mehrere parallele Prozesse auf demselben Host binden RTP an verteilte
   Startports statt alle an 4000; Bind-Kollisionen sind die Ausnahme und
   werden als `WARNING` geloggt; keine fehlschlagende RTP-Transport-Erstellung.
   (Lokal gemessen, siehe oben. Offen: Verifikation mit ≥2 echten K8s-Jobs auf
   einem `hostNetwork`-Node.)
2. Offen: `kubectl logs` zweier gleichzeitiger Jobs zeigen kein
   `"Unable to create RTP/RTCP socket"`.
3. ✅ `rtp_port` / `rtp_port_range` / `rtp_randomize_port` per YAML, Env
   (`SIP_RTP_*`) und CLI setzbar. Operator-Injektion optional (s. o.).
4. ✅ `pytest tests` (57 passed) und `mypy .` grün. Einzel-Call-Verhalten
   ändert sich nur im zufälligen Startport innerhalb 4000–4200.
5. ✅ Fehlgeschlagenes `createRecorder()` führt nicht mehr zum nativen Abort.
