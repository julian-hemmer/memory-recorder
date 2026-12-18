"""The voices pages: `/voices` and `/voices/{id}`, where people are named, merged and deleted, and the names found in
conversations (#25) confirmed or refused.

Every change is a plain form (POST, then back to a page), so it works without JavaScript.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from ..people import MAX_NAME, People
from ..pipeline.voices import VoiceError
from .forms import read_form

PRIVATE = {"Cache-Control": "no-store"}  # transcripts and names
BIGINT_MAX = 2**63 - 1
VoiceId = Annotated[int, Path(ge=1, le=BIGINT_MAX)]


def voice_id_field(value: str | None) -> int:
    if value is None or not value.isascii() or not value.isdigit() or not 1 <= int(value) <= BIGINT_MAX:
        raise HTTPException(400, "not a voice id")
    return int(value)


def voices_router(templates: Jinja2Templates, people: People) -> APIRouter:
    router = APIRouter()

    def to(path: str) -> Response:
        return RedirectResponse(path, 303, headers=PRIVATE)

    def not_found(request: Request) -> HTMLResponse:
        message = "Cette voix n'existe plus : elle a pu être supprimée, ou réunie avec une autre."
        return templates.TemplateResponse(request, "not_found.html", {"message": message}, 404, PRIVATE)

    @router.get("/voices", response_class=HTMLResponse)
    def voices_page(request: Request) -> Response:
        return templates.TemplateResponse(request, "voices.html", {"people": people.all()}, headers=PRIVATE)

    @router.get("/voices/{voice_id}", response_class=HTMLResponse)
    def voice_page(request: Request, voice_id: VoiceId) -> Response:
        person = people.one(voice_id)
        if person is None:
            return not_found(request)
        others = [other for other in people.all() if other.id != voice_id]
        context = {"person": person, "others": others}
        return templates.TemplateResponse(request, "voice.html", context, headers=PRIVATE)

    @router.post("/voices/{voice_id}/name")
    async def rename(request: Request, voice_id: VoiceId) -> Response:
        name = (await read_form(request)).get("name", "")
        if len(name) > MAX_NAME:
            raise HTTPException(400, f"a name has at most {MAX_NAME} characters")
        try:
            people.rename(voice_id, name)
        except VoiceError as error:
            raise HTTPException(404, str(error)) from error
        return to(f"/voices/{voice_id}")

    @router.post("/voices/{voice_id}/suggestion")
    async def answer_suggestion(request: Request, voice_id: VoiceId) -> Response:
        """Yes: the suggested name becomes the voice's. No: it is not suggested again. A suggestion that changed
        meanwhile is left alone, and the page shows the new one."""
        fields = await read_form(request)
        name, answer = fields.get("name", ""), fields.get("answer")
        if not name or len(name) > MAX_NAME or answer not in ("yes", "no"):
            raise HTTPException(400, "name and answer (yes or no) are needed")
        try:
            if answer == "yes":
                people.confirm_name(voice_id, name)
            else:
                people.reject_name(voice_id, name)
        except VoiceError as error:
            raise HTTPException(404, str(error)) from error
        return to(f"/voices/{voice_id}")

    @router.post("/voices/{voice_id}/consent")
    async def consent(request: Request, voice_id: VoiceId) -> Response:
        fields = await read_form(request)
        if fields.get("given") not in ("0", "1"):
            raise HTTPException(400, "given must be 0 or 1")
        try:
            people.set_consent(voice_id, fields["given"] == "1")
        except VoiceError as error:
            raise HTTPException(404, str(error)) from error
        return to(f"/voices/{voice_id}")

    @router.post("/voices/{voice_id}/merge")
    async def merge(request: Request, voice_id: VoiceId) -> Response:
        other = voice_id_field((await read_form(request)).get("other"))
        if other == voice_id:
            raise HTTPException(400, "a voice cannot be merged with itself")
        try:
            people.merge(voice_id, other)
        except VoiceError as error:
            raise HTTPException(404, str(error)) from error
        return to(f"/voices/{voice_id}")

    @router.post("/voices/{voice_id}/delete")
    def forget(voice_id: VoiceId) -> Response:
        try:
            people.forget(voice_id)
        except VoiceError as error:
            raise HTTPException(404, str(error)) from error
        return to("/voices")

    return router
