from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from fitoutguide.desk import Desk
from fitoutguide.fitout_dialogue.contracts import InputProblem, instant
from fitoutguide.fitout_order import service as order_service
from fitoutguide.fitout_order.contracts import operations_from
from fitoutguide.permit_citations.contracts import Principal
from fitoutguide.permit_editions.contracts import ShiftConflict

AT = datetime.fromisoformat('2030-06-05T14:00:00+00:00')


def clock(minutes):
    return AT + timedelta(minutes=minutes)


def principal(groups=('clause-desk',)):
    return Principal('preview-operator', frozenset(groups), True)


def operation(name, **fields):
    body = {
        'id': name,
        'wing': 'east',
        'work_type': 'low-noise',
        'noise_dba': 58,
        'declared_from': '2030-06-05T14:00:00Z',
        'declared_until': '2030-06-05T16:00:00Z',
        'duration_minutes': 30,
        'margin_minutes': 10,
    }
    body.update(fields)
    return body


def clause(identity, *, work_starts='2030-06-05T14:00:00Z', work_ends='2030-06-05T15:45:00Z',
           wings=('east',), work_types=('low-noise', 'lining', 'sanding'), max_dba=65,
           groups=('clause-desk',), valid_from=None, valid_until=None):
    body = {
        'label': identity,
        'text': '东翼限音装修可在申报时段内作业。',
        'scope': 'loquat-plaza',
        'attributes': {'wings': list(wings), 'work_types': list(work_types),
                       'work_starts': work_starts, 'work_ends': work_ends, 'max_dba': max_dba},
        'terms': ['装修'],
    }
    if groups:
        body['groups'] = list(groups)
    if valid_from:
        body['valid_from'] = valid_from
    if valid_until:
        body['valid_until'] = valid_until
    return {'id': identity, 'kind': 'clause', 'op': 'put', 'body': body}


def publish(desk, publication, changes, cursor=0):
    return desk.publish({'publication': publication, 'expected_cursor': cursor, 'changes': changes})


def ask(desk, operations, *, request_id='order-check', facts=None, **extra):
    payload = {
        'text': '装修', 'subject': 'preview-operator', 'mall': 'loquat-plaza',
        'at': '2030-06-05T14:00:00Z', 'operations': operations,
        'request_id': request_id,
    }
    if facts is not None:
        payload['facts'] = facts
    payload.update(extra)
    return desk.query(payload, principal())


@pytest.fixture
def order_desk(tmp_path):
    desk = Desk(tmp_path / 'order.sqlite')
    publish(desk, 'order-sheet', [clause('east-all')])
    return desk


# ---------------------------------------------------------------------------
# Request shape
# ---------------------------------------------------------------------------

def test_operation_input_is_normalized_and_bounded():
    operations = operations_from([
        {'id': 'demo', 'wing': 'EAST', 'work_type': 'Low-Noise', 'noise_dba': 58,
         'declared_from': '2030-06-05T22:00:00+08:00', 'declared_until': '2030-06-05T15:00:00Z',
         'duration_minutes': 30, 'margin_minutes': 10},
    ])
    only = operations[0]
    assert only.name == 'demo'
    assert only.wing == 'east' and only.work_type == 'low-noise'
    assert only.declared_from == clock(0)
    assert only.minutes == 30 and only.margin_minutes == 10
    assert only.group == 'shared'


def test_request_level_facts_are_operation_defaults():
    operations = operations_from(
        [{'id': 'demo', 'declared_from': '2030-06-05T14:00:00Z',
          'declared_until': '2030-06-05T15:00:00Z', 'duration_minutes': 30}],
        defaults={'wing': 'east', 'work_type': 'lining', 'noise_dba': 55},
    )
    assert operations[0].wing == 'east'
    assert operations[0].work_type == 'lining'


@pytest.mark.parametrize('broken, code', [
    ([{'id': 'a', 'wing': 'east', 'work_type': 'lining', 'noise_dba': 55,
       'declared_from': '2030-06-05T14:00:00Z', 'declared_until': '2030-06-05T14:10:00Z',
       'duration_minutes': 20}], 'operation_exceeds_declared_window'),
    ([{'id': 'a', 'wing': 'east', 'work_type': 'lining', 'noise_dba': 55,
       'declared_from': '2030-06-05T15:00:00Z', 'declared_until': '2030-06-05T14:00:00Z',
       'duration_minutes': 20}], 'invalid_operation_window'),
    ([{'id': 'a', 'wing': 'east', 'work_type': 'lining', 'noise_dba': 55,
       'declared_from': '2030-06-05T14:00:00Z', 'declared_until': '2030-06-05T15:00:00Z',
       'duration_minutes': 20, 'unknown_knob': 1}], 'unknown_operation_field'),
])
def test_malformed_operation_is_rejected(broken, code):
    with pytest.raises(InputProblem, match=code):
        operations_from(broken)


def test_duplicate_operation_identifiers_cannot_alias_a_schedule():
    with pytest.raises(InputProblem, match='duplicate_operation_id'):
        operations_from([operation('demo'), operation('demo')])


def test_order_acceptance_identifier_is_reserved():
    with pytest.raises(InputProblem, match='reserved_operation_id'):
        operations_from([operation('whole-order')])


# ---------------------------------------------------------------------------
# Coverage
# ---------------------------------------------------------------------------

def test_order_cites_one_clause_per_operation_with_a_full_span(order_desk):
    result = ask(order_desk, [operation('demo', declared_until='2030-06-05T15:30:00Z'),
                              operation('lining', declared_until='2030-06-05T15:30:00Z')])
    assert result['action'] == 'cite-night-work-permission'
    assert [o['status'] for o in result['order']['operations']] == ['scheduled', 'scheduled']
    assert all(item['clause'] == 'east-all' for item in result['order']['placements'])
    assert {citation['id'] for citation in result['permit_citations']} == {'demo', 'lining'}


def test_operation_must_fit_inside_the_clause_work_window(tmp_path):
    desk = Desk(tmp_path / 'window.sqlite')
    publish(desk, 'window-sheet', [
        clause('short', work_ends='2030-06-05T14:30:00Z'),
    ])
    result = ask(desk, [operation('demo', declared_until='2030-06-05T16:00:00Z', duration_minutes=60)])
    assert result['action'] == 'send-to-night-supervisor'
    assert result['order']['blocked'] == {'demo': 'operation_not_covered_for_full_window'}
    assert result['permit_citations'] == []


def test_restricted_clause_is_never_cited(tmp_path):
    desk = Desk(tmp_path / 'restricted.sqlite')
    publish(desk, 'restricted-sheet', [clause('regional-only', groups=('regional-supervisor',))])
    result = ask(desk, [operation('demo')])
    assert result['permit_citations'] == []
    assert result['order']['blocked'] == {'demo': 'restricted_material'}


def test_operational_hold_removes_the_whole_basis(tmp_path):
    desk = Desk(tmp_path / 'hold.sqlite')
    publish(desk, 'hold-sheet', [clause('east-all')])
    publish(desk, 'hold-notice', [
        {'id': 'stop-east', 'kind': 'block', 'op': 'put',
         'body': {'scope': 'loquat-plaza', 'target': 'east-all'}},
    ], cursor=1)
    result = ask(desk, [operation('demo')])
    assert result['permit_citations'] == []
    assert result['order']['blocked'] == {'demo': 'operational_hold'}


def test_clause_that_lapses_mid_operation_cannot_cover_it(tmp_path):
    desk = Desk(tmp_path / 'lapse.sqlite')
    publish(desk, 'lapse-sheet', [
        clause('lapsing', valid_until='2030-06-05T14:20:00Z'),
    ])
    result = ask(desk, [operation('demo', duration_minutes=60, declared_until='2030-06-05T15:45:00Z')])
    assert result['permit_citations'] == []
    assert result['order']['blocked'] == {'demo': 'operation_not_covered_for_full_window'}


def test_order_reorders_operations_so_every_clause_basis_is_kept(tmp_path):
    desk = Desk(tmp_path / 'reorder.sqlite')
    publish(desk, 'reorder-sheet', [
        clause('lining-early', work_types=('lining',),
               work_starts='2030-06-05T14:00:00Z', work_ends='2030-06-05T14:40:00Z'),
        clause('demo-late', work_types=('low-noise',),
               work_starts='2030-06-05T14:40:00Z', work_ends='2030-06-05T16:00:00Z'),
    ])
    result = ask(desk, [
        operation('demo', duration_minutes=30, declared_until='2030-06-05T16:00:00Z'),
        operation('lining', work_type='lining', duration_minutes=30,
                  declared_until='2030-06-05T14:40:00Z'),
    ])
    assert result['action'] == 'cite-night-work-permission'
    by_name = {item['operation']: item for item in result['order']['placements']}
    assert by_name['lining']['clause'] == 'lining-early'
    assert by_name['demo']['clause'] == 'demo-late'
    assert instant(by_name['demo']['scheduled_start']) >= instant(by_name['lining']['scheduled_end']) + timedelta(minutes=10)


def test_sound_limit_is_checked_per_operation(tmp_path):
    desk = Desk(tmp_path / 'db.sqlite')
    publish(desk, 'strict-sheet', [clause('strict', max_dba=45)])
    quiet = ask(desk, [operation('quiet', noise_dba=40)], request_id='quiet')
    loud = ask(desk, [operation('loud', noise_dba=60)], request_id='loud')
    assert quiet['action'] == 'cite-night-work-permission'
    assert loud['order']['blocked'] == {'loud': 'sound_limit_requires_supervisor'}


def test_clause_from_another_wing_cannot_cover_the_operation(tmp_path):
    desk = Desk(tmp_path / 'wing.sqlite')
    publish(desk, 'west-sheet', [clause('west-only', wings=('west',))])
    result = ask(desk, [operation('demo', wing='east')])
    assert result['permit_citations'] == []
    assert result['order']['blocked'] == {'demo': 'fitout_zone_unverified'}


def test_started_operation_is_rejected_at_intake(order_desk):
    with pytest.raises(InputProblem, match='fitout_work_already_started'):
        ask(order_desk, [operation('demo', declared_from='2030-06-05T13:50:00Z')])


# ---------------------------------------------------------------------------
# Hoarding layout
# ---------------------------------------------------------------------------

def _option(identity, earliest, latest, proof_minutes=120):
    return order_service.Option(
        identity, identity, 'text', clock(earliest), clock(latest),
        clock(proof_minutes), 'test', {'wing': 'east', 'work_ends': '2030-06-05T18:00:00Z', 'max_dba': 65},
    )


def _ops(rows):
    return operations_from(rows)


def test_shared_hoarding_never_overlaps_and_keeps_margin():
    operations = _ops([operation('a', duration_minutes=60), operation('b', duration_minutes=60)])
    options = {'a': (_option('ca', 0, 120),), 'b': (_option('cb', 0, 120),)}
    layout = order_service.layout(operations, options)
    assert layout.feasible
    by_name = layout.by_operation()
    a, b = by_name['a'], by_name['b']
    assert a.start <= b.start
    assert b.start - a.end >= timedelta(minutes=10)


def test_separate_hoardings_may_run_in_parallel():
    operations = _ops([operation('north', hoarding='north'), operation('south', hoarding='south')])
    options = {'north': (_option('cn', 0, 60),), 'south': (_option('cs', 0, 60),)}
    layout = order_service.layout(operations, options)
    assert layout.feasible
    starts = {item.start for item in layout.placed}
    assert starts == {clock(0)}


def test_earliest_first_greed_can_strand_a_later_operation():
    # 'late' may only run early on the shared barrier; if 'early' took the
    # first free slot the later window would be missed.  The layout must find
    # the feasible order even though the crew asked to start as soon as
    # possible.
    operations = _ops([
        operation('early', duration_minutes=30, declared_until='2030-06-05T15:30:00Z'),
        operation('late', duration_minutes=30, declared_until='2030-06-05T14:30:00Z'),
    ])
    options = {
        'early': (_option('ce', 0, 90),),
        'late': (_option('cl', 0, 30),),
    }
    layout = order_service.layout(operations, options)
    assert layout.feasible
    by_name = layout.by_operation()
    assert by_name['late'].start == clock(0)
    assert by_name['early'].start >= by_name['late'].end + timedelta(minutes=10)


def test_impossible_margins_block_the_whole_order():
    operations = _ops([operation('a', duration_minutes=60), operation('b', duration_minutes=60)])
    options = {'a': (_option('ca', 0, 60),), 'b': (_option('cb', 60, 60),)}
    layout = order_service.layout(operations, options)
    assert not layout.feasible
    assert {item.name for item in layout.missing} == {'a', 'b'}


def test_operations_in_different_windows_need_no_margin():
    operations = _ops([operation('a', duration_minutes=30, declared_until='2030-06-05T14:30:00Z'),
                       operation('b', duration_minutes=30, declared_from='2030-06-05T15:00:00Z',
                                 declared_until='2030-06-05T15:30:00Z')])
    options = {'a': (_option('ca', 0, 30),), 'b': (_option('cb', 60, 90),)}
    layout = order_service.layout(operations, options)
    assert layout.feasible
    by_name = layout.by_operation()
    assert by_name['a'].start == clock(0)
    assert by_name['b'].start == clock(60)


# ---------------------------------------------------------------------------
# Whole-order acceptance
# ---------------------------------------------------------------------------

def test_whole_order_is_one_acceptance_choice(order_desk):
    result = ask(order_desk, [operation('demo'), operation('lining')])
    assert result['order']['acceptance_choice'] == 'whole-order'
    assert result['decision_window']['valid_by_choice'].keys() == {'whole-order'}
    assert result['handover_check']['primary'] == 'whole-order'
    assert result['handover_check']['operations'] == ['demo', 'lining']


def test_acceptance_signs_the_whole_order(order_desk):
    result = ask(order_desk, [operation('demo'), operation('lining')])
    signed = order_desk.handover(result['receipt'], 'loquat-plaza', {'choice': 'whole-order'},
                                 principal(), clock=clock(5))
    assert signed['action'] == 'record-permit-check'
    assert signed['expired_operations'] == []
    assert [item['operation'] for item in signed['placements']] == ['demo', 'lining']
    again = order_desk.handover(result['receipt'], 'loquat-plaza', {'choice': 'whole-order'},
                                principal(), clock=clock(6))
    assert not again['changed']
    assert again['first_checked_at'] == signed['first_checked_at']


def test_one_expired_operation_refuses_the_whole_order(tmp_path):
    desk = Desk(tmp_path / 'expiry.sqlite')
    publish(desk, 'split-window', [
        clause('early-basis', work_types=('sanding',), work_ends='2030-06-05T14:10:00Z'),
        clause('late-basis', work_types=('lining',), work_ends='2030-06-05T15:45:00Z'),
    ])
    result = ask(desk, [operation('demo', work_type='sanding', duration_minutes=5,
                                  declared_until='2030-06-05T14:10:00Z'),
                        operation('lining', work_type='lining', duration_minutes=30,
                                  declared_until='2030-06-05T15:30:00Z')])
    assert result['action'] == 'cite-night-work-permission'
    limits = result['decision_window']['valid_by_operation']
    assert limits['demo'] < limits['lining']
    refused = desk.handover(result['receipt'], 'loquat-plaza', {'choice': 'whole-order'},
                            principal(), clock=clock(15))
    assert refused['action'] == 'send-to-night-supervisor'
    assert refused['reason'] == 'whole_order_proof_expired'
    assert refused['expired_operations'] == ['demo']
    history = desk.activity('loquat-plaza', principal())['recent_order_checks']
    assert history[0]['action'] == 'send-to-night-supervisor'


def test_unschedulable_order_cannot_be_signed(order_desk):
    result = ask(order_desk, [operation('demo', duration_minutes=60,
                                        declared_until='2030-06-05T15:00:00Z'),
                              operation('lining', duration_minutes=60,
                                        declared_until='2030-06-05T15:00:00Z')])
    assert result['action'] == 'send-to-night-supervisor'
    assert result['order']['blocked'] == {'demo': 'hoarding_schedule_infeasible',
                                          'lining': 'hoarding_schedule_infeasible'}
    with pytest.raises(InputProblem, match='order_not_schedulable'):
        order_desk.handover(result['receipt'], 'loquat-plaza', {'choice': 'whole-order'},
                            principal(), clock=clock(5))


def test_order_receipt_replays_and_is_invalidated_by_a_stop_notice(order_desk):
    payload = {
        'text': '装修', 'subject': 'preview-operator', 'mall': 'loquat-plaza',
        'at': '2030-06-05T14:00:00Z', 'request_id': 'order-replay',
        'operations': [operation('demo', declared_until='2030-06-05T15:30:00Z')],
    }
    first = order_desk.query(payload, principal())
    repeated = Desk(order_desk.editions.path).query(deepcopy(payload), principal())
    assert repeated == first
    publish(order_desk, 'stop-notice', [
        {'id': 'stop-east', 'kind': 'block', 'op': 'put',
         'body': {'scope': 'loquat-plaza', 'target': 'east-all'}},
    ], cursor=1)
    with pytest.raises(InputProblem, match='unknown_or_invalidated_receipt'):
        order_desk.receipt(first['receipt'], 'loquat-plaza', principal())
    revised = ask(order_desk, [operation('demo', declared_until='2030-06-05T15:30:00Z')],
                  request_id='after-stop')
    assert revised['action'] == 'send-to-night-supervisor'
    assert revised['permit_citations'] == []


def test_order_requests_keep_the_single_query_contract(order_desk):
    # A request without operations still behaves as a single-clause query.
    payload = {
        'text': '装修', 'subject': 'preview-operator', 'mall': 'loquat-plaza',
        'at': '2030-06-05T14:00:00Z', 'request_id': 'plain',
        'facts': {'wing': 'east', 'work_type': 'low-noise', 'noise_dba': 58,
                  'proposed_at': '2030-06-05T14:20:00Z'},
    }
    result = order_desk.query(payload, principal())
    assert result['action'] == 'cite-night-work-permission'
    assert 'order' not in result
    assert result['permit_citations'][0]['id'] == 'east-all'


def test_margin_without_operations_is_rejected(order_desk):
    payload = {
        'text': '装修', 'subject': 'preview-operator', 'mall': 'loquat-plaza',
        'at': '2030-06-05T14:00:00Z', 'margin_minutes': 10,
    }
    with pytest.raises(InputProblem, match='margin_requires_operations'):
        order_desk.query(payload, principal())


def test_replayed_order_key_cannot_change_the_plan(order_desk):
    ask(order_desk, [operation('demo')], request_id='frozen-plan')
    with pytest.raises(ShiftConflict, match='request_id_reused'):
        ask(order_desk, [operation('demo', duration_minutes=40)], request_id='frozen-plan')
