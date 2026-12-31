"""Shared HTTP handling for forms that can contain credentials."""

from collections.abc import Callable, Coroutine, Mapping
from typing import Final

from fastapi import HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

MAX_JSON_FORM_BYTES: Final = 2 * 1024 * 1024
NO_STORE_HEADERS: Final[Mapping[str, str]] = {"Cache-Control": "no-store"}


def require_multipart_upload(request: Request) -> str:
    content_type = request.headers.get("content-type", "")
    if content_type.partition(";")[0].strip().lower() != "multipart/form-data":
        raise HTTPException(415, "Use a multipart file upload.")
    return content_type


class PrivateFormRoute(APIRoute):
    """Keep the raw request body and confidential values out of validation failures and caches."""

    def validation_detail(self, error: RequestValidationError) -> object:
        del error
        return "Invalid request."

    def get_route_handler(self) -> Callable[[Request], Coroutine[object, object, Response]]:
        handler = super().get_route_handler()

        async def safe_handler(request: Request) -> Response:
            try:
                response = await handler(request)
            except RequestValidationError as error:
                raise HTTPException(422, self.validation_detail(error), headers=NO_STORE_HEADERS) from None
            except HTTPException as error:
                error.headers = {**(error.headers or {}), **NO_STORE_HEADERS}
                raise
            response.headers.update(NO_STORE_HEADERS)
            return response

        return safe_handler
