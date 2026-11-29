"""FastMCP entry point for the accounted API."""

from __future__ import annotations

import argparse
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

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
    instructions=DESCRIPTION,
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
    request: Request, ctx: Context, idempotency_key: OperationKey | None = None
) -> dict[str, Any]:
    """Сравнить выпуски 7710537160-unreg от 01.09.2026 и 01.10.2026 по полным номерам РУ.

    Ответ содержит найденные строки и изменения между выпусками. По отсутствию
    строки нельзя сделать вывод о безопасности или действующей регистрации.
    Запрос учитывается в квоте API.
    """
    client = ctx.lifespan_context["api"]
    try:
        result = await client.query(request, idempotency_key)
    except DeliveryError as exc:
        raise ToolError(str(exc)) from None
    return result.model_dump(mode="json", exclude_unset=True)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def describe_contract() -> dict[str, Any]:
    """Показать версии источников, лимиты и ограничения услуги. Квота не расходуется."""
    return {
        "source_id": SOURCE_ID,
        "source": "Росздравнадзор, письма о безопасности медицинских изделий",
        "source_url": "https://roszdravnadzor.gov.ru/opendata/7710537160-unreg",
        "before_version": BEFORE_VERSION,
        "after_version": AFTER_VERSION,
        "max_ru_numbers": MAX_ROWS,
        "max_ru_number_length": MAX_IDENTIFIER_LENGTH,
        "matching": "Точные полные непустые номера регистрационных удостоверений.",
        "limitations": [
            "Пустая выдача не подтверждает безопасность или доступность изделия.",
            "Исчезновение строки из новой версии не подтверждает отзыв письма или изделия.",
            "Текущая регистрация, применимость, серия и безопасность не определяются.",
        ],
        "path": PATH,
        "max_body_bytes": MAX_BODY_BYTES,
        "requires_api_key_for_query": True,
    }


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
