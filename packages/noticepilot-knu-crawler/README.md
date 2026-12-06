# NoticePilot crawler

The crawler turns board listings and detail records into normalized notice
documents. It derives calendar candidates, evaluates publication policy, and
serializes selected events to ICS.

Use [the offline walkthrough](../../docs/INSTALL.md#offline-crawler-and-calendar)
with the authored files in [samples/synthetic](samples/synthetic/). To generate a
local test foundation, run `python3 -B tools/build_synthetic_foundation.py
--output-dir /absolute/path/to/empty-foundation` from this directory.

[Python requirements](requirements.txt) · [Schemas](schemas/) ·
[PostgreSQL migrations](migrations/postgresql/)

The live collection commands use explicit source configuration. Fixture tests
operate on synthetic data. The optional academic authority workflow requires
its independently authorized source document.
