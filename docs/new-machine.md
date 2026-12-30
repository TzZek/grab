# Setting up grab on another machine

This reproduces the full local pipeline: download, whisper.cpp transcription,
Ollama summary, Kev tags, Obsidian notes. Run `grab doctor` at any point to
see what is still missing; it checks only what your config uses.

## 1. System packages

| Package | Why |
|---|---|
| `uv` | Python environment |
| `ffmpeg` | merging, compression, probing |
| `deno` (or node, bun) | yt-dlp's YouTube challenge solver |
| `ollama` | summaries (on AMD: the ROCm or Vulkan build) |
| `cmake`, a C++ compiler, Vulkan headers | building whisper.cpp |

Arch: `sudo pacman -S uv ffmpeg deno ollama cmake vulkan-headers shaderc`

## 2. The tool

```bash
git clone https://github.com/TzZek/grab.git ~/dev/content/grab
cd ~/dev/content/grab
uv sync --locked --extra all
mkdir -p ~/.local/bin && ln -sf "$PWD/.venv/bin/grab" ~/.local/bin/grab
```

## 3. Config

```bash
mkdir -p ~/.config/grab
cp contrib/config.example.toml ~/.config/grab/config.toml
```

Edit `output_dir` and `obsidian_vault`. `~` is expanded. To mirror an existing
machine exactly, copy its `~/.config/grab/config.toml` instead.

## 4. Cookies (private, never in git)

`~/.config/grab/cookies.json` holds logged-in sessions for YouTube, Twitter,
Reddit, and Instagram. Public content works without it. Copy it from a machine
that has it, or export fresh ones from the browser:

```bash
scp other-pc:~/.config/grab/cookies.json ~/.config/grab/
chmod 600 ~/.config/grab/cookies.json
```

YouTube rotates cookies often; if yt-dlp warns they are no longer valid,
re-export rather than copy.

## 5. Models

**Transcription: whisper.cpp with Vulkan** (works on AMD and Intel GPUs, no ROCm needed)

```bash
git clone --branch v1.9.6 --depth 1 https://github.com/ggml-org/whisper.cpp ~/.local/src/whisper.cpp
cd ~/.local/src/whisper.cpp
cmake -B build -DGGML_VULKAN=ON -DCMAKE_BUILD_TYPE=Release
cmake --build build -j --config Release
ln -sf "$PWD/build/bin/whisper-cli" ~/.local/bin/whisper-cli
mkdir -p ~/.local/share/whisper.cpp
curl -L -o ~/.local/share/whisper.cpp/ggml-large-v3-turbo.bin \
  https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-large-v3-turbo.bin
echo "1fc70f774d38eb169993ac391eea357ef47c88757ef72ee5943879b7e8e2bc69  $HOME/.local/share/whisper.cpp/ggml-large-v3-turbo.bin" | sha256sum -c
```

If cmake cannot find SPIR-V headers, install `spirv-headers` (or build
SPIRV-Headers into `~/.local` and add `-DCMAKE_CXX_FLAGS=-I$HOME/.local/include`).

**Speaker names: NeMo-Speech** (optional; writes [who says what](notes.md#who-is-speaking) in interviews and podcasts)

NVIDIA's program (Apache 2.0) and speaker model (OpenMDW 1.1), 126 MB together. This installs them only if
both have the right checksum:

```bash
mkdir -p ~/.local/share/nemo-speech ~/.local/bin && cd ~/.local/share/nemo-speech
curl -L -o program.tar.gz \
  https://github.com/NVIDIA/NeMo-Speech.cpp/releases/download/v0.4.0/nemo-speech-0.4.0-linux-x86_64-vulkan.tar.gz
curl -L -o Nemotron-3-Diarization.q8_0.gguf \
  https://huggingface.co/nvidia/Nemotron-3-Diarization/resolve/52a432672732425e4c19765b9fec9b5810e6f4ba/Nemotron-3-Diarization.q8_0.gguf
sha256sum -c <<'EOF' && tar xzf program.tar.gz --strip-components=1 && ln -sf "$PWD/bin/nemo-speech" ~/.local/bin/nemo-speech
b142c2091143622086aeff41dbef3981de402b8b104d5aa5de0f233e6fff6dcd  program.tar.gz
08456d9e22cd9a323c0364d98375f3746d6e68507ebb705cd46438c534c7a3a1  Nemotron-3-Diarization.q8_0.gguf
EOF
rm program.tar.gz
```

It uses the graphics card through Vulkan, or else the processor, which is also fast enough. It stays offline:
grab gives it the model as a file. To remove it, delete `~/.local/share/nemo-speech` and `~/.local/bin/nemo-speech`.
Installed somewhere else? Set `NEMO_SPEECH_BIN` and `NEMO_SPEECH_MODEL`.

**Summaries: Ollama**

```bash
sudo systemctl enable --now ollama
ollama pull qwen3.8:27b        # about 17 GB
```

**Tags: Kev decision model** (optional; about 12 GB of memory)

`ollama pull kev:9b-q8_0` (needs Ollama 0.40.4 or later). To skip Kev, set
`tags_backend = "llm"` and the summarizer writes the tags instead.

## 6. Memory budget

| Model | Memory |
|---|---|
| qwen3.8:27b | about 17 GB |
| Kev-9B | about 12 GB |
| whisper large-v3-turbo | under 2 GB |
| speaker model | about 1 GB, for a few seconds |

On a machine with an integrated AMD GPU the models use system RAM. Make sure
the GPU is allowed a large enough share (BIOS UMA setting or the kernel's GTT
size), otherwise Ollama falls back to CPU for part of the model.

A machine that cannot hold the models can borrow another's over the network:

```bash
grab config set summarize_backend openai-compatible
grab config set summarize_api_base http://other-pc:11434/v1
grab config set tags_api_base http://other-pc:11434
```

The serving machine must listen beyond localhost (`OLLAMA_HOST=0.0.0.0` for
Ollama).

## 7. The vault

Clone your notes repo to the path in `obsidian_vault`. Notes written on one
machine reach the other through that repo's own sync.

## 8. Verify

```bash
grab doctor
grab https://www.youtube.com/watch?v=jNQXAC9IVRw -q 360 --no-compress   # download only
grab https://www.youtube.com/watch?v=jNQXAC9IVRw --vault                # full pipeline
```

## Updating

`uv.lock` holds the exact version and checksum of every Python package, and
`uv sync --locked` installs those and nothing else. Nothing changes until you
update on purpose:

1. In `pyproject.toml`, move the date of `exclude-newer` to about a week ago. Newer
   releases are ignored, because malicious ones are usually found within days.
2. When a site stops working, update only yt-dlp: `uv lock --upgrade-package yt-dlp`.
   For everything: `uv lock --upgrade`.
3. Look at what changed with `git diff uv.lock`, then
   `uv sync --locked --extra all` and run the tests:
   `uv run --locked python -m unittest discover -s tests`

The cobalt image is pinned the same way, by its checksum in `src/grab/cobalt.py`. To
move to a newer one, `docker pull ghcr.io/imputnet/cobalt:latest`, put the digest it
prints into that file, and restart with `grab cobalt stop` and `grab cobalt start`.

Do not install grab from PyPI: the package called `grab` there is a different project.
