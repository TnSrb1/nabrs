<div align="center">

<img src="docs/assets/logo.svg" width="88" alt="TenderSRB logo">

# TenderSRB

**Serbian public tenders, filtered for you. An AI tells you whether to bid.**

[![CI](https://github.com/TnSrb1/nabrs/actions/workflows/ci.yml/badge.svg)](https://github.com/TnSrb1/nabrs/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.12-1f3760?style=flat-square)](pyproject.toml)
[![License](https://img.shields.io/badge/license-proprietary-c07f1a?style=flat-square)](LICENSE)

[Live app](https://app.nab.rs) · [Architecture](docs/ARCHITECTURE.md) · [Diagrams](docs/diagrams/architecture.svg) · [AI pipeline](docs/AI_PIPELINE.md) · [Agentic delivery](docs/AGENTIC_DELIVERY.md) · [Decisions (ADR)](docs/DECISIONS.md) · [Code map](docs/CODE_MAP.md) · [Database schema](docs/DB_SCHEMA.md)

<br>

<img src="docs/assets/screenshots/ai-deep-requirements.png" alt="AI analysis of a tender specification: match score, reasons, risks, and a list of requirements, each with its source document and the exact quote" width="720">

*The verdict the product delivers: whether to bid, and every requirement with the exact quote it came from.* ([How it works](docs/AI_PIPELINE.md); the screenshot is rendered by the real application on invented data.)

</div>

---

## What this repository is

This is a **public snapshot of a private production repository**, exported from it at a single commit (see [`SHOWCASE_SOURCE`](SHOWCASE_SOURCE)). It has no git history and is refreshed by export, not by pushes.

What is intentionally **not** published:

- **Connectors to procurement portals.** Only the adapter contract (`src/parsers/base.py`, `capabilities.py`, `guards.py`, `registry.py`) and a demo adapter (`src/parsers/example/`) are included. The adapter code that talks to the live portals stays private.
- Deployment scripts (`deploy/`), server runbooks, operational state and internal working notes. The Dockerfile and `infra/config.yaml` are published.

Everything else (the web app, the Telegram bot, the workers, the database layer, the migrations and most of the tests) is the code that runs in production.

> **Language note:** the product interface, the tender data and the AI prompts are in Serbian and Russian on purpose, because they serve Serbian buyers and suppliers. Developer-facing text (code comments, docstrings, log and exception messages, CLI help and documentation) is in English.

## Screenshots

| Landing | Public tender catalogue | Pricing |
|:---:|:---:|:---:|
| <img src="docs/assets/screenshots/home.png" alt="Landing page" width="300"> | <img src="docs/assets/screenshots/tenderi.png" alt="Tender catalogue by CPV category" width="300"> | <img src="docs/assets/screenshots/plans.png" alt="Pricing page" width="300"> |

<sub>Production, Serbian locale, desktop. Captured with <code>scripts/shots/shot.sh</code>; the landing shot is dated 19 October 2026 on its tender card.</sub>

### AI analysis

| Requirements with exact quotes | Limit running out | Limit used up |
|:---:|:---:|:---:|
| <img src="docs/assets/screenshots/ai-deep-requirements.png" alt="Specification analysis: match score, reasons, risks, and a list of requirements, each with its source document and the exact quote; a notice says 5 of 6 parts were analysed" width="300"> | <img src="docs/assets/screenshots/ai-limit-soft.png" alt="Deep analysis button with the remaining allowance: 2 of 10 left, the limit is running out" width="300"> | <img src="docs/assets/screenshots/ai-limit-exhausted.png" alt="Monthly limit used up: used 10 of 10, with a button to move to a higher plan" width="300"> |

<sub>English locale, desktop width. Rendered by the real application on a fake database with an invented tender (no real data), with <code>scripts/shots/shot.sh</code>, 20 October 2026. How the analysis works: [AI pipeline](docs/AI_PIPELINE.md).</sub>

## What it does

- **Collects tenders** from Serbian public procurement portals and TED notices for the Western Balkans, normalised into one schema. Eight sources are enabled and seven have delivered data (see [Numbers](#numbers)); the rest of the registered adapters are switched off until enabled in the `sources` table.
- **Matches** every notice against each subscriber's templates: keywords (with Serbian Latin/Cyrillic folding and stemming), CPV codes, regions, budget and sources.
- **Explains with AI**: a relevance verdict, a deep analysis of the technical specification, a "bid or not" assessment and a document checklist. Usage is metered per plan.
- **Reads every document format**: `.pdf`, `.doc`, `.docx`, `.odt`, `.rtf`, `.xls`, `.xlsx`, `.txt` and `.zip` archives are turned into text; scanned files are marked, not silently skipped. Long documentation can be analysed step by step, with every requirement backed by an exact quote that a checker has found in the source. That mode is behind a feature flag with a per-tenant override set by an operator, and is off in production as of 22 October 2026. See [AI pipeline](docs/AI_PIPELINE.md).
- **Delivers** to Telegram ([@nabrs_bot](https://t.me/nabrs_bot)) and email, with deadline reminders, award notifications and a "tender changed" message (new deadline, amount or documents) to subscribers who already received the tender, at most once a day per tender.
- **Web cabinet**: a feed with sorting and filters, a template wizard built from ready-made packages, an account hub (plan, channels, templates) and a dashboard whose tabs switch without a page reload.
- **Public catalogue**: tenders by CPV category and a CPV code directory, indexed for search engines. Search accepts a source tender number as well as words: a long number that matches exactly one tender opens its card, an ambiguous or short one (a year) falls back to the list.
- **Honest AI limits**: the public help page states what the AI reads (up to 30 files and 300,000 characters per tender, which formats, which sources) and the home page shows the quick and deep analysis allowances per plan separately. Both are filled from the code constants, and a test pins the literals, so the page cannot drift from the limits.
- **Procurement plans** (buyers' intentions before a tender exists): collection is implemented behind a feature flag that is **off**; no plan data is collected or shown yet.
- **Three interface languages**: Serbian (Latin, default), Russian and English.

## Architecture

<img src="docs/assets/architecture-animated.svg" alt="Animated architecture diagram: sources, ingest, PostgreSQL, routing, AI and delivery workers, the web cabinet, the Telegram bot and the subscriber, with data flows highlighted in turn" width="100%">

<sub>Animated: each data flow is highlighted in turn. Text version below.</sub>

```mermaid
flowchart LR
    S[(Procurement<br/>sources)] --> I[ingest]
    I --> R[tenders_raw]
    R --> N[tenders_normalized]
    N --> M[routing<br/>matching engine]
    M --> O[(delivery_outbox)]
    O --> A[ai<br/>Claude analysis]
    A --> D[delivery]
    D --> T[Telegram bot]
    D --> E[Email]
    N --> W[Web cabinet<br/>& public catalogue]
```

Every stage is a standalone worker process. Stages communicate through PostgreSQL tables (an outbox pattern), so any worker can restart without losing work. The full diagrams are in [`docs/diagrams/`](docs/diagrams/), and the data model is in [`docs/DB_SCHEMA.md`](docs/DB_SCHEMA.md).

**Multi-tenancy is enforced in the database, not only in the code.** The API and the bot connect as a restricted role under `FORCE ROW LEVEL SECURITY`, and every tenant-scoped table carries its own policy.

| Layer | Technology |
|---|---|
| Web & API | FastAPI, Jinja2, htmx, pre-built Tailwind CSS, strict CSP (`script-src 'self'`) |
| Bot | aiogram 3 |
| Data | PostgreSQL 16 with pgvector, Redis 7, SQLAlchemy 2.0 (async) + asyncpg, Alembic |
| AI | Anthropic Claude for translation, relevance and specification analysis; per-plan limits and a usage ledger. Models are set in `infra/config.yaml` |
| Billing | Payment gateways behind one interface (Stripe and Paddle connectors, selected by config; implemented, not yet live) |
| Infra | Docker Compose, Caddy, Ubuntu 24.04 VPS |
| Quality | pytest, ruff, black, mypy ratchet, disposable PostgreSQL for database tests |

## How the AI part works

<img src="docs/assets/ai-pipeline-animated.svg" alt="Animated AI pipeline: documents, text extraction, gate before the call, fast verdicts, step-by-step analysis with a quote critic, and the usage ledger" width="100%">

<sub>Animated: each stage is highlighted in turn. Details and the code behind each stage: [`docs/AI_PIPELINE.md`](docs/AI_PIPELINE.md).</sub>

## How it is built

<img src="docs/assets/agentic-delivery-animated.svg" alt="Animated agentic delivery: value check, brief, isolated worktree, mutation check, draft pull request, independent gate, second-agent review, merge, automatic rollout, production check and knowledge layers" width="100%">

<sub>Animated: each phase is highlighted in turn. Roles, rules and evidence: [`docs/AGENTIC_DELIVERY.md`](docs/AGENTIC_DELIVERY.md).</sub>

## Engineering practices

- **Row-level security with `FORCE`.** Every tenant-scoped table has a policy, `ENABLE` and `FORCE` row-level security. The application role is not the table owner, so the policy applies to it. Cross-tenant access goes only through `SECURITY DEFINER` functions. Integration tests run against a throwaway PostgreSQL instance.
- **Paid AI calls follow one rule set.** Each paid model call has a tier limit, a gate that runs *before* the call, and a usage record *after* it. Automatic analysis is also gated by subscription status, not only by plan.
- **Migrations are checked without a database.** Migration invariants are verified by rendering Alembic in offline SQL mode, and a single Alembic head is enforced before every push.
- **A quality gate before every PR.** `scripts/gate.sh` runs ruff, black, pytest with a 70% coverage floor and the mypy ratchet; run it locally before opening a pull request.
- **New tests are mutation-checked.** Each new test must turn red when the fix it guards is removed. Without this, a test only shows that the code runs.
- **Agent-assisted development with human ownership.** Work is split between a coordinator agent and worker agents (Claude Code), each on an isolated git worktree and a draft pull request, with a written verification report. The owner makes product and risk decisions and merges the high-risk paths (migrations, deployment, authentication, billing) personally. The kit that coordinates the agents is published separately: [TnSrb1/agent-ops](https://github.com/TnSrb1/agent-ops).

## Numbers

As of October 2026.

| Metric | Value |
|---|---|
| Tenders processed | 60,000+ |
| Notifications delivered | 25,000+ |
| Sources | 8 enabled, 7 with data (jnportal, bih_enabavke, cejn, nis, ted_balkan, worldbank, cfcu); the eighth has produced no tenders yet |
| Automated tests | about 8,000 (private repository; this snapshot runs a subset, see [Running the tests](#running-the-tests)) |
| Database migrations | 60 (head `0060`) |
| Architecture decision records | 27 (in [`docs/DECISIONS.md`](docs/DECISIONS.md); 7 more are withheld because they contain operational or connector detail) |

## Repository layout

```text
src/
  api/        FastAPI app: public site, cabinet, admin, auth, templates, static
  bots/       Telegram bot (aiogram)
  workers/    ingest, routing, ai, delivery, reminders, reports (one process each)
  parsers/    source adapter contract, registry and a demo adapter (example/)
  ai/         Claude client, prompts, tier limits
  billing/    payment gateways (Stripe, Paddle)
  db/         models and session (RLS-aware)
  domain/     pure logic: text normalisation, deadlines, matching rules
alembic/      database migrations
infra/        application configuration (config.yaml)
scripts/      gate.sh (pre-PR checks), code_map.py, shots/ (visual checks)
tests/        unit, API and database tests
docs/         architecture diagrams, ADRs, database schema, code map
```

## Running the tests

Requirements: Python 3.12. Database tests also need Docker or a local PostgreSQL 16.

```bash
git clone https://github.com/TnSrb1/nabrs.git
cd nabrs
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"

python3 -m pytest -q
```

Tests that need the unpublished connectors, deployment files or operational data are skipped by a `conftest.py` generated for this snapshot, so `python3 -m pytest -q` runs without flags and fewer tests run than in the private repository.

## Documentation

| Document | Purpose |
|---|---|
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Bird's-eye view, code map and the invariants, each tied to the code and the test that hold it |
| [`docs/rules/`](docs/rules/) | The written rules for the database, money and AI layers that the invariants come from |
| [`docs/AI_PIPELINE.md`](docs/AI_PIPELINE.md) | The AI path of a tender: documents, gate, verdicts, step-by-step analysis, ledger |
| [`docs/AGENTIC_DELIVERY.md`](docs/AGENTIC_DELIVERY.md) | How the product is built with coordinator and worker agents under a human owner |
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | Architecture Decision Records |
| [`docs/DB_SCHEMA.md`](docs/DB_SCHEMA.md) | Data model and row-level security |
| [`docs/CODE_MAP.md`](docs/CODE_MAP.md) | Where each route, table and module lives (generated) |
| [`docs/GLOSSARY.md`](docs/GLOSSARY.md) | Domain terms (Serbian and English) |
| [`docs/UI_SKILLS_ADAPTER.md`](docs/UI_SKILLS_ADAPTER.md) | Boundaries of the interface review skills |
| [`SECURITY.md`](SECURITY.md) · [`CONTRIBUTING.md`](CONTRIBUTING.md) | Reporting security issues and contribution rules |

## Limitations

- **This is a snapshot, not a project you can run end to end.** The portal connectors, deployment files, server runbooks and operational state are not here; without the connectors there is no live data, and tests that need them are skipped.
- **Not every figure is reproducible from this repository.** The tender and delivery counts in [Numbers](#numbers) come from the production database.
- **Billing is implemented but not live**, and the stepwise document analysis is behind a feature flag that is off in production, with no per-tenant override set.
- **The agents got things wrong, and the process exists because of it.** Three kinds of mistake that shaped the rules:
  - a test run narrowed to the changed files was green while the full gate was red, and a commit went out on top of failing tests;
  - a docstring claimed the bot connected as the table owner, so the code was written against a database role that was not the real one, and operator buttons failed until the claim was checked against the running system;
  - a stale line in a status document, and a measuring tool's report that was never confirmed by a click, each produced a task for a defect that did not exist.
- **No rework rate is claimed.** GitHub holds no review rounds for these pull requests (the 300 most recent, queried with `gh pr list` on 21 October 2026, have none), so the share of work that came back for changes cannot be computed from it, and a number here would be invented.

## Contact

- Live app: [app.nab.rs](https://app.nab.rs)
- Telegram bot: [@nabrs_bot](https://t.me/nabrs_bot)
- Project channel (news and beta testing): [t.me/nabrs_news](https://t.me/nabrs_news)

## License

Proprietary. Copyright © 2026 TenderSRB. All rights reserved; see [LICENSE](LICENSE). This repository is published for reading and evaluation; no license is granted to use or redistribute its contents.
