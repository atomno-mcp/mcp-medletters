from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from uuid import UUID, uuid4

import httpx
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import SecretStr, ValidationError

import mcp_medletters
from mcp_medletters.client import PATH, ApiClient
from mcp_medletters.config import PREFIX, Settings
from mcp_medletters.errors import DeliveryError
from mcp_medletters.schemas import Request, Response

TEST_KEY = "atn_mock_test_only"
TOOL = "compare_safety_letters"
PACKAGE_PATH = str(Path(mcp_medletters.__file__).resolve().parents[1])


@pytest.fixture
def samples():
    ru_number = "ФСЗ TEST-001"
    request = {
        "schema_version": "medletter-delivery-request/v1",
        "before_version": "20260901",
        "after_version": "20261001",
        "ru_numbers": [ru_number],
    }
    snapshot = {
        "url": "https://example.invalid/unreg.csv",
        "finished_utc": "2026-10-01T00:00:00Z",
        "bytes": 123,
        "sha256": "a" * 64,
        "complete": True,
        "row_count": 10,
    }
    letter = {
        "occurrence_id": "a" * 64 + ":2",
        "data": {
            "letter_num": "TEST-001",
            "letter_date": "2026-09-01",
            "public_date": "2026-09-02",
            "name": "Тестовое медизделие",
            "ru_num": ru_number,
            "ru_date": "",
            "producer": "",
            "letter_theme": "",
            "add_letter_num": "",
            "add_letter_date": "",
        },
        "matched_ru": [ru_number],
        "source_sha256": snapshot["sha256"],
        "logical_csv_record": 2,
        "physical_line_end": 2,
        "manual_references": [],
        "applicability": None,
        "current_registration_status": None,
        "batch": None,
        "safety": None,
    }
    reply = {
        "schema_version": "medletter-delivery-result/v1",
        "status": "ok",
        "ru_numbers": [ru_number],
        "source_before": {**snapshot, "version": "20260901"},
        "source_after": {**snapshot, "version": "20261001"},
        "current": [letter],
        "added": [letter],
        "removed": [],
        "coverage": {
            "latest_rows_without_ru": 1,
            "blank_ru_relevance": "unknown",
            "unmatched_is_not_clearance": True,
            "matching": "exact_nonempty_full_identifier_any_prefix",
        },
        "rights": {
            "attribution": "Sample",
            "source_terms_url": "https://example.invalid",
            "source_terms": "Sample",
        },
        "limitations": ["Тестовое ограничение."],
        "authorization_verified": True,
        "billing_verified": True,
    }
    yield request, reply


@pytest.mark.parametrize("field", ["authorization_verified", "billing_verified"])
def test_verification_flag_rejects_json_integer(samples, field):
    _, reply = samples
    with pytest.raises(ValidationError) as error:
        Response.model_validate_json(json.dumps({**reply, field: 1}))
    assert [issue["loc"] for issue in error.value.errors()] == [(field,)]


@pytest.mark.parametrize("schema_mode", ["validation", "serialization"])
def test_verification_flags_keep_json_boolean_contract(samples, schema_mode):
    _, reply = samples
    result = Response.model_validate_json(json.dumps(reply))
    assert result.authorization_verified is True
    assert result.billing_verified is True
    properties = Response.model_json_schema(mode=schema_mode)["properties"]
    for field in ("authorization_verified", "billing_verified"):
        assert properties[field]["type"] == "boolean"
        assert properties[field]["const"] is True


@pytest.mark.parametrize("new_versions", [False, True], ids=["original", "explicit-new"])
async def test_real_client_over_stdio(samples, new_versions):
    request, expected = samples
    if new_versions:
        request = {**request, "before_version": "20261101", "after_version": "20261201"}
        expected["source_before"]["version"] = request["before_version"]
        expected["source_after"]["version"] = request["after_version"]
    requests = []
    recorded_billing = set()
    billing_headers = []
    raw_bodies = []

    class MockAPI(BaseHTTPRequestHandler):
        def do_POST(self):
            operation = self.headers["Idempotency-Key"]
            raw_body = self.rfile.read(int(self.headers["Content-Length"]))
            body = json.loads(raw_body)
            raw_bodies.append(raw_body)
            billing_headers.append(self.headers.get_all("X-Atomno-Billing-Source", []))
            requests.append((self.path, self.headers["X-API-Key"], operation, body))
            if self.headers["X-API-Key"] == TEST_KEY:
                recorded_billing.add(operation)
                response, status = expected, 200
            else:
                response = {
                    "schema_version": "delivery-error/v1",
                    "status": "error",
                    "code": "product_not_included",
                }
                status = 403
            output = json.dumps(response).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(output)))
            self.end_headers()
            self.wfile.write(output)

        def log_message(self, *_args):
            pass

    async def exercise(endpoint, api_key, *, positive):
        parameters = StdioServerParameters(
            command=sys.executable,
            args=["-m", "mcp_medletters.server"],
            env={
                f"{PREFIX}_API_KEY": api_key,
                f"{PREFIX}_BASE_URL": endpoint,
                "PYTHONPATH": PACKAGE_PATH,
                "PYTHONUTF8": "1",
            },
        )
        async with stdio_client(parameters) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                identity = await session.initialize()
                assert identity.serverInfo.name == "mcp-medletters"
                assert identity.serverInfo.version == mcp_medletters.__version__
                tools = {tool.name: tool for tool in (await session.list_tools()).tools}
                assert set(tools) == {TOOL, "describe_contract"}
                assert tools[TOOL].outputSchema is not None
                assert tools[TOOL].inputSchema["properties"]["request"]["description"]
                assert tools[TOOL].inputSchema["properties"]["idempotency_key"]["description"]
                query_schema = tools[TOOL].inputSchema
                assert query_schema["properties"]["billing_source"]["description"]
                assert "billing_source" not in query_schema["required"]
                contract_schema = tools["describe_contract"].outputSchema
                assert contract_schema is not None
                assert contract_schema["additionalProperties"] is False
                contract = await session.call_tool("describe_contract")
                assert not contract.isError and contract.structuredContent["path"] == PATH
                assert set(contract_schema["required"]) == set(contract.structuredContent)
                assert contract.structuredContent["before_version"] == "20260901"
                assert contract.structuredContent["after_version"] == "20261001"
                assert "list_sector_source_versions" in " ".join(
                    contract.structuredContent["limitations"]
                )
                if positive:
                    bad = await session.call_tool(TOOL, {"request": {}})
                    assert bad.isError and not requests
                    invalid = await session.call_tool(
                        TOOL, {"request": request, "billing_source": "subscription"}
                    )
                    assert invalid.isError and not requests
                    operation = str(uuid4())
                    args = {
                        "request": request,
                        "idempotency_key": operation,
                        "billing_source": "package",
                    }
                    first = await session.call_tool(TOOL, args)
                    replay = await session.call_tool(TOOL, args)
                    fresh = await session.call_tool(TOOL, {"request": request})
                    assert not first.isError and first.structuredContent == expected
                    assert not replay.isError and replay.structuredContent == expected
                    assert not fresh.isError and fresh.structuredContent == expected
                    assert requests[:2] == [(PATH, TEST_KEY, operation, request)] * 2
                    assert billing_headers == [["package"], ["package"], []]
                    assert raw_bodies[0] == raw_bodies[1] == raw_bodies[2]
                    assert requests[2][:2] == (PATH, TEST_KEY)
                    assert requests[2][2] != operation and UUID(requests[2][2]).version == 4
                    assert recorded_billing == {operation, requests[2][2]}
                else:
                    before = len(requests)
                    denied = await session.call_tool(
                        TOOL, {"request": request, "billing_source": "package"}
                    )
                    assert denied.isError and len(requests) == before + 1
                    assert billing_headers[-1] == ["package"]
                    message = denied.content[0].text
                    assert "HTTP 403 product_not_included" in message
                    assert api_key not in message

    with ThreadingHTTPServer(("127.0.0.1", 0), MockAPI) as gateway:
        worker = Thread(target=gateway.serve_forever, daemon=True)
        worker.start()
        try:
            await exercise(f"http://127.0.0.1:{gateway.server_port}", TEST_KEY, positive=True)
            await exercise(
                f"http://127.0.0.1:{gateway.server_port}", "atn_mock_wrong_scope", positive=False
            )
        finally:
            gateway.shutdown()
            worker.join(timeout=5)


@pytest.mark.parametrize(
    ("status", "backend_body", "expected_error"),
    [
        (401, {}, "HTTP 401 unauthorized"),
        (
            403,
            {
                "schema_version": "delivery-error/v1",
                "status": "error",
                "code": "product_not_included",
            },
            "HTTP 403 product_not_included",
        ),
        (409, {}, "HTTP 409 operation_conflict"),
        (429, {}, "HTTP 429 quota_or_rate_limit"),
        (503, {}, "HTTP 503 unexpected_response"),
        (302, {}, "HTTP 302 unexpected_response"),
        (200, {"billing_verified": False}, "HTTP 200 invalid_response"),
    ],
)
async def test_gateway_errors_are_explicit_and_never_retried(
    samples, status, backend_body, expected_error
):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(
            status, json=backend_body, headers={"Location": "https://elsewhere.invalid"}
        )

    client = ApiClient(
        Settings("https://cabinet.atomno-api.ru", SecretStr(TEST_KEY), 5),
        transport=httpx.MockTransport(respond),
    )
    try:
        with pytest.raises(DeliveryError, match=expected_error) as error:
            await client.query(Request.model_validate(samples[0]))
        assert len(calls) == 1 and calls[0].method == "POST"
        assert TEST_KEY not in str(error.value)
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    ("exception_type", "message"),
    [(httpx.ReadTimeout, "timeout"), (httpx.ConnectError, "unavailable")],
)
async def test_transport_failure_keeps_operation_id(samples, exception_type, message):
    operation = str(uuid4())
    calls = []

    def fail(request):
        calls.append(request)
        raise exception_type(TEST_KEY, request=request)

    client = ApiClient(
        Settings("https://cabinet.atomno-api.ru", SecretStr(TEST_KEY), 5),
        transport=httpx.MockTransport(fail),
    )
    try:
        with pytest.raises(DeliveryError, match=message) as error:
            await client.query(Request.model_validate(samples[0]), operation)
        assert operation in str(error.value) and TEST_KEY not in str(error.value)
        assert len(calls) == 1
    finally:
        await client.aclose()


async def test_missing_key_never_calls_api(samples):
    def fail(_request):
        raise AssertionError("No HTTP request expected")

    client = ApiClient(
        Settings("https://cabinet.atomno-api.ru", None, 5), transport=httpx.MockTransport(fail)
    )
    try:
        with pytest.raises(DeliveryError, match="missing_api_key"):
            await client.query(Request.model_validate(samples[0]))
    finally:
        await client.aclose()


async def test_body_size_limit_before_transport():
    def fail(_request):
        raise AssertionError("No HTTP request expected")

    request = Request(ru_numbers=[("🟦" * 250) + str(i) for i in range(100)])
    client = ApiClient(
        Settings("https://cabinet.atomno-api.ru", SecretStr(TEST_KEY), 5),
        transport=httpx.MockTransport(fail),
    )
    try:
        with pytest.raises(DeliveryError, match="request_too_large"):
            await client.query(request)
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    "patch",
    [
        {"ru_numbers": [" "]},
        {"ru_numbers": ["line\nbreak"]},
        {"ru_numbers": ["duplicate", "duplicate"]},
        {"ru_numbers": ["https://example.invalid"]},
        {"before_version": "2026-09-01"},
        {"before_version": 20260901},
        {"before_version": "20260229"},
        {"before_version": "20261001"},
        {"before_version": "20261101"},
    ],
)
def test_product_specific_input_validation(samples, patch):
    doc = {**samples[0], **patch}
    with pytest.raises(ValidationError):
        Request.model_validate(doc)


def test_snapshot_ids_allow_explicit_dates_and_keep_defaults(samples):
    baseline = samples[0]
    without_ids = {key: value for key, value in baseline.items() if not key.endswith("_version")}
    assert Request.model_validate(without_ids).model_dump() == baseline
    explicit = {**baseline, "before_version": "20261101", "after_version": "20261201"}
    assert Request.model_validate(explicit).model_dump() == explicit
