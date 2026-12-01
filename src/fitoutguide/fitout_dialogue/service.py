import re
from datetime import datetime, timezone
from dataclasses import replace
from .contracts import InputProblem, Request, checked_facts, instant, key, tokenize


def parse(payload, fields, *, clock=None):
    if not isinstance(payload, dict):
        raise InputProblem('expected_object', 'request')
    from ..settings import ORDER_FIELDS
    allowed = {'text', 'subject', 'mall', 'at', 'facts', 'limit', 'conversation', 'request_id'} | ORDER_FIELDS
    if extra := sorted(payload.keys() - allowed):
        raise InputProblem('unknown_request_field', extra[0])
    text = payload.get('text', '')
    if not isinstance(text, str) or len(text) > 1000:
        raise InputProblem('invalid_query_length', 'text')
    scope = key(payload.get('mall'), 'mall')
    subject = key(payload.get('subject'), 'subject')
    at = instant(payload['at']) if 'at' in payload else (clock or datetime.now(timezone.utc))
    limit = payload.get('limit', 5)
    if type(limit) is not int or not 1 <= limit <= 30:
        raise InputProblem('limit_out_of_range', 'limit')
    conversation = payload.get('conversation')
    request_id = payload.get('request_id')
    if conversation is not None:
        key(conversation, 'conversation')
    if request_id is not None:
        key(request_id, 'request_id')
    facts = checked_facts(payload.get('facts', {}), fields)
    apply_operational_fact_limits(facts, at)
    return Request(
        text, subject, scope, at, tokenize(text),
        facts,
        limit, conversation, request_id,
    )


def with_context(current, earlier_text):
    inherited = tuple(term for term in tokenize(earlier_text) if not term.excluded)
    return replace(current, terms=(*inherited, *current.terms))


def eligible_terms(request):
    forbidden = {term.value for term in request.terms if term.excluded}
    included = tuple(dict.fromkeys(term.value for term in request.terms if not term.excluded))
    return tuple(part for part in included if part not in forbidden), forbidden


def apply_operational_fact_limits(facts, moment):
    noise_dba = facts.get('noise_dba')
    if noise_dba is not None and not 0 <= noise_dba <= 130:
        raise InputProblem('outside_noise_dba_range', 'noise_dba')
    proposed = facts.get('proposed_at')
    if proposed is not None and proposed < moment:
        raise InputProblem('fitout_work_already_started', 'proposed_at')
    if facts.get('wing') and not re.fullmatch(r'[a-z0-9-]+', facts['wing']):
        raise InputProblem('invalid_building_wing', 'wing')


def classified_intent(request):
    return 'permit-follow-up' if request.conversation else 'new-work-authorization'
