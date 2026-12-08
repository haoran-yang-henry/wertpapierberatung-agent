from __future__ import annotations

import httpx
import pytest

from advisory.config import Settings
from advisory.container import Container, build_container
from advisory.main import create_app
from golden import AS_OF


@pytest.fixture
async def core() -> Container:
    return await build_container(Settings(core_storage="memory", as_of_date=AS_OF, app_env="test"))


@pytest.fixture
async def api(core: Container):
    app = create_app(container=core)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://core") as client:
        yield client
