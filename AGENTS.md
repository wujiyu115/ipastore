# AGENTS.md

## Testing rule (mandatory)

After changing backend code, update/add tests under `backend/tests/` and run the full suite before claiming done:

```bash
cd backend && .venv/bin/python -m pytest tests/ -q
```

## Layout

- `backend/`: FastAPI app (`app.py`), SQLite settings+repos (`db.py`), IPA plist/icon parsing (`ipa.py`), GitHub discovery/download (`github.py`), sync loop (`watcher.py`), source JSON (`source.py`).
- `frontend/`: Vite + React + TS admin UI.
- 源格式固定为轻松签 / 全能签的 `{name, identifier, sourceURL, apps:[...]}`，见 README。
