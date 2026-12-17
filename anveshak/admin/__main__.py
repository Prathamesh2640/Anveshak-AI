"""`python -m anveshak.admin serve` runs the listener; `python -m anveshak.admin purge` runs one purge and exits."""

import asyncio
import json
import sys

import uvicorn

from anveshak.admin.app import AdminSettings, create_admin
from anveshak.admin.purge import purge
from anveshak.core.common.db import Database
from anveshak.core.common.redis import connect


async def _purge_once(settings: AdminSettings) -> int:
    db = Database(settings, role="anv_maint", password=settings.anv_maint_password)
    state = connect(settings.redis_state_host, settings.redis_state_port, settings.redis_password)
    try:
        deleted = await purge(db, state, by="cli")
    finally:
        await db.close()
        await state.aclose()
    print(json.dumps({"purged": deleted}))
    return 0 if deleted is not None else 1  # null: another purge is running


def main(argv: list[str]) -> int:
    command = argv[1:]
    if command == ["serve"]:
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
    if command == ["purge"]:
        return asyncio.run(_purge_once(AdminSettings()))
    print("usage: python -m anveshak.admin serve|purge", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
