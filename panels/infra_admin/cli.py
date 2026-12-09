"""`python -m panels.infra_admin.cli <command>`

    create-owner --email <e-mail>       first owner (password via getpass, TOTP in the browser)
    reset-totp --email <e-mail>         lost authenticator
"""

from __future__ import annotations

import sys

from panels.common import cli
from panels.infra_admin.app import create_app


def main(argv: list[str] | None = None) -> int:
    return cli.main(create_app, "python -m panels.infra_admin.cli", sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())
