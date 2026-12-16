# Roadmap

## Built

- [x] Phase 0: Monorepo, config, env template, CI
- [x] Phase 1: FastAPI API, SQLAlchemy models, Alembic migration, ARQ queue (inline mode for dev), live progress over SSE, crash recovery
- [x] Phase 2: Indexer: blob-less clone, file discovery (skips generated, vendored, venv and migration files), tree-sitter code map, Ruff (Pyright if installed), git churn, explainable risk ranker
- [x] Phase 3: Sandbox: Docker backend (no network, dropped capabilities, limits, separate install container) and local dev backend; dependency auto-detection; JUnit-based test runner; coverage
- [x] Phase 3: LLM router: free-model fallback lists, retries, cooldown on rate limits, JSON repair, response cache, token and USD budgets
- [x] Phase 4: Agent: review, then prove (failing test, run twice), then fix (search/replace edits), then verify (lint, 3/3 passes, regression check)
- [x] Phase 5: Eval harness: mines real bug-fix commits, validates fail-to-pass tests, measures localization, grades patches on hidden maintainer tests, single-shot baseline
- [x] Phase 6: Dashboard: scan form, live stages and log, findings, proof/fix/trace page, accuracy page
- [x] Phase 7: Dockerfiles, compose stack with Caddy HTTPS, CI and deploy workflows, deploy guide

## Next

1. **Run the real eval** on 100–200 bugs from 8–10 popular repos with free models and publish the numbers on the Accuracy page.
2. **Ablations:** re-run the eval without proof tests, without callers/callees context, and without retries. Show what each part adds.
3. **Real usage:** a GitHub App so maintainers can opt in to scans of their repos.
4. **Merged PRs:** 3–5 human-reviewed fixes accepted upstream, linked from the README.
5. **Cost engineering:** route easy steps to the cheapest model, and report tokens per verified fix before and after.
6. **Better localization:** add a cheap LLM triage pass over the top 200 ranked functions before deep review. Measure the top-10 hit rate before and after.
7. **Technical write-up:** design, numbers and failure analysis.
