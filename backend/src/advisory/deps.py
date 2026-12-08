from __future__ import annotations

from fastapi import Request

from advisory.container import Container


def container(request: Request) -> Container:
    return request.app.state.container
