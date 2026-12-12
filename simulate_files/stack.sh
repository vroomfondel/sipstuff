#!/usr/bin/env bash
# ==============================================================
# PJSIP Stack – Asterisk + sipstuff Callee Clients
# ==============================================================
# Wrapper für podman kube play mit pjsip-stack.yaml.
#
# Verwendung:
#   ./stack.sh start   – Pod + Container starten
#   ./stack.sh stop    – Pod + Container entfernen
#   ./stack.sh logs    – Logs anzeigen (all|asterisk|transcribe|autoanswer|realtime|init)
#   ./stack.sh status  – Status des Pods anzeigen
#   ./stack.sh exec    – Asterisk CLI öffnen (optional: Shell in einem Client-Container)
# ==============================================================

set -euo pipefail

# ---- Konfiguration -------------------------------------------

POD_NAME="pjsip-stack"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

ASTERISK_NAME="${POD_NAME}-asterisk"
TRANSCRIBE_NAME="${POD_NAME}-pjsip-autoanswer-transcribe"
AUTOANSWER_NAME="${POD_NAME}-pjsip-autoanswer"
REALTIME_NAME="${POD_NAME}-pjsip-realtime-tts"
INIT_NAME="${POD_NAME}-phonon-model-fetch"

# Piper TTS (für Pre-Flight-Check)
PIPER_MODEL_DIR="${SCRIPT_DIR}/../sipstuff_data.local/piper-models"
PIPER_MODEL_NAME="de_DE-thorsten-high.onnx"

# Parakeet STT (für Pre-Flight-Check)
STT_MODEL_DIR="${SCRIPT_DIR}/../sipstuff_data.local/whisper-models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8"

HF_CACHE_DIR="${SCRIPT_DIR}/../sipstuff_data.local/hf-cache"
HF_TOKEN_FILE="${PROJECT_ROOT}/.hf-token.local"
HF_SECRET_NAME="hf-token"

SIP_DOMAIN="127.0.0.1"

# ---- Hilfsfunktionen -----------------------------------------

require_model() {
    if [[ ! -f "${PIPER_MODEL_DIR}/${PIPER_MODEL_NAME}" ]]; then
        echo "FEHLER: Piper-Modell nicht gefunden: ${PIPER_MODEL_DIR}/${PIPER_MODEL_NAME}"
        echo ""
        echo "Modell herunterladen:"
        echo "  mkdir -p ${PIPER_MODEL_DIR}"
        echo "  wget -P ${PIPER_MODEL_DIR}/ \\"
        echo "    https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/thorsten/high/de_DE-thorsten-high.onnx"
        echo "  wget -P ${PIPER_MODEL_DIR}/ \\"
        echo "    https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/thorsten/high/de_DE-thorsten-high.onnx.json"
        exit 1
    fi
}

require_stt_model() {
    if [[ ! -f "${STT_MODEL_DIR}/encoder.int8.onnx" ]]; then
        echo "FEHLER: Parakeet-STT-Modell nicht gefunden: ${STT_MODEL_DIR}"
        echo ""
        echo "Einmalig herunterladen (~640 MB, Mount ist im Pod read-only):"
        echo "  mkdir -p ${SCRIPT_DIR}/../sipstuff_data.local/whisper-models"
        echo "  ./start_callee.sh   # lädt beim ersten Start, danach Ctrl+C"
        exit 1
    fi
}

prepare_hf() {
    mkdir -p "${HF_CACHE_DIR}"
    local token="${HF_TOKEN:-}"
    if [[ -z "$token" && -f "${HF_TOKEN_FILE}" ]]; then
        token="$(sed -n 's/^token:[[:space:]]*//p' "${HF_TOKEN_FILE}")"
    fi
    if [[ -n "$token" ]]; then
        printf 'apiVersion: v1\nkind: Secret\nmetadata:\n  name: %s\ntype: Opaque\ndata:\n  token: %s\n' \
            "${HF_SECRET_NAME}" "$(printf %s "$token" | base64 -w0)" | podman kube play --replace - >/dev/null
        echo "HF-Token als podman secret '${HF_SECRET_NAME}' hinterlegt."
    else
        echo "Kein HF-Token (HF_TOKEN oder ${HF_TOKEN_FILE}): Phonon nur aus vorhandenem Cache, sonst Piper."
    fi
}

resolve_container() {
    case "$1" in
        asterisk)                    echo "$ASTERISK_NAME" ;;
        transcribe|1001|tts)         echo "$TRANSCRIBE_NAME" ;;
        autoanswer|1003)             echo "$AUTOANSWER_NAME" ;;
        realtime|1004)               echo "$REALTIME_NAME" ;;
        *)                           return 1 ;;
    esac
}

wait_for_asterisk() {
    echo "Warte auf Asterisk (${SIP_DOMAIN}:5060)..."
    local max_retries=30
    local retry=0
    while [[ $retry -lt $max_retries ]]; do
        if timeout 2 bash -c "echo > /dev/tcp/${SIP_DOMAIN}/5060" 2>/dev/null; then
            echo "Asterisk erreichbar!"
            return 0
        fi
        retry=$((retry + 1))
        echo "  Warte... ($retry/$max_retries)"
        sleep 2
    done
    echo "WARNUNG: Asterisk nicht erreichbar nach ${max_retries} Versuchen."
}

# ---- Subcommands ---------------------------------------------

cmd_start() {
    require_model
    require_stt_model
    prepare_hf

    echo "=== Starte PJSIP Stack via kube play ==="
    cd "$SCRIPT_DIR"
    podman kube play pjsip-stack.yaml --replace

    wait_for_asterisk

    echo ""
    echo "=== Stack gestartet ==="
    echo "  Pod:       ${POD_NAME}"
    echo "  Asterisk:  ${ASTERISK_NAME}"
    echo "  1001:      ${TRANSCRIBE_NAME}"
    echo "  1003:      ${AUTOANSWER_NAME}"
    echo "  1004:      ${REALTIME_NAME}"
    echo ""
    echo "Softphone mit 1002/geheim1002 registrieren, dann 1001 anrufen."
}

cmd_stop() {
    echo "=== Stoppe PJSIP Stack ==="
    cd "$SCRIPT_DIR"
    podman kube down pjsip-stack.yaml 2>/dev/null || true
    podman secret rm "${HF_SECRET_NAME}" >/dev/null 2>&1 || true
    echo "Pod entfernt."
}

cmd_logs() {
    local target="${1:-all}"
    case "$target" in
        all)                             podman pod logs -f "$POD_NAME" ;;
        init)                            podman logs -f "$INIT_NAME" ;;
        *)
            local name
            name="$(resolve_container "$target")" || { echo "Verwendung: $0 logs [all|asterisk|transcribe|autoanswer|realtime|init]"; exit 1; }
            podman logs -f "$name" ;;
    esac
}

cmd_status() {
    podman pod ps --filter "name=${POD_NAME}"
    echo ""
    podman ps --filter "pod=${POD_NAME}" --format "table {{.Names}}\t{{.Status}}\t{{.Image}}"
}

cmd_exec() {
    local target="${1:-asterisk}"
    local name
    name="$(resolve_container "$target")" || { echo "Verwendung: $0 exec [asterisk|transcribe|autoanswer|realtime]"; exit 1; }
    if [[ "$name" == "$ASTERISK_NAME" ]]; then
        podman exec -it "$name" asterisk -rvvv
    else
        podman exec -it "$name" bash
    fi
}

# ---- Main ----------------------------------------------------

case "${1:-}" in
    start)  cmd_start ;;
    stop)   cmd_stop ;;
    logs)   cmd_logs "${2:-all}" ;;
    status) cmd_status ;;
    exec)   cmd_exec "${2:-asterisk}" ;;
    *)
        echo "Verwendung: $0 {start|stop|logs|status|exec}"
        echo ""
        echo "  start   – Pod + Container starten (podman kube play)"
        echo "  stop    – Pod + Container entfernen (podman kube down)"
        echo "  logs    – Logs anzeigen (all|asterisk|transcribe|autoanswer|realtime|init; tts = transcribe)"
        echo "  status  – Pod-Status anzeigen"
        echo "  exec    – Asterisk CLI öffnen (exec transcribe|autoanswer|realtime: Shell im Client)"
        exit 1
        ;;
esac
