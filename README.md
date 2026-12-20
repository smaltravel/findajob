# Findajob Project

Welcome to the Findajob project! An AI-powered job search assistant that helps you find and analyze job opportunities.

## Local MVP (recommended)

This is the local-first path: one user, one Mac, Python venv, FastAPI, SQLite, HTMX/Jinja, and OpenRouter when you have a key. Docker, Celery, Postgres, and the old frontend remain in the repo for the earlier stack; they are not required to run this slice.

### Create a venv and install

Python 3.12 or newer:

```bash
cd ~/Projects/findajob
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-local.txt
cp .env.example .env
```

Edit `.env` and set `OPENROUTER_API_KEY` if you want automatic CV normalization, CV coach analysis, and optional LLM match notes. `OPENROUTER_MODEL` defaults to `google/gemma-4-26b-a4b-it:free` when unset; a value in `.env` wins. Without a key the app still runs: CV text is saved, you edit the profile blocks yourself, the coach uses a local fallback, and matching uses local metrics only.

### Run locally

```bash
source .venv/bin/activate
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>.

- **Profile**: upload a PDF or DOCX, edit profile blocks that map to `schemas/cv-schema.json` (pencil to edit, check to save), download a PDF composed from that JSON. Total experience is computed from experience dates. After an upload, the saved CV name and path stay visible on the upload field. If upload or OpenRouter normalize fails, click **Upload and extract** again without choosing a new file.
- **Coach**: guided Q&A (one predefined question at a time) to improve work-experience wording and suggest education for missing target-role skills. Apply writes the profile JSON immediately; you can still edit any block afterward. Uses OpenRouter when `OPENROUTER_API_KEY` is set, otherwise a deterministic local fallback. If `OPENROUTER_MODEL` is unset, the default is `google/gemma-4-26b-a4b-it:free`.
- **Shortlist**: fetch BA fixture vacancies, keep (`packet_ready`) or skip, then update tracker status (`new`, `skipped`, `packet_ready`, `applied`, `reject`, `invite`, `ghost`).
- Runtime files live in gitignored `data/` (`findajob.db`, `profile.json`, uploads).

The live Agentur für Arbeit Jobbörse client is not wired yet (`BA_FETCH_MODE=fixture`). Set `BA_FETCH_MODE=live` only after that adapter exists.

### Share with a friend

1. Push this repo (or send a clone) **without** `.env` or `data/`.
2. Your friend creates their own `.venv`, copies `.env.example` to `.env`, and adds their own OpenRouter key.
3. They run the same `uvicorn` command. Each machine keeps its own SQLite profile and tracker.

Do not commit `.venv`, `.env`, or `data/`.

## Repository Structure

```text
findajob/
├── app/                     # Local MVP: FastAPI + Jinja/HTMX + SQLite
├── requirements-local.txt   # Slim deps for the local path
├── .env.example             # OPENROUTER_API_KEY and local settings
├── backend/                 # Earlier FastAPI backend with job processing and AI analysis
│   ├── app/                # Main application code
│   │   ├── core/          # Core functionality (LLM integration, spiders)
│   │   ├── models.py      # Database models
│   │   ├── routes/        # API endpoints
│   │   ├── schemas/       # Pydantic schemas
│   │   └── services/      # Business logic services
│   ├── Dockerfile         # Backend container configuration
│   └── requirements.txt   # Python dependencies
├── frontend/               # Single-page application (HTML/CSS/JS)
│   └── index.html         # Main dashboard interface
├── docker-compose.yml      # Multi-container setup configuration
├── nginx.conf             # Nginx reverse proxy configuration
└── schemas/               # Additional schema definitions
```

## Getting Started

### Prerequisites

1. **Install Docker and Docker Compose** (Required)

   ```bash
   # Ubuntu/Debian
   sudo apt update
   sudo apt install docker.io docker-compose
   
   # macOS
   brew install docker docker-compose
   
   # Windows
   # Download Docker Desktop from https://www.docker.com/products/docker-desktop
   ```

2. **Install VS Code** (Recommended)
   - Download from [https://code.visualstudio.com/](https://code.visualstudio.com/)
   - Install Docker extension for better container management

### Setup Instructions

#### Option 1: Using VS Code (Recommended)

1. **Clone the Repository:**

   ```bash
   git clone https://github.com/smaltravel/findajob.git
   cd findajob
   ```

2. **Open in VS Code:**

   ```bash
   code .
   ```

3. **Start the Application:**
   - Right-click on `docker-compose.yml` in VS Code
   - Select "Docker Compose: Up"
   - Wait for all services to start

#### Option 2: Using Shell Commands

1. **Clone the Repository:**

   ```bash
   git clone https://github.com/smaltravel/findajob.git
   cd findajob
   ```

2. **Start the Application:**

   ```bash
   docker-compose up -d
   ```

3. **Check Status:**

   ```bash
   docker-compose ps
   ```

### Accessing the Application

Once all services are running:

- **Frontend Dashboard**: <http://localhost:80>
- **Backend API**: <http://localhost:8000>
- **API Documentation**: <http://localhost:8000/docs>

### Stopping the Application

#### VS Code

- Right-click on `docker-compose.yml`
- Select "Docker Compose: Down"

#### Shell

```bash
docker-compose down
```

## Features

- **AI-Powered Job Analysis**: Intelligent job matching using LLM models
- **Multi-Source Job Scraping**: LinkedIn and other job platforms
- **Smart CV Matching**: Background alignment scoring (0-100%)
- **Cover Letter Generation**: AI-generated personalized cover letters
- **Job Pipeline Management**: Automated job search workflows
- **Modern Web Interface**: Responsive dashboard with real-time updates

## Technology Stack

- **Backend**: FastAPI, Python, PostgreSQL
- **Frontend**: HTML5
- **AI**: Ollama (local) / Google Gemini (cloud)
- **Infrastructure**: Docker, Docker Compose, Nginx
- **Job Scraping**: Custom spiders with API integration

## Contributing

Contributions are welcome! Please follow these guidelines:

1. Fork the repository
2. Create a feature branch (`git checkout -b feature/amazing-feature`)
3. Commit your changes (`git commit -m 'Add amazing feature'`)
4. Push to the branch (`git push origin feature/amazing-feature`)
5. Open a Pull Request

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.
