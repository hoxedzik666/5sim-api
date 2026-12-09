"""Fixtures for the infra admin tests.

Re-uses the throwaway PostgreSQL cluster fixtures of `panels/tests/conftest.py` (run on their own,
`pytest panels/infra_admin/tests` starts one cluster; together with `panels/tests` pytest starts one
per directory) and adds the fake infra-status server and infra app/user fixtures from `support.py`.
"""

from panels.infra_admin.tests.support import (  # noqa: F401 - pytest fixtures
    fake_status,
    infra_app,
    infra_clean,
    infra_signed_in,
    infra_user,
)
from panels.tests.conftest import engine, panel_config, pg_url  # noqa: F401 - pytest fixtures
