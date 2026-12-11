"""Transport for the accounted API endpoint."""

from __future__ import annotations

import json
from typing import Literal
from uuid import uuid4

import httpx
from pydantic import ValidationError

from . import __version__
from .config import PREFIX, Settings
from .errors import DeliveryError
from .schemas import ApiError, Request, Response

PATH = "/medletters/v1/query"
MAX_BODY_BYTES = 65_536

_STATUS_CODES = {
    400: "invalid_request",
    401: "unauthorized",
    403: "access_denied",
    404: "endpoint_not_found",
    405: "method_not_allowed",
    409: "operation_conflict",
    413: "request_too_large",
    429: "quota_or_rate_limit",
}

_STATUS_HINTS = {
    401: "Проверьте API-ключ и его право на эту услугу.",
    403: "Проверьте доступ API-ключа к этой услуге.",
    409: "Для повтора используйте исходные параметры операции.",
    429: "Проверьте квоту и ограничение частоты запросов.",
}


class ApiClient:
    def __init__(
        self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._api_key = settings.api_key
        headers = {
            "Accept": "application/json",
            "User-Agent": f"atomno-mcp-medletters/{__version__}",
        }
        if settings.api_key is not None:
            headers["X-API-Key"] = settings.api_key.get_secret_value()
        self._http = httpx.AsyncClient(
            base_url=settings.base_url,
            headers=headers,
            timeout=settings.timeout,
            transport=transport,
            follow_redirects=False,
            trust_env=False,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def query(
        self,
        request: Request,
        idempotency_key: str | None = None,
        *,
        billing_source: Literal["package"] | None = None,
    ) -> Response:
        if self._api_key is None:
            raise DeliveryError(f"missing_api_key. Задайте {PREFIX}_API_KEY для этой услуги.")
        try:
            body = json.dumps(
                request.model_dump(exclude_none=True), ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
        except UnicodeEncodeError:
            raise DeliveryError("invalid_request. Входные данные должны быть в UTF-8.") from None
        if len(body) > MAX_BODY_BYTES:
            raise DeliveryError("request_too_large. Максимум 65536 байт JSON UTF-8.")

        operation = idempotency_key or str(uuid4())
        headers = {"Content-Type": "application/json", "Idempotency-Key": operation}
        if billing_source is not None:
            headers["X-Atomno-Billing-Source"] = billing_source
        try:
            reply = await self._http.post(
                PATH,
                content=body,
                headers=headers,
            )
        except httpx.TimeoutException:
            raise DeliveryError(
                f"timeout. API не ответил в срок. Для повтора той же операции используйте {operation}."
            ) from None
        except httpx.HTTPError:
            raise DeliveryError(
                f"unavailable. Запрос не завершён. Для повтора той же операции используйте {operation}."
            ) from None

        if reply.status_code != 200:
            try:
                code = ApiError.model_validate_json(reply.content).code
            except ValidationError:
                code = _STATUS_CODES.get(reply.status_code, "unexpected_response")
            if code == self._api_key.get_secret_value() or code.startswith("atn_"):
                code = _STATUS_CODES.get(reply.status_code, "unexpected_response")
            hint = _STATUS_HINTS.get(reply.status_code, "")
            if reply.status_code == 403 and code == "product_not_included":
                hint = "Услуга недоступна по подписке ключа."
            raise DeliveryError(
                f"HTTP {reply.status_code} {code}. Idempotency-Key: {operation}. {hint}".rstrip()
            )
        try:
            return Response.model_validate_json(reply.content)
        except ValidationError:
            raise DeliveryError(
                f"HTTP 200 invalid_response. Ответ не соответствует договору API. Idempotency-Key: {operation}."
            ) from None
