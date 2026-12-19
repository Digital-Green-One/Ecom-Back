"""Posting rules API (finance/admin). Edits create a new version; previews are dry runs."""

from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.response import Response

from apps.accounting import rules, selectors
from apps.accounting.api import rule_serializers as rz
from apps.accounting.api.views import Base, problems
from apps.kernel.errors import ApiError

HISTORY = OpenApiParameter("history", bool, description="Include superseded versions.")
EVENT = OpenApiParameter("event_type", str, description="Only rules of this event type.")


class PostingRulesView(Base):
    serializer_class = rz.PostingRuleSerializer

    @extend_schema(
        operation_id="accounting_posting_rules_list",
        summary="Posting rules by event (active versions; history=true for every version)",
        parameters=[EVENT, HISTORY],
        responses={200: rz.PostingRuleSerializer(many=True), **problems(401, 403)},
    )
    def get(self, request):
        history = request.query_params.get("history", "").lower() in ("1", "true")
        qs = selectors.posting_rules(
            history=history, event_type=request.query_params.get("event_type")
        )
        return Response(rz.PostingRuleSerializer(qs, many=True).data)

    @extend_schema(
        operation_id="accounting_posting_rules_create",
        summary="Create a posting rule (version 1)",
        request=rz.RuleCreateSerializer,
        responses={201: rz.PostingRuleSerializer, **problems(400, 401, 403, 409)},
    )
    def post(self, request):
        s = rz.RuleCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        rule = rules.create_rule(request.actor, _plain(s.validated_data))
        return Response(
            rz.PostingRuleSerializer(selectors.posting_rule(rule.pk)).data,
            status=status.HTTP_201_CREATED,
        )


def _plain(data):
    return {
        **data,
        "lines": [dict(ln) for ln in data["lines"]],
        "conditions": dict(data["conditions"]),
    }


class PostingRuleDetailView(Base):
    serializer_class = rz.PostingRuleSerializer

    @extend_schema(
        operation_id="accounting_posting_rules_history",
        summary="Every version of one rule, newest first",
        responses={200: rz.PostingRuleSerializer(many=True), **problems(401, 403, 404)},
    )
    def get(self, request, rule_key):
        versions = selectors.rule_versions(rule_key)
        if not versions:
            raise ApiError("POSTING_RULE_NOT_FOUND", 404, "Posting rule not found.")
        return Response(rz.PostingRuleSerializer(versions, many=True).data)

    @extend_schema(
        operation_id="accounting_posting_rules_update",
        summary="Edit a rule: saves a new version, effective for new events only",
        request=rz.RuleBodySerializer,
        responses={200: rz.PostingRuleSerializer, **problems(400, 401, 403, 404)},
    )
    def put(self, request, rule_key):
        s = rz.RuleBodySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        rule = rules.new_version(request.actor, rule_key, _plain(s.validated_data))
        return Response(rz.PostingRuleSerializer(selectors.posting_rule(rule.pk)).data)


class RuleSchemaView(Base):
    serializer_class = rz.RuleSchemaSerializer

    @extend_schema(
        operation_id="accounting_posting_rules_schema",
        summary="Event types, amount sources, condition keys and roles a rule may use",
        responses={200: rz.RuleSchemaSerializer, **problems(401, 403)},
    )
    def get(self, request):
        return Response(rz.RuleSchemaSerializer(rules.describe()).data)


class RulePreviewView(Base):
    serializer_class = rz.RulePreviewSerializer

    @extend_schema(
        operation_id="accounting_posting_rules_preview",
        summary="Dry run: the journal lines a sample payload would post (nothing is written)",
        request=rz.RulePreviewInSerializer,
        responses={200: rz.RulePreviewSerializer, **problems(400, 401, 403, 404)},
    )
    def post(self, request):
        s = rz.RulePreviewInSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        rule = None
        if v["rule_key"]:
            rule = selectors.rule_versions(v["rule_key"]).first()
            if rule is None:
                raise ApiError("POSTING_RULE_NOT_FOUND", 404, "Posting rule not found.")
        draft = _plain(v["draft"]) if v["draft"] else None
        result = rules.preview(v["event_type"], v["payload"], rule=rule, draft=draft)
        return Response(rz.RulePreviewSerializer(result).data)
