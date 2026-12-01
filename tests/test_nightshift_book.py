from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace

import pytest

from fitoutguide.desk import Desk
from fitoutguide.permit_editions.contracts import ShiftConflict
from fitoutguide.fitout_dialogue.contracts import InputProblem


def test_same_request_replays_receipt_after_restart(desk, payload, principal):
    original = desk.query(payload, principal)
    reopened = Desk(desk.editions.path)
    later = reopened.query(deepcopy(payload), principal)
    assert later == original
    restored = reopened.receipt(later['receipt'], payload['mall'], principal)
    assert restored['permit_citations'] == original['permit_citations']


def test_ticket_cannot_cross_audience_or_subject(desk, payload, principal):
    ticket = desk.query(payload, principal)['receipt']
    guest = replace(principal, groups=frozenset())
    outsider = replace(principal, subject='shift-visitor')
    for person in (guest, outsider):
        with pytest.raises(InputProblem, match='unknown_or_invalidated_receipt'):
            desk.receipt(ticket, payload['mall'], person)
    assert desk.activity(payload['mall'], outsider)['counts'] == {}


def test_changed_generation_invalidates_materialized_receipt(desk, payload, principal, incident):
    decision = desk.query(payload, principal)
    desk.publish(incident)
    with pytest.raises(InputProblem, match='unknown_or_invalidated_receipt'):
        desk.receipt(decision['receipt'], payload['mall'], principal)
    revised = desk.query(payload, principal)
    assert revised['receipt'] != decision['receipt']
    assert revised['cursor'] == 2
    assert revised['generation'] == 2


def test_idempotency_key_rejects_different_query_in_same_generation(desk, payload, principal):
    desk.query(payload, principal)
    with pytest.raises(ShiftConflict, match='request_id_reused'):
        desk.query(dict(payload, text='another time'), principal)
    assert sum(desk.activity(payload['mall'], principal)['counts'].values()) == 1


def test_concurrent_receipt_retries_produce_one_business_action(desk, payload, principal):
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: desk.query(payload, principal), range(8)))
    tickets = {entry['receipt'] for entry in results}
    assert len(tickets) == 1
    assert sum(desk.activity(payload['mall'], principal)['counts'].values()) == 1


def test_independent_queries_do_not_share_operational_candidates(desk, payload, principal):
    single = desk.query(payload, principal)
    other = dict(payload, request_id='another-realm', **{'mall':'separate-branch'})
    outside = desk.query(other, principal)
    replay = desk.query(payload, principal)
    assert 'clause-001' not in {row['id'] for row in outside['permit_citations']}
    assert replay == single
    assert outside['receipt'] != single['receipt']

from dataclasses import replace


def test_followup_recovers_shared_terms_only_for_same_active_permissions(desk, payload, principal):
    first = desk.query(payload, principal)
    assert first['permit_citations'][0]['quote']
    prompt = dict(payload, text='what about next', request_id='follow-up')
    followup = desk.query(prompt, principal)
    assert followup['retrieval']['context_used'] is True
    assert followup['permit_citations'][0]['id'] == first['permit_citations'][0]['id']
    other = replace(principal, groups=frozenset())
    downgraded = desk.query(dict(prompt, request_id='follow-downgrade'), other)
    assert downgraded['retrieval']['context_used'] is False
    assert downgraded['permit_citations'] == []


def test_document_revocation_prevents_context_and_citations_after_old_generation_switch(desk, payload, principal, incident):
    original = desk.query(payload, principal)
    assert original['permit_citations']
    desk.publish(incident)
    desk.rollback(1, 2)
    current = desk.query(dict(payload, text='what about next', request_id='after-revoke'), principal)
    assert current['retrieval']['context_used'] is False
    assert current['permit_citations'] == []
    assert 'clause-001' not in str(current)
