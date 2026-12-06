# Contributing

Start with the [installation guide](docs/INSTALL.md) and run the tests for the
part of the project you change. For an integration check, install the documented
dependencies and run `npm run ci:javascript` from the root.

Use synthetic notice content in issues, tests, and documentation. A regression
fixture should contain only the fields and strings needed to demonstrate the
behavior. Preserve schema validation, adapter boundaries, and review or
publication decisions when changing data flow.

Open a pull request with the behavior change, the verification command and
result, and any fixture or migration impact. Public CI runs with read-only
repository permissions and human review governs merge decisions.

Report security issues through the procedure in [SECURITY.md](SECURITY.md).
