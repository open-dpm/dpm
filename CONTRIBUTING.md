# Contributing to DPM

Thank you for your interest in the project. Contributions are welcome.

## Development setup

```bash
git clone https://github.com/open-dpm/dpm.git
cd dpm
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest
```

## Workflow

1. Fork / branch from `main`
2. Conventional Commits (English): `feat(validators): add X`
3. Ensure `pytest` passes
4. Open PR with description and test plan

## Contributor License Agreement

DPM is dual-licensed (AGPL-3.0 and a separate commercial license), so every contributor must
agree to the [Contributor License Agreement](CLA.md) once. When you open your first pull
request, the CLA bot will ask you to sign by posting this comment on the PR:

> I have read the CLA Document and I hereby sign the CLA

The bot records your signature and won't ask again. PRs cannot be merged until the CLA is signed.

## Code style

- Python 3.11+
- Type hints where practical
- Write the primary documentation and user-facing messages in English. Keep optional translations under `docs/<language>/`. Link to the English original and identify the release the translation covers.
- When editing a translated guide, compare both versions for who acts, what the check proves and what happens next. Check examples, units and links. If a translation falls behind, label its covered version and direct readers to the current English guide.
- Commit messages: Conventional Commits, English, single line

## Documentation

Guides in `docs/` have a Russian version in `docs/ru/`. Change both in the same pull request; `tests/test_docs.py` compares their sections and commands.
