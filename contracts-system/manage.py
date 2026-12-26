"""Local, explicit administration. Importing this module does not create a DB."""

import argparse
import getpass
import ipaddress
import json
import os
from pathlib import Path
import sys

from app import MAX_REQUEST_BYTES, configuration, create_app


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local personnel system")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Serve locally using Waitress")
    run.add_argument("--host", default=os.environ.get("CONTRACTS_HOST", "127.0.0.1"))
    run.add_argument("--port", type=int, default=os.environ.get("CONTRACTS_PORT"))
    commands.add_parser(
        "check-config", help="Inspect configuration without creating files or a database"
    )
    admin = commands.add_parser(
        "create-admin", help="Interactively create the first administrator only"
    )
    admin.add_argument("--username")
    admin.add_argument("--full-name")
    admin.add_argument("--email")
    args = parser.parse_args(argv)
    if args.command == "check-config":
        config = configuration()
        token_file = Path(config["STAFF_API_TOKEN_FILE"])
        try:
            token_file_ready = token_file.is_file() and token_file.stat().st_size > 0
        except OSError:
            token_file_ready = False
        print(
            json.dumps(
                dict(
                    service="contracts",
                    instance_directory_exists=Path(config["INSTANCE_PATH"]).is_dir(),
                    sqlite_configured=str(config["SQLALCHEMY_DATABASE_URI"]).startswith("sqlite:"),
                    signing_key_configured=bool(config["SECRET_KEY"])
                    or Path(config["SECRET_KEY_FILE"]).is_file(),
                    staff_api_configured=bool(config["STAFF_API_URL"]),
                    staff_token_available=bool(config["STAFF_API_TOKEN"]) or token_file_ready,
                    session_cookie_name=config["SESSION_COOKIE_NAME"],
                ),
                indent=2,
            )
        )
        return 0
    try:
        app = create_app()
        if args.command == "run":
            port = args.port if args.port is not None else app.config["PROFILE"].contracts_port
            if not 1 <= port <= 65535:
                raise ValueError("Choose a valid local port.")
            try:
                loopback = args.host == "localhost" or ipaddress.ip_address(args.host).is_loopback
            except ValueError:
                loopback = False
            if not loopback and not app.config["SESSION_COOKIE_SECURE"]:
                raise ValueError("Shared hosting requires approved HTTPS and secure cookies.")
            from waitress import serve

            print("Contracts service starting on the configured local address.", flush=True)
            serve(
                app,
                host=args.host,
                port=port,
                threads=4,
                max_request_body_size=MAX_REQUEST_BYTES,
                inbuf_overflow=MAX_REQUEST_BYTES + 1024 * 1024,
                clear_untrusted_proxy_headers=True,
            )
            return 0
        from auth_routes import create_initial_admin, initial_admin_values

        form = dict(
            username=args.username or input("Administrator username: "),
            full_name=args.full_name or input("Display name: "),
            email=args.email or input("Account email: "),
        )
        form["password"] = getpass.getpass("Password (12 to 128 characters): ")
        form["password_confirm"] = getpass.getpass("Confirm password: ")
        values, errors = initial_admin_values(form)
        if errors:
            print(
                "Invalid administrator details. Check the required fields and password policy.",
                file=sys.stderr,
            )
            return 1
        with app.app_context():
            create_initial_admin(values)
        print("Initial administrator created. Sign in with the credentials you chose.")
        return 0
    except Exception:
        # Native database/URL exceptions may include configuration or user data.
        # Do not echo them, password values, API credentials or raw SQL.
        print(
            "Unable to complete this operation. Check local configuration, setup state and storage.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
