# Changelog

## [0.1.2] — 2026-12-11

### Added

- Необязательный аргумент `billing_source="package"` для запроса с явно выбранным предоплаченным пакетом.
- При отсутствии аргумента клиент отправляет запрос по прежнему контракту.

## [0.1.1] — 2026-12-02

### Fixed

- Клиент принимает ID выпусков в формате `YYYYMMDD` и проверяет порядок пары.
- Встроенная пара остаётся значением по умолчанию. Справка объясняет, как проверить доступность выпусков через удалённый MCP.

## [0.1.0] — 2026-11-29

### Added

- Инструменты `compare_safety_letters` и `describe_contract`.
- Подключение с ключом API и повтор операции по `Idempotency-Key`.
- Возврат происхождения данных, ограничений и сведений об учёте запроса из ответа API.

[0.1.2]: https://github.com/atomno-mcp/mcp-medletters/releases/tag/v0.1.2
[0.1.1]: https://github.com/atomno-mcp/mcp-medletters/releases/tag/v0.1.1
[0.1.0]: https://github.com/atomno-mcp/mcp-medletters/releases/tag/v0.1.0
