ARG python_version=3.14
ARG debian_version=slim-trixie
ARG pjsip_version=2.18
ARG portaudio_ref=1ca0eeedb678c3cca80f3306c474d69a7a4b5278

# ─── Stage 1: Build PJSIP with Python bindings ─────────────────────────────
FROM python:${python_version}-${debian_version} AS pjsip-builder

ARG pjsip_version

RUN apt update && \
    apt -y install build-essential python3-dev swig \
        libasound2-dev libssl-dev libopus-dev wget && \
    pip install --no-cache-dir setuptools && \
    rm -rf /var/lib/apt/lists/*

# Snapshot existing libs so we can stage only what PJSIP adds
RUN ls /usr/local/lib/*.so* 2>/dev/null | sort > /tmp/_libs_before.txt || true

COPY dist_scripts/install_pjsip.sh /tmp/install_pjsip.sh
RUN PJSIP_VERSION=${pjsip_version} PYTHON=python3 /tmp/install_pjsip.sh --system

# Stage artifacts for multi-stage COPY
RUN mkdir -p /pjsip-libs /pjsip-python && \
    ls /usr/local/lib/*.so* 2>/dev/null | sort > /tmp/_libs_after.txt && \
    comm -13 /tmp/_libs_before.txt /tmp/_libs_after.txt | xargs -I{} cp -P {} /pjsip-libs/ && \
    python3 -c "\
import pjsua2, _pjsua2, os, shutil;\
dst='/pjsip-python';\
shutil.copy2(pjsua2.__file__, dst);\
shutil.copy2(_pjsua2.__file__, dst);\
print('Staged libs:', os.listdir('/pjsip-libs'));\
print('Staged python:', os.listdir(dst))"

# ─── Stage 2: Build PortAudio from source with PulseAudio support (Debian's libportaudio2 is ALSA-only) ───
FROM python:${python_version}-${debian_version} AS portaudio-builder

ARG portaudio_ref

RUN apt-get update && \
    apt-get -y install --no-install-recommends build-essential cmake git ca-certificates libasound2-dev libpulse-dev && \
    rm -rf /var/lib/apt/lists/*

# PulseAudio host API is not in any release tag yet (newest: v19.7.0), so pin a commit
RUN git init -q /tmp/portaudio && \
    cd /tmp/portaudio && \
    git fetch -q --depth 1 https://github.com/PortAudio/portaudio.git "${portaudio_ref}" && \
    git checkout -q FETCH_HEAD && \
    cmake -B build -DCMAKE_INSTALL_PREFIX=/usr -DPA_USE_PULSEAUDIO=ON -DPA_USE_ALSA=ON && \
    cmake --build build -j$(nproc) && \
    DESTDIR=/portaudio_install cmake --install build

# ─── Stage 3: Main image ───────────────────────────────────────────────────
FROM python:${python_version}-${debian_version}

# repeat without defaults in this build-stage
ARG python_version
ARG debian_version
ARG pjsip_version

# https://docs.docker.com/develop/develop-images/dockerfile_best-practices/

RUN apt update && \
    apt -y full-upgrade && \
    apt -y install htop procps iputils-ping locales vim tini bind9-dnsutils \
        libasound2t64 libssl3t64 libopus0 libpulse0 && \
    pip install --upgrade pip && \
    rm -rf /var/lib/apt/lists/*

COPY --from=portaudio-builder /portaudio_install/ /
RUN ldconfig

RUN sed -i -e 's/# de_DE.UTF-8 UTF-8/de_DE.UTF-8 UTF-8/' /etc/locale.gen && \
    locale-gen && \
    update-locale LC_ALL=de_DE.UTF-8 LANG=de_DE.UTF-8 && \
    rm -f /etc/localtime && \
    ln -s /usr/share/zoneinfo/Europe/Berlin /etc/localtime


# MULTIARCH-BUILD-INFO: https://itnext.io/building-multi-cpu-architecture-docker-images-for-arm-and-x86-1-the-basics-2fa97869a99b
ARG TARGETOS
ARG TARGETARCH
RUN echo "I'm building for $TARGETOS/$TARGETARCH"

# default UID and GID are the ones used for selenium in seleniarm/standalone-chromium:107.0

ARG UID=1200
ARG GID=1201
ARG UNAME=pythonuser
RUN groupadd -g ${GID} -o ${UNAME} && \
    useradd -m -u ${UID} -g ${GID} -o -s /bin/bash ${UNAME}

# PJSIP shared libraries from builder (all .so files that PJSIP added)
COPY --from=pjsip-builder /pjsip-libs/ /usr/local/lib/
# Python bindings staged to /pjsip-python/ in builder (avoids site-packages vs dist-packages path issues)
COPY --from=pjsip-builder /pjsip-python/ /tmp/pjsip-python/
RUN PYDIR=$(python3 -c "import site; print(site.getsitepackages()[0])") && \
    cp /tmp/pjsip-python/* "$PYDIR/" && \
    rm -rf /tmp/pjsip-python && \
    ldconfig

ENV PATH="/home/${UNAME}/.local/bin:$PATH"

WORKDIR /app

COPY --chown=${UID}:${GID} requirements.txt ./
COPY --chown=${UID}:${GID} README.md pyproject.toml ./
COPY --chown=${UID}:${GID} sipstuff ./sipstuff

# Install build-essential temporarily for compiling C extensions (e.g. numpy on arm64),
# pip install as pythonuser via runuser, then purge build tools — all in one layer.
RUN apt update && \
    apt -y install --no-install-recommends build-essential linux-libc-dev && \
    runuser -u ${UNAME} -- env PATH="/home/${UNAME}/.local/bin:$PATH" \
        pip3 install --no-cache-dir --upgrade -r ./requirements.txt && \
    runuser -u ${UNAME} -- env PATH="/home/${UNAME}/.local/bin:$PATH" \
        pip install --no-cache-dir -e . && \
    apt -y purge --auto-remove build-essential linux-libc-dev && \
    rm -rf /var/lib/apt/lists/*

# Optional: CUDA runtime libs for faster-whisper GPU inference
# Build with: docker build --build-arg INSTALL_CUDA=true ...
ARG install_cuda=false
RUN if [ "$install_cuda" = "true" ]; then \
    runuser -u ${UNAME} -- env PATH="/home/${UNAME}/.local/bin:$PATH" \
        pip install --no-cache-dir nvidia-cuda-runtime-cu12 nvidia-cublas-cu12 nvidia-cudnn-cu12 nvidia-curand-cu12 nvidia-cufft-cu12 nvidia-cusolver-cu12 nvidia-cusparse-cu12 nvidia-nvjitlink-cu12 && \
    if [ "$(uname -m)" = "x86_64" ]; then \
        runuser -u ${UNAME} -- env PATH="/home/${UNAME}/.local/bin:$PATH" \
            pip install --no-cache-dir onnxruntime-gpu && \
        echo "onnxruntime-gpu installed (x86_64)"; \
    else \
        echo "SKIP onnxruntime-gpu — not available for $(uname -m), using CPU onnxruntime"; \
    fi && \
    python3 -c "\
import subprocess, pathlib;\
res = subprocess.run(['find', '/home', '-path', '*/nvidia/*/lib', '-type', 'd'], capture_output=True, text=True);\
dirs = [d for d in res.stdout.strip().splitlines() if d];\
pathlib.Path('/etc/ld.so.conf.d/nvidia-pip.conf').write_text('\n'.join(dirs) + '\n') if dirs else None;\
print('nvidia lib dirs:', dirs)" && \
    ldconfig; \
    fi

# Optional: OpenVINO STT backend for Intel GPU / CPU inference
# Build with: docker build --build-arg INSTALL_OPENVINO=true ...
ARG install_openvino=false
RUN if [ "$install_openvino" = "true" ]; then \
    apt update && \
    apt -y install --no-install-recommends build-essential linux-libc-dev && \
    runuser -u ${UNAME} -- env PATH="/home/${UNAME}/.local/bin:$PATH" \
        pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch torchvision && \
    runuser -u ${UNAME} -- env PATH="/home/${UNAME}/.local/bin:$PATH" \
        pip install --no-cache-dir ".[openvino]" && \
    apt -y purge --auto-remove build-essential linux-libc-dev && \
    rm -rf /var/lib/apt/lists/*; \
    fi

# Intel OpenCL runtime for the OpenVINO GPU plugin (amd64 only); legacy1 covers Gen8-Gen11, the current release Gen12+
RUN if [ "$install_openvino" = "true" ] && [ "$(uname -m)" = "x86_64" ]; then \
    apt update && \
    apt -y install --no-install-recommends curl ca-certificates ocl-icd-libopencl1 && \
    mkdir /tmp/intel-ocl && cd /tmp/intel-ocl && \
    igc=https://github.com/intel/intel-graphics-compiler/releases/download && \
    neo=https://github.com/intel/compute-runtime/releases/download && \
    curl -fsSL --remote-name-all \
        $igc/igc-1.0.17537.20/intel-igc-core_1.0.17537.20_amd64.deb \
        $igc/igc-1.0.17537.20/intel-igc-opencl_1.0.17537.20_amd64.deb \
        $neo/24.35.30872.22/intel-opencl-icd-legacy1_24.35.30872.22_amd64.deb \
        $igc/v2.43.9/intel-igc-core-2_2.43.9+23453_amd64.deb \
        $igc/v2.43.9/intel-igc-opencl-2_2.43.9+23453_amd64.deb \
        $neo/26.44.40734.8/intel-opencl-icd_26.44.40734.8-0_amd64.deb \
        $neo/26.44.40734.8/libigdgmm12_22.10.2_amd64.deb && \
    printf '%s  %s\n' \
        7f2af5b0e567a43625a748effb744d0b3c96acf805467d099e46eee617e11b2a intel-igc-core_1.0.17537.20_amd64.deb \
        ac2088331d55c7de15bd57373f73630e95b40e1275934bcfd96bf0c3e03769a7 intel-igc-opencl_1.0.17537.20_amd64.deb \
        1ac4639c148ab6c9db6bc5a7733ca40bac3782cccc5b3da8e8cb7da8e8f20b1b intel-opencl-icd-legacy1_24.35.30872.22_amd64.deb \
        552916f771d8ec69a04e88f7c5a760f29c9cb2302dbf721ebde2144eae94817f intel-igc-core-2_2.43.9+23453_amd64.deb \
        aec09bf2e1f30f6bfb79597a42b3f7d9935c5835c5cfbf863f28ceff48fc88d6 intel-igc-opencl-2_2.43.9+23453_amd64.deb \
        9d54a23957cb695a9602d389e70d124b3734331a732e7e20074bb6894e221d22 intel-opencl-icd_26.44.40734.8-0_amd64.deb \
        053fceadb84a1d2f9a30a0d1bc9b16424b3f1a90cc49900fcd80aadcf25c8a4d libigdgmm12_22.10.2_amd64.deb \
        | sha256sum -c - && \
    apt -y install --no-install-recommends ./*.deb && \
    cd / && rm -rf /tmp/intel-ocl && \
    apt -y purge --auto-remove curl && \
    rm -rf /var/lib/apt/lists/*; \
    fi

USER ${UNAME}



# set environment variables
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

#ENV PYTHONPATH=${PYTHONPATH:+${PYTHONPATH}:}/app:/app/mqttstuff
ENV PYTHONPATH=/app

ARG gh_ref=gh_ref_is_undefined
ENV GITHUB_REF=$gh_ref
ARG gh_sha=gh_sha_is_undefined
ENV GITHUB_SHA=$gh_sha
ARG buildtime=buildtime_is_undefined
ENV BUILDTIME=$buildtime

# https://hynek.me/articles/docker-signals/

# STOPSIGNAL SIGINT
# ENTRYPOINT ["/usr/bin/tini", "--"]

# ENV TINI_SUBREAPER=yes
# ENV TINI_KILL_PROCESS_GROUP=yes
# ENV TINI_VERBOSITY=3

ENTRYPOINT ["tini", "--"]
CMD ["tail", "-f", "/dev/null"]
# CMD ["python3", "main.py"]
