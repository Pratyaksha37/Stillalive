from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from stillalive import __version__
from stillalive.api.routes import auth, budgets, connections, meta, projects, public
from stillalive.config import get_settings
from stillalive.db import session_scope
from stillalive.rules import sync_rules


@asynccontextmanager
async def lifespan(app: FastAPI):
    with session_scope() as session:
        sync_rules(session)
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="Stillalive", version=__version__, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[get_settings().dashboard_url],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    for module in (meta, auth, connections, projects, budgets):
        app.include_router(module.router, prefix="/api")
    app.include_router(public.router)
    return app


app = create_app()
