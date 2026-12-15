from pathlib import Path

import pytest

from apps.kernel.api.schema import render_openapi

SNAPSHOT = Path(__file__).resolve().parents[2] / "docs" / "openapi.json"


def test_openapi_has_no_generator_warnings():
    render_openapi(strict=True)


def test_openapi_snapshot_is_current():
    assert SNAPSHOT.exists(), "docs/openapi.json is missing: run `make openapi`"
    assert SNAPSHOT.read_text() == render_openapi(), (
        "docs/openapi.json is out of date: run `make openapi` and commit the result"
    )


def test_openapi_documents_health_and_problem_schema():
    import json

    schema = json.loads(render_openapi())
    assert schema["info"] == {
        "title": "Retail Platform API",
        "version": "1.0.0",
        "description": schema["info"]["description"],
    }
    assert "/api/v1/health" in schema["paths"]
    assert "Problem" in schema["components"]["schemas"]


def test_openapi_output_is_deterministic():
    assert render_openapi() == render_openapi()
    assert render_openapi().endswith("}\n")


@pytest.mark.parametrize("path", ["/api/v1/schema/"])
def test_schema_endpoint_is_served(client, path):
    response = client.get(path)
    assert response.status_code == 200
