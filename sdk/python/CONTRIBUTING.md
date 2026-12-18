# Contributing to the TeleStore Python SDK

Report bugs and propose features in the SDK issue tracker. For public API or server-contract changes, discuss the proposal in an issue first. Fork this repository, create a topic branch, and submit a focused pull request.

## Set up and test

Use Python 3.10 or newer. From your fork:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]" build "twine>=7,<8"
python -m pytest -q
python -m build
python -m twine check --strict dist/*
```

On Windows PowerShell, activate with `.venv/Scripts/Activate.ps1` instead. The tests use mocked HTTP and need no Telegram account or running server. GitHub Actions tests Python 3.10 and 3.12.

Add regression coverage for changed behavior. Keep request identity, retry behavior, bounded memory, and existing client methods compatible; document any intentional breaking change or server requirement. Never include real API keys, private file links or customer content.

Explain the issue, change and verification in the PR. A maintainer reviews passing checks before merging. SDK releases are made by maintainers through the verified release workflow.

The project is MIT licensed. Keep existing notices and contribute only material you have the right to share. Report vulnerabilities privately through the repository's Security tab.
