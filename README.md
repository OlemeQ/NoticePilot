# NoticePilot

NoticePilot turns university notices into reviewable calendar events. Use the
browser to load a synthetic example or paste notice text, inspect the supporting
evidence, and export selected events as an `.ics` file.

The local demo uses React and Vite, a mock Express analysis API, and authored
fixtures. It runs without an API key, database, or live university request.

## Run the demo

Install Node.js 22 (22.12 or newer). From the repository root:

```sh
npm ci --ignore-scripts --no-audit --no-fund
npm run dev:server
```

In a second terminal:

```sh
npm run dev -- --host 127.0.0.1
```

Open `http://127.0.0.1:5173` and load the sample notice. Select the events you want
to export after reviewing their dates and evidence.

[Installation and local demos](docs/INSTALL.md) · [Architecture](docs/ARCHITECTURE.md) ·
[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

## License

The NoticePilot project code and documentation are available under the
[MIT License](LICENSE) with Copyright (c) 2026 OlemeQ.

Third-party material retains its applicable licenses and notices. Source
notices are in [licenses/](licenses/). The browser build includes the
project license at `dist/LICENSE`, the Vite template notice under
`dist/licenses/`, and the generated `dist/third-party-licenses.md`. Keep
these files with the browser bundle. See the
[installation guide](docs/INSTALL.md#docker-demo) for the demo notice URL.

This source release remains a review candidate.
