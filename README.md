# Findajob Project

Welcome to the Findajob project! An AI-powered job search assistant that helps you find and analyze job opportunities.

## Local MVP (recommended)

This is the local-first path: one user, one Mac, Python venv, FastAPI, SQLite, HTMX/Jinja, and Google AI Studio or OpenRouter when you have a key. Docker, Celery, Postgres, and the old frontend remain in the repo for the earlier stack; they are not required to run this slice.

### Create a venv and install

Python 3.12 or newer:

```bash
cd ~/Projects/findajob
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-local.txt
cp .env.example .env
```

Edit `.env` if you want automatic CV normalization, CV coach analysis, and short vacancy summaries on Search.

- Set `GOOGLE_API_KEY` (or `GEMINI_API_KEY`) to use Google AI Studio. `GOOGLE_MODEL` defaults to `gemini-3.5-flash-lite`. You can also set Gemma ids such as `gemma-4-26b-a4b-it` or another Gemini model such as `gemini-helium`. The Coach page can override the provider and model for coach runs only; normalize and scoring keep the env default.
- Set `OPENROUTER_API_KEY` to use OpenRouter. `OPENROUTER_MODEL` defaults to `google/gemma-4-26b-a4b-it:free` when unset; a value in `.env` wins. The Coach picker lists OpenRouter models available to that key, with a free/paid note from the API pricing fields. If the OpenRouter key is missing, the picker says so.
- If a Google key is set, AI Studio is used for normalize and scoring. Otherwise OpenRouter is used. Set `LLM_PROVIDER=google` or `LLM_PROVIDER=openrouter` to force one provider. Coach runs use the provider and model saved on the Coach page.

Without a key the app still runs: CV text is saved, you edit the profile blocks yourself, the coach uses a local fallback, and matching uses local metrics only. If a chosen coach model fails, that run stops and the page shows one line with the provider HTTP status and message. Other failed LLM calls also show the provider HTTP status and message.

### Run locally

```bash
source .venv/bin/activate
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>.

- **Profile**: upload a PDF or DOCX, edit profile blocks that map to `schemas/cv-schema.json` (pencil to edit, check to save), download a PDF composed from that JSON. Experience descriptions are stored as Markdown achievement bullets and rendered on the profile and PDF. Total experience is computed from experience dates. If upload or LLM normalize fails, the error is shown and **Upload and extract** can reuse the last saved CV when no new file is chosen.
- **Coach**: analyzes the current profile JSON first, plus extracted CV text when present. Question 1 proposes 3–5 search directions from the profile; you can multi-select and add your own. Chosen directions are stored on the profile JSON as `search_directions`. Question 2 guesses 1–3 CV problems, with multi-select and a free-form field, knowing later CVs will be composed once per direction. Question 3 asks which language invitation CVs and bios should use (`cv_language`: german, english, or both). Question 4 confirms city, country, and work mode. The coach then suggests ATS-oriented Markdown achievement rewrites (bullets for action, scope, tools, role-fit keywords, and source-backed metrics only) and drafts About versions stored in `bios`: one key per search direction. Profile → About shows exactly those bios. Extra bio keys are dropped. `summary` stays available for the PDF composer and follows the first direction bio when About is saved. Each suggestion shows the current text on the left and the proposed text on the right. Apply writes the right-hand proposal into the profile JSON immediately; you can still edit any block afterward, including each bio on Profile → About. Uses Google AI Studio or OpenRouter when a matching key is set, otherwise a deterministic local fallback. Pick the coach provider and model on the Coach page; the choice is stored locally and does not change the normalize model. Vacancy match scores are algorithmic and do not use the coach model. If the chosen coach model fails, the run stops instead of switching to the local coach.
- **Search**: run every stored profile search direction against the live Agentur für Arbeit Jobbörse, extract vacancy fields with code, normalize each result with the free environment model, store the normalized vacancy in the SQLite `jobs` table, and show results from those stored vacancies. Long directions still search the Jobbörse, with shorter fallback queries if the full phrase returns no hits. The page shows today's saved searches by default and can switch to one calendar day, a period, or all time. A small calendar marks the selected period the way booking sites do: start and end days are filled, and the days between them are highlighted. Dates with saved entries show the count only when that count is greater than 0. Filters choose directions, exclusive match bands (over 90 complete, over 75 to 90 most suitable, over 50 to 75 average, over 0 to 50 low), and vacancy status. The default status filter is new. Skipped vacancies stay hidden unless the status filter is skipped or all statuses. A score of 0 stays out of every band. Each card shows chips for search direction, match band, and current status (`new`, `skipped`, `applied`, `first interview`, `second interview`, `offer received`, `offer accepted`). Skip marks the vacancy skipped. Apply advances that vacancy to the next status and the button then names the following step. The bin button deletes the vacancy, its search entries, and its status record. Search adds each result card as soon as that vacancy is scored and summarized. If a model call fails, the extracted vacancy text is kept. The stylesheet URL includes a version stamp so a normal reload picks up new CSS.
- Runtime files live in gitignored `data/` (`findajob.db`, `profile.json`, uploads).

Search uses the public Jobbörse endpoints `https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs` and `/pc/v4/jobdetails/{base64(refnr)}`. Vacancy pages are `https://www.arbeitsagentur.de/jobsuche/jobdetail/{refnr}`. Set `BA_FETCH_MODE=fixture` only for offline UI work.

### Share with a friend

1. Push this repo (or send a clone) **without** `.env` or `data/`.
2. Your friend creates their own `.venv`, copies `.env.example` to `.env`, and adds their own Google AI Studio or OpenRouter key.
3. They run the same `uvicorn` command. Each machine keeps its own SQLite profile and tracker.

Do not commit `.venv`, `.env`, or `data/`.

## Repository Structure

```text
findajob/
├── app/                     # Local MVP: FastAPI + Jinja/HTMX + SQLite
├── requirements-local.txt   # Slim deps for the local path
├── .env.example             # LLM provider keys and local settings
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
