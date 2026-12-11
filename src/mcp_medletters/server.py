"""FastMCP entry point for the accounted API."""

from __future__ import annotations

import argparse
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from . import __version__
from .client import MAX_BODY_BYTES, PATH, ApiClient
from .config import PREFIX, Settings
from .errors import DeliveryError
from .schemas import (
    AFTER_VERSION,
    BEFORE_VERSION,
    MAX_IDENTIFIER_LENGTH,
    MAX_ROWS,
    SOURCE_ID,
    ContractDescription,
    OperationKey,
    Request,
    Response,
)

PACKAGE = "atomno-mcp-medletters"
DESCRIPTION = "Сверка писем Росздравнадзора о безопасности медизделий по полным номерам РУ."
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


@asynccontextmanager
async def _lifespan(_server: FastMCP) -> AsyncIterator[dict[str, ApiClient]]:
    client = ApiClient(Settings.from_env())
    try:
        yield {"api": client}
    finally:
        await client.aclose()


mcp = FastMCP(
    "mcp-medletters",
    version=__version__,
    instructions=(
        f"{DESCRIPTION} Пара по умолчанию и лимиты есть в describe_contract. "
        "compare_safety_letters ищет по номеру РУ и возвращает строки позднего выпуска "
        "и изменения между выпусками. Доступность выбранных выпусков определяет API."
    ),
    lifespan=_lifespan,
    mask_error_details=True,
)


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True
    ),
    output_schema=Response.model_json_schema(),
)
async def compare_safety_letters(
    request: Annotated[
        Request, Field(description="Номера РУ и ID выпусков в хронологическом порядке.")
    ],
    ctx: Context,
    idempotency_key: Annotated[
        OperationKey | None,
        Field(description="UUIDv4 исходной операции для повтора. По умолчанию создаётся новый."),
    ] = None,
    billing_source: Annotated[
        Literal["package"] | None,
        Field(description="Укажите package, если пользователь явно выбрал предоплаченный пакет."),
    ] = None,
) -> dict[str, Any]:
    """Найти письма Росздравнадзора о безопасности медизделий по 1–100 разным полным номерам РУ.

    Возвращает строки позднего выпуска (current), добавления и удаления.
    Передайте ID раннего и позднего выпуска в формате YYYYMMDD. Если их опустить,
    используются прежние значения из describe_contract. Доступность проверяет API.
    Безопасность, применимость и действующую регистрацию проверяют отдельно.

    Требуется API-ключ. Новая успешная операция расходует квоту API. Для получения
    сохранённого результата без нового списания повторите тот же запрос с прежним
    idempotency_key, API-ключом и API-хостом.
    """
    client = ctx.lifespan_context["api"]
    try:
        result = await client.query(request, idempotency_key, billing_source=billing_source)
    except DeliveryError as exc:
        raise ToolError(str(exc)) from None
    return result.model_dump(mode="json", exclude_unset=True)


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    ),
)
def describe_contract() -> ContractDescription:
    """Показать встроенную пару по умолчанию и лимиты сверки писем по номерам РУ.

    Без параметров возвращает адрес источника, правила совпадения, ограничения
    охвата и требования API. Справка работает локально, без ключа и расхода квоты.
    Для поиска писем используйте compare_safety_letters.
    """
    return ContractDescription(
        source_id=SOURCE_ID,
        source="Росздравнадзор, письма о безопасности медицинских изделий",
        source_url="https://roszdravnadzor.gov.ru/opendata/7710537160-unreg",
        before_version=BEFORE_VERSION,
        after_version=AFTER_VERSION,
        max_ru_numbers=MAX_ROWS,
        max_ru_number_length=MAX_IDENTIFIER_LENGTH,
        matching="Точные полные непустые номера регистрационных удостоверений.",
        limitations=[
            "before_version и after_version в этой справке — значения клиента по умолчанию.",
            "Список принятых API выпусков проверяйте через list_sector_source_versions "
            "в общем удалённом MCP, если инструмент доступен по вашему ключу.",
            "Пустая выдача не подтверждает безопасность или доступность изделия.",
            "Исчезновение строки из новой версии не подтверждает отзыв письма или изделия.",
            "Текущая регистрация, применимость, серия и безопасность не определяются.",
        ],
        path=PATH,
        max_body_bytes=MAX_BODY_BYTES,
        requires_api_key_for_query=True,
    )


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=PACKAGE, description=DESCRIPTION)
    parser.add_argument("--version", "-V", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--transport", "-t", choices=("stdio", "http", "sse", "streamable-http"), default="stdio"
    )
    parser.add_argument("--host", choices=LOOPBACK_HOSTS, default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--log-level", "-l", type=str.upper, choices=LOG_LEVELS)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    level = args.log_level or os.environ.get(f"{PREFIX}_LOG_LEVEL", "INFO").strip().upper()
    if level not in LOG_LEVELS:
        parser.error(f"{PREFIX}_LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}")
    if not 1 <= args.port <= 65535:
        parser.error("--port must be from 1 to 65535")
    try:
        Settings.from_env()
    except ValueError as exc:
        parser.error(str(exc))
    logging.basicConfig(level=level)
    if args.transport == "stdio":
        mcp.run(transport="stdio", show_banner=False)
    else:
        mcp.run(
            transport=args.transport,
            host=args.host,
            port=args.port,
            show_banner=False,
            host_origin_protection=True,
            allowed_hosts=[],
            allowed_origins=[],
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
