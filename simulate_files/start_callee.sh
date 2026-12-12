#!/usr/bin/env bash
# ==============================================================
# Start pjsip-autoanswer-transcribe container standalone
# ==============================================================
# Run from simulate_files/ directory.
# ==============================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

USE_CUDA=false
USE_OPENVINO=false

for arg in "$@"; do
  case "$arg" in
    --cuda)     USE_CUDA=true ;;
    --openvino) USE_OPENVINO=true ;;
  esac
done

GPU_FLAGS=()
STT_DEVICE_FLAGS=()

sipstuff_image="xomoxcc/sipstuff:latest"

if "$USE_CUDA" || "$USE_OPENVINO" ; then
  sipstuff_image="xomoxcc/sipstuff:latest"
  PYTHON_VERSION=3.14
  DEBIAN_VERSION=slim-trixie
  PJSIP_VERSION=2.18
  sipstuff_image="xomoxcc/sipstuff:python-${PYTHON_VERSION}-${DEBIAN_VERSION}-pjsip_${PJSIP_VERSION}-nocuda-noopenvino"
fi

if "$USE_CUDA"; then
  GPU_FLAGS=(--device nvidia.com/gpu=all)
  STT_DEVICE_FLAGS=(--stt-device cuda)
  sipstuff_image="${sipstuff_image/nocuda/cuda}"
fi

if "$USE_OPENVINO"; then
  GPU_FLAGS=("--device" "/dev/dri/renderD128:/dev/dri/renderD128" "--group-add" "226" "--group-add" "993" "--group-add" "128")
  STT_DEVICE_FLAGS=("--stt-backend" "openvino")
  sipstuff_image="${sipstuff_image/noopenvino/openvino}"
fi

SND_DEVICE_FLAGS=()

if "$USE_CUDA" || "$USE_OPENVINO"; then
  STT_BACKEND="${STT_BACKEND:-faster-whisper}"
else
  STT_BACKEND="${STT_BACKEND:-parakeet}"
fi
case "$STT_BACKEND" in
  parakeet)
    if "$USE_CUDA" || "$USE_OPENVINO"; then
      echo "FEHLER: STT_BACKEND=parakeet läuft nur auf CPU, nicht mit --cuda/--openvino (STT_BACKEND=faster-whisper setzen)" >&2
      exit 1
    fi
    STT_DEVICE_FLAGS=(--stt-backend parakeet)
    STT_MODEL_FLAGS=()
    ;;
  faster-whisper)
    STT_MODEL_FLAGS=(--stt-model large-v3 --stt-live-model base)
    ;;
  *)
    echo "FEHLER: STT_BACKEND muss parakeet oder faster-whisper sein: ${STT_BACKEND}" >&2
    exit 1
    ;;
esac
#SND_DEVICE_FLAGS+=("-v" "/run/user/$(id -u)/pulse:/run/user/1200/pulse")
#SND_DEVICE_FLAGS+=("-e" "PULSE_SERVER=unix:/run/user/1200/pulse/native")

data_dir="${SCRIPT_DIR}/../sipstuff_data.local"

if ! [ -d "${data_dir}" ] ; then
  mkdir -p "${data_dir}"
fi

if ! [ -d "${data_dir}/hf-cache" ] ; then
  mkdir -p "${data_dir}/hf-cache"
fi

set +x

PIPER_MODEL="${PIPER_MODEL:-de_DE-thorsten-high}"
TTS_ENGINE="${TTS_ENGINE:-phonon}"

HF_FLAGS=()
if [ -n "${HF_TOKEN:-}" ] ; then
  HF_FLAGS=(-v "${data_dir}/hf-cache:/hf-cache" -e HF_HOME=/hf-cache -e HF_TOKEN)
else
  HF_FLAGS=(-v "${data_dir}/hf-cache:/hf-cache:ro" -e HF_HOME=/hf-cache -e HF_HUB_OFFLINE=1)
fi

podman run --rm -it --userns=keep-id:uid=1200,gid=1201 \
  "${SND_DEVICE_FLAGS[@]}" \
  "${GPU_FLAGS[@]}" \
  "${HF_FLAGS[@]}" \
  --network=host \
  --name pjsip-autoanswer-transcribe \
  -e LOG_LEVEL=3 \
  -v "${SCRIPT_DIR}/../sipstuff/realtime/pjsip_realtime_tts.py:/app/sipstuff/realtime/pjsip_realtime_tts.py:ro" \
  -v "${SCRIPT_DIR}/../sipstuff/transcribe/pjsip_live_transcribe.py:/app/sipstuff/transcribe/pjsip_live_transcribe.py:ro" \
  -v "${SCRIPT_DIR}/../sipstuff/autoanswer/pjsip_autoanswer_tts_n_wav.py:/app/sipstuff/autoanswer/pjsip_autoanswer_tts_n_wav.py:ro" \
  -v "${data_dir}/piper-models:/piper-models" \
  -v "${data_dir}/whisper-models:/whisper-models" \
  -v "${data_dir}/recordings_callee:/recordings" \
  "${sipstuff_image}" \
  sipstuff-cli callee_live-transcribe \
    --server 127.0.0.1 \
    --user 1001 \
    --password geheim1001 \
    --local-port 5062 \
    --tts-engine "${TTS_ENGINE}" \
    --piper-model "${PIPER_MODEL}" \
    --tts-data-dir /piper-models \
    --tts-text "Willkommen! Sie sind mit dem automatischen Anrufbeantworter verbunden. ... Bitte hinterlassen Sie eine Nachricht nach dem Signalton." \
    --wav-dir /recordings \
    "${STT_MODEL_FLAGS[@]}" \
    --stt-data-dir /whisper-models \
    --stt-language de \
    --transcribe \
    "${STT_DEVICE_FLAGS[@]}"

