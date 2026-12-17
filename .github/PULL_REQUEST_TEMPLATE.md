## What and why
<!-- One or two sentences: what changes, and which requirement, hard case or issue it serves. -->

## Module(s) touched
<!-- Only touch your own module. If you must edit another module, say why and tag its owner. -->

## How I tested it
- [ ] New or changed behaviour has a test (for TDD features: the failing test is in an earlier commit)
- [ ] `ruff check . && ruff format --check .` passes
- [ ] `pytest --cov=app` passes locally

## AI use
- [ ] I used no AI for this change
- [ ] I used AI (tool and model: ______). I ran the code, I understand every line, and the tool is named in the commit message if it wrote more than half
- [ ] If AI output was wrong or rejected, I added an entry to `docs/prompt-log.md`

## Reviewer checklist
- [ ] Merged with a **merge commit or rebase, not squash** (squash hides the red/green TDD history)
- [ ] No secrets, real personal data or other teams' code
