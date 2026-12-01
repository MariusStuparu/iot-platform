FROM python:3.14-slim AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential cmake && \
    rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

COPY pyproject.toml uv.lock ./
COPY llm-analyst/pyproject.toml ./llm-analyst/
# Build llama-cpp-python from source, tuned for the Raspberry Pi 5 (Cortex-A76):
#  - LLAVA_BUILD=OFF: skip the multimodal CLI tools (tools/mtmd) that fail to link
#    under this toolchain (C++ objects linked with gcc); we only use the text bindings.
#  - GGML_NATIVE=OFF + -mcpu=cortex-a76: we cross-build on Apple Silicon via buildx, so
#    -mcpu=native would emit instructions the Pi 5 can't run (SIGILL). Target A76 explicitly
#    to get NEON + dotprod (the quantized-inference speedup) while staying Pi-safe.
#  - -Wl,--no-as-needed,-lstdc++: ggml's shared libs are linked by gcc; without forcing
#    --no-as-needed the linker drops libstdc++, leaving libggml-base.so with an undefined
#    C++ ABI symbol (_ZTVN10__cxxabiv117__class_type_infoE) at load time. Comma form keeps
#    it a single token through CMAKE_ARGS splitting.
ENV CMAKE_ARGS="-DLLAVA_BUILD=OFF -DGGML_NATIVE=OFF -DCMAKE_C_FLAGS=-mcpu=cortex-a76 -DCMAKE_CXX_FLAGS=-mcpu=cortex-a76 -DCMAKE_EXE_LINKER_FLAGS=-Wl,--no-as-needed,-lstdc++ -DCMAKE_SHARED_LINKER_FLAGS=-Wl,--no-as-needed,-lstdc++"
RUN uv sync --frozen --package llm-analyst --no-dev --no-install-workspace

COPY llm-analyst/src/ ./llm-analyst/src/
COPY llm-analyst/knowledge/ ./llm-analyst/knowledge/

FROM python:3.14-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 libstdc++6 && \
    rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

COPY --from=builder /app /app

# Model is mounted as a volume — not baked into the image
VOLUME /models

WORKDIR /app/llm-analyst
CMD ["uv", "run", "--frozen", "--package", "llm-analyst", "python", "-m", "src.main"]
