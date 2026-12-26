# Getting started

## Requirements

- Python 3.11 or newer
- `uv` or pip
- A local model or external application only when a chosen component requires it

## Run the dashboard demo

```powershell
uv venv
uv pip install -e ".[dev]"
usine init
usine serve --demo
```

Open `http://127.0.0.1:8765`.

The demo exercises the dashboard with simulated components. It does not claim that a real model or multimedia production has run.

## Inspect and test

```powershell
usine doctor
usine components --check
usine skills
pytest
ruff check src tests
```

Hardware-dependent integrations may need their own local service and configuration.
