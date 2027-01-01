"""Modular FastAPI routers for the Sadou local control plane."""

from fastapi import FastAPI

from sadou.routers import (
    accounts,
    ai,
    drafts_templates,
    embedded_browser,
    login_import,
    media,
    oauth,
    publishing,
    settings_ops,
    system,
)


def register_routers(app: FastAPI) -> None:
    """Register all domain routers preserving static-before-dynamic path order."""
    app.include_router(system.router)
    app.include_router(embedded_browser.router)
    app.include_router(login_import.router)
    app.include_router(accounts.router)
    app.include_router(oauth.router)
    app.include_router(media.router)
    app.include_router(settings_ops.router)
    app.include_router(publishing.router)
    app.include_router(ai.router)
    app.include_router(drafts_templates.router)
