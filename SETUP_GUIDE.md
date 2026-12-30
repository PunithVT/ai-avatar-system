# 🎬 AI Avatar System - Complete Setup Guide

## 📋 Prerequisites

### To run it on your computer
- **Docker** with **Docker Compose** v2 (`docker compose version` should print a version)
- **Git**
- **One LLM**: an **Anthropic API key**, or an **OpenAI API key**, or
  [Ollama](https://ollama.com) for a free local model
- An NVIDIA GPU is optional. Without one everything still works, but lip-sync is slow.

Only for the manual installation (without Docker): **Python** 3.11+,
**Node.js** 20.9+, **FFmpeg**, PostgreSQL and Redis.

### Only for deploying to AWS
- An AWS account and the **AWS CLI**, configured with credentials
- **Terraform**, for the ECS path below

---

## 🚀 Quick Start (Local Development)

### Step 1: Get the code

```bash
git clone https://github.com/PunithVT/ai-avatar-system.git
cd ai-avatar-system
```

### Step 2: Create your settings file

```bash
cp .env.example .env
bash scripts/generate_secrets.sh
```

The second command writes a random `SECRET_KEY` and `JWT_SECRET_KEY` into
`.env`. Both are required: the backend refuses to start with the placeholders
from `.env.example`. (On Windows, run these commands in Git Bash or WSL.)

Then open `.env` in an editor and set your API key. Nothing else has to change:

```env
ANTHROPIC_API_KEY=sk-ant-...
```

To use OpenAI or Ollama instead, see [LLM Configuration](#llm-configuration).
AWS credentials are not needed: files are stored on your own disk by default.

### Step 3: Start the services

```bash
# Start everything (the first time, this builds the images and takes a while)
docker compose up -d

# Check that the services are running
docker compose ps

# Read the logs (Ctrl+C to stop reading)
docker compose logs -f
```

Or run `./start.sh`, which does steps 2 and 3, waits until the app answers, and
shows the backend's log if it does not start.

### Step 4: Access Application

- **Frontend**: http://localhost:3000
- **Backend API**: http://localhost:8000
- **API Documentation**: http://localhost:8000/docs
- **Celery Flower**: http://localhost:5555

To start with three ready-made avatars, run the demo script. It prints an email
and a password; sign in with those to see the avatars.

```bash
docker compose exec -T backend python - < scripts/seed_demo.py
```

---

## 📦 Installation Methods

### Method 1: Docker (Recommended)

```bash
# Build and start
docker compose up --build -d

# Stop
docker compose down

# Stop and DELETE the database and other stored data
docker compose down -v
```

### Method 2: Manual Installation

#### Backend Setup

Do Step 1 and Step 2 of the Quick Start first (the code and `.env`). PostgreSQL and
Redis have to be running; to run only those two in Docker:

```bash
docker compose up -d postgres redis
```

```bash
cd backend

# Create virtual environment
python -m venv venv

# Activate virtual environment
# Windows:
venv\Scripts\activate
# Linux/Mac:
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Run migrations
alembic upgrade head

# Start server
uvicorn main:app --reload --port 8000
```

#### Frontend Setup

```bash
cd frontend

# Install dependencies
npm install

# Start development server
npm run dev
```

---

## 🏗️ AWS Deployment

### Step 1: Setup AWS Infrastructure

```bash
# Initialize Terraform
cd infrastructure
terraform init

# Create terraform.tfvars
cat > terraform.tfvars <<EOF
aws_region      = "us-east-1"
environment     = "production"
s3_bucket_name  = "my-avatar-system-storage"
db_password     = "choose-a-strong-password"
jwt_secret_key  = "$(openssl rand -hex 32)"
secret_key      = "$(openssl rand -hex 32)"
EOF

# Plan deployment
terraform plan -out=tfplan

# Apply infrastructure
terraform apply tfplan
```

**What this creates:** VPC, RDS Postgres, ElastiCache Redis, S3 + CloudFront,
ALB, ECR repositories, and a GPU-backed ECS cluster (EC2 Auto Scaling group —
**not Fargate, which has no GPU support** and so cannot run MuseTalk).

Required variables with no default: `s3_bucket_name`, `db_password`,
`jwt_secret_key`, `secret_key`. The last two must be at least 32 characters —
the application refuses to start otherwise.

### Step 2: Deploy Application

```bash
chmod +x deploy.sh
./deploy.sh production
```

This builds both images, pushes them to ECR, applies the Terraform, then rolls
the ECS services onto the new images and waits for them to stabilise. Expect
the first run to take a while: the backend cold start downloads ~9 GB of
MuseTalk weights.

When it finishes it prints the application URL (the ALB DNS name).

> **Before real use, put TLS in front of it.** The listener created here is
> HTTP:80. Production config sets `AUTH_COOKIE_SECURE=true`, which means the
> auth cookie will not be sent over plain HTTP — so logins will not persist
> until you add an ACM certificate and an HTTPS listener, or front the ALB
> with CloudFront.

> **Cost.** A `g5.xlarge` on demand, plus RDS, ElastiCache, ALB and a NAT
> gateway, is meaningfully more than the single-VM path in the README. If you
> only need one box, `scripts/deploy-aws.sh` on a GPU instance is far cheaper.

### Step 3: Setup DNS (Optional)

1. Go to Route53 in the AWS Console
2. Create a hosted zone for your domain
3. Create an **A (alias) record pointing at the ALB** — not at CloudFront.
   CloudFront here fronts the S3 media bucket; the application is served by the
   load balancer.
4. Request an ACM certificate for the domain and attach it to a new HTTPS
   listener on the ALB, then set `cors_origins = "https://yourdomain.com"` in
   `terraform.tfvars` and re-apply.
4. Update nameservers at your domain registrar

---

## 🔧 Configuration

After changing `.env`, run `docker compose up -d` to apply it. (`docker compose
restart` keeps the old settings.)

### Avatar Engine Options

**MuseTalk** (default, lip-sync; download its models once with
`bash scripts/setup_musetalk.sh`):
```env
AVATAR_ENGINE=musetalk
AVATAR_RESOLUTION=512
```

**LiveAvatar** (higher fidelity, minutes per reply, needs 48 GB of GPU memory;
see the README):
```env
AVATAR_ENGINE=liveavatar
```

**Simple** (Fastest, static + audio):
```env
AVATAR_ENGINE=simple
```

### LLM Configuration

**Use Claude (Recommended)**:
```env
LLM_PROVIDER=anthropic
LLM_MODEL=claude-sonnet-5-5
ANTHROPIC_API_KEY=your_key_here
```

**Use OpenAI**:
```env
LLM_PROVIDER=openai
LLM_MODEL=gpt-4o
OPENAI_API_KEY=your_key_here
```

**Use a local model** (install [Ollama](https://ollama.com), then `ollama pull llama3.1`):
```env
LLM_PROVIDER=ollama
LLM_MODEL=llama3.1
# Only when the backend runs in Docker Desktop: Ollama is on your computer,
# not inside the container.
OPENAI_BASE_URL=http://host.docker.internal:11434/v1
```

### STT/TTS Configuration

**Whisper (STT)**:
```env
STT_PROVIDER=whisper
WHISPER_MODEL=base  # tiny, base, small, medium, large-v3, large-v3-turbo
```

**Edge TTS** (free online voices; what the default install speaks with):
```env
TTS_PROVIDER=edge
```

**Supertonic** (local voices, no network needed after the first download):
```env
TTS_PROVIDER=supertonic
```

**Chatterbox** (cloned voices) cannot be used in the same install as MuseTalk
lip-sync. See "Voice Cloning" in the README before choosing it.

---

## 📊 Monitoring & Maintenance

### View Logs

```bash
# All services
docker compose logs -f

# Specific service
docker compose logs -f backend

# Last 100 lines
docker compose logs --tail=100 backend
```

### Database Management

```bash
# Access PostgreSQL
docker compose exec postgres psql -U avatar_user -d avatar_db

# Backup database
docker compose exec -T postgres pg_dump -U avatar_user avatar_db > backup.sql

# Restore database
docker compose exec -T postgres psql -U avatar_user avatar_db < backup.sql
```

### Redis Management

```bash
# Access Redis CLI
docker compose exec redis redis-cli

# Clear cache
docker compose exec redis redis-cli FLUSHALL
```

### Celery Tasks

The Celery Flower dashboard is at http://localhost:5555 (development only).

```bash
# Restart worker
docker compose restart celery-worker
```

---

## 🧪 Testing

### Backend Tests

```bash
cd backend

# Run all tests
pytest

# Run with coverage
pytest --cov=app tests/

# Run specific test
pytest tests/test_avatars.py -v
```

### Frontend Tests

```bash
cd frontend

# Run tests
npm test
```

---

## 🔐 Security Best Practices

1. **Environment Variables**
   - Never commit `.env` file
   - Use AWS Secrets Manager for production
   - Rotate API keys regularly

2. **Database**
   - Use strong passwords
   - Enable SSL connections
   - Regular backups

3. **API**
   - Enable rate limiting
   - Use JWT authentication
   - HTTPS only in production

4. **S3**
   - Enable bucket versioning
   - Use presigned URLs for sensitive content
   - Enable CloudFront for CDN

---

## 🐛 Troubleshooting

### Common Issues

**Problem**: Database connection error
```bash
# Solution: Check PostgreSQL is running
docker compose ps postgres
docker compose logs postgres
```

**Problem**: The backend keeps restarting, and its log says `SECRET_KEY` or
`JWT_SECRET_KEY` "is still a placeholder" or "must be at least 32 characters"
```bash
# Solution: Generate the keys, then start again
bash scripts/generate_secrets.sh
docker compose up -d
```
A key you typed yourself that is too short is not replaced. Empty it in `.env`
(for example `SECRET_KEY=`) and run the same commands.

**Problem**: `could not select device driver "nvidia"`
```bash
# Solution: This computer has no usable NVIDIA GPU. Start without the GPU file:
docker compose -f docker-compose.yml -f docker-compose.override.yml up -d
# and remove any COMPOSE_FILE line from .env
```

**Problem**: GPU not detected
```bash
# Solution: Install the NVIDIA Container Toolkit
# https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html
# then start with the GPU file (see "Enable GPU acceleration" below)
```

**Problem**: Out of memory
```bash
# Solution: Increase Docker memory limit
# Docker Desktop > Settings > Resources > Memory
```

**Problem**: S3 upload fails
```bash
# Solution: Check AWS credentials
aws s3 ls
aws sts get-caller-identity
```

**Problem**: Avatar generation is slow
```bash
# Solution: 
# 1. Use GPU if available
# 2. Reduce AVATAR_RESOLUTION
# 3. Use "simple" avatar engine for faster results
```

---

## 📈 Performance Optimization

### Backend Optimization

1. **Enable GPU acceleration** (development)

   The default setup runs on the CPU. With an NVIDIA driver and the NVIDIA
   Container Toolkit installed, add the GPU file:

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.override.yml -f docker-compose.gpu.yml up -d
   ```

   To make this the default for `docker compose` and `./start.sh`, add this line
   to `.env` (on Windows, separate the names with `;`):

   ```env
   COMPOSE_FILE=docker-compose.yml:docker-compose.override.yml:docker-compose.gpu.yml
   ```

   The production file already uses the GPU; nothing needs adding there.

2. **Keep one server worker per GPU**

   Do not raise `UVICORN_WORKERS` above 1. Each worker process loads its own
   speech models and starts its own lip-sync process, and live sessions are
   held in the process — more workers means several copies of the models
   competing for one GPU and sessions that cannot find each other. The server
   is async, so one process already serves many conversations. To scale, run
   more backend containers (one per GPU) behind the load balancer.

   Set `PRELOAD_MODELS=true` so the models load at startup, not on the first turn.

3. **Enable caching**
   - Use Redis for session data
   - Enable avatar video caching in database

### Frontend Optimization

1. **Enable Next.js image optimization**
2. **Use CDN for static assets**
3. **Enable compression**

### Database Optimization

1. **Add indexes**
   ```sql
   CREATE INDEX idx_avatar_user_id ON avatars(user_id);
   CREATE INDEX idx_session_avatar_id ON sessions(avatar_id);
   ```

2. **Connection pooling**
   ```python
   # In config.py
   pool_size=10
   max_overflow=20
   ```

---

## 📚 API Documentation

### Upload Avatar
```http
POST /api/v1/avatars/upload
Content-Type: multipart/form-data

name: "My Avatar"
file: [image file]
```

### Create Session
```http
POST /api/v1/sessions/create
Content-Type: application/json

{
  "avatar_id": "xxx-xxx-xxx",
  "settings": {}
}
```

### WebSocket Connection
```javascript
const ws = new WebSocket('ws://localhost:8000/ws/session/{session_id}')

// Send text message
ws.send(JSON.stringify({
  type: 'text',
  text: 'Hello!'
}))

// Send audio
ws.send(JSON.stringify({
  type: 'audio',
  audio: base64AudioData
}))
```

---

## 🤝 Support

### Get Help

1. Read the [README](README.md)
2. Open an issue: https://github.com/PunithVT/ai-avatar-system/issues

### Contributing

Contributions are welcome! Please read CONTRIBUTING.md for guidelines.

---

## 📄 License

MIT License - See LICENSE file for details

---

**Built with ❤️ for production use**
