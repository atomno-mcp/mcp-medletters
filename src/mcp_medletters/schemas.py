"""Typed request and accounted-response fields of the delivery API."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_ROWS = 100
OperationKey = Annotated[
    str,
    Field(
        pattern=r"^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$",
        description="Canonical UUIDv4. Reuse only to replay exactly the same API operation.",
    ),
]


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class ApiError(ContractModel):
    schema_version: Literal["delivery-error/v1"]
    status: Literal["error"]
    code: Annotated[str, Field(pattern=r"^[a-z_]{1,100}$")]


BEFORE_VERSION = "20260901"
AFTER_VERSION = "20261001"
SOURCE_ID = "7710537160-unreg"
MAX_IDENTIFIER_LENGTH = 256

RuNumber = Annotated[str, Field(min_length=1, max_length=MAX_IDENTIFIER_LENGTH)]


def _check_snapshot_date(value: str) -> str:
    try:
        date.fromisoformat(value)
    except ValueError:
        raise ValueError("Укажите существующую календарную дату выпуска в формате YYYYMMDD.") from None
    return value


SnapshotVersion = Annotated[str, Field(pattern=r"^[0-9]{8}$"), AfterValidator(_check_snapshot_date)]


class Request(ContractModel):
    schema_version: Literal["medletter-delivery-request/v1"] = "medletter-delivery-request/v1"
    before_version: SnapshotVersion = Field(
        default=BEFORE_VERSION, description="ID раннего выпуска Росздравнадзора в формате YYYYMMDD."
    )
    after_version: SnapshotVersion = Field(
        default=AFTER_VERSION, description="ID позднего выпуска Росздравнадзора в формате YYYYMMDD."
    )
    ru_numbers: Annotated[
        list[RuNumber],
        Field(
            min_length=1,
            max_length=MAX_ROWS,
            description="Разные полные номера регистрационных удостоверений, включая их префиксы.",
        ),
    ]

    @model_validator(mode="after")
    def _order_snapshots(self) -> Request:
        if self.before_version >= self.after_version:
            raise ValueError("before_version должна предшествовать after_version.")
        return self

    @field_validator("ru_numbers")
    @classmethod
    def _check_ru_numbers(cls, numbers: list[str]) -> list[str]:
        for number in numbers:
            if not number.strip() or "://" in number or "\\" in number:
                raise ValueError("укажите полные непустые номера РУ без URL и обратных слешей")
            if any(ord(character) < 32 for character in number):
                raise ValueError("номер РУ содержит управляющий символ")
        if len(set(numbers)) != len(numbers):
            raise ValueError("укажите разные номера РУ")
        return numbers


class ContractDescription(ContractModel):
    source_id: str
    source: str
    source_url: str
    before_version: str
    after_version: str
    max_ru_numbers: int
    max_ru_number_length: int
    matching: str
    limitations: list[str]
    path: str
    max_body_bytes: int
    requires_api_key_for_query: bool


class Snapshot(ContractModel):
    version: str
    url: str
    finished_utc: str
    bytes: Annotated[int, Field(ge=1)]
    sha256: str
    complete: Literal[True]
    row_count: Annotated[int, Field(ge=1)]


class LetterFields(ContractModel):
    letter_num: str
    letter_date: str
    public_date: str
    name: str
    ru_num: str
    ru_date: str
    producer: str
    letter_theme: str
    add_letter_num: str
    add_letter_date: str


class ReferencedLetter(ContractModel):
    letter_num: str
    letter_date: str
    ru: str
    url: str
    bytes: Annotated[int, Field(ge=1)]
    sha256: str
    artifact_verified: Literal[True]


class VerifiedReference(ContractModel):
    id: str
    link_status: Literal["verified_manual"]
    provenance: Literal["previously_verified_document_reference"]
    scope: str
    cancelling: ReferencedLetter
    target: ReferencedLetter


class LetterOccurrence(ContractModel):
    occurrence_id: Annotated[str, Field(pattern=r"^[a-f0-9]{64}:[1-9][0-9]*$")]
    data: LetterFields
    matched_ru: list[str]
    source_sha256: str
    logical_csv_record: Annotated[int, Field(ge=2)]
    physical_line_end: Annotated[int, Field(ge=2)]
    manual_references: list[VerifiedReference]
    applicability: None
    current_registration_status: None
    batch: None
    safety: None


class Coverage(ContractModel):
    latest_rows_without_ru: Annotated[int, Field(ge=0)]
    blank_ru_relevance: Literal["unknown"]
    unmatched_is_not_clearance: Literal[True]
    matching: Literal["exact_nonempty_full_identifier_any_prefix"]


class Rights(ContractModel):
    attribution: str
    source_terms_url: str
    source_terms: str


class Response(ContractModel):
    schema_version: Literal["medletter-delivery-result/v1"]
    status: Literal["ok"]
    ru_numbers: list[str]
    source_before: Snapshot
    source_after: Snapshot
    current: list[LetterOccurrence]
    added: list[LetterOccurrence]
    removed: list[LetterOccurrence]
    coverage: Coverage
    rights: Rights
    limitations: list[str]
    authorization_verified: Literal[True]
    billing_verified: Literal[True]

    @field_validator("authorization_verified", "billing_verified", mode="before")
    @classmethod
    def require_true(cls, value: object) -> object:
        if value is not True:
            raise ValueError("API не подтвердил авторизацию или учёт операции.")
        return value
