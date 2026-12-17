"""Reading an HTML form without `python-multipart`: urlencoded fields, with a size limit."""

from __future__ import annotations

from urllib.parse import parse_qs

from fastapi import HTTPException, Request

MAX_FORM_BYTES = 4096


async def read_form(request: Request) -> dict[str, str]:
    """The first value of each field. 413 when the body is larger than `MAX_FORM_BYTES`."""
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > MAX_FORM_BYTES:
            raise HTTPException(413, "form too large")
    return {name: values[0] for name, values in parse_qs(body.decode("utf-8", "replace")).items()}
