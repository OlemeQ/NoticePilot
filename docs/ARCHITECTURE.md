# Architecture

The browser accepts notice text and lets a user review candidate deadlines and
events before export. React renders the review interface. Vite serves the
development frontend and proxies local API requests. Express applies request and
response validation around the mock analysis handler. The browser exports
selected events with its ICS serializer.

The Python crawler is a separate input path. It parses board listing and detail
records, normalizes notice content, extracts candidates, and applies publication
policy before constructing event and subscription projections. The bundled
inputs are synthetic and run through offline modes.

| Boundary | Implementation |
| --- | --- |
| Browser, review state, local export | [src](../src/) |
| HTTP routes, legacy projections, strict schemas and adapters | [server/src](../server/src/) |
| Shared calendar and public demo policy | [shared](../shared/) |
| Crawler, decisions, registry and feed generation | [Crawler package](../packages/noticepilot-knu-crawler/) |
| SQLite S-Lite bridge and optional PostgreSQL runtimes | [server/python](../server/python/) |
| PostgreSQL schema | [Migrations](../packages/noticepilot-knu-crawler/migrations/postgresql/) |
| Synthetic corpus and expectations | [test-corpus](../test-corpus/) |

## Data boundaries

Adapters normalize manual, crawler, and persisted inputs before passing them to
core domain consumers. Candidate events carry source evidence and review state.
Publication and feed eligibility are evaluated separately from candidate
extraction.

S-Lite stores subscription state in a local SQLite database. Its reference
foundation can be generated offline from synthetic notices. The PostgreSQL
runtimes have separate migration and persistence contracts. The academic
authority path requires the official input identified by its validator. The
database-free demo uses the browser and mock API path.

## Further reading

- [Notice canonicalization](architecture/crawled-notice-canonicalization-contract.md)
- [Collection](architecture/general-notice-collection-v1.md)
- [Published notice feeds](architecture/published-notice-calendar-feed-v0.1.md)
- [S-Lite persistence](architecture/slite-durable-feed.md)
- [Subscription foundation](architecture/subscription-foundation-contract.md)
