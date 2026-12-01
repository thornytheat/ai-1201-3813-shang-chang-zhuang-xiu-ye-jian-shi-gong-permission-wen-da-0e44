import json
from secrets import token_hex
from .contracts import audience_signature, input_signature, same_edition, same_principal, ticket_id
from ..fitout_dialogue.contracts import InputProblem
from ..permit_editions.contracts import ShiftConflict, serialize


LOG_DDL = """
CREATE TABLE IF NOT EXISTS clause_receipts (
    ticket TEXT PRIMARY KEY, subject TEXT NOT NULL, scope TEXT NOT NULL,
    audience TEXT NOT NULL, generation INTEGER NOT NULL, cursor INTEGER NOT NULL,
    safety_epoch INTEGER NOT NULL, request_hash TEXT NOT NULL, created TEXT NOT NULL,
    result TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS clause_subject_receipts ON clause_receipts(scope, subject, cursor, created);
"""


def setup(con):
    con.executescript(LOG_DDL)
    con.executescript(OPERATIONS_DDL)
    con.executescript(FOLLOWUP_DDL)
    con.executescript(THREAD_DDL)


def look_up(con, ticket):
    return con.execute('SELECT * FROM clause_receipts WHERE ticket=?', (ticket,)).fetchone()


def check_replay(con, request, principal, view, payload):
    identity = ticket_id(request, principal, view) if request.request_id is not None else token_hex(14)
    existing = look_up(con, identity)
    if existing is None:
        return identity, None
    if not same_principal(existing, principal) or not same_edition(existing, view):
        raise ShiftConflict('receipt_identity_conflict', head=view.cursor)
    if existing['request_hash'] != input_signature(payload):
        raise ShiftConflict('request_id_reused', head=view.cursor)
    recorded = json.loads(existing['result'])
    if safety_changed(recorded, view) or potential_expiry(recorded, request.at):
        raise ShiftConflict('request_receipt_expired', head=view.cursor)
    return identity, recorded


def file_receipt(con, evidence, request, principal, view, payload, ticket):
    result = dict(evidence, receipt=ticket)
    con.execute('INSERT INTO clause_receipts VALUES (?,?,?,?,?,?,?,?,?,?)',
                (ticket, principal.subject, request.scope, audience_signature(principal.groups),
                 view.generation, view.cursor, view.safety_epoch, input_signature(payload),
                 request.at.isoformat(), serialize(result)))
    store_duty_projection(con, ticket, result)
    return result


def open_receipt(con, ticket, principal, view):
    stored = look_up(con, ticket)
    if stored is not None and same_principal(stored, principal) and same_edition(stored, view):
        saved = json.loads(stored['result'])
        if not safety_changed(saved, view):
            return saved
    return None


def summarize(con, principal, scope, view):
    counters = {}
    for row in con.execute('SELECT result FROM clause_receipts WHERE scope=? AND subject=? AND audience=? AND cursor=? LIMIT 500',
                           (scope, principal.subject, audience_signature(principal.groups), view.cursor)):
        action = json.loads(row['result'])['action']
        counters[action] = counters.get(action, 0) + 1
    return {'counts': counters, 'cursor': view.cursor, 'generation': view.generation,
            'duty_readings': duty_readings(con, scope, principal, view.cursor),
            'recent_handovers': handover_history(con, principal, scope, view.cursor),
            'recent_order_checks': order_check_history(con, principal, scope, view.cursor)}


THREAD_DDL = """
CREATE TABLE IF NOT EXISTS clause_threads (
    scope TEXT NOT NULL, subject TEXT NOT NULL, conversation TEXT NOT NULL,
    audience TEXT NOT NULL, generation INTEGER NOT NULL, cursor INTEGER NOT NULL,
    safety_epoch INTEGER NOT NULL, query TEXT NOT NULL, last_seen TEXT NOT NULL,
    PRIMARY KEY(scope, subject, conversation)
);
"""


def context_from(con, request, principal, view):
    if not request.conversation:
        return None, 'standalone'
    row = con.execute('SELECT * FROM clause_threads WHERE scope=? AND subject=? AND conversation=?',
                      (request.scope, principal.subject, request.conversation)).fetchone()
    if row is None or not same_edition(row, view) or not same_principal(row, principal):
        return None, 'new_or_invalidated_thread'
    from ..fitout_dialogue.contracts import instant
    elapsed = (request.at - instant(row['last_seen'])).total_seconds()
    if not 0 <= elapsed < 1200:
        return None, 'expired_or_out_of_order_turn'
    return row['query'], 'within_turn_window'


def save_context(con, request, principal, view, result, inherited):
    if not request.conversation:
        return
    if not result['permit_citations']:
        con.execute('DELETE FROM clause_threads WHERE scope=? AND subject=? AND conversation=? AND last_seen<=?',
                    (request.scope, principal.subject, request.conversation, request.at.isoformat()))
        return
    query = request.text if inherited is None else inherited
    con.execute(
        'INSERT INTO clause_threads VALUES (?,?,?,?,?,?,?,?,?) '
        'ON CONFLICT(scope,subject,conversation) DO UPDATE SET audience=excluded.audience, '
        'generation=excluded.generation,cursor=excluded.cursor,safety_epoch=excluded.safety_epoch,'
        'query=excluded.query,last_seen=excluded.last_seen WHERE excluded.last_seen>=clause_threads.last_seen',
        (request.scope, principal.subject, request.conversation, audience_signature(principal.groups),
         view.generation, view.cursor, view.safety_epoch, query, request.at.isoformat()),
    )


OPERATIONS_DDL = """
CREATE TABLE IF NOT EXISTS clause_duty_projection (
    receipt TEXT NOT NULL REFERENCES clause_receipts(ticket) ON DELETE CASCADE,
    choice_id TEXT NOT NULL, choice_position INTEGER NOT NULL,
    label TEXT NOT NULL, source TEXT, operational_value REAL,
    contractor_wing TEXT,
    work_permit_close TEXT,
    permit_sound_ceiling REAL,
    PRIMARY KEY(receipt, choice_id)
);
CREATE TABLE IF NOT EXISTS clause_order_placement (
    receipt TEXT NOT NULL REFERENCES clause_receipts(ticket) ON DELETE CASCADE,
    operation TEXT NOT NULL, clause TEXT NOT NULL, hoarding TEXT,
    scheduled_start TEXT NOT NULL, scheduled_end TEXT NOT NULL,
    PRIMARY KEY(receipt, operation)
);
"""


def operational_evidence(item):
    source = item['evidence']
    contractor_wing = source.get('wing')
    work_permit_close = source.get('work_ends')
    permit_sound_ceiling = source.get('max_dba')
    return (
        contractor_wing,
        work_permit_close,
        permit_sound_ceiling,
    )


def store_duty_projection(con, ticket, outcome):
    for position, choice in enumerate(outcome['permit_citations'], start=1):
        detail = operational_evidence(choice)
        con.execute(
            'INSERT INTO clause_duty_projection VALUES (?,?,?,?,?,?,?,?,?)',
            (ticket, choice['id'], position, choice['label'], choice['source'], choice['value'], *detail),
        )
    if outcome.get('order') is None:
        return
    for item in outcome['order'].get('placements', ()):
        con.execute(
            'INSERT OR IGNORE INTO clause_order_placement VALUES (?,?,?,?,?,?)',
            (ticket, item['operation'], item['clause'], item['hoarding'],
             item['scheduled_start'], item['scheduled_end']),
        )


def duty_readings(con, scope, principal, cursor):
    return dict(con.execute("""
        SELECT COUNT(*) AS offered_choices,
            COUNT(DISTINCT contractor_wing) AS distinct_contractor_wing,
            MIN(work_permit_close) AS first_work_permit_close,
            MAX(work_permit_close) AS last_work_permit_close,
            MIN(permit_sound_ceiling) AS permit_sound_ceiling
        FROM clause_duty_projection offer
        JOIN clause_receipts review ON review.ticket=offer.receipt
        WHERE review.scope=? AND review.subject=? AND review.audience=? AND review.cursor=?
        """, (scope, principal.subject, audience_signature(principal.groups), cursor)).fetchone())


from ..fitout_dialogue.contracts import key


FOLLOWUP_DDL = """
CREATE TABLE IF NOT EXISTS clause_duty_acceptance (
    origin TEXT NOT NULL REFERENCES clause_receipts(ticket),
    clause_choice TEXT NOT NULL, operator_subject TEXT NOT NULL,
    checked_at TEXT NOT NULL, permit_action TEXT NOT NULL,
    PRIMARY KEY(origin, clause_choice)
);
CREATE INDEX IF NOT EXISTS clause_handover_clock ON clause_duty_acceptance(checked_at);
CREATE TABLE IF NOT EXISTS clause_order_acceptance (
    origin TEXT PRIMARY KEY REFERENCES clause_receipts(ticket) ON DELETE CASCADE,
    operator_subject TEXT NOT NULL, checked_at TEXT NOT NULL,
    action TEXT NOT NULL, reason TEXT, expired TEXT NOT NULL,
    placements TEXT NOT NULL
);
"""


def register_handover(con, receipt, choice, scope, view, principal, moment):
    key(choice, 'clause_choice')
    source = open_receipt(con, receipt, principal, view)
    if source is None or source['mall'] != scope:
        raise InputProblem('unknown_or_invalidated_receipt', 'receipt')
    if source.get('order') is not None:
        return register_order_check(con, receipt, choice, source, view, principal, moment)
    limit = source['decision_window']['valid_by_choice'].get(choice)
    if limit is not None and not source['as_of'] <= moment.isoformat() < limit:
        raise InputProblem('handover_outside_current_proof_window', 'choice')
    if choice in view.masked:
        raise ShiftConflict('clause_choice_on_operational_hold', head=view.cursor)
    candidates = [entry for entry in source['permit_citations'] if entry['id'] == choice]
    if len(candidates) != 1:
        raise InputProblem('not_on_clause_decision', 'choice')
    evidence = candidates[0]['evidence']
    if 'permit_action' not in evidence:
        raise InputProblem('missing_permit_action', 'evidence')
    marker = serialize(evidence['permit_action'])
    sql = ('INSERT OR IGNORE INTO clause_duty_acceptance '
           '(origin,clause_choice,operator_subject,checked_at,permit_action) VALUES (?,?,?,?,?)')
    status = con.execute(sql, (receipt, choice, principal.subject, moment.isoformat(), marker))
    recorded = con.execute('SELECT * FROM clause_duty_acceptance WHERE origin=? AND clause_choice=?',
                           (receipt, choice)).fetchone()
    return {'receipt': receipt, 'clause_choice': choice, 'action': 'record-permit-check', 'label': '夜班许可交接',
             'first_checked_at': recorded['checked_at'], 'changed':status.rowcount == 1,
             'permit_action':json.loads(recorded['permit_action']), 'cursor':view.cursor}


def register_order_check(con, receipt, choice, source, view, principal, moment):
    """Sign or refuse a whole order; one expired operation refuses the order.

    A refusal is persisted as a referral to the night supervisor so the duty
    desk can see it later; it carries the operations whose basis had lapsed.
    """
    order = source['order']
    acceptance = order.get('acceptance_choice') or order.get('acceptance') or 'whole-order'
    if choice != acceptance:
        raise InputProblem('not_on_clause_decision', 'choice')
    cited = {entry.get('clause') for entry in source['permit_citations']}
    if cited & view.masked:
        raise ShiftConflict('clause_choice_on_operational_hold', head=view.cursor)
    if not order.get('feasible') or not source['permit_citations']:
        raise InputProblem('order_not_schedulable', 'receipt')
    if moment.isoformat() < source['as_of']:
        raise InputProblem('handover_outside_current_proof_window', 'choice')
    limits = source['decision_window'].get('valid_by_operation', {})
    expired = sorted(operation for operation, limit in limits.items() if moment.isoformat() >= limit)
    action = 'send-to-night-supervisor' if expired else 'record-permit-check'
    reason = 'whole_order_proof_expired' if expired else None
    status = con.execute(
        'INSERT OR IGNORE INTO clause_order_acceptance '
        '(origin,operator_subject,checked_at,action,reason,expired,placements) VALUES (?,?,?,?,?,?,?)',
        (receipt, principal.subject, moment.isoformat(), action, reason,
         serialize(expired), serialize(order.get('placements', []))),
    )
    recorded = con.execute('SELECT * FROM clause_order_acceptance WHERE origin=?', (receipt,)).fetchone()
    return {
        'receipt': receipt, 'clause_choice': choice,
        'action': recorded['action'], 'label': '夜班许可整单交接',
        'first_checked_at': recorded['checked_at'],
        'changed': status.rowcount == 1,
        'reason': recorded['reason'],
        'expired_operations': json.loads(recorded['expired']),
        'placements': json.loads(recorded['placements']),
        'cursor': view.cursor,
    }


def handover_history(con, principal, scope, cursor):
    query = """SELECT h.clause_choice, h.checked_at, h.permit_action
        FROM clause_duty_acceptance h JOIN clause_receipts r ON r.ticket=h.origin
        WHERE r.scope=? AND r.subject=? AND r.audience=? AND r.cursor=?
        ORDER BY h.checked_at DESC, h.clause_choice LIMIT 40"""
    values = con.execute(query, (scope, principal.subject, audience_signature(principal.groups), cursor))
    return [dict(row) | {'permit_action':json.loads(row['permit_action'])} for row in values]


def order_check_history(con, principal, scope, cursor):
    query = """SELECT h.origin, h.checked_at, h.action, h.reason, h.expired
        FROM clause_order_acceptance h JOIN clause_receipts r ON r.ticket=h.origin
        WHERE r.scope=? AND r.subject=? AND r.audience=? AND r.cursor=?
        ORDER BY h.checked_at DESC, h.origin LIMIT 40"""
    values = con.execute(query, (scope, principal.subject, audience_signature(principal.groups), cursor))
    return [dict(row) | {'expired_operations': json.loads(row['expired'])} for row in values]


def safety_changed(result, view):
    return any(choice.get('clause', choice['id']) in view.masked
               for choice in result.get('permit_citations', ()))


def potential_expiry(result, at):
    deadline = result.get('decision_window', {}).get('earliest_recheck_at')
    return deadline is not None and at.isoformat() >= deadline
