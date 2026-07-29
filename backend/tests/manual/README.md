# Manual Verification Scripts

These are ad-hoc, standalone scripts for manual verification of specific subsystems
(onchain whale transfers, news pollers, auth flows, etc.). They are **not** pytest
tests and are not collected by the pytest runner (see `tests/pytest.ini` for collection
roots — `tests/manual/` is excluded).

## Why kept (not deleted)

These scripts remain useful for:
- Quick smoke-testing a provider after key rotation / config change;
- Reproducing a bug report against the real upstream API;
- Verifying new onchain RPC endpoints before wiring into the poller.

## Running

Each script is standalone and uses the backend's async primitives directly:

```bash
# from backend/ root (venv active)
python -m tests.manual.test_whale
python -m tests.manual._debug_auth   # ⚠️ uses a throwaway test account, not real creds
```

## Notes

- `_debug_auth.py` / `_debug_password.py` use throwaway `@test.com` accounts for auth
  flow verification — they are **not** backdoors and contain no real credentials.
- L2 cleanup (2026-07-26): moved out of `backend/` root to keep the package root clean
  and prevent these scripts from being mistaken for production modules.
