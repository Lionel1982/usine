# Contributing to Usine

Usine is an early-stage local-first production engine. Contributions that improve reliability, clarity, tests and documented integrations are welcome.

Read the relevant document in `docs/`, inspect nearby tests, and check the current branch status before changing code. Keep documentation aligned with behavior that is implemented and tested.

```bash
uv venv
uv pip install -e ".[dev]"
pytest
ruff check src tests
```

Add or update focused tests with behavior changes. Do not commit local homes, model outputs, credentials, personal paths or generated artifacts. In pull requests, explain the user-visible result, tests run, and any local model, GPU or application requirements. Clearly label experimental and planned behavior.
