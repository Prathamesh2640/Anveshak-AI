import pytest

from anveshak.core.tenancy.abuse import Abuse, Standing
from anveshak.core.tenancy.limits import Limits, Policy, Verdict


class OpenLimits(Limits):
    """Unit tests have no redis-state: everything is allowed here. The real limits have integration tests."""

    def __init__(self, state, db, tenancy) -> None:
        super().__init__(state, db, tenancy)
        self.flags: dict[str, bool] = {}

    async def policy(self) -> Policy:
        roomy = self.tenancy.keyless.model_copy(update={"max_results": 5})
        return Policy({"anon": roomy}, self.tenancy.keyless, self.tenancy.per_ip, self.flags, 0)

    async def bucket(self, key, per_min, name, *, period_s=60) -> Verdict:
        return Verdict(True, per_min, per_min, 0, name)

    async def daily(self, counts, name) -> Verdict:
        return Verdict(True, counts[0][1], counts[0][1], 0, name)

    async def hold_stream(self, key, run, limit, ttl_s=130) -> bool:
        return True

    async def release_stream(self, key, run) -> None:
        pass


class NoAbuse(Abuse):
    """Nobody has done anything wrong in a unit test."""

    async def add(self, subjects, kind) -> None:
        pass

    async def standing(self, subjects) -> Standing:
        return Standing(0, 0, False, {})

    async def repeated(self, subjects, digest) -> None:
        pass


@pytest.fixture(autouse=True)
def open_limits(monkeypatch):
    monkeypatch.setattr("anveshak.api.app.Limits", OpenLimits)
    monkeypatch.setattr("anveshak.api.app.Abuse", NoAbuse)
