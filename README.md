# CodeVerify Agent

**An AI code reviewer that proves every bug with a failing test before it reports it, and only calls a bug fixed
when the test passes.**

Most AI reviewers give opinions. CodeVerify Agent reports a bug only when it can write a test that **fails on the
current code**. It calls a bug fixed only when its patch makes that test **pass 3 out of 3 times** and **doesn't
break any of the repo's own tests**.

- **Works on:** public Python repos on GitHub that use pytest
- **Two ways to use it:** scan a whole repo, or paste a GitHub issue link to fix that one bug

---

## How it works

```mermaid
flowchart LR
    A[GitHub repo or issue link] --> B[Clone and run<br/>the repo's own tests]
    B --> C[Map the code<br/>functions, lint hints, git history]
    C --> D[Rank risky functions]
    D --> E[Prove<br/>write a test that fails]
    E --> F[Skeptic judge<br/>is this a real bug?]
    F --> G[Fix<br/>small patch]
    G --> H[Verify<br/>test passes 3/3, no regressions]
    H --> I[Dashboard<br/>finding, test, diff, every step]
```

At each step, weak findings are filtered out. A bug is never shown as **Fixed** unless a test backs it up.

### Fix a specific GitHub issue

Paste an **issue link** instead of a repo link (for example `https://github.com/owner/repo/issues/123`). The agent
reads the issue, runs its code example to find the functions that actually ran, writes a test that reproduces the
bug, then fixes it and verifies the fix the same way. If it cannot reproduce the bug, it says so instead of guessing.

### What each result means

| Status         | Meaning                                                                             |
| -------------- | ----------------------------------------------------------------------------------- |
| **Fixed**      | Bug proven by a failing test, and the patch passes that test with no regressions    |
| **Unverified** | Bug proven and the patch passes, but the repo had no tests to check for regressions |
| **Proven**     | Bug proven by a failing test, but no patch passed verification                      |
| **Suggestion** | Possible issue that couldn't be proven with a reliable test                         |
| **Rejected**   | The skeptic judge found the code is working as intended                             |

---

## Results so far

Every fix below was checked again by hand after the agent finished: the repo's own test suite was re-run, and the
fixed function was tested with thousands of extra inputs.

**Real open-source issues: 4 fixed out of 8 tried**

| Issue                                                                                              | Result    |
| -------------------------------------------------------------------------------------------------- | --------- |
| [python-humanize/humanize #566](https://github.com/python-humanize/humanize/issues/566)             | **Fixed** |
| [python-jsonschema/jsonschema #1610](https://github.com/python-jsonschema/jsonschema/issues/1610)   | **Fixed** |
| [python-jsonschema/jsonschema #1589](https://github.com/python-jsonschema/jsonschema/issues/1589)   | **Fixed** |
| [huggingface/smolagents #3515](https://github.com/huggingface/smolagents/issues/3515)               | **Fixed** |

**Planted bugs: 5 fixed out of 9.** Three small test repos with known bugs:
[invoicekit](https://github.com/Pranav5543/invoicekit), [timewindow](https://github.com/Pranav5543/timewindow) and
[textparse](https://github.com/Pranav5543/textparse).

---

## What you see in the dashboard

- **Home:** paste a repo or issue link and press **Start scan**. A live tracker shows each stage as it runs. Scroll
  down for the results so far and recent scans.
- **Scan report:** the stages, repo stats and one card per finding.
- **Finding page:** what goes wrong (input, expected, actual), why it happens, the verification checks, the proof
  test, the fix as a diff, and every step the agent took.
- **Accuracy:** how the agent is measured on real bugs.

---

## Architecture

```mermaid
flowchart TD
    UI[Dashboard<br/>Next.js] -->|HTTP and live updates| API[API<br/>FastAPI]
    API --> DB[(SQLite)]
    API --> W[Scan pipeline<br/>runs in the background]
    W --> SB[Sandbox<br/>separate process with CPU, memory and time limits]
    W --> LLM[LLM router<br/>free Groq models with fallback]
    W --> GH[GitHub<br/>repo and issue]
    W --> DB
```

Repo code never runs inside the API process. Each scan gets its own workspace, and tests run in a separate process
with resource limits and no internet access (internet is allowed only while installing the repo's dependencies).

---

## Run it locally

Use Linux, macOS, or Windows with WSL. On Windows, run the backend inside WSL and the dashboard in PowerShell.

### What you need

- Python 3.11 or newer
- Node.js 20 or newer
- Git
- A free Groq API key from [console.groq.com](https://console.groq.com)

### 1. Get the code

```bash
git clone https://github.com/Pranav5543/CodeVerify-Agent.git
cd CodeVerify-Agent
```

### 2. Set up the backend

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

### 3. Create `backend/.env`

Make a file called `.env` inside the `backend` folder and paste this in. Replace `YOUR_KEY` with your Groq key and
`yourname` with your username.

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

Then create the data folder. The database tables are created automatically on first start.

```bash
mkdir -p ~/codeverify-data
```

`.env` is in `.gitignore`, so your key is never committed.

### 4. Start the API (terminal 1)

```bash
cd backend
source .venv/bin/activate
uvicorn app.api.main:app --host 0.0.0.0 --port 8000
```

Open http://localhost:8000 to check that it's running.

### 5. Start the dashboard (terminal 2)

```bash
cd frontend
npm install
NEXT_PUBLIC_API_URL=http://localhost:8000 npm run dev
```

On Windows PowerShell, set the variable like this instead:

```powershell
$env:NEXT_PUBLIC_API_URL="http://localhost:8000"; npm run dev
```

Open **http://localhost:3000**, paste a GitHub repo or issue link and press **Start scan**.

> **Tip:** Free Groq keys have daily limits. Start with a small scan (5 functions). If the log keeps showing
> `waiting 90s`, the day's limit is used up, so try again tomorrow.

---

## Command line

Run these from the `backend` folder with the virtual environment active.

```bash
# Scan a repo
python -m app.cli scan https://github.com/pallets/click --max 5

# Measure accuracy on real bugs that maintainers fixed
python -m app.cli eval --repos https://github.com/pallets/click --since 2025-06-01 --cases 3

# Remove old scans with 0 fixed bugs (lists them first; add --yes to delete)
python scripts/remove_empty_scans.py

# Run the test suite
pytest -q
```

### How accuracy is measured

The eval replays **real bug-fix commits** made after a cut-off date, so the model can't have memorised the fix. The
agent works on the buggy version without seeing the maintainers' tests, and its patch is then graded by those
hidden tests.

---

## Project structure

```
CodeVerify-Agent/
├── backend/
│   ├── app/
│   │   ├── api/        # FastAPI routes
│   │   ├── agent/      # issue reading, prove, judge, fix, verify
│   │   ├── indexer/    # code map, lint hints, git history, risk ranking
│   │   ├── sandbox/    # sandboxed test runs and dependency setup
│   │   ├── llm/        # model router with retries and fallback
│   │   ├── worker/     # scan pipeline
│   │   ├── eval/       # accuracy harness on real bugs
│   │   └── cli.py      # command-line tool
│   ├── scripts/        # maintenance scripts
│   └── tests/
└── frontend/           # Next.js dashboard
```

## Tech stack

**Backend:** Python, FastAPI, SQLAlchemy, SQLite, LiteLLM with Groq models, tree-sitter, Ruff, pytest
**Frontend:** Next.js, React, Tailwind CSS, TanStack Query, Recharts

## Known limits

- Python only, and repos must run with pytest.
- Bugs that depend on business rules usually end up as suggestions.
- Free LLM tiers are rate-limited, so big scans are slow.

## License

MIT
