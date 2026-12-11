"""FastAPI dependency providers for client_map_finder."""

from __future__ import annotations

from fastapi import Request

from app.application.map_service import MapFinderService


def get_map_service(request: Request) -> MapFinderService:
    return request.app.state.map_service
