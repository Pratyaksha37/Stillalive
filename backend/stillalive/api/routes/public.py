"""Endpoints the smart-link edge worker calls, plus a built-in `/p/<slug>` page for self-hosting."""

import hmac
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from stillalive import badge, smartlinks
from stillalive.config import get_settings
from stillalive.db import get_session, utcnow

router = APIRouter(tags=["smart links"])
PAGE = (Path(__file__).resolve().parent.parent.parent / "templates" / "waking.html").read_text()


def edge_auth(x_edge_secret: str | None = Header(default=None)) -> None:
    secret = get_settings().edge_shared_secret
    if secret and not (x_edge_secret and hmac.compare_digest(secret, x_edge_secret)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "edge secret required")


class VisitIn(BaseModel):
    ip: str
    user_agent: str = ""
    method: str = "GET"


@router.post("/api/public/links/{slug}/visit", dependencies=[Depends(edge_auth)])
def visit(slug: str, body: VisitIn, session: Session = Depends(get_session)) -> dict:
    return smartlinks.handle_visit(session, slug, body.ip, body.user_agent, body.method).__dict__


@router.get("/api/public/visits/{visit_id}", dependencies=[Depends(edge_auth)])
def visit_status(visit_id: str, session: Session = Depends(get_session)) -> dict:
    result = smartlinks.visit_status(session, visit_id)
    if result is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown visit")
    return result


@router.post("/api/public/visits/{visit_id}/left", status_code=204, dependencies=[Depends(edge_auth)])
def visit_left(visit_id: str, session: Session = Depends(get_session)) -> None:
    smartlinks.visit_left(session, visit_id)


# --- built-in smart link page (used when the edge worker is not deployed) ---------------


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    return forwarded.split(",")[0].strip() if forwarded else (request.client.host if request.client else "")


@router.api_route("/p/{slug}", methods=["GET", "HEAD"], response_class=HTMLResponse, include_in_schema=False)
def smart_link(slug: str, request: Request, session: Session = Depends(get_session)):
    d = smartlinks.handle_visit(
        session, slug, _client_ip(request), request.headers.get("user-agent", ""), request.method
    )
    if d.action == "not_found":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such demo")
    if d.action == "redirect":
        return RedirectResponse(d.redirect_url, status_code=302)
    html = (
        PAGE.replace("{{PROJECT}}", _escape(d.project_name or slug))
        .replace("{{STATUS_URL}}", f"/p/{slug}/status?visit={d.visit_id}")
        .replace("{{LEFT_URL}}", f"/p/{slug}/left?visit={d.visit_id}")
        .replace("{{EXPECTED}}", str(d.expected_seconds))
        .replace("{{MODE}}", d.action)
        .replace("{{FALLBACK}}", _escape(d.fallback_url or ""))
    )
    return HTMLResponse(html, headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})


@router.get("/p/{slug}/status", include_in_schema=False)
def smart_link_status(slug: str, visit: str, session: Session = Depends(get_session)) -> dict:
    result = smartlinks.visit_status(session, visit)
    if result is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown visit")
    return result


@router.post("/p/{slug}/left", status_code=204, include_in_schema=False)
def smart_link_left(slug: str, visit: str, session: Session = Depends(get_session)) -> None:
    smartlinks.visit_left(session, visit)


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


@router.get("/badge/{slug}.svg", include_in_schema=False)
def status_badge(slug: str, session: Session = Depends(get_session)) -> Response:
    project = smartlinks.project_for_slug(session, slug)
    if project is None:
        message, color = "unknown", "#9f9f9f"
    else:
        message, color = badge.badge_text(session, project, utcnow())
    return Response(
        badge.render_svg("demo", message, color),
        media_type="image/svg+xml",
        headers={"Cache-Control": "max-age=300"},
    )
