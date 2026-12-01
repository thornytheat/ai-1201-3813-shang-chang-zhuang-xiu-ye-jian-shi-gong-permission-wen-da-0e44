from copy import deepcopy
from dataclasses import replace
from datetime import datetime

import pytest

from fitoutguide.desk import Desk
from fitoutguide.permit_citations.contracts import Principal
from fitoutguide.permit_editions.contracts import ShiftConflict
from fitoutguide.fitout_dialogue.contracts import InputProblem


CLOCK = datetime.fromisoformat('2030-06-05T14:00:00+00:00')


def fresh(desk, payload, principal, label):
    raw = deepcopy(payload)
    raw['request_id'] = label
    return desk.query(raw, principal)


def test_duty_notes_and_index_reference_match_issued_receipt(desk, payload, principal):
    receipt = fresh(desk, payload, principal, 'handover-view')
    guard = receipt['handover']
    result = receipt['permit_citations']
    assert guard['offered'] == len(result)
    assert guard['handover_ready']
    assert [note['choice'] for note in guard['offer_notes']] == [item['id'] for item in result]
    assert receipt['handover_check']['primary'] == result[0]['id']
    assert receipt['handover_check']['receipt_field'] == 'fitout_duration'
    assert 'fitout_duration' in guard['offer_notes'][0]['handover']
    assert receipt['retrieval']['source_tally']['view_generation'] == receipt['generation']


def test_signed_handover_persists_and_replays_without_second_signature(desk, payload, principal):
    receipt = fresh(desk, payload, principal, 'confirmed')
    identity = receipt['permit_citations'][0]['id']
    scope = payload['mall']
    saved = desk.handover(receipt['receipt'], scope, {'choice':identity}, principal, clock=CLOCK)
    assert saved['changed']
    assert saved['action'] == 'record-permit-check'
    reread = Desk(desk.editions.path)
    twice = reread.handover(receipt['receipt'], scope, {'choice':identity}, principal, clock=CLOCK)
    assert not twice['changed']
    assert saved['first_checked_at'] == twice['first_checked_at']
    assert len(reread.activity(scope, principal)['recent_handovers']) == 1


def test_confirm_only_a_subjects_own_current_choice(desk, payload, principal):
    receipt = fresh(desk, payload, principal, 'handover-bound')
    scope = payload['mall']
    with pytest.raises(InputProblem, match='not_on_clause_decision'):
        desk.handover(receipt['receipt'], scope, {'choice':'unrelated-id'}, principal, clock=CLOCK)
    outsider = replace(principal, subject='independent-operator')
    with pytest.raises(InputProblem, match='unknown_or_invalidated_receipt'):
        desk.handover(receipt['receipt'], scope, {'choice':'clause-001'}, outsider, clock=CLOCK)
    with pytest.raises(InputProblem, match='unknown_or_invalidated_receipt'):
        desk.handover(receipt['receipt'], 'other-realm', {'choice':'clause-001'}, principal, clock=CLOCK)


def test_new_catalog_prevents_old_receipt_handover(desk, payload, principal, incident):
    original = fresh(desk, payload, principal, 'before-incident')
    assert original['handover']['handover_ready']
    desk.publish(incident)
    with pytest.raises(InputProblem, match='unknown_or_invalidated_receipt'):
        desk.handover(original['receipt'], payload['mall'], {'choice':'clause-001'}, principal, clock=CLOCK)
    updated = fresh(desk, payload, principal, 'after-incident')
    assert updated['cursor'] == original['cursor']+1
    assert updated['snapshot'] != original['snapshot'] or updated['safety_epoch'] != original['safety_epoch']


def test_degraded_operational_or_publication_evidence_is_inspectable(desk, payload, principal, incident):
    initial = fresh(desk, payload, principal, 'normal-evidence')
    published = desk.publish(incident)
    updated = fresh(desk, payload, principal, 'degradation-evidence')
    assert initial['action'] == 'cite-night-work-permission'
    assert initial['handover_check']['can_confirm']
    assert published['quarantined'][0]['row'] == len(incident['changes'])
    assert updated['generation'] == published['generation']
    assert updated['retrieval']['source_tally']['view_generation'] == published['generation']
    assert updated['retrieval']['intake_review']['observed'] >= updated['retrieval']['intake_review']['admissible']


def test_query_activity_aggregates_only_the_actual_subject(desk, payload, principal):
    receipt = fresh(desk, payload, principal, 'readings')
    scope = payload['mall']
    work = desk.activity(scope, principal)
    assert work['duty_readings']['offered_choices'] == len(receipt['permit_citations'])
    assert work['counts'] == {'cite-night-work-permission':1}
    outsider = Principal('off-duty', principal.groups, False)
    assert desk.activity(scope, outsider)['duty_readings']['offered_choices'] == 0
    assert desk.activity(scope, outsider)['recent_handovers'] == []


def test_empty_catalog_offers_query_safe_operator_review(tmp_path, payload, principal):
    desk = Desk(tmp_path/'empty.sqlite')
    outcome = fresh(desk, payload, principal, 'closed-catalog')
    basis = outcome['retrieval']['intake_review']
    assert outcome['action'] == 'send-to-night-supervisor'
    assert outcome['permit_citations'] == []
    assert basis == {'observed':0, 'admissible':0, 'top_blocker':'no_live_candidate',
                     'unresolved_fields':[], 'operator_action':'请向当班岗补齐施工区域、作业内容及设备声级'}
    assert outcome['handover_check']['can_confirm'] is False


def test_acceptance_changes_cannot_reuse_an_old_expected_cursor(desk, payload, principal, incident):
    before = fresh(desk, payload, principal, 'before-switch')
    applied = desk.publish(incident)
    assert applied['cursor'] == 2
    with pytest.raises(ShiftConflict, match='stale_cursor'):
        desk.rollback(1, before['cursor'])
    assert desk.status()['generation'] == 2
    assert desk.history()[0]['publication'] == incident['publication']


def test_ordinary_query_cannot_replay_as_an_operator(desk, payload):
    reader = Principal(payload['subject'], frozenset(), False)
    with pytest.raises(InputProblem, match='clock_override_requires_operator'):
        desk.query(payload, reader)
    assert desk.activity(payload['mall'], reader)['counts'] == {}
    assert desk.status()['cursor'] == 1


def test_publication_error_identifies_field_and_survives_restart(desk, incident):
    recorded = desk.publish(incident)
    assert recorded['quarantined'][0]['field'] == 'label'
    stored = Desk(desk.editions.path).history()[0]
    assert stored['quarantined'] == recorded['quarantined']
    assert stored['digest'] == recorded['digest']
    assert stored['accepted'] == recorded['accepted']
