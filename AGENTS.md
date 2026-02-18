# Agent Instructions

- Use the `Makefile` as the source of truth for environment-aware commands.
- For dependency setup, use `make install` (it provisions/uses `.venv`).
- For running the app, use a `make` target (for example `make run`) instead of calling system Python directly.
- For tests, use `make test` so test execution uses the project `.venv`.
- If a needed run/test/install target is missing, add/update the `Makefile` target first, then use it.
