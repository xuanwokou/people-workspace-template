"""Compatibility entry point. No default accounts and no import side effects."""

from manage import main

if __name__ == "__main__":
    raise SystemExit(main(["create-admin"]))
