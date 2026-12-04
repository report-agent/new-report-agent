"""CLI tool to reset an admin password.

Usage:
    python -m app.gateway.auth.reset_admin
    python -m app.gateway.auth.reset_admin --email admin@example.com

Writes the new password to ``.deer-flow/admin_initial_credentials.txt``
(mode 0600) instead of printing it, so CI / log aggregators never see
the cleartext secret.
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import sys

from app.gateway.auth.credential_file import write_initial_credentials
from app.gateway.auth.password import hash_password
from app.gateway.auth.repositories.factory import create_user_repository


async def _run(email: str | None) -> int:
    from deerflow.config import get_app_config
    from deerflow.persistence.engine import (
        close_engine,
        get_session_factory,
        init_engine_from_config,
    )

    config = get_app_config()
    await init_engine_from_config(config.database)
    try:
        sf = get_session_factory()
        if sf is None:
            print("Error: persistence engine not available (check config.database).", file=sys.stderr)
            return 1

        repo = create_user_repository(sf)

        if email:
            user = await repo.get_user_by_username(email) if (getattr(repo, "email_free", False) is True) else await repo.get_user_by_email(email)
        else:
            user = next((u for u in await repo.list_users() if u.system_role == "admin" and not u.disabled and u.password_hash), None)

        if user is None:
            if email:
                print(f"Error: user '{email}' not found.", file=sys.stderr)
            else:
                print("Error: no admin user found.", file=sys.stderr)
            return 1

        if user.system_role != "admin" or user.oauth_provider:
            print("Error: only local admin credentials may be reset.", file=sys.stderr)
            return 1
        account = user.username or user.email
        new_password = secrets.token_urlsafe(16)
        user.password_hash = hash_password(new_password)
        user.token_version += 1
        user.needs_setup = True
        await repo.update_user(user)

        cred_path = write_initial_credentials(account, new_password, label="reset", identifier_label="username" if getattr(repo, "email_free", False) is True else "email")
        print(f"Password reset for: {account}")
        print(f"Credentials written to: {cred_path} (mode 0600)")
        print("Next login will require setup (password).")
        return 0
    finally:
        await close_engine()


def main() -> None:
    parser = argparse.ArgumentParser(description="Reset admin password")
    parser.add_argument("--username", help="Local admin username")
    parser.add_argument("--email", help="Admin email (default: first admin found)")
    args = parser.parse_args()

    from dotenv import load_dotenv

    from deerflow.env import load_selected_env_file

    if not load_selected_env_file():
        load_dotenv()

    exit_code = asyncio.run(_run(args.username or args.email))
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
