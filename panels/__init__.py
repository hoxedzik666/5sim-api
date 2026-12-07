"""Management panels (INFRA_V2 section 7): WAF panel, infra admin and the infra-status sidecar.

One image (`platform-panels`, `panels/Dockerfile`) runs every panel process; the entry points are
listed in `.docs/architecture/INFRA_V2_CONTRACTS.md` section 1. Shared code lives in
`panels.common`; this package itself imports nothing so `python -m panels.<x>` stays cheap.
"""
