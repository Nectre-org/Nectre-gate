# Nectre Platform: Plan for a Pay-per-Call Data & Tool Gateway for AI Agents

**Audience:** CTO / engineering leadership
**Status:** Proposal for review
**Date:** 11 December 2026
**Basis:** The existing Nectre-gate codebase (MCP data gateway, weather tooling, Polymarket paper-trading harness), and public
information from Monid, treg and Orthogonal gathered on 11 Dec 2026.

---

## 0. Executive summary

AI agents need data and tools from hundreds of third-party APIs. Each API has its own sign-up, key, billing and schema, and
agents cannot get through sign-ups and card forms on their own. A new category of **agent API gateways** solves this with one
key, one prepaid balance, natural-language discovery of endpoints, and pay-per-call billing through a proxy that holds the provider
keys. The three most visible players are **Monid**, **treg** and **Orthogonal** (YC W26, $4.3M seed reported). Each claims
2,700–4,400 endpoints.

**Proposal:** build Nectre into a competing gateway with feature parity on the core loop: search → inspect price/schema →
call → pay per call. Then win on things none of the three offer today:

1. **Provenance on every response.** Who supplied the data, under what licence, how fresh it is (`as_of`), and whether it was
   truncated. Nectre-gate already does this. None of the competitors document anything comparable.
2. **Auditable billing.** A hash-chained, append-only usage ledger that customers can verify. Nectre already runs this pattern
   in production for its paper-trading log (152k rows, chain verified).
3. **Normalized, verified vertical endpoints.** Not only raw upstream JSON but settled answers, starting with weather (where all
   three competitors are thin: 17, 1 and 1 endpoints) and prediction-market/event data.
4. **Self-hostable open core.** The same engine runs hosted or inside a customer's VPC. This answers the data-retention concern
   reviewers raise about proxies that see every request and response body.

Roughly **60–70% of the gateway engine already exists** in Nectre-gate: catalog store, OpenAPI import, capability search,
an SSRF-safe proxy, MCP server, ledger, health probes. The missing pieces are multi-tenancy, money (metering, wallet, payments),
spend controls, scale infrastructure, the provider marketplace and, above all, **catalog supply with resale rights**.

**Proposed timeline:**
- **MVP launch** (paid, 300–500 endpoints, Stripe wallet): about 8–10 weeks with 3–4 engineers.
- **Feature parity, excluding catalog size:** about 5–6 months.
- **Catalog parity** (2,500+ endpoints): depends mainly on business development, not engineering.

---

## 1. Market landscape

### 1.1 The common pattern (the parity bar)
All three competitors have converged on the same product:

| Layer | What they all offer |
|---|---|
| Discovery | Natural-language "capability" search ("find a work email", "backlinks for a domain"), returning endpoint cards with input schema, price and (sometimes) reliability |
| Access | One platform key; provider keys held server-side; hosted MCP server; REST API; CLI; agent skill / `llms.txt` |
| Billing | Prepaid balance, no subscription, pay per call / per result / per success; small free credit on sign-up |
| Crypto rails | HTTP 402 pay-per-call with stablecoins (x402 on Base, MPP) for wallets without an account |
| Spend controls | Per-call max cost, daily/monthly budgets, scoped keys, tool allow-lists, dry run / test keys |
| Supply | Mix of direct providers and wrappers/resellers of aggregators (DataForSEO, TikHub, Apify, SerpApi, scrapers) |
| Categories | SERP/SEO, scraping, social media, people/company enrichment, finance/crypto, prediction markets, generative media (image/video/voice), e-commerce |

### 1.2 Competitor teardown

| | **Monid** (monid.ai) | **treg** (treg.to) | **Orthogonal** (orthogonal.com, formerly orth.sh) |
|---|---|---|---|
| Positioning | Pay-per-call wallet + marketplace for agents | "OpenRouter for agent tools" | Agent API discovery + payments layer (YC W26) |
| Claimed catalog | 4,400+ tools, 112+ providers | 4,362 endpoints, 150 providers | 2,719 endpoints, 111 APIs |
| Interfaces | MCP (`mcp.monid.ai/v1`), CLI (`@monid-ai/cli`), REST, Skill, OpenAPI | MCP (`treg.to/mcp/`), CLI, Claude Code plugin, skill | MCP (`mcp.orthogonal.com`), CLI (`orth`), REST, TS + Python SDK |
| Discovery flow | discover → inspect → run (only run is billed) | catalog_search → catalog_get (price, alternatives, measured reliability) → call | search → get_details → quote → use |
| Billing | Prepaid wallet via Stripe, auto-reload; $1 free; x402 (USDC on Base/Monad) | Prepaid; provider rate with **no markup** (claimed); $1 free; cached repeats at 10%; misses on per-success tools free; x402/MPP | Credits, org, agent account ($5 starter) or wallet via x402 / MPP / Circle; failed calls refunded |
| Spend controls | Budgets per window, run caps, tenants, disputes, webhooks | Per-call max-cost header, per-customer daily budgets, scoped agent tokens (tool list + daily cap) | Daily/monthly/per-call limits per account and key, allow-lists, `maxSpend`, `dryRun`, test keys |
| Notable features | Large social/scraper catalog (TikHub 914 eps, DataForSEO 216) | Own-key-first with platform-key fallback; routed capability tools with failover; BYO keys/tools; managed end-user auth | Self-serve provider listing (`/sell`) with monthly payouts; agent-owned accounts |
| Weather | 17 endpoints (Weather Underground, AccuWeather, IQAir), $0.01–0.05 | 1 endpoint (Open-Meteo daily via Crawl4AI), $0.00015 | 1 provider (Precip AI rainfall), from $0.002 |
| Prediction markets | Surf: Polymarket + Kalshi, 24 eps @ $0.024 | Valyu search, $0.005–0.05 | Kalshi (free, 37), Polymarket US (from $0.005), Surf (145) |
| Finance | 70 equity eps + crypto/DeFi/forex/macro | 57 stock eps (Polygon, Tiingo, EODHD, Finnhub…) + crypto | Financial Datasets, Finnhub, CoinGecko, DEX Screener |
| Provenance / freshness | Not documented | Not documented (verbatim passthrough) | Not documented (only `priceCents`) |
| Published weaknesses | Markup undisclosed; conflicting catalog counts; low third-party transparency score | No SLA ("early access"); licence restricts hosted resale; no public data-retention policy | Take rate undisclosed; HTTP 402 means both "top up" and "limit reached"; x402 payments not refunded |

Adjacent players to watch: Apify (scraping marketplace), Composio and Arcade (auth + actions; Arcade acquired Smithery),
Pipedream Connect (Workday), Zapier MCP, RapidAPI.

**Caveat:** catalog counts conflict across each company's own pages and change month to month. Treat them as order-of-magnitude.
Prices are "from" prices as listed on 11 Dec 2026.

### 1.3 Where the openings are
1. **Trust.** No competitor tells the agent *how current* the data is, *what licence* applies, or whether the response was cut.
   Agents that cite sources or make decisions with money need this.
2. **Verifiable billing.** Every competitor asks customers to trust its meter. A hash-chained ledger the customer can verify is
   cheap for us and hard for them to retrofit.
3. **Depth in decision-grade verticals.** Weather, event settlement, economic releases and sports are thin everywhere. These are the
   inputs prediction-market, insurance, energy and logistics agents pay most for.
4. **Data residency / self-host.** Proxies see every request and response body. Regulated customers need either a strict
   no-retention policy or to run the gateway themselves.
5. **Transparency.** Published take rate, published markup, published SLA. All three are vague on at least one of these.

---

## 2. What we have today (Nectre-gate)

Repository: `Nectre-gate` (Python 3.11+, GPL-3.0-or-later). About 3,900 lines including tests; 65 tests passing.

| Capability needed | Existing implementation | Reuse level |
|---|---|---|
| Catalog store | `src/nectregate/registry.py`: SQLite registry of `Source` → `Endpoint` → `Param` | Keep interface, add Postgres backend |
| Catalog import | `importers/openapi.py` (OpenAPI 3 + Swagger 2, `$ref` resolution, auth scheme detection), `importers/manifest.py` (YAML) | Direct reuse; extend for POST bodies |
| Capability search | `router.py`: BM25 + optional dense embeddings (fastembed) merged with reciprocal rank fusion; `cli.py:run_eval` scores top-1/top-3 routing accuracy against `evals/*.yaml` | Direct reuse; scale index |
| Safe proxy | `executor.py`: SSRF block (private/loopback/link-local/reserved IPs), redirect allow-list per source, credentials stripped on cross-host redirect, param validation/coercion, response size/list/string caps, TTL cache | Direct reuse; add methods, passthrough mode |
| Provenance | `models.py: Envelope` with source, licence, trust, freshness, request URL (secrets removed), `retrieved_at`, `as_of` + basis, truncation notes, untrusted-content warning | Core differentiator |
| Agent interface | `server.py`: MCP server, 4 fixed tools (search/describe/query/list), stdio + streamable HTTP | Extend to parity tool set |
| Append-only ledger | `paper/db.py`: SQLite triggers forbidding UPDATE/DELETE, per-row SHA-256 hash chain, `verify_chain` | Pattern reused for usage ledger |
| Money simulation | `paper/bankroll.py`: account, ledger, sizing, fees, settlement | Pattern reused for wallet |
| Reliability measurement | `paper/run.py` `source_log` (per-call ok/latency/truncation); `weather/ping.py` health probes | Generalize to every endpoint |
| Vertical depth | `weather/` (ensembles, GRIB via Herbie, ECMWF open data, stations), 6 weather source packs; Polymarket Gamma/CLOB integration (`paper/polymarket.py`) | Seed of the verified vertical catalog |

**Main gaps:** multi-tenancy and auth, metering and payments, spend controls, non-GET methods, async jobs, horizontal scale
(SQLite and an in-process cache today), provider marketplace, a public web presence, and catalog supply.

---

## 3. Product definition

### 3.1 Personas
- **Agent builder** (primary): a developer wiring Claude Code / Cursor / custom agents to external data. Wants one key, one bill,
  and predictable cost.
- **AI product company**: embeds the gateway for its own end users. Needs tenants, per-customer budgets and end-user auth.
- **Data provider** (supply side): wants agent distribution without building billing. Needs self-serve listing and payouts.
- **Regulated/enterprise team**: needs self-host or no-retention, audit trails and an SLA.

### 3.2 Core user journeys
1. Sign up → $1 free credit → copy key → `claude mcp add nectre ...` → agent searches "hourly temperature at JFK" → gets
   ranked endpoints with price → calls → receives data + provenance → balance drops by the shown price.
2. Set a $5/day budget on the CI agent's key, restricted to 3 tools → the agent loops → the 4th call over budget is refused with
   `BUDGET_EXCEEDED`, not charged.
3. A provider uploads an OpenAPI spec → cards are drafted automatically → the provider sets prices and tests → it is reviewed and listed → monthly payout.
4. An enterprise runs `nectre-gate serve` in its VPC with its own provider keys and the same MCP interface. Nothing leaves its network.

### 3.3 Feature list (MoSCoW)

**Must (MVP)**
- Accounts, orgs, API keys (hashed, scoped, expiring), agent tokens with tool allow-list + daily call cap
- Capability search, endpoint card (schema, price, provenance metadata, reliability), call (envelope or raw passthrough)
- Prepaid wallet (Stripe Checkout), auto-reload, free credit with abuse controls
- Per-endpoint pricing: per call / per result / per success, optional base fee; quote before call
- Spend controls: per-call max cost header, daily/monthly budgets per key and org, dry run, test keys (stored examples, $0)
- Charge only on success; hash-chained usage ledger; usage export
- MCP (hosted, OAuth + key), REST + OpenAPI spec, CLI, `llms.txt` / `skill.md`
- Seed catalog of 300–500 endpoints with resale rights, plus the verified weather vertical
- Public catalog pages per category, docs, status page

**Should (parity)**
- Measured reliability (30-day success, p50/p95 latency), alternatives per capability, public rankings
- Routed capability tools with automatic failover (`nectre.serp`, `nectre.scrape`, `nectre.email.find`, ...)
- BYO provider keys (not metered) with optional platform-key fallback
- Async jobs (image/video/voice generation) with `call_result` polling and webhooks
- Feedback / dispute / refund flow
- Tenants (`X-Nectre-Tenant`) and per-end-user budgets for AI product companies
- Python + TypeScript SDKs (generated from OpenAPI)

**Could (differentiation)**
- Provider marketplace with self-serve listing and Stripe Connect payouts, published take rate
- x402 (USDC on Base) and MPP pay-per-call for keyless wallets
- Customer-verifiable ledger proofs (signed daily ledger head hash)
- Normalized vertical endpoints with cross-source consistency checks (weather, event settlement, economic releases)
- Self-host enterprise edition with license key and support

**Won't (for now)**
- Write actions on customer SaaS accounts (Composio/Arcade territory), a general workflow builder, or our own LLM inference

---

## 4. Architecture

### 4.1 Components
```
                        ┌───────────────────────────── Public web (catalog pages, docs, dashboard) ─┐
Agents ── MCP (HTTP) ──►│                                                                            │
CLI/SDK ── REST ───────►│  API service (FastAPI)                                                     │
x402 wallet ── 402 ────►│   ├─ AuthN/Z (keys, OAuth, agent tokens, tenants)                         │
                        │   ├─ Catalog API  ── Router (BM25 + embeddings, RRF)                      │
                        │   ├─ Quote + Policy engine (price, budgets, caps, allow-lists)            │
                        │   ├─ Executor (SSRF-safe proxy, envelope | passthrough, cache)            │
                        │   ├─ Metering → Usage ledger (hash-chained, append-only)                  │
                        │   └─ Wallet (Stripe, x402/MPP)                                            │
                        └──────────┬───────────────┬───────────────┬────────────────────────────────┘
                                   │               │               │
                             Postgres         Redis           Worker queue (arq)
                     (catalog, orgs, keys,  (rate limits,    (async media jobs, webhooks,
                      ledger, wallet)        budget counters, health probes, reliability
                                             response cache)  aggregation, payouts)
                                   │
                             KMS-encrypted provider credential vault
```

### 4.2 Technology choices (recommended)
| Concern | Choice | Reason |
|---|---|---|
| Language | Python 3.12 (keep) | Existing engine, pydantic models, httpx; FastAPI fits |
| API framework | FastAPI + uvicorn | Async, OpenAPI out of the box, pydantic v2 |
| MCP | Existing `mcp` SDK, streamable HTTP, mounted in the same app | Already in use |
| DB | Postgres 16 (hosted), SQLite (self-host/dev) behind a storage interface | Keeps self-host simple |
| Cache/counters | Redis | Atomic budget counters, rate limits, shared response cache |
| Queue | arq (Redis) | Light; async-native |
| Secrets | Cloud KMS envelope encryption of provider keys in Postgres | Keys never in env vars or logs in hosted mode |
| Payments | Stripe (Checkout, Customer Balance/auto-reload, Connect for payouts); x402 SDK for Base | Standard; crypto later |
| Web | Next.js (catalog, docs, dashboard) or server-rendered Jinja for MVP | SEO-indexable catalog pages are a growth channel |
| Hosting | Containers on Fly.io / Render / AWS ECS; Postgres managed | Two regions later |
| Observability | OpenTelemetry → Grafana/Honeycomb; Sentry | Per-endpoint latency/error is a product feature, not only ops |

### 4.3 Request lifecycle (sync call)
1. **Authenticate** key → org, scopes, tenant/end-user headers.
2. **Resolve** endpoint id (or routed capability → candidate providers ranked by fit → reliability → price).
3. **Validate** params (existing `_build`/`_coerce` in `executor.py`).
4. **Quote** the worst-case price (per-result endpoints: price × max results requested).
5. **Policy check** (fail closed, before any upstream call):
   - allow-list (403 `NOT_ALLOWED`)
   - `X-Nectre-Max-Cost` (402 `MAX_COST_EXCEEDED`)
   - key/org/tenant budgets via an atomic Redis reserve (429 `BUDGET_EXCEEDED`)
   - balance (402 `INSUFFICIENT_BALANCE`)
6. **Cache lookup** (keyed on the public URL + body hash; cached hits billed at a discount, flagged in the envelope).
7. **Credential selection:** BYO key → platform key (→ fallback on 401/402/429 if enabled), decrypted only in memory.
8. **Execute** through the SSRF-safe executor (existing redirect allow-list, credential stripping, caps).
9. **Settle:**
   - success = 2xx and no error body
   - count results via `result_count_path`
   - final price ≤ reserved; release the rest of the reservation
   - write the ledger row (hash-chained)
   - debit the wallet in the same transaction
10. **Respond:** envelope (default) or verbatim passthrough, with `X-Nectre-Charged-Micro`, `X-Nectre-Served-Via` and `X-Nectre-Ledger-Id` headers.

### 4.4 Async lifecycle (media generation)
Call → reserve → enqueue → return `run_id` (202) → worker polls/receives the provider webhook → settle → store the result
(signed URL, expiry) → `call_result(run_id)` / customer webhook. Cancelled runs are not charged, and failures release the reservation.

---

## 5. Data model (Postgres sketch)

```sql
-- tenancy
orgs(id, name, created_at, plan, stripe_customer_id, retention_policy)            -- retention: none|metadata|full
users(id, email, created_at) ; org_members(org_id, user_id, role)
api_keys(id, org_id, prefix, hash, name, scopes text[], tools_allow text[], daily_call_cap,
         daily_budget_micro, monthly_budget_micro, per_call_max_micro, mode, expires_at, revoked_at)  -- mode: live|test
tenants(id, org_id, external_id, daily_budget_micro)

-- catalog
providers(id, name, homepage, licence, trust, status, payout_account_id, take_rate_bps)
sources(id, provider_id, base_url, allowed_hosts text[], cache_ttl, credential_modes text[], freshness, tags text[])
endpoints(id, source_id, method, path, capability, summary, description, params jsonb, body_schema jsonb,
          response_fields text[], as_of_field, max_items, max_chars, async_mode,
          price_unit, price_micro, base_micro, result_count_path, upstream_cost_micro, status, version)
endpoint_examples(endpoint_id, request jsonb, response jsonb)                       -- powers test keys + docs
credentials(id, owner_kind, owner_id, source_id, kms_ciphertext, created_at, last_used_at)  -- owner: platform|org

-- money
wallets(org_id, balance_micro, reserved_micro, auto_reload_threshold_micro, auto_reload_amount_micro)
topups(id, org_id, amount_micro, method, external_ref, status, created_at)        -- method: stripe|x402|mpp|promo
usage_ledger(id bigserial, org_id, key_id, tenant_id, endpoint_id, run_id, ts, upstream_status, units,
             charged_micro, upstream_cost_micro, served_via, cache_hit, latency_ms, request_hash,
             prev_hash, row_hash)                                                  -- append-only, hash-chained
payouts(id, provider_id, period, gross_micro, fee_micro, net_micro, status, stripe_transfer_id)

-- quality
call_stats_daily(endpoint_id, day, calls, successes, p50_ms, p95_ms, errors_by_code jsonb)
probes(id, endpoint_id, params jsonb, schedule)          ; probe_results(probe_id, ts, ok, ms, note)
feedback(id, org_id, ledger_id, kind, reason, status, refund_micro)               -- kind: wrong|empty|slow|other
```

Ledger rules (carried over from `paper/db.py`):
- Triggers forbid UPDATE/DELETE.
- `row_hash = sha256(prev_hash || canonical_json(row))`.
- A nightly job signs the day's head hash and publishes it to the customer dashboard, so customers can verify their export.

All money is stored as integer **micro-USD** to avoid float drift.

---

## 6. Public interfaces

### 6.1 REST (v1)
| Method | Path | Purpose |
|---|---|---|
| GET | `/v1/catalog/search?q=&limit=&category=` | Capability search; returns cards with price + reliability |
| GET | `/v1/catalog/endpoints/{id}` | Full card: params, body schema, price model, provenance metadata, alternatives, 30-day stats |
| GET | `/v1/catalog/categories` | Category tree with counts |
| POST | `/v1/quote/{id}` | Price for given params, without calling |
| POST | `/v1/call/{id}` | Call; returns envelope (default) or raw (`?format=raw`) |
| ANY | `/v1/proxy/{id}/{path...}` | Verbatim passthrough for SDK-style use |
| GET | `/v1/runs/{run_id}` | Async result |
| GET | `/v1/balance` · `/v1/usage` · `/v1/ledger/export` | Money and audit |
| POST | `/v1/feedback` | Report a bad result (feeds refunds and reliability) |
| CRUD | `/v1/keys`, `/v1/budgets`, `/v1/tenants`, `/v1/credentials` | Admin |

Request headers: `X-Nectre-Max-Cost`, `X-Nectre-Tenant`, `X-Nectre-End-User`, `Idempotency-Key`.
Response headers: `X-Nectre-Charged-Micro`, `X-Nectre-Served-Via` (`platform|byo|platform_fallback|cache`),
`X-Nectre-Ledger-Id`.

Error codes (distinct, unlike Orthogonal's overloaded 402):

| HTTP | Code | Meaning |
|---|---|---|
| 400 | `INVALID_PARAMS` | Params failed validation |
| 402 | `INSUFFICIENT_BALANCE` | Top-up URL included |
| 402 | `MAX_COST_EXCEEDED` | Quote is above the `X-Nectre-Max-Cost` header |
| 403 | `NOT_ALLOWED` | Allow-list refusal |
| 429 | `BUDGET_EXCEEDED` | Includes which budget and its reset time |
| 429 | `RATE_LIMITED` | Rate limit hit |
| 502 | `UPSTREAM_ERROR` | Not charged |
| 504 | `UPSTREAM_TIMEOUT` | Not charged |

### 6.2 MCP tools
`search(query, limit, category)`, `get(endpoint_id)`, `quote(endpoint_id, params)`, `call(endpoint_id, params, format)`,
`call_media(...)`, `call_result(run_id)`, `balance()`, `my_tools()`, `request_tool(description)`, `feedback(ledger_id, kind, reason)`.
The existing tools (`search_sources`, `describe_source`, `query_source`, `list_categories`) stay as aliases for backwards compatibility.
Auth: OAuth for interactive clients, bearer key for headless.

### 6.3 CLI
`nectre login | search | get | quote | call | balance | usage | keys | budgets`. This is a separate thin client package, kept apart
from the existing `nectre-gate` admin/self-host CLI.

### 6.4 Agent-facing docs
`/llms.txt`, `/skill.md` (install-as-skill), one Markdown page per category (`/tools/weather.md`) for agent and SEO discovery.

---

## 7. Billing and pricing

### 7.1 Price model per endpoint
- `per_call`: fixed price, charged on success.
- `per_result`: `base + price × units`, with units read from `result_count_path`; quoted at the requested maximum.
- `per_success`: charged only when the provider returns a positive hit (email found, etc.); misses are $0.
- Cache hit: 10–20% of the price (decide). Clearly flagged in the envelope.

### 7.2 Pricing policy (recommendation)
- **Commodity endpoints** (SERP, scraping, enrichment): at or near upstream cost to match treg's "no markup" claim. Margin comes from
  volume discounts we negotiate upstream and don't pass on 1:1.
- **Verified/normalized endpoints** (our verticals): priced for value, 3–10× upstream data cost.
- **Marketplace listings:** providers set the price; we take a **published** take rate (proposal: 10–15%, undercutting nothing but
  stated openly, unlike Monid and Orthogonal).
- **Free credit:** $1 on email + phone verification. Test keys are always free.

### 7.3 Wallet mechanics
- Top-up via Stripe Checkout ($5 minimum), auto-reload below a threshold.
- The balance is reserved before the call and settled after. A reservation that is never settled expires and is released by a sweeper.
- Agents cannot pay by themselves. The top-up URL is returned in the 402 body so the agent can hand it to its human.
- Phase D: x402 (USDC on Base) and MPP for keyless pay-per-call. Payment is verified before the call; failed calls are refunded to the
  wallet as credit (Orthogonal does not refund x402, so refunding is an advantage).

### 7.4 Unit economics to model before launch
- Upstream cost per call by category (from provider rate cards and reseller deals).
- Stripe fees on small top-ups (fixed fee dominates under $10, so set a minimum top-up).
- Free-credit abuse rate.
- Infra cost per 1M calls (estimate after a load test; the proxy is I/O-bound, so expect cents per 1k calls).

---

## 8. Catalog supply strategy (the hardest part)

Engineering can reach feature parity in months. **Catalog parity is a business-development problem.**

### 8.1 Legal prerequisite: resale rights
Many API terms forbid reselling or sharing access through a third party. For every provider served on **our** key:
- get a reseller / partner / marketplace agreement, **or**
- list it as **BYO-key only** (the customer's own key, never metered: legally safe, still useful), **or**
- use an aggregator that already grants resale (several competitors' catalogs are wrappers of DataForSEO, TikHub, Apify, SerpApi
  and scrapers).

### 8.2 Seed catalog for the MVP (300–500 endpoints)
Ranked by observed demand across all three competitors:
1. **SERP/search:** Serper, Brave, Exa, Tavily, DataForSEO SERP
2. **Scraping:** Firecrawl or ScrapingBee, plus one social scraper aggregator (TikHub or ScrapeCreators)
3. **Enrichment:** Hunter, Apollo, People Data Labs, an email verifier
4. **Finance/crypto:** Finnhub, Polygon, CoinGecko, FRED (public)
5. **Prediction markets:** Polymarket Gamma + CLOB (already integrated), Kalshi public API
6. **Weather (our wedge):** the full Nectre weather stack (NWS, IEM incl. MOS and CLI, aviationweather METAR, Open-Meteo
   forecast/ensemble/historical, NCEI GHCN-Daily, ECMWF open data, HRRR/GFS/NBM via Herbie), plus normalized endpoints
7. **Public/open data:** Wikipedia, OpenAlex, REST Countries, Frankfurter (already in `demo_sources/`), Census, GovInfo, CourtListener
8. **Generative media (Phase C/D):** via Replicate/fal/OpenRouter-style aggregators

### 8.3 Scaling to 2,500+
- Bulk OpenAPI import (existing importer), with an LLM-assisted card writer for summaries/examples, reviewed by a human.
- A `request_tool` queue plus "searches with no good match" analytics decide what to add next.
- Provider self-serve listing (Phase D) turns supply into a marketplace flywheel.

### 8.4 Catalog quality bar (differentiator)
Every listed endpoint has:
- at least one stored example request/response
- a health probe
- licence and freshness metadata
- an `as_of_field` where the data has one
- a routing eval question in `evals/`

Every release ships with routing accuracy (top-1/top-3) measured on the eval set.

---

## 9. Verified vertical endpoints (moat)

The pattern, proven first on weather (Part 1 of the current work):
1. Ingest the same quantity from several independent sources.
2. Normalize units, time zone, local-day boundaries and the **definition** of the quantity (e.g. "daily high" as NWS climate
   report vs routine hourly METAR max vs model grid value).
3. Cross-check: flag same-definition disagreements; report model bias against the authoritative definition.
4. Serve one answer with `definition`, `as_of`, `sources_agreeing`, `sources_disagreeing` and a confidence value.

Live finding (11 Dec 2026, 7 US stations):
- The NWS climate report and the hourly METAR maximum differ by 1°F on 9 of 14 station-days.
- GHCN-Daily lags about 8 days.
- Gridded models miss station lows by up to 7°F.

Raw-passthrough gateways cannot see these problems. A normalized endpoint can.

Candidate endpoints:
- `weather.daily_observed(station, date, definition)`
- `weather.bracket_odds(station, date, brackets)`
- `market.settlement_value(market_id)`
- `econ.release(series, date)` (settles CPI/NFP-style markets)
- sports result endpoints

Target buyers: prediction-market traders and agents, insurers, energy and commodity desks.

**Public track record:** the existing hash-chained prediction log (paper-trading harness) becomes a public calibration page
(Brier score vs market, CLV), proof of data quality that no competitor can show.

---

## 10. Security, privacy, compliance

| Area | Requirement |
|---|---|
| SSRF / egress | Keep `executor.py` protections (private-IP block, redirect allow-list, credential stripping); run egress through a dedicated proxy with an allow-list per source; hosted mode never allows `ALLOW_PRIVATE` |
| Provider keys | KMS envelope encryption; decrypted in memory per call; never logged; rotated; per-source scoping |
| Customer keys | Stored as salted hashes; prefix shown; scopes and expiry; immediate revocation |
| Prompt-injection | Existing `UNTRUSTED_NOTE` in every envelope; size caps to protect agent context |
| Data retention | Default: store request metadata and hashes only, not bodies; org-level `retention_policy` (none/metadata/full); published policy |
| Abuse | Free-credit verification, rate limits per key/IP, anomaly alerts on spend spikes, provider ToS enforcement (e.g. no scraping of disallowed targets) |
| Compliance | ToS, privacy policy, DPA template, GDPR data export/delete; SOC 2 Type I in year one if selling to enterprise |
| Payments | Stripe handles card data (no PCI scope); x402 wallets verified on-chain before execution |
| Brand/IP | Feature parity only. No use of competitors' names, logos, copy or page layouts in product or marketing beyond factual comparison |

---

## 11. Reliability and operations

- **SLOs (proposal):** 99.9% gateway availability (excluding upstream failures); p95 gateway overhead < 80 ms.
- **Upstream health:** scheduled probes per endpoint (generalizing `weather/ping.py`), plus passive stats from every call.
  Endpoints below 90% 7-day success are auto-flagged "degraded" in search results.
- **Failover:** routed capability tools try the next-ranked provider on 5xx/timeout. Each call is charged only once.
- **Status page** with per-provider health (also a reliability-transparency feature).
- **Runbooks:** upstream outage, a leaked provider key (rotate + re-encrypt), wallet/ledger mismatch (ledger is the source of truth,
  wallet is recomputable), a stuck reservation sweeper.

---

## 12. Roadmap

| Phase | Weeks | Scope | Exit criteria |
|---|---|---|---|
| **A: Foundation** | 1–3 | FastAPI service wrapping Registry/Router/Executor; storage interface + Postgres; Redis; orgs/users/keys/agent tokens; usage ledger (hash-chained); non-GET methods + body params in `Endpoint`; passthrough mode; CI | End-to-end call with a key against a mocked provider; ledger `verify_chain` passes; 0 regressions in the existing 65 tests |
| **B: MVP launch** | 4–9 | Price model + quotes; policy engine (max-cost, budgets, allow-lists, dry run, test keys); Stripe wallet + auto-reload + free credit; charge-on-success settlement; hosted MCP with OAuth; REST + OpenAPI; client CLI; seed catalog 300–500 eps with resale rights; public catalog pages, docs, `llms.txt`; status page; ToS/privacy/retention policy | Paying external users; budget/cap tests green; < 1% billing disputes |
| **C: Quality** | 10–13 | Reliability stats + rankings; routed capabilities with failover; BYO keys + fallback; feedback/dispute/refund; routing eval 500+ questions; first verified vertical endpoints (weather) | Failover tested; routing top-3 ≥ 90% on the eval set |
| **D: Marketplace + rails** | 14–20 | Provider self-serve listing, review queue, Stripe Connect payouts, published take rate; x402 + MPP; tenants and end-user budgets; async media jobs + webhooks; Python/TS SDKs | First 10 third-party providers listed and paid out |
| **E: Scale** | 20+ | Catalog to 2,500+; second vertical (event settlement / economic releases); self-host enterprise edition; SOC 2 Type I; second region | Catalog parity; first enterprise self-host customer |

### 12.1 Team (proposal)
- 1 backend lead (gateway, policy, ledger)
- 1 backend/infra engineer (Postgres/Redis/queue, deploy, observability, security)
- 1 full-stack engineer (dashboard, catalog site, docs, SDK/CLI)
- 1 integrations engineer (catalog supply, importers, probes, verticals)
- 0.5 BD / partnerships for reseller agreements, starting in week 1
- Part-time legal review for ToS, DPA and reseller contracts

### 12.2 Budget lines to estimate (not yet costed)
Upstream prepaid float for platform keys; hosting (managed Postgres, Redis, containers); Stripe fees; KMS; observability;
legal; SOC 2 auditor.

---

## 13. KPIs
- **Activation:** % of sign-ups making a paid call within 7 days.
- **Discovery quality:** routing top-1/top-3 accuracy; % of searches with no good match.
- **Reliability:** gateway availability; per-category upstream success; failover save rate.
- **Money:** GMV (gross call spend), net revenue, take rate, gross margin per category, dispute/refund rate, free-credit abuse rate.
- **Supply:** endpoints live; endpoints with resale rights; marketplace providers; time-to-list.
- **Retention:** weekly active keys; net revenue retention by org.

---

## 14. Risks and mitigations

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Can't obtain resale rights at scale | High | High | BYO-key listings; aggregator partners; marketplace self-listing; lead with verticals we own |
| Competitors already have 3–4k endpoints and distribution | High | Medium | Don't compete on count first; compete on trust, verticals, self-host, transparency |
| Thin margins on commodity resale | High | Medium | Value pricing on verified endpoints; volume deals upstream; marketplace take rate |
| Billing bugs erode trust | Medium | High | Integer micro-USD, reservation/settle, hash-chained ledger, property tests, daily reconciliation |
| Upstream outages blamed on us | High | Medium | Failover, status page, charge-on-success, transparent reliability stats |
| Proxy abuse (scraping misuse, fraud) | Medium | High | Verification, rate limits, anomaly detection, per-provider usage policies |
| Data-retention / privacy concerns | Medium | High | Default metadata-only retention, published policy, self-host option |
| Open-source licence lets competitors host our code | Medium | Medium | Decide AGPL + commercial licence for the hosted core (current repo is GPL-3.0, which does not cover network use) |

---

## 15. Open decisions for the CTO
1. **Payments order:** Stripe first (recommended; most customers are card-based developers) vs x402 first (crypto-native audience).
2. **Licence:** keep GPL-3.0, or move the core to AGPL-3.0 + a commercial licence for the hosted/enterprise edition.
3. **Web stack:** Next.js app vs server-rendered pages for the MVP catalog and dashboard.
4. **Hosting/region:** Fly.io vs AWS; US-only at launch vs US + EU.
5. **Pricing policy:** zero markup on commodity endpoints (parity with treg) vs a small uniform margin; the published marketplace take rate.
6. **First vertical after weather:** event/prediction-market settlement vs economic releases vs sports.
7. **Brand:** product name and domain for the hosted service (separate from the open-source `nectre-gate`).

---

## 16. Sources (retrieved 11 Dec 2026)
- Monid: https://monid.ai · https://monid.ai/docs · https://monid.ai/tools.md · https://monid.ai/tools/weather.md ·
  https://monid.ai/tools/prediction-markets.md · https://monid.ai/tools/equities.md · https://monid.ai/docs/guide/pricing
- treg: https://treg.to · https://treg.to/catalog · https://treg.to/llms.txt · https://treg.to/pricing
- Orthogonal: https://www.orthogonal.com/ · https://www.orthogonal.com/catalog · https://www.orthogonal.com/docs ·
  https://www.orthogonal.com/docs/concepts/pricing · https://www.orthogonal.com/docs/payments ·
  https://www.orthogonal.com/docs/limits · https://www.orthogonal.com/sell
- Third-party: https://www.eesel.ai/blog/treg · https://www.eesel.ai/blog/treg-alternatives ·
  https://apis.io/providers/monid/ · https://apis.io/providers/orthogonal/ ·
  https://www.newswire.ca/news-releases/orthogonal-raises-4-3m-seed-for-ai-agent-service-discovery-orchestration-and-payments-across-the-internet-822267904.html

Notes: some details come from summaries of long pages, not verbatim text (Orthogonal prediction-market listings, the treg licence
terms). `treg.to/tools` returned HTTP 401. Verify prices and counts before external use.

