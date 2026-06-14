# Contributing

Janus is source-available under the [Business Source License 1.1](LICENSE). The
source is open for you to read, run for non-production use, and modify for your
own needs. It is a commercial product, so external contributions are reviewed
selectively and may be declined; please open an issue to discuss any substantial
change before sending a pull request.

## Development setup

```bash
git clone https://github.com/fa8i/janus-assistant
cd janus-assistant
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,telegram]"
```

## Before opening a PR

```bash
ruff check src tests      # lint (must pass)
pytest -q                 # full test suite (must pass)
```

- Keep changes focused; match the style of the surrounding code.
- Add or update tests for behavior changes.
- Do not include secrets, personal data or machine-specific paths.
- User-facing strings are bilingual (English/Spanish) via `janus.i18n.t(...)`.

## Reporting bugs

Open an issue with steps to reproduce and the output of `janus doctor`. For
security issues, follow [SECURITY.md](SECURITY.md) instead.
