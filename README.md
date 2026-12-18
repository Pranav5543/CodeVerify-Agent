# CodeVerify Agent

**Autonomous AI code reviewer with test-verified bug fixes.** It proves every bug with a failing test before reporting it.

Most AI reviewers give opinions. CodeVerify Agent reports a bug only when it can write a test that
**fails on the current code**. It calls a bug fixed only when its patch makes that test **pass 3 out of 3
times** and **doesn't break any existing test**. All code runs in a sandbox with no internet access.

- **Live demo:** _add your Vercel link here_
- **Language support:** Python repos that use pytest

---

## How it works

```mermaid
flowchart LR
    A[GitHub repo URL] --> B[Index the repo<br/>code map, linters, git history]
    B --> C[Rank risky functions<br/>with a reason for every score]
    C --> D[Review<br/>LLM looks for bugs]
    D --> E[Prove<br/>write a test that fails]
    E --> F[Skeptic judge<br/>is this a real bug?]
    F --> G[Fix<br/>small search/replace patch]
    G --> H[Verify<br/>proof passes 3/3, no regressions]
    H --> I[Dashboard<br/>finding, test, diff, trace]
```

At each step, weak findings are filtered out. A bug is never shown as **Fixed** unless a test
backs it up.

### Fix a specific GitHub issue

Paste an **issue link** instead of a repo link (for example
`https://github.com/owner/repo/issues/123`). The agent reads the issue and its comments, finds the
functions it names, writes a test that reproduces the reported bug, then fixes it and verifies the fix
the same way: the test passes 3 out of 3 times and the repo's own tests still pass. If it cannot
reproduce the bug, it says so instead of guessing.

### What each result means

| Status               | Meaning                                                                             |
| -------------------- | ----------------------------------------------------------------------------------- |
| **Fixed**      | Bug proven by a failing test, and the patch passes that test with no regressions    |
| **Unverified** | Bug proven and the patch passes, but the repo had no tests to check for regressions |
| **Proven**     | Bug proven by a failing test, but no patch passed verification                      |
| **Suggestion** | Possible issue that couldn't be proven with a reliable test                         |
| **Rejected**   | The skeptic judge found the code is working as intended                             |

---

## Architecture

```mermaid
flowchart TD
    UI[Dashboard<br/>Next.js on Vercel] -->|HTTPS| API[API<br/>FastAPI]
    API --> Q[(Redis queue)]
    Q --> W[Worker<br/>agent pipeline]
    W --> SB[Docker sandbox<br/>no network, CPU and memory limits]
    W --> LLM[LLM router<br/>free Groq models with fallback]
    API --> DB[(Postgres<br/>Neon)]
    W --> DB
```

The API, worker, Redis and sandbox run on one free Oracle Cloud VM. The dashboard runs on Vercel and
the database on Neon. The whole setup costs ₹0.

---

## Run it locally (Windows with WSL, Linux or macOS)

### What you need

- Python 3.11 or newer
- Node.js 20 or newer
- Git
- A free Groq API key from [console.groq.com](https://console.groq.com)

### 1. Get the code

```bash
git clone https://github.com/Pranav5543/codeverify-agent.git
cd codeverify-agent
```

### 2. Set up the backend

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

### 3. Create `backend/.env`

Make a file called `.env` inside the `backend` folder and paste this in. Replace `YOUR_KEY` with your
Groq key, and `yourname` with your Linux username.

```env
ENV=dev
DATA_DIR=/home/yourname/codeverify-data
DATABASE_URL=sqlite:////home/yourname/codeverify-data/codeverify.db
QUEUE_MODE=inline
SANDBOX_BACKEND=local
CORS_ORIGINS=http://localhost:3000
ADMIN_TOKEN=any-secret-text

GROQ_API_KEY=YOUR_KEY
LLM_FAST_MODELS=groq/openai/gpt-oss-120b,groq/qwen/qwen3.8-27b,groq/openai/gpt-oss-20b
LLM_STRONG_MODELS=groq/openai/gpt-oss-120b,groq/qwen/qwen3.8-27b
```

Then create the data folder (the database tables are created automatically on first start):

```bash
mkdir -p ~/codeverify-data
```

### 4. Start the API (terminal 1)

```bash
cd backend
source .venv/bin/activate
uvicorn app.api.main:app --host 0.0.0.0 --port 8000
```

Check it: open http://localhost:8000/api/health in your browser.

### 5. Start the dashboard (terminal 2)

```bash
cd frontend
npm install
NEXT_PUBLIC_API_URL=http://localhost:8000 npm run dev
```

Open **http://localhost:3000**, paste a GitHub repo URL (for example
`https://github.com/pallets/click`) and start a scan.

> **Tip:** Free Groq keys have rate limits. Start with a small scan (5 functions). If the log shows
> `waiting 90s` again and again, you've used up the day's limit, so try again tomorrow.

---

## Command-line usage

Run these from the `backend` folder with the virtual environment active.

```bash
# Scan a repo
python -m app.cli scan https://github.com/pallets/click --max 5

# Measure accuracy on real bugs that maintainers fixed
python -m app.cli eval --repos https://github.com/pallets/click --since 2025-06-01 --cases 3

# Run the test suite
pytest -q
```

### How accuracy is measured

The eval replays **real bug-fix commits** made after a cut-off date, so the model can't have memorised
the fix. CodeVerify Agent works on the buggy version without seeing the maintainers' tests. Its patch is
then graded by those hidden tests.

---

## Deploy for free

See **[docs/DEPLOY.md](docs/DEPLOY.md)** for step-by-step instructions:

1. **Neon:** free Postgres database
2. **Oracle Cloud Always Free VM:** API, worker, Redis and sandbox with one `docker compose up`
3. **Vercel:** dashboard

---

## Project structure

```
codeverify-agent/
├── backend/
│   ├── app/
│   │   ├── api/        # FastAPI routes
│   │   ├── agent/      # review, prove, judge, fix, verify
│   │   ├── indexer/    # code map, linters, git history, risk ranking
│   │   ├── sandbox/    # Docker and local sandboxes, test runner
│   │   ├── llm/        # model router with retries and fallback
│   │   ├── worker/     # scan pipeline and job queue
│   │   ├── eval/       # accuracy harness on real bugs
│   │   └── cli.py      # command-line tool
│   └── tests/
├── frontend/           # Next.js dashboard
├── infra/              # docker-compose, Caddy, sandbox image
└── docs/DEPLOY.md
```

## Tech stack

**Backend:** FastAPI, SQLAlchemy, Alembic, ARQ and Redis, LiteLLM, tree-sitter, Ruff, pytest
**Frontend:** Next.js, Tailwind CSS, TanStack Query, Recharts
**Infrastructure:** Docker, Caddy, GitHub Actions, Oracle Cloud, Neon, Vercel

## Known limits

- Python only, and repos must run with pytest.
- Bugs that depend on business rules usually end up as suggestions.
- Free LLM tiers are rate-limited, so big scans are slow.

## License

MIT
