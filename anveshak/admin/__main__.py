"""`python -m anveshak.admin serve`"""

import sys

import uvicorn

from anveshak.admin.app import AdminSettings, create_admin


def main(argv: list[str]) -> int:
    if argv[1:] != ["serve"]:
        print("usage: python -m anveshak.admin serve", file=sys.stderr)
        return 2
    settings = AdminSettings()
    # the address comes from the validated settings only: there is no command-line way to widen it
    uvicorn.run(
        create_admin(settings),
        host=settings.admin_bind,
        port=settings.admin_port,
        log_config=None,
        access_log=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
