import asyncio

import httpx

from app.main import app


def get_response(path: str) -> httpx.Response:
    async def request() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            return await client.get(path)

    return asyncio.run(request())


def test_legacy_users_endpoints_are_removed():
    assert get_response("/users").status_code == 404
    assert get_response("/users/3be6f6ab-0f1f-45b3-ba5d-39d18cc48057").status_code == 404


def test_old_health_routes_are_removed():
    assert get_response("/health").status_code == 404
    assert get_response("/health/db").status_code == 404
