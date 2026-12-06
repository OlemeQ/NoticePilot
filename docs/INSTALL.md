# Install and run NoticePilot

Use Node.js 22.12 or newer within the Node 22 series. The local browser demo
requires npm. Crawler examples and the complete public test command also use
Python 3.12 and a virtual environment.

## Browser and mock API

```sh
npm ci --ignore-scripts --no-audit --no-fund
npm run dev:server
```

In another terminal, run `npm run dev -- --host 127.0.0.1` and open
`http://127.0.0.1:5173`. Vite proxies API requests to `127.0.0.1:3001`.
Use the bundled sample or paste a synthetic notice. The mock API is also
available directly:

```sh
curl --fail http://127.0.0.1:3001/api/health
curl --fail http://127.0.0.1:3001/api/analyze \
  -H 'Content-Type: application/json' \
  --data '{"mode":"mock","language":"en","noticeTitle":"Example workshop","noticeText":"Submit your example registration by 2026-12-21."}'
```

The `ai` analysis mode is a stub. The demo uses `mock`. Build the frontend with
`npm run build`, which writes the browser bundle to `dist/`.
Keep `dist/third-party-licenses.md` with the rest of `dist/` when distributing
the browser bundle. It contains the license notices for bundled dependencies
and generated browser runtime code.

## Offline crawler and calendar

From the repository root, set up Python:

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip --isolated install -r packages/noticepilot-knu-crawler/requirements.txt
```

Run the offline commands from the crawler directory:

```sh
cd packages/noticepilot-knu-crawler
python -B knu_crawler_probe.py --offline-parser-check
python -B knu_crawler_probe.py --offline-detail-check
python -B knu_observation_collector.py --offline-check
python -B noticepilot_candidate_extractor.py --offline-candidate-check
demo_dir="$(mktemp -d)"
python -B noticepilot_ics_exporter.py --offline-export-check --output-dir "$demo_dir"
```

The last command creates `noticepilot.ics` under the temporary directory.
Use the `--offline-*` flags for fixture verification. The crawler also has
explicit live collection modes that contact its configured sources.

## Optional local S-Lite SQLite demo

From the repository root, create a private test directory and bootstrap the
database from synthetic notices:

```sh
sandbox="$(mktemp -d)"
chmod 700 "$sandbox"
python3 -B packages/noticepilot-knu-crawler/tools/build_synthetic_foundation.py \
  --output-dir "$sandbox/foundation"
python3 -B server/python/slite_maintenance.py bootstrap \
  --database-path "$sandbox/slite.sqlite3" \
  --foundation-root "$sandbox/foundation"
```

To use that database with the loopback API, see the optional S-Lite variables in
[the environment example](../.env.example). Supply an administrative key
through the process environment and set `NOTICEPILOT_ENABLE_SLITE_FEED=true`.
Keep the SQLite database, key, and generated
capability URLs private.

## Docker demo

With Docker and the Compose plugin:

```sh
docker compose up --build
```

Open `http://127.0.0.1:8080`. The demo image serves the built browser
application, the health endpoint, and the mock analysis API. The Compose file
binds the host port to loopback and requires no database or credentials.

The browser notices are available at
`http://127.0.0.1:8080/third-party-licenses.md`. After building locally, verify
that the demo serves the same notice file:

```sh
node scripts/verify-browser-license-response.mjs http://127.0.0.1:8080
```

The optional [Render Blueprint](../render.yaml) uses the same demo image.
It configures a single Docker web service and leaves automatic deployment off.

The alternate `docker-compose.public-beta.yml` template uses the `runtime`
image target. It requires a separate local PostgreSQL environment and an
authorized official academic schedule file that matches the authority
validator. Set `NOTICEPILOT_ACADEMIC_PARENT_SCHEDULE_PATH` to the local input path
and supply `POSTGRES_PASSWORD` through the process environment.
The optional macOS published-notice installer uses the same schedule variable.
The schedule and production data are outside this source distribution. Use the
default demo for clean-room verification.

## Environment and checks

[.env.example](../.env.example) documents supported variables. Starting Node
does not load this file automatically. Pass selected variables through the
process environment or configure your process manager explicitly.

Run the public checks after installing the Node and Python dependencies.
The workflow contract check uses Ruby and its bundled Psych YAML parser.
Verify that `ruby -rpsych -e 'puts Psych::VERSION'` runs before starting the checks.
Bash 5 or newer is required to exercise the public-beta shutdown tests.

On macOS, [install Bash with Homebrew](https://formulae.brew.sh/formula/bash)
and put its executable directory first on `PATH` in the terminal running npm.

```sh
brew install bash
export PATH="$(brew --prefix bash)/bin:$PATH"
bash --version
```

With Node 22 and Bash 5 on `PATH`, run the public CI command and the focused
shutdown suite:

```sh
npm run ci:javascript
npm run test:public-beta-bash5
```

The public CI command builds the UI, runs the public Node and incremental
crawler tests, validates the synthetic corpus, runs selected Python fixture
tests, and performs the high-severity npm dependency audit. The focused
shutdown command checks the Bash version before running its suite. Historical
baselines, authoritative academic seed inputs, and physical calendar clients
require separate evidence.
