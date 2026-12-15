"""OpenAPI generation: deterministic rendering, the problem+json component, `make openapi`."""

import json

from drf_spectacular.drainage import GENERATOR_STATS
from drf_spectacular.generators import SchemaGenerator

PROBLEM_SCHEMA = {
    "type": "object",
    "description": "RFC 7807 problem details, served as application/problem+json on errors.",
    "properties": {
        "type": {"type": "string"},
        "title": {"type": "string"},
        "status": {"type": "integer"},
        "code": {"type": "string", "description": "Stable machine-readable error code."},
        "detail": {"type": "string"},
        "request_id": {"type": "string", "format": "uuid"},
        "errors": {
            "type": "object",
            "additionalProperties": {},
            "description": "Present on VALIDATION_ERROR: field name to error messages.",
        },
    },
    "required": ["type", "title", "status", "code", "detail", "request_id"],
}


def add_problem_component(result, generator, request, public):
    """spectacular postprocessing hook: publish the shared `Problem` error schema."""
    result.setdefault("components", {}).setdefault("schemas", {})["Problem"] = PROBLEM_SCHEMA
    return result


class SchemaWarnings(Exception):
    """drf-spectacular reported warnings or errors while generating the schema."""


def render_openapi(*, strict: bool = False) -> str:
    """The OpenAPI document as stable JSON (sorted keys, 2-space indent, trailing newline).

    With `strict`, any spectacular warning or error raises `SchemaWarnings`.
    """
    GENERATOR_STATS.reset()
    schema = SchemaGenerator().get_schema(request=None, public=True)
    if strict and GENERATOR_STATS:
        problems = [*GENERATOR_STATS._warn_cache, *GENERATOR_STATS._error_cache]
        raise SchemaWarnings("\n".join(problems))
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"
