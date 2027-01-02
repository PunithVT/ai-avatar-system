<div align="center">

<h1>🎭 AvatarAI — Real-Time AI Avatar Platform</h1>

<p><strong>Upload a photo · Clone a voice · Talk to any face in real time</strong></p>

<p>
  <a href="https://github.com/PunithVT/ai-avatar-system/stargazers"><img src="https://img.shields.io/github/stars/PunithVT/ai-avatar-system?style=for-the-badge&color=7c3aed" alt="Stars"/></a>
  <a href="https://github.com/PunithVT/ai-avatar-system/forks"><img src="https://img.shields.io/github/forks/PunithVT/ai-avatar-system?style=for-the-badge&color=3b82f6" alt="Forks"/></a>
  <a href="https://github.com/PunithVT/ai-avatar-system/issues"><img src="https://img.shields.io/github/issues/PunithVT/ai-avatar-system?style=for-the-badge" alt="Issues"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg?style=for-the-badge" alt="MIT License"/></a>
  <a href="https://github.com/sponsors/PunithVT"><img src="https://img.shields.io/badge/Sponsor-ea4aaa?style=for-the-badge&logo=githubsponsors&logoColor=white" alt="Sponsor"/></a>
</p>

<p>
  <img src="https://img.shields.io/badge/Next.js-16-black?logo=next.js&style=flat-square" alt="Next.js"/>
  <img src="https://img.shields.io/badge/FastAPI-0.141-009688?logo=fastapi&style=flat-square" alt="FastAPI"/>
  <img src="https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&style=flat-square" alt="Python"/>
  <img src="https://img.shields.io/badge/TypeScript-5-3178C6?logo=typescript&style=flat-square" alt="TypeScript"/>
  <img src="https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&style=flat-square" alt="Docker"/>
  <img src="https://img.shields.io/badge/CUDA-11.8-76B900?logo=nvidia&style=flat-square" alt="CUDA"/>
  <img src="https://img.shields.io/badge/PostgreSQL-15-336791?logo=postgresql&style=flat-square" alt="PostgreSQL"/>
  <img src="https://img.shields.io/badge/Redis-7-DC382D?logo=redis&style=flat-square" alt="Redis"/>
</p>

<p>
  <a href="#-screenshots">Screenshots</a> ·
  <a href="#-quick-start">Quick Start</a> ·
  <a href="#-features">Features</a> ·
  <a href="#-architecture">Architecture</a> ·
  <a href="#-gpu--aws-deployment">GPU / AWS Deploy</a> ·
  <a href="#-api-reference">API</a> ·
  <a href="#-roadmap">Roadmap</a>
</p>

> **The most complete open-source AI avatar / digital human system.**
> Real-time talking-head lip-sync · Zero-shot voice cloning (optional) · Multi-LLM · Runs locally or on AWS.

<br/>

<a href="docs/images/chat.webp"><img src="docs/images/chat.webp" alt="A live conversation in AvatarAI: the avatar on the left, the streamed transcript on the right" width="920"/></a>

<sub>A live conversation: the avatar speaks each sentence as the model streams it. Portrait: <em>Mona Lisa</em>, Leonardo da Vinci (public domain).</sub>

</div>

---

## 🎬 What is AvatarAI?

AvatarAI is an open-source, production-ready platform for building **photorealistic AI avatar conversations**. Upload any face photo and have a real-time conversation — with **lip-sync video generated on every single response**. Replies use a natural stock voice, or a voice cloned from a 10-second audio clip in an install set up for that ([one or the other today](#-voice-cloning), not lip-sync and cloning together).

<div align="center">

<a href="docs/images/moving-avatar-demo.mp4"><img src="docs/images/lipsync-demo.gif" alt="A presenter seen from the thighs up, speaking and gesturing with both hands" width="360"/></a>

<sub><strong>A <a href="#-moving-avatars-optional">moving avatar</a> speaking.</strong> Her hands and expression come from a short clip; this repository's MuseTalk pipeline made the mouth from a speech recording — unedited output, rendered ahead of time.<br/><a href="docs/images/moving-avatar-demo.mp4">Watch it with sound</a>. She is not a real person: the face and clip were generated with FLUX.2 and LTX-2.5.</sub>

</div>

```
[mic] → Whisper STT → Claude / GPT / Ollama (streaming) → TTS → MuseTalk lip-sync → [video]
                              < 2–4 s to first video chunk on AWS GPU >
```

**What makes AvatarAI different:**
- 🎤 **Zero-shot voice cloning** — 10 seconds of audio is all you need (Chatterbox Multilingual). Optional, and [not in the same install as MuseTalk lip-sync](#-voice-cloning)
- 🎭 **Any face, any language** — upload a JPEG, pick from 23 languages, start talking
- 🙌 **Moving avatars** — give an avatar two short clips and it gestures while it talks and breathes while it listens ([how](#-moving-avatars-optional))
- ⚡ **Token-streaming pipeline** — the LLM streams live tokens while TTS + lip-sync run per sentence; the first video chunk plays before the model finishes its reply
- ✋ **Barge-in** — speak (or hit stop) mid-reply and the avatar yields instantly, like a real conversation
- 🔒 **Local mode** — local storage, local Whisper, local LLM via Ollama, and a [local voice](#-voice-cloning) (`TTS_PROVIDER=supertonic`; the default voice is Microsoft's online Edge TTS)
- 🔌 **Multi-LLM** — Claude (with prompt caching), GPT-6, or any local model via Ollama / vLLM / LM Studio
- 🚀 **AWS GPU deployment** — one-command deploy to `g5.xlarge` for true real-time (~30 FPS)
- 🏗️ **Production-grade** — JWT + httpOnly-cookie auth, per-user rate limiting, Postgres + Alembic, S3/CloudFront, Prometheus, CI, a real test suite — the only project in this niche you can ship as a product, not just a demo

---

## 📸 Screenshots

<table>
  <tr>
    <td width="50%" align="center">
      <a href="docs/images/home.webp"><img src="docs/images/home.webp" alt="Landing page"/></a>
      <br/><sub><strong>Home</strong> — start a conversation or clone a voice</sub>
    </td>
    <td width="50%" align="center">
      <a href="docs/images/avatars.webp"><img src="docs/images/avatars.webp" alt="Avatar Studio: upload a photo and pick an avatar"/></a>
      <br/><sub><strong>Avatar Studio</strong> — upload a photo; the face is detected and cropped for you</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <a href="docs/images/chat.webp"><img src="docs/images/chat.webp" alt="Live conversation with streamed transcript"/></a>
      <br/><sub><strong>Live conversation</strong> — type, hold to talk, or go hands-free; interrupt at any time</sub>
    </td>
    <td width="50%" align="center">
      <a href="docs/images/voice.webp"><img src="docs/images/voice.webp" alt="Voice Studio: clone a voice and assign it to an avatar"/></a>
      <br/><sub><strong>Voice Studio</strong> — record 10–60 s to clone a voice, then assign it to an avatar</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <a href="docs/images/history.webp"><img src="docs/images/history.webp" alt="Conversation history"/></a>
      <br/><sub><strong>History</strong> — reopen, rename, summarise or export past conversations</sub>
    </td>
    <td width="50%" align="center">
      <a href="docs/images/settings.webp"><img src="docs/images/settings.webp" alt="Account settings"/></a>
      <br/><sub><strong>Settings</strong> — profile and password; guests can turn their session into an account</sub>
    </td>
  </tr>
</table>

<sub>Screenshots are of the real app running against a real backend. To retake them after a UI change, see <a href="docs/images/README.md">docs/images/README.md</a>.</sub>

---

## ⚔️ How AvatarAI compares

| | **AvatarAI** | Duix-Avatar | Linly-Talker | AIAvatarKit |
|---|---|---|---|---|
| Real-time conversation | ✅ WebSocket streaming | ❌ offline video gen | ✅ (Gradio / WebRTC spin-off) | ✅ |
| Lip-sync video | ✅ MuseTalk V1.5 | ✅ proprietary models | ✅ multiple engines | ❌ (drives external avatars) |
| Voice cloning | ✅ 10 s, 23 languages ([instead of lip-sync](#-voice-cloning)) | ✅ | ✅ | ❌ |
| Barge-in / interruption | ✅ | ❌ | ✅ (stream variant) | ✅ |
| Local / free LLM | ✅ Ollama, vLLM | ❌ | ✅ | ✅ |
| Web app with auth & history | ✅ Next.js + JWT + Postgres | ❌ Windows client | ❌ Gradio demo UI | ❌ library |
| Rate limiting, CI, tests, IaC | ✅ | ❌ | ❌ | ❌ |
| License | MIT | custom | MIT | Apache-2.0 |

> Toolkits like Linly-Talker are great research playgrounds; Duix ships a Windows product. **AvatarAI is the one you can deploy as a real multi-user web service.**

---

## ✨ Features

| Category | Details |
|---|---|
| 🤖 **LLM Backends** | Claude (prompt-cached) · GPT-6 · **Ollama / vLLM / LM Studio (local, free)** |
| 🎤 **Voice Cloning** | Record 10–60 s → Chatterbox Multilingual zero-shot cloning. Optional: [needs an install without MuseTalk](#-voice-cloning) |
| 🗣️ **Speech-to-Text** | Whisper (`faster-whisper`, CUDA) · optional streaming recognizer (sherpa-onnx) with a running transcript |
| 🎬 **Lip-Sync Video** | MuseTalk V1.5 persistent worker (30 FPS on GPU) · optional GFPGAN restore · FFmpeg fallback (CPU) |
| ⚡ **Streaming Pipeline** | Live LLM tokens + per-sentence video chunks over WebSocket |
| ✋ **Barge-In** | Speak or hit stop mid-reply — in-flight turn cancels in ms |
| 🔉 **TTS Engines** | chatterbox (voice cloning; optional, instead of MuseTalk) · supertonic (local CPU; optional) · edge-tts (free neural voices) → gTTS — never silent |
| 😊 **Emotion Detection** | Live emotion badges per message |
| 🌍 **23 Languages** | Whisper multilingual STT + Edge TTS or Chatterbox voices |
| 🏠 **Local-First Storage** | `USE_LOCAL_STORAGE=true` — no AWS needed for dev |
| 🔐 **Auth & Sessions** | JWT authentication, conversation history, persistent sessions |
| 📊 **Observability** | Prometheus · Celery Flower · Sentry · structured logging |
| 🧪 **Tested** | 286 backend tests (pytest) + 96 frontend tests (vitest), both run in CI |
| 🚀 **AWS GPU Deploy** | One-command `g5.xlarge` deploy with CUDA 11.8 + float16 |

---

## 🏗️ Architecture

```
┌──────────────────────────────────────────────────────────────┐
│                        Browser / Client                       │
│  ┌─────────────┐  ┌──────────────┐  ┌──────────────────────┐ │
│  │Avatar Studio│  │ Voice Studio │  │   Chat Interface     │ │
│  │  (upload)   │  │  (cloning)   │  │ Idle anim + chunks   │ │
│  └──────┬──────┘  └──────┬───────┘  └──────────┬───────────┘ │
└─────────┼───────────────┼─────────────────────┼─────────────┘
          │ REST           │ REST                │ WebSocket
          ▼                ▼                     ▼
┌──────────────────────────────────────────────────────────────┐
│                       FastAPI Backend                         │
│  ┌──────────────────────────────────────────────────────┐    │
│  │                  WebSocket Manager                    │    │
│  │  split sentences → TTS → MuseTalk → stream chunks    │    │
│  └──────────────────────────────────────────────────────┘    │
│  ┌──────────┐ ┌───────────┐ ┌──────────┐ ┌───────────────┐  │
│  │  Whisper │ │Claude/GPT │ │ Edge TTS │ │  MuseTalk     │  │
│  │   STT    │ │  / Llama  │ │   TTS    │ │  (GPU/CPU)    │  │
│  └──────────┘ └───────────┘ └──────────┘ └───────────────┘  │
│  ┌──────────┐ ┌──────────┐  ┌──────────┐ ┌───────────────┐  │
│  │PostgreSQL│ │  Redis   │  │  Celery  │ │ Local FS / S3 │  │
│  └──────────┘ └──────────┘  └──────────┘ └───────────────┘  │
└──────────────────────────────────────────────────────────────┘
```

### Real-Time Data Flow (one conversation turn)

```
[User types / speaks]
        │
        ▼
  Whisper STT ─────────────────► transcript
        │
        ▼
  Claude / GPT / Llama ────────► full response text
        │
        ▼
  Split into sentences ────────► ["Hello!", "How are you?", ...]
        │
        ├── sentence 1 → TTS → MuseTalk → video_chunk WS → browser plays
        ├── sentence 2 → TTS → MuseTalk → video_chunk WS → queued
        └── sentence N → TTS → MuseTalk → video_chunk WS → queued
```

---

## 📁 Project Structure

```
ai-avatar-system/
├── backend/                    # FastAPI application
│   ├── app/
│   │   ├── api/v1/             # REST endpoints (users, avatars, sessions, messages)
│   │   ├── services/           # Core services (LLM, TTS, STT, animator, storage)
│   │   ├── models/             # SQLAlchemy DB models
│   │   └── websocket.py        # Real-time WebSocket handler + sentence streaming
│   ├── alembic/                # Database migrations
│   ├── models/MuseTalk/        # MuseTalk V1.5 (lip-sync engine)
│   │   └── scripts/
│   │       └── musetalk_worker.py  # Persistent worker (models loaded once)
│   ├── tests/                  # pytest suite
│   ├── Dockerfile              # CUDA 11.8 base image
│   └── requirements.txt
├── frontend/                   # Next.js 16 application
│   ├── app/                    # App Router pages
│   ├── components/             # React components (ChatInterface, IdleAvatar, etc.)
│   ├── lib/api.ts              # Axios API client
│   └── store/                  # Zustand global state
├── nginx/
│   └── nginx.conf              # Reverse proxy (HTTP → backend/frontend, WebSocket)
├── scripts/
│   ├── generate_secrets.sh     # Fill in the signing keys in .env / .env.prod
│   ├── seed_demo.py            # Create three demo avatars
│   ├── setup_musetalk.sh       # Download MuseTalk models (~9 GB)
│   └── deploy-aws.sh           # One-command EC2 GPU deployment
├── docker-compose.yml          # Base stack — publishes nothing, mounts no source
├── docker-compose.override.yml # Development: .env, localhost ports, source mount (auto-loaded)
├── docker-compose.gpu.yml      # Development on an NVIDIA GPU (optional)
├── docker-compose.prod.yml     # Production additions (GPU, model + upload mounts, logging)
├── start.sh                    # One-command local start (./start.sh --help)
├── .env.example                # Development env template
└── .env.prod.example           # Production env template
```

---

## 🚀 Quick Start

### Prerequisites

- **Docker & Docker Compose** v2+ (recommended)
- OR: Python 3.11+, Node.js 20.9+, FFmpeg, PostgreSQL, Redis

### Option A — Docker (development)

Works with or without a GPU.

```bash
git clone https://github.com/PunithVT/ai-avatar-system.git
cd ai-avatar-system
cp .env.example .env
bash scripts/generate_secrets.sh     # fills in SECRET_KEY and JWT_SECRET_KEY
```

Open `.env` in an editor and set `ANTHROPIC_API_KEY` (or `OPENAI_API_KEY`
together with `LLM_PROVIDER=openai` and a model such as `LLM_MODEL=gpt-6-luna`).
Then start everything:

```bash
docker compose up -d
```

The first start builds the images and takes a while. `./start.sh` does the same
steps in one go, waits until the app answers, and shows the log if it does not.

> The two signing keys are required: the backend refuses to start on the
> placeholders in `.env.example`. On a machine without `bash`, run
> `openssl rand -hex 32` twice and paste one result after `SECRET_KEY=` and the
> other after `JWT_SECRET_KEY=` in `.env`.

| Service | URL |
|---|---|
| 🖥️ Frontend | http://localhost:3000 |
| ⚙️ Backend API | http://localhost:8000 |
| 📖 Swagger Docs | http://localhost:8000/docs |
| 🌸 Celery Flower | http://localhost:5555 |

> **No AWS required.** Set `USE_LOCAL_STORAGE=true` (default) — uploads saved to `backend/uploads/`.

**Using an NVIDIA GPU.** The plain command above runs on the CPU. With the
NVIDIA driver and the
[NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
installed, start with this instead:

```bash
docker compose -f docker-compose.yml -f docker-compose.override.yml -f docker-compose.gpu.yml up -d
```

To make that the default for every `docker compose` command and for
`./start.sh`, add this line to `.env` (on Windows, separate the names with `;`):

```env
COMPOSE_FILE=docker-compose.yml:docker-compose.override.yml:docker-compose.gpu.yml
```

**Want something to talk to immediately?** Create three ready-made demo avatars
(AI-generated faces with their own personalities):

```bash
docker compose exec -T backend python - < scripts/seed_demo.py     # Option A (Docker)
backend/venv/bin/python scripts/seed_demo.py                       # Option B (manual)
```

Avatars are private to the account that owns them, so the script creates a demo
account and prints its email and password. **Sign in with those** to see the
avatars. To put them in an account of your own instead, add
`--email you@example.com --password 'your-password'` (after `python -` in the
Docker command); the account is created if it does not exist, and running it
again adds nothing twice.

Prebuilt images are also published on every release — `ghcr.io/punithvt/ai-avatar-system-backend` and `…-frontend`.

### Option B — Manual (development)

From the project root:

```bash
cp .env.example .env
bash scripts/generate_secrets.sh     # fills in SECRET_KEY and JWT_SECRET_KEY
```

Set your `ANTHROPIC_API_KEY` in `.env` as in Option A. PostgreSQL and Redis have
to be running; the quickest way is to run just those two in Docker:

```bash
docker compose up -d postgres redis
```

(With your own PostgreSQL, create a user and database that match `DATABASE_URL`
in `.env`.) Then:

```bash
# Backend
cd backend
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
alembic upgrade head
uvicorn main:app --reload --port 8000
```

```bash
# Frontend (new terminal, from the project root)
cd frontend
npm install
npm run dev
```

### Option C — Enable MuseTalk Lip-Sync

```bash
# Download models (~9 GB, one-time)
bash scripts/setup_musetalk.sh

```

`AVATAR_ENGINE=musetalk` is already the default in `.env`. Restart the backend
so it finds the models:

```bash
docker compose restart backend       # Docker; otherwise restart uvicorn
```

> After changing `.env`, use `docker compose up -d` instead: `restart` keeps
> the old settings.

---

## 🚀 GPU & AWS Deployment

MuseTalk achieves **30 FPS at 256×256 on a V100-class GPU** (source: [MuseTalk paper](https://arxiv.org/abs/2410.10122)). On CPU it is 30–50× slower. Deploying on AWS gets you genuine real-time performance.

### Recommended Instance

| Instance | GPU | VRAM | Spot $/hr | MuseTalk FPS |
|---|---|---|---|---|
| `g4dn.xlarge` | T4 | 16 GB | ~$0.16 | ~15–20 FPS |
| `g5.xlarge` | A10G | 24 GB | ~$0.30 | **~30 FPS** ✓ |
| `g6.xlarge` | L4 | 24 GB | ~$0.24 | **~30 FPS** ✓ |

**Recommended: `g5.xlarge` Spot** (~$72/mo at 8 hrs/day).

### One-Command EC2 Deploy

```bash
# 1. Launch g5.xlarge with Ubuntu 22.04 LTS, SSH in, then:
bash <(curl -fsSL https://raw.githubusercontent.com/PunithVT/ai-avatar-system/main/scripts/deploy-aws.sh)

# 2. Fill in your settings:
nano /opt/ai-avatar-system/.env.prod

# 3. Deploy with them. Use this same command for every later update:
bash /opt/ai-avatar-system/scripts/deploy-aws.sh
```

In step 2, set at least:

- `ANTHROPIC_API_KEY`
- `DATABASE_PASSWORD` — letters and digits. Choose it before the first start:
  Postgres keeps the password it was created with.
- `BACKEND_URL`, `FRONTEND_URL` and `CORS_ORIGINS` — your `https://` address.

`SECRET_KEY` and `JWT_SECRET_KEY` are generated for you. Running the script again
updates the installation in place; it never deletes `.env.prod`, uploads or
model weights.

The script automatically:
- Installs Docker + nvidia-docker2
- Verifies GPU is accessible
- Downloads MuseTalk models (~9 GB)
- Starts all services with GPU passthrough + float16 (2× faster via Tensor Cores)

### Manual Production Docker

```bash
cp .env.prod.example .env.prod
bash scripts/generate_secrets.sh .env.prod   # fills in SECRET_KEY and JWT_SECRET_KEY
nano .env.prod                               # the same settings as in step 2 above
bash scripts/setup_musetalk.sh               # lip-sync models (~9 GB, one-time)
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml up -d
```

`--env-file .env.prod` is required: it is where the `${...}` substitutions in
the compose files (the URLs the frontend is built with, the database password)
come from. Without it they silently fall back to development defaults. No `.env`
file is needed on a production host.

> The compose stack always uses its own Postgres and Redis containers. The
> `DATABASE_URL`, `REDIS_URL` and `CELERY_…` values in `.env.prod` are ignored
> there.

> **Upgrading an existing deployment:** earlier versions started the stack
> without `--env-file`, so Postgres was initialised with the placeholder
> password regardless of `.env.prod`. If your database volume already exists,
> either keep `DATABASE_PASSWORD=change_this_password` in `.env.prod`, or
> change the password inside Postgres first
> (`ALTER USER avatar_user PASSWORD '...'`) and then set the same value.
>
> **Signing keys.** The app no longer starts when `SECRET_KEY` or
> `JWT_SECRET_KEY` is a placeholder from the example files or the
> documentation, because anyone could forge logins with it. Run
> `bash scripts/generate_secrets.sh .env.prod` (`deploy-aws.sh` does this
> itself, but see the next note). It replaces only placeholders; if it replaces one, everyone has to
> sign in again.
>
> **First update with `deploy-aws.sh`.** The copy of the script already on the
> server does none of this, and without `--update` it deletes the
> installation. Fetch the new version first, then run it:
>
> ```bash
> cd /opt/ai-avatar-system
> git pull --ff-only origin main
> bash scripts/deploy-aws.sh
> ```
>
> **nginx.** After pulling a new `nginx.conf`, restart that container:
> `docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml restart nginx`.
> (`deploy-aws.sh` does this too.)
>
> **A load balancer or TLS proxy in front.** nginx now passes on the address
> it sees, not the one the client claims. Behind another proxy that is the
> proxy's address, so follow the `set_real_ip_from` comment at the top of
> `nginx/nginx.conf`, or all visitors share one rate limit.
>
> **Developing on a GPU.** `docker compose up` no longer reserves one; see
> [Option A](#option-a--docker-development).

**How the compose files fit together:**
- `docker-compose.yml` is the base for every setup: no application or database
  port is published, no source directory is mounted, and no GPU is required.
- `docker-compose.override.yml` is loaded automatically by a plain
  `docker compose up` and adds `.env` and the development conveniences — the
  backend, frontend, Postgres, Redis and Flower on `127.0.0.1`, and the backend source
  mount. It is **not** loaded when files are named with `-f`, so none of that
  reaches production.
- `docker-compose.gpu.yml` is optional and gives the development stack a GPU.
- `docker-compose.prod.yml` adds, for a GPU host:
  - Settings from `.env.prod`
  - GPU reservation (`nvidia` driver, count=1) for backend + celery-worker
  - `float16` inference enabled automatically on CUDA → ~2× speedup
  - `backend/models` (the MuseTalk weights) and `backend/uploads` mounted from the host
  - Log rotation (100 MB max, 5 files)
  - Flower disabled (security)

In production only nginx is published (80/443). The backend runs **one**
server process (`UVICORN_WORKERS=1`): each process loads its own models and
holds its own live sessions, so scale with more backend containers — one per
GPU — rather than more workers. Set `PRELOAD_MODELS=true` so models load at
startup instead of on the first conversation.

`GET /health` reports `avatar_engine_state` — whether the lip-sync worker is
actually running, or has failed and replies are falling back to a still image.

### Verify GPU is Working

```bash
# Check GPU is visible in container
docker exec avatar-backend python -c "
import torch
print('CUDA:', torch.cuda.is_available())
print('GPU:', torch.cuda.get_device_name(0))
print('VRAM:', round(torch.cuda.get_device_properties(0).total_memory/1024**3,1), 'GB')
"

# Expected on g5.xlarge:
# CUDA: True
# GPU: NVIDIA A10G
# VRAM: 24.0 GB

# Live GPU utilisation
docker exec avatar-backend nvidia-smi
```

---

## 🎛️ Avatar Engines

`AVATAR_ENGINE` selects how video is generated. MuseTalk is the default and
stays installed whatever else you add; any engine failure falls back to
`simple` rather than failing the turn.

| Engine | VRAM | Speed | Use it for |
|---|---|---|---|
| `simple` | none | instant | CPU hosts, no lip-sync |
| `musetalk` | 16–24 GB | ~30 FPS | **default** — live conversation |
| `flashhead` | ~9 GB, NVIDIA only | 96 FPS on an RTX 4090 (upstream's figure) | live conversation with head movement; check the licence |
| `liveavatar` | **48 GB** (FP8) / 80 GB | minutes per turn | offline renders where fidelity beats latency |

### FlashHead (optional)

[SoulX-FlashHead](https://github.com/Soul-AILab/SoulX-FlashHead) Lite generates
the whole picture from one photo, so the head moves and not only the mouth.

```bash
bash scripts/setup_flashhead.sh     # checks the GPU first, then ~8 GB of weights
# then in .env:
AVATAR_ENGINE=flashhead
```

In Docker, run the setup inside the backend container instead, then restart it:

```bash
docker compose exec -T -e BACKEND_DIR=/app backend bash -s < scripts/setup_flashhead.sh
```

Before you choose it:

- **Licence.** FlashHead is Apache-2.0, but the Lite model decodes with the
  LTX-Video 0.9 VAE, whose own licence appears to allow research use only
  ([open question upstream](https://github.com/Soul-AILab/SoulX-FlashHead/issues/88)).
  Settle that before any commercial use.
- **Not yet run on a GPU in this project.** The integration is tested with
  FlashHead's real code and small random weights, which says nothing about
  picture quality or speed. After the first reply, `/health` → `lipsync_fps`
  has to stay above 25 for live conversation.
- **Each sentence starts from the photo.** The head moves while speaking and
  returns to the photo's pose for the next sentence, which can show as a jump.
- **The first start takes minutes**, while the models compile.
- `FACE_RESTORE` has no effect on it.

It has its own Python environment (torch 2.7; MuseTalk needs 2.2), so installing
it leaves the default engine alone.

### LiveAvatar (optional)

[Alibaba LiveAvatar](https://github.com/Alibaba-Quark/LiveAvatar) (Wan2.2-S2V-14B
+ LoRA, Apache 2.0) produces higher fidelity than MuseTalk and supports
10,000+ second continuous generation from a single reference image.

```bash
bash scripts/setup_liveavatar.sh    # checks VRAM first, then ~60 GB of weights
# then in .env:
AVATAR_ENGINE=liveavatar
```

**It is not a MuseTalk replacement, and MuseTalk remains the default.** Two
reasons, both structural:

- **48 GB VRAM minimum** with FP8, 80 GB without. That is a different hardware
  tier from the `g5.xlarge` this project targets.
- **It loads the 14B model on every invocation.** Upstream's entry point
  (`minimal_inference/s2v_streaming_interact.py`) runs once and exits — there
  is no persistent-worker mode, which is exactly what MuseTalk uses to keep
  per-turn cost to inference alone. So a turn costs minutes, not milliseconds.

That makes LiveAvatar a fit for the **offline Celery render path**, where a
slow better-looking result is the point, and a poor fit for live conversation.
Switching back is one setting: `AVATAR_ENGINE=musetalk`.

> Giving LiveAvatar a persistent worker would mean patching upstream. That is
> the maintenance debt that got SadTalker removed from this project, so it has
> deliberately not been done.

---

## 🧍 Moving Avatars (optional)

By default an avatar is one still picture and only its mouth moves. Give it two
short videos of itself and it moves like a person: it listens while idle, and
gestures while it speaks.

| Clip | What it shows |
|---|---|
| `listening` | Standing quietly, blinking, hands at rest. Loops while nothing is said |
| `talking` | Gesturing, lips nearly closed. MuseTalk replaces the mouth; the rest is this footage |

```bash
curl -X PUT "$API/api/v1/avatars/$AVATAR_ID/motion" -H "Authorization: Bearer $TOKEN" \
  -F listening=@listening.mp4 -F talking=@talking.mp4
```

**Both clips must begin and end in the same pose**, or every loop and every
start of a reply shows a jump. Keep the face visible and turned to the camera
throughout. Clips may be 1–20 seconds and 12 MB each; they are stored without
sound at `AVATAR_MOTION_HEIGHT` (768). `DELETE` on the same address goes back to
the still picture.

It needs `AVATAR_ENGINE=musetalk` on a GPU, and is meant for the
[live stream](#-live-stream-webrtc-optional) with `LIPSYNC_PROGRESSIVE=true`,
where gestures run on from one sentence to the next. The first use of a talking
clip finds the face in every frame of it, which takes a while; the result is
kept on disk. There is no upload screen for the clips yet.

---

## 🔍 Face Restoration (optional)

MuseTalk regenerates the mouth region at **256×256** and the worker scales it
back up to the crop size, while the avatar itself is stored at
`AVATAR_RESOLUTION` (512). The mouth therefore renders at roughly half the
resolution of the face around it — and that gap, not the model, is the
pipeline's visible quality ceiling. Swapping lip-sync engines doesn't close it;
a face restorer does.

```bash
bash scripts/setup_face_restore.sh   # installs gfpgan + ~520 MB of weights
# then in .env:
FACE_RESTORE=gfpgan                  # off | gfpgan
```

`gfpgan` is deliberately **not** in `requirements.txt`. It depends on
`basicsr`, which ships no wheel and builds from source, and whose `setup.py`
collides with the CUDA base image's preinstalled `cuda-toolkit` — listing it
there failed the backend image build for everyone, including people who never
enable restoration. It lives in `backend/requirements-face-restore.txt` and is
installed by the setup script, the same way MuseTalk and Chatterbox are.

For the same reason, restoration is a **bare-metal / GPU-host feature today**:
inside the CUDA container the `basicsr` build needs work that hasn't been done
yet.

GFPGAN runs over each composited frame after MuseTalk has blended its generated
mouth back in, so it sees a complete face to detect.

**It is off by default, deliberately.** Restoration runs *per frame*, so it
trades FPS for sharpness, and whether that trade is worth it depends on your
GPU and how close to real-time you need to stay. A/B it against
`FACE_RESTORE=off` on the same avatar and audio before leaving it on.

Everything about it degrades rather than breaks: missing weights, a broken
`gfpgan` install, CPU-only hardware, or a single frame that fails to restore
all fall back to plain MuseTalk output. Lip-sync is the feature; sharpness is
the nicety.

---

## 🧠 Conversation Memory

The LLM context is a fixed window of the most recent turns (`MAX_CONTEXT_MESSAGES`,
60). Anything older used to be dropped outright, so a long conversation quietly
forgot its own beginning — the avatar would lose your name twenty minutes in.

Turns leaving the window are now folded into a running summary carried in the
system prompt, and persisted to `Conversation.summary` so a browser refresh
doesn't lose it.

```bash
CONVERSATION_MEMORY=true          # default
MEMORY_SUMMARY_MAX_CHARS=1500
```

**A summary rather than embeddings, deliberately.** It costs one LLM call when
the window overflows — roughly once every 30 turns, not once per reply — needs
no vector store or embedding model, and works with every provider the project
supports. Requiring an embeddings API would have broken the "runs fully local
and free with Ollama" path, since Anthropic has no embeddings endpoint and a
local embedding model is another dependency to install and keep working.

The tradeoff is honest: a summary is lossy. It carries the *thread* of a
conversation, not verbatim recall of a detail from an hour ago. Fact-level
retrieval is what RAG would add, and that remains open on the roadmap.

Failure never costs a turn — if summarisation fails, the window truncates
exactly as it did before and the reply proceeds.

---

## 📡 Live Stream (WebRTC, optional)

By default each spoken sentence reaches the browser as its own MP4, played one
after another. It works everywhere, but every sentence boundary is a small
stutter, and each clip is uploaded, fetched and decoded before it can start.

`MEDIA_TRANSPORT=webrtc` replaces that with **one continuous audio and video
stream** per conversation:

- Between sentences the stream shows the avatar's still face, so the picture
  never tears down and there is no gap or flash at a sentence boundary.
- Interrupting is immediate: the server drops what it had queued and the
  stream is back on the idle face in the same instant.
- Clips go straight onto the stream — no upload, no fetch, nothing stored.

It is **off by default** and falls back on its own. A browser that cannot
connect simply keeps receiving clips, and if a stream fails mid-reply the
sentences it had not finished are re-sent as clips, in order — nothing is lost.

```env
MEDIA_TRANSPORT=webrtc
# Add a TURN relay for users behind strict firewalls:
WEBRTC_ICE_SERVERS=[{"urls":["stun:stun.l.google.com:19302"]}]
```

**Before enabling it in production:**

- The backend must be reachable from browsers over **UDP**. A default Docker
  bridge network does not give you that: run the backend container with host
  networking, or put a TURN relay in front. There is no setting that bounds
  the port range.
- Each open conversation encodes video continuously on the CPU — measured at
  roughly a fifth of a core while idle, more while speaking.
- `GET /health` reports `media_transport` and `webrtc_available`; the chat
  header shows "Live stream" when a conversation is actually on it.

In hands-free mode the microphone travels over the same connection, and the
server decides when you have started and finished speaking — see
[Hands-Free Mode](#-hands-free-mode). Push-to-talk and typed messages are
unchanged.

**Frames as they are generated (`LIPSYNC_PROGRESSIVE=true`, optional).** By
default a sentence is lip-synced in full, encoded, and only then put on the
stream. With this on, MuseTalk's frames go onto the stream batch by batch
while the rest of the sentence is still being generated, so the avatar starts
moving after the first batch instead of after the last. It only starts early
when the measured generation speed is comfortably faster than playback
(15% above the frame rate, from the previous sentence) — otherwise it would
run dry mid-word — so on a slow GPU or a CPU it quietly keeps the default
behaviour. `GET /health` reports `lipsync_fps`, the speed it measured.

---

## 🙌 Hands-Free Mode

Tap the **Radio** button next to the mic and just talk — no tap-to-record. The
avatar detects when you start and stop speaking, and speaking over a reply
interrupts it.

How turns are decided (`frontend/lib/vad.ts`):

- **Adaptive threshold.** The detector measures the room's ambient level for
  ~700 ms, then listens for speech a margin above it, and keeps tracking the
  floor while nobody is talking. A fixed threshold works at a desk and fails
  in a cafe.
- **Pause tolerance.** A turn ends after ~900 ms of continuous silence, so
  "I think… maybe we should" stays one turn instead of three.
- **Noise rejection.** Anything shorter than ~300 ms is discarded rather than
  sent, so a cough or a door doesn't cost an STT call and an LLM turn.
- **Echo cancellation** is requested on the mic. Without it the open mic hears
  the avatar through the speakers and the session talks to itself.

The detector is pure — it takes `(level, timestamp)` samples and returns turn
boundaries — so its timing logic can be exercised against a synthetic trace
without a browser or a microphone.

### On the live stream: the server decides turns

A loudness threshold cannot tell a finished thought from a pause for breath.
When a conversation is on the [live stream](#-live-stream-webrtc-optional),
hands-free sends the microphone up the same WebRTC connection instead, and the
**server** decides turns with two models from the
[Pipecat](https://github.com/pipecat-ai/pipecat) framework:

- **Silero VAD** detects speech starting and stopping, frame by frame.
- **Smart Turn** is asked at each pause whether the sentence sounds finished.
  A complete sentence is answered at once; a pause mid-sentence is waited out
  (up to `TURN_MAX_WAIT_SECS`), and if you carry on it stays one turn.

Speaking over the avatar interrupts it — the server does that itself, and
raises its detection threshold while the avatar is talking so its own voice
is not mistaken for yours. Short answers ("yes", "no") count as turns.

Both models run on CPU (well under a millisecond per audio frame for the
detector, about a tenth of a second per end-of-turn decision). The microphone
is processed only while hands-free is on; nothing is listened to, buffered or
transcribed otherwise. If the stream drops, hands-free carries on with the
browser-side detector above without you doing anything.

```env
VOICE_TURN_DETECTION=smart   # smart | vad (silence timeout only) | off (browser-side)
TURN_MAX_WAIT_SECS=3.0
STT_PARTIALS=auto            # running transcript while you speak (auto = on a GPU)
```

### Streaming speech-to-text (optional)

Whisper transcribes an utterance only after it has ended, so the transcript —
and therefore the reply — starts late, and a "running" transcript means
re-transcribing everything said so far. A streaming recognizer consumes the
audio as it arrives instead.

```bash
bash scripts/setup_streaming_stt.sh     # downloads the model (475 MB)
```

```env
STT_STREAMING=sherpa
```

This runs NVIDIA's Nemotron streaming model through
[sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx), on CPU. Measured on a
4-core laptop: the first words appear about **0.6 s** after you start
speaking, and the final transcript is ready about **0.2 s** after you stop
(Whisper `small` on the same machine: 1.5 s after you stop, and no running
transcript). It applies to hands-free on the live stream.

It is used for English, Spanish, French, Italian, Portuguese, Dutch, German,
Turkish, Russian, Arabic, Hindi, Japanese, Korean, Vietnamese and Ukrainian;
other languages, and any utterance it cannot handle, go to Whisper
automatically. The model takes about 630 MB of memory, and all decoding shares
one thread, so under several simultaneous speakers some utterances fall back
to Whisper rather than queue.

---

## 🎤 Voice Cloning

Powered by [Chatterbox Multilingual](https://github.com/resemble-ai/chatterbox) (Resemble AI) — zero-shot voice cloning from a 10-second sample, in 23 languages.

1. Go to **Voice** tab → **Clone Voice**
2. Record 10–60 s of clear speech (or upload a WAV/MP3/WebM)
3. Name it → **Clone** → select it for your session

**In the default install the cloned voice is saved but not heard:** replies use
a stock voice, and the app tells you so. Hearing it needs Chatterbox, which is
a separate choice:

> **One install does lip-sync or cloned voices, not both.** Chatterbox pins
> `torch==2.6.0` / `transformers==5.2.0` / `librosa==0.11.0`, while the
> MuseTalk lip-sync pipeline needs torch 2.2 / transformers 4.37, and the
> backend loads both from its own Python environment. So Chatterbox is not in
> `requirements.txt` or in the Docker image, and installing it into a second
> virtualenv has no effect.

| | Lip-sync video | Cloned voices |
|---|---|---|
| Default install, Docker images, AWS deploy | ✅ MuseTalk | ❌ stock voice |
| Backend with Chatterbox added | ❌ still image + voice | ✅ |

To have cloned voices, follow [Option B](#option-b--manual-development), then
replace the packages in that backend environment (MuseTalk stops working in it):

```bash
cd backend
source venv/bin/activate
pip install -r requirements-tts.txt
pip install torchvision==0.21.0    # the version that matches torch 2.6
```

and set in `.env`, then restart the backend:

```env
TTS_PROVIDER=chatterbox
AVATAR_ENGINE=simple
```

pip will warn that these versions differ from `requirements.txt`; that is the
conflict described above. This combination is not covered by the automated
tests. A GPU is strongly recommended.

Without Chatterbox nothing breaks: speech comes from **edge-tts** (free
Microsoft neural voices, CPU-only, needs the network) and then gTTS.

**A local voice with no network: `TTS_PROVIDER=supertonic`.** Edge TTS is an
unofficial Microsoft endpoint: it needs the network and could stop working.
[Supertonic](https://huggingface.co/Supertone/supertonic-3) runs on your own
CPU instead — about four times faster than real time on a laptop — and covers
18 of the 23 languages (Hebrew, Malay, Norwegian, Swahili and Chinese fall
through to Edge TTS). It does not clone voices. Two things to know before
shipping it: its weights (about 400 MB, downloaded on first use) are licensed
**BigScience OpenRAIL-M**, which carries use restrictions you must pass on to
your users, and its upstream repository was archived in September 2026, so it
will not receive fixes. That is why it is optional rather than the default.

```bash
# REST API
curl -X POST http://localhost:8000/api/v1/voices/clone \
  -F "audio=@my_voice.wav" -F "name=My Voice" -F "language=en"
```

---

## 📡 API Reference

### Authentication

```bash
POST /api/v1/users/register   { "email": "...", "username": "...", "password": "..." }
POST /api/v1/users/login      form: username=<email> password=... → { "access_token": "..." }
POST /api/v1/users/guest      (no body)                         → { "access_token": "..." }
POST /api/v1/users/refresh    guests only; renews the token     → { "access_token": "..." }
POST /api/v1/users/logout     clears the httpOnly auth cookie

# Every resource route requires an identity — pass the bearer token:
Authorization: Bearer <access_token>
# ...or rely on the httpOnly cookie that /login and /guest set for browsers.
```

`/guest` backs the UI's **Continue as Guest** button. It creates a real but
anonymous account, so a guest's avatars and transcripts are scoped to them
alone — guests never share data with each other. Guest accounts have no
usable password (they are reachable only via the token above, which
`/refresh` renews for as long as the app is in use) and are deleted after
`GUEST_RETENTION_HOURS` of inactivity by the `cleanup_guest_accounts` task.
Set `GUEST_ACCOUNTS_ENABLED=false` to require sign-up.

Registration rules: passwords are 8–128 characters, usernames are 3–39
characters of `[A-Za-z0-9_-]` (must start and end alphanumeric), and email
addresses are normalised to lower case so `User@x.com` and `user@x.com` are
the same account.

### Avatars

```
POST   /api/v1/avatars/upload        Upload photo (multipart: file + name)
                                     limits: MAX_UPLOAD_SIZE (413 if over),
                                     ALLOWED_EXTENSIONS, name ≤ 200 chars
GET    /api/v1/avatars/              List avatars
DELETE /api/v1/avatars/{id}          Delete avatar
PUT    /api/v1/avatars/{id}/voice    Assign voice to avatar
PUT    /api/v1/avatars/{id}/motion   Make it move (multipart: listening + talking clips)
DELETE /api/v1/avatars/{id}/motion   Back to the still picture
```

### Sessions & Messages

```
POST   /api/v1/sessions/create       { "avatar_id": "..." }
POST   /api/v1/sessions/{id}/end
GET    /api/v1/messages/session/{id}
```

### WebSocket

```
WS  /ws/session/{session_id}
```

**Client → Server:**
```json
{ "type": "text",         "text": "Hello!" }
{ "type": "audio",        "audio": "<base64-webm>" }
{ "type": "stop" }                                  // barge-in: cancel the in-flight reply
{ "type": "set_voice",    "voice_id": "<uuid>" }    // attach a cloned voice (owner-checked)
{ "type": "set_language", "language": "es" }
{ "type": "ping" }
```

**Server → Client:**
```json
{ "type": "token",            "token": "Hel" }       // live LLM stream
{ "type": "transcription",    "text": "Hello!" }
{ "type": "message",          "content": "Hi!", "role": "assistant" }
{ "type": "video_chunk_start","total_chunks": -1 }   // -1 = streaming, total unknown
{ "type": "video_chunk",      "chunk_index": 0, "video_url": "...", "text": "Hi!" }
{ "type": "video_chunk_end",  "sent_chunks": 3 }
{ "type": "status",           "message": "Animating…", "stage": "animation" }
{ "type": "tts_fallback",     "engine": "edge-tts", "voice_cloned": false, "message": "…" }
{ "type": "interrupted",      "message": "Previous response interrupted" }
{ "type": "error",            "message": "Something went wrong" }
```

---

## ⚙️ Configuration

Key `.env` variables:

```bash
# LLM
LLM_PROVIDER=anthropic            # anthropic | openai | ollama (local & free)
LLM_MODEL=claude-sonnet-5-5       # or gpt-6-luna · llama3.1 · qwen2.5 …
ANTHROPIC_API_KEY=sk-ant-...
OPENAI_BASE_URL=                  # e.g. http://localhost:11434/v1 for Ollama / vLLM / LM Studio

# Avatar engine
AVATAR_ENGINE=musetalk            # musetalk (default) | flashhead | liveavatar (48GB+) | simple (CPU)
MUSETALK_PATH=models/MuseTalk

# TTS — automatic fallback chain: chatterbox → edge-tts → gtts
# chatterbox is not installed by default (see "Voice Cloning"); without it
# this transparently uses edge-tts.
TTS_PROVIDER=chatterbox           # chatterbox | edge | gtts | supertonic (local)

# STT
WHISPER_MODEL=large-v3-turbo      # tiny | base | small | medium | large-v3 | large-v3-turbo

# Storage
USE_LOCAL_STORAGE=true            # false → AWS S3 (+ presigned URLs / CloudFront)
S3_BUCKET_NAME=...

# Auth — both required: random, different, at least 32 characters
SECRET_KEY=
JWT_SECRET_KEY=
JWT_EXPIRATION_HOURS=24
```

Fill in the two keys with a command, not by hand. It writes a random value for
each and leaves keys you have already set alone:

```bash
bash scripts/generate_secrets.sh             # .env
bash scripts/generate_secrets.sh .env.prod   # production
```

Commands do not run inside a `.env` file: a line such as `SECRET_KEY=$(...)`
is taken literally, and the app refuses it.

---

## 🛠️ Tech Stack

### Frontend
| Library | Purpose |
|---|---|
| Next.js 16 + React 18 | App framework |
| TypeScript 5 | Type safety |
| Tailwind CSS | Styling |
| Zustand | Global state |

### Backend
| Library | Purpose |
|---|---|
| FastAPI | Async REST API + WebSocket |
| SQLAlchemy 2 (async) | ORM with asyncpg |
| PostgreSQL 15 | Primary database |
| Alembic | Migrations |
| Redis 7 | Cache + Celery broker |
| Celery | Background tasks |

### AI / ML
| Model | Purpose |
|---|---|
| Claude / GPT-6 / Ollama (local) | LLM conversation |
| Whisper (`faster-whisper`) | Speech-to-text |
| Edge TTS → gTTS | Default voices: free, no GPU |
| Chatterbox Multilingual (Resemble AI) | Optional: zero-shot voice cloning, 23 languages (without MuseTalk) |
| MuseTalk V1.5 | Photorealistic lip-sync (30 FPS on GPU) |

---

## 🧪 Running Tests

```bash
cd backend
pytest -v                           # all tests
pytest tests/test_health.py         # single module
pytest --cov=app --cov-report=html  # HTML coverage
```

---

## 📰 What's New

- **2027-01** — first tagged release, v1.0.0 · moving avatars with gestures · a faster MuseTalk worker · GPT-6 support
- **2026-12** — server-side voice turns with streaming speech-to-text · lip-sync shown while it is still rendering · SoulX-FlashHead engine (optional) · hardened media uploads
- **2026-06** — Edge-TTS neural fallback chain · local LLMs via Ollama/vLLM · demo avatar seeding · prebuilt GHCR images · cascade-delete + WebM-STT + 429 fixes · SEO/metadata pass
- **2026-05** — httpOnly-cookie auth (XSS-safe) · conversation resume from history · end-to-end WebSocket tests · perf indexes (migration 0002)
- **2026-03** — Chatterbox Multilingual replaces XTTS v2 (23 languages) · MuseTalk persistent worker (models load once) · barge-in interruption · live token streaming

---

## 🗺️ Roadmap

- [x] **Streaming LLM** — TTS + lip-sync start before the LLM finishes (token-by-token) ✅
- [x] **Barge-in** — interrupt the avatar mid-reply by speaking ✅
- [x] **Local LLMs** — Ollama / vLLM / LM Studio via OpenAI-compatible API ✅
- [x] **Hands-free mode** — VAD-driven always-listening with auto end-of-turn (no tap-to-record) ✅
- [x] **WebRTC delivery** — one continuous audio/video stream instead of chunked MP4 (opt-in: `MEDIA_TRANSPORT=webrtc`)
- [x] **WebRTC microphone + semantic turn detection** — hands-free audio on the same connection; Silero VAD + Smart Turn decide turns on the server
- [x] **Streaming speech-to-text** — words appear as you speak; final transcript ~0.2 s after you stop (opt-in: `STT_STREAMING=sherpa`)
- [x] **Progressive lip-sync** — frames reach the stream as they are generated (opt-in: `LIPSYNC_PROGRESSIVE=true`; needs a GPU faster than real time)
- [ ] **Wav2Lip engine** — lighter lip-sync option for weaker GPUs
- [ ] **Emotion-driven animation** — detected emotion changes facial expression
- [ ] **Embeddable widget** — drop a talking avatar into any website with 3 lines of JS
- [x] **Long-term memory** — rolling summary carries context past the window ✅ *(RAG + vector DB still open for fact-level recall)*
- [ ] **UI i18n** — the pipeline speaks 23 languages; the UI should too

---

## ❓ FAQ

<details>
<summary><strong>Do I need a GPU?</strong></summary>

No — everything runs on CPU. MuseTalk takes 30–90 s/sentence on CPU (the `simple` engine is instant). For real-time lip-sync, use an AWS `g5.xlarge` (~$0.30/hr spot) or any 16 GB+ NVIDIA card.
</details>

<details>
<summary><strong>Can I run it with no API key, fully offline?</strong></summary>

Yes, with two settings. Set `LLM_PROVIDER=ollama` and `LLM_MODEL=llama3.1`, and run [Ollama](https://ollama.com) (`ollama run llama3.1`): no API key is needed. (With the backend in Docker, also set `OPENAI_BASE_URL` to an address the container can reach, such as `http://host.docker.internal:11434/v1` on Docker Desktop.)

The default voice, Edge TTS, still uses the network. For speech on your own machine set `TTS_PROVIDER=supertonic` as well (18 of the 23 languages). Whisper and MuseTalk already run locally. The models are downloaded the first time each is used, so start once while online.
</details>

<details>
<summary><strong>How do I get something to talk to quickly?</strong></summary>

Run the demo script from the [Quick Start](#-quick-start). It creates three demo avatars (AI-generated faces, distinct personalities) in a new account and prints the email and password to sign in with.
</details>

<details>
<summary><strong>How do I get MuseTalk models?</strong></summary>

Run `bash scripts/setup_musetalk.sh` — downloads ~9 GB of models automatically.
</details>

<details>
<summary><strong>Why does the first response take longer?</strong></summary>

The MuseTalk persistent worker loads all models into GPU VRAM on the first request (~60 s on GPU, ~5 min on CPU). Subsequent requests reuse the loaded models.
</details>

<details>
<summary><strong>What happens if the TTS model can't load?</strong></summary>

The pipeline degrades gracefully: chatterbox (if installed) → **edge-tts** (free Microsoft neural voices) → gTTS. The UI shows a one-time notice when a cloned voice couldn't be applied.
</details>

<details>
<summary><strong>What avatar photo works best?</strong></summary>

A clear, well-lit frontal face photo (JPEG/PNG/WebP). Avoid sunglasses or heavy occlusion.
</details>

---

## 🤝 Contributing

Contributions welcome! Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a PR.

Found a security problem? Please report it privately: see [SECURITY.md](SECURITY.md).

```bash
git clone https://github.com/PunithVT/ai-avatar-system.git
git checkout -b feat/my-feature
# make changes + tests
git commit -m "feat(backend): add my feature"
git push origin feat/my-feature
```

---

## 💜 Sponsor

AvatarAI is MIT-licensed and developed in the open. If it saves you time, or
your company is running it in production, sponsoring directly funds the work
that is expensive to do for free:

- **GPU time** for testing the MuseTalk lip-sync pipeline across resolutions
  and hardware
- **Model evaluation** as new TTS and STT releases land, so the defaults stay
  current instead of drifting
- **Maintenance** — dependency and security upkeep, issue triage, and review

<a href="https://github.com/sponsors/PunithVT">
  <img src="https://img.shields.io/badge/Sponsor-GitHub%20Sponsors-ea4aaa?logo=githubsponsors&logoColor=white" alt="Sponsor on GitHub" />
</a>

Not in a position to sponsor? Starring the repo, filing a good bug report, or
writing about what you built with it all genuinely help.

---

## 📄 License

MIT © 2026 — see [LICENSE](LICENSE) for details.

---

<div align="center">

**If AvatarAI saves you time or inspires your project, please ⭐ star the repo.**

<a href="https://github.com/PunithVT/ai-avatar-system/stargazers">
  <img src="https://img.shields.io/github/stars/PunithVT/ai-avatar-system?style=social" alt="GitHub stars"/>
</a>

<br/><br/>

<a href="https://star-history.com/#PunithVT/ai-avatar-system&Date">
  <img src="https://api.star-history.com/svg?repos=PunithVT/ai-avatar-system&type=Date" width="600" alt="Star History Chart" />
</a>

<br/><br/>

<sub>Built with FastAPI · Next.js · MuseTalk V1.5 · Chatterbox · Whisper · Claude AI</sub>

</div>
