# Agent notes

Setting up this repository on a Mac (tools, clone, checks, desktop widget): follow [docs/mac-setup.md](docs/mac-setup.md).

How the pieces fit is in [README.md](README.md). Things the files won't tell you:

- **The daily workflow owns `history.json`** and commits it every day. Run `git pull --rebase` before pushing. Run `scripts/pick.py` only with `--check`, or with `--root` pointing at a copy of `quotes.md` and `history.json`.
- **`scripts/scriptwidget_watchdog.py` runs on the Python that ships with macOS (3.9).** Keep its syntax 3.9-compatible; a test runs it with `/usr/bin/python3`.
- **A Mac widget stuck on an old quote** is almost always a ScriptWidget update. Read the README's "ScriptWidget updates freeze the Mac widget" first.
- **Before committing**, run the checks in [.github/workflows/checks.yml](.github/workflows/checks.yml). Coverage must stay at 100%.
- **The app with accounts is in `app/`.** Use the words in [GLOSSARY.md](GLOSSARY.md). `app/quotes_app` reuses `scripts/pick.py`, which `app/build.sh` copies next to it.
- **This repository is public.** AWS account ids, email addresses, widget links and the Google client secret must never be committed. They belong in the ignored `terraform.tfvars` and `backend.hcl`.
