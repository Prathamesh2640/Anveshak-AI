"""A fault switch for drills: one provider's calls fail, so a fall back can be watched on a running stack."""

import httpx

# the host each provider is called on; `local` is whatever LLAMA_URL names, so it cannot be drilled this way
HOSTS = {
    "groq": "api.groq.com",
    "gemini": "generativelanguage.googleapis.com",
    "openrouter": "openrouter.ai",
    "workers_ai": "api.cloudflare.com",
}
FAULTS = ("429", "500", "timeout")


class _Fault(httpx.AsyncBaseTransport):
    def __init__(self, host: str, fault: str, inner: httpx.AsyncBaseTransport) -> None:
        self.host, self.fault, self.inner = host, fault, inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host != self.host:
            return await self.inner.handle_async_request(request)
        if self.fault == "timeout":
            raise httpx.ReadTimeout("fault drill", request=request)
        headers = {"retry-after": "1"} if self.fault == "429" else {}
        return httpx.Response(int(self.fault), headers=headers, json={}, request=request)

    async def aclose(self) -> None:
        await self.inner.aclose()


def fault_transport(spec: str, inner: httpx.AsyncBaseTransport) -> httpx.AsyncBaseTransport:
    """`groq:500`, `groq:429` or `groq:timeout`: that provider's calls fail, every other call passes."""
    provider, _, fault = spec.partition(":")
    if provider not in HOSTS or fault not in FAULTS:
        raise ValueError(f"fault {spec!r} is <{'|'.join(HOSTS)}>:<{'|'.join(FAULTS)}>")
    return _Fault(HOSTS[provider], fault, inner)


def provider_client(spec: str) -> httpx.AsyncClient:
    """The client model calls go out on. With a drill set (`CoreSettings.fault_provider`), that provider fails."""
    if not spec:
        return httpx.AsyncClient()
    return httpx.AsyncClient(transport=fault_transport(spec, httpx.AsyncHTTPTransport()))
