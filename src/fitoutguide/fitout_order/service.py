"""Clause coverage and hoarding scheduling for a multi-operation order.

An order has to satisfy two families of rules at once:

* clause coverage -- every operation's working span (its scheduled start plus
  the trade's required duration) must sit inside a clause that is effective for
  the whole span and readable by the asking subject.  A clause that is on an
  operational hold, belongs to another authorization group, or only covers the
  start of the operation cannot be cited.
* hoarding use -- operations that occupy the same barrier may not overlap and
  must leave the declared shift-change margin between them.  Taking the earliest
  slot on a barrier without looking ahead can make a later operation miss its
  own declared window, so the layout searches operation orders for each barrier
  instead of placing operations in list order.

Layouts of different hoardings are independent, so each barrier is scheduled on
its own and the results are recombined in the caller's operation order.
"""

from dataclasses import dataclass

from ..contractor_scope.contracts import clean_time, number, private_groups, supports
from ..contractor_scope.handover import proof_end
from ..works_retrieval.contracts import reachable
from . import request as order_request
from .contracts import ACCEPTANCE_CHOICE

DP_LIMIT = 12

# Reported per-operation reasons, most authoritative first.
REASON_ORDER = (
    'operational_hold',
    'restricted_material',
    'outside_effective_scope',
    'clause_proof_has_no_live_window',
    'clause_window_missing',
    'operation_not_covered_for_full_window',
    'fitout_zone_unverified',
    'activity_not_authorized',
    'sound_limit_requires_supervisor',
    'hoarding_schedule_infeasible',
    'no_live_candidate',
)
REASON_RANK = {reason: position for position, reason in enumerate(REASON_ORDER)}


@dataclass(frozen=True, slots=True)
class Option:
    clause_id: str
    label: str
    text: str
    earliest: object
    latest: object
    proof_expires: object
    proof_boundary: str
    evidence: dict

    @property
    def identity(self):
        return self.clause_id

    def covers(self, moment):
        return self.earliest <= moment <= self.latest


@dataclass(frozen=True, slots=True)
class Placed:
    operation: object
    option: Option
    start: object

    @property
    def end(self):
        return self.start + self.operation.duration


@dataclass(frozen=True, slots=True)
class Layout:
    placed: tuple
    missing: tuple

    @property
    def feasible(self):
        return not self.missing

    def by_operation(self):
        return {item.operation.name: item for item in self.placed}


def _rejection(row, operation):
    attributes = row.get('attributes', {})
    if not supports(attributes, operation.wing, 'wings'):
        return 'fitout_zone_unverified'
    if not supports(attributes, operation.work_type, 'work_types'):
        return 'activity_not_authorized'
    permitted = number(attributes, 'max_dba', minimum=0, maximum=130)
    if permitted is None or operation.noise_dba > permitted:
        return 'sound_limit_requires_supervisor'
    return None


def _bounds(row, operation):
    attributes = row.get('attributes', {})
    opens = clean_time(attributes.get('work_starts'), 'work_starts')
    closes = clean_time(attributes.get('work_ends'), 'work_ends')
    valid_from = clean_time(row['valid_from'], 'valid_from') if row.get('valid_from') else operation.declared_from
    valid_until = clean_time(row['valid_until'], 'valid_until') if row.get('valid_until') else operation.declared_until
    if opens is None or closes is None or valid_from is None or valid_until is None:
        return 'clause_window_missing', None
    lower = max(operation.declared_from, opens, valid_from)
    ceiling = min(operation.declared_until, closes, valid_until)
    if lower + operation.duration > ceiling:
        return 'operation_not_covered_for_full_window', None
    return None, (lower, ceiling - operation.duration, ceiling)


def options_for(operation, view, request, groups):
    """Coverage options for one operation plus the reasons its own clauses failed.

    Clauses bound to another mall or another building zone cannot apply to the
    operation.  They are skipped so a rejection reason always describes a clause
    that could otherwise have covered this operation; if the catalog has no
    clause for the operation's zone at all, that is reported as such.
    """
    options = []
    reasons = set()
    elsewhere = 0
    for row in view.records:
        if row['kind'] != 'clause':
            continue
        if row['scope'] not in (request.scope, 'global'):
            continue
        attributes = row.get('attributes', {})
        if not supports(attributes, operation.wing, 'wings'):
            elsewhere += 1
            continue
        if row['id'] in view.masked:
            reasons.add('operational_hold')
            continue
        allowed = private_groups(row)
        if allowed and allowed.isdisjoint(groups):
            reasons.add('restricted_material')
            continue
        if not reachable(row, request):
            reasons.add('outside_effective_scope')
            continue
        problem = _rejection(row, operation)
        if problem:
            reasons.add(problem)
            continue
        problem, bounds = _bounds(row, operation)
        if problem:
            reasons.add(problem)
            continue
        lower, upper, ceiling = bounds
        expires, boundary = proof_end(row, request)
        if expires is None or expires <= request.at:
            reasons.add('clause_proof_has_no_live_window')
            continue
        permitted = number(attributes, 'max_dba', minimum=0, maximum=130)
        evidence = {'wing': operation.wing, 'work_ends': ceiling.isoformat(), 'max_dba': permitted}
        options.append(Option(row['id'], row.get('label', ''), row.get('text', ''),
                              lower, upper, expires, boundary, evidence))
    if not options and not reasons and elsewhere:
        reasons.add('fitout_zone_unverified')
    return tuple(options), reasons


def _merged(options):
    spans = sorted((option.earliest, option.latest) for option in options)
    merged = []
    for lower, upper in spans:
        if merged and lower <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], upper))
        else:
            merged.append((lower, upper))
    return merged


def _earliest_at(spans, moment):
    for lower, upper in spans:
        if upper < moment:
            continue
        return max(lower, moment)
    return None


def pick_option(options, moment):
    suitable = [option for option in options if option.covers(moment)]
    # Prefer the longest-lived proof, then the lowest identifier, so equal
    # schedules produce stable citations.
    return min(suitable, key=lambda option: (-option.proof_expires.timestamp(), option.identity))


def _gap(previous, current):
    # Operations sharing a hoarding keep the larger of the two declared
    # shift-change margins between them: whichever crew is taking over needs
    # its room, and neither margin may be squeezed out by the other.
    return max(previous.margin, current.margin)


def _assemble(members, starts, options):
    placed = []
    for operation in members:
        moment = starts[operation.name]
        placed.append(Placed(operation, pick_option(options[operation.name], moment), moment))
    return tuple(placed)


def _complete(members, options, first, start_first):
    """Schedule the remaining members after ``first``; earliest finish wins.

    With the first operation fixed, the finishing time of a prefix dominates:
    any suffix that fits after a later finish also fits after an earlier one and
    starts no later.  Keeping only the earliest finish per (placed set, last)
    state therefore preserves both feasibility and the earliest layout.
    """
    rest = [operation for operation in members if operation is not first]
    if not rest:
        return _assemble(members, {first.name: start_first}, options)
    spans = {operation.name: _merged(options[operation.name]) for operation in rest}
    count = len(rest)
    best = {}
    backtrack = {}
    for index, operation in enumerate(rest):
        start = _earliest_at(spans[operation.name], start_first + first.duration + _gap(first, operation))
        if start is None:
            continue
        best[(1 << index, index)] = (start + operation.duration, start.timestamp())
        backtrack[(1 << index, index)] = (0, None, start)
    for mask in range(1, 1 << count):
        for last in range(count):
            if not mask >> last & 1:
                continue
            state = best.get((mask, last))
            if state is None:
                continue
            finish, total = state
            for following in range(count):
                if mask >> following & 1:
                    continue
                start = _earliest_at(spans[rest[following].name],
                                     finish + _gap(rest[last], rest[following]))
                if start is None:
                    continue
                candidate = (start + rest[following].duration, total + start.timestamp())
                key = (mask | 1 << following, following)
                current = best.get(key)
                if current is None or candidate < current:
                    best[key] = candidate
                    backtrack[key] = (mask, last, start)
    full = (1 << count) - 1
    final = None
    for last in range(count):
        if (full, last) in best and (final is None or best[(full, last)] < best[final]):
            final = (full, last)
    if final is None:
        return None
    starts = {first.name: start_first}
    key = final
    while key[0]:
        mask, last, start = backtrack[key]
        starts[rest[key[1]].name] = start
        key = (mask, last)
    return _assemble(members, starts, options)


def _schedule_large(members, options, budget=60000):
    """Depth-first ordering search with a node budget for large barriers.

    Every operation in a left-shifted layout starts at the earliest moment its
    window and the barrier allow, so enumerating operation orders with earliest
    starts is exhaustive for feasibility.  The budget only limits the search
    on unusually large barriers; when it is exhausted without a layout the
    order is treated as infeasible.
    """
    spans = {operation.name: _merged(options[operation.name]) for operation in members}
    order = {operation.name: position for position, operation in enumerate(members)}
    nodes = [0]
    seen = {}
    found = []

    def visit(remaining, previous, finish, starts, placed):
        nodes[0] += 1
        if nodes[0] > budget or found:
            return
        if not remaining:
            found.append(tuple(placed))
            return
        state = (frozenset(operation.name for operation in remaining), previous.name if previous else None)
        recorded = seen.get(state)
        if recorded is not None and recorded <= finish:
            return
        seen[state] = finish
        branches = []
        for operation in remaining:
            base = operation.declared_from if previous is None else finish + _gap(previous, operation)
            start = _earliest_at(spans[operation.name], base)
            if start is not None:
                branches.append((start, order[operation.name], operation))
        branches.sort(key=lambda branch: (branch[0], branch[1]))
        for start, _, operation in branches:
            rest = tuple(entry for entry in remaining if entry is not operation)
            visit(rest, operation, start + operation.duration,
                  dict(starts, **{operation.name: start}), placed + [(operation, start)])

    visit(tuple(members), None, None, {}, [])
    if not found:
        return None
    starts = {operation.name: start for operation, start in found[0]}
    return _assemble(members, starts, options)


def _schedule(members, options):
    # The first operation of a left-shifted layout starts at the earliest
    # moment its own window permits (the barrier is free then), so trying each
    # operation as the first is exhaustive over orderings.  Feasible layouts
    # are ranked by the crew's two operational wishes: open the barrier as
    # early as possible, then finish as early as possible.  Only when the
    # earliest opening would strand a later operation does another operation
    # open the barrier instead.
    candidates = sorted(members, key=lambda operation: (operation.declared_from, operation.name))
    chosen = None
    for first in candidates:
        spans = _merged(options[first.name])
        start = _earliest_at(spans, first.declared_from)
        if start is None:
            continue
        placed = _complete(members, options, first, start)
        if placed is None:
            continue
        finishing = max(item.end for item in placed)
        rank = (start, finishing, tuple(item.operation.name for item in placed))
        if chosen is None or rank < chosen[0]:
            chosen = (rank, placed)
    return None if chosen is None else chosen[1]


def layout(operations, options):
    """Place every operation, or report which operations could not be placed."""
    groups = {}
    for operation in operations:
        groups.setdefault(operation.group, []).append(operation)
    placed = []
    missing = []
    for members in groups.values():
        covered = [operation for operation in members if options[operation.name]]
        missing.extend(operation for operation in members if not options[operation.name])
        if not covered:
            continue
        if len(covered) > DP_LIMIT:
            scheduled = _schedule_large(tuple(covered), options)
        else:
            scheduled = _schedule(tuple(covered), options)
        if scheduled is None:
            missing.extend(covered)
        else:
            placed.extend(scheduled)
    order = {operation.name: position for position, operation in enumerate(operations)}
    placed.sort(key=lambda item: order[item.operation.name])
    missing.sort(key=lambda operation: order[operation.name])
    return Layout(tuple(placed), tuple(missing))


def blockers(operations, options, reasons, placed_names):
    """One reported reason per operation that has no placed slot of its own."""
    report = {}
    for operation in operations:
        if operation.name in placed_names:
            continue
        if options[operation.name]:
            report[operation.name] = 'hoarding_schedule_infeasible'
            continue
        candidates = [entry for entry in reasons.get(operation.name, ()) if entry in REASON_RANK]
        report[operation.name] = min(candidates, key=REASON_RANK.get, default='no_live_candidate')
    return report


# --------------------------------------------------------------------------
# Whole-order decision
# --------------------------------------------------------------------------

def assess(view, request, groups):
    """Coverage options, per-operation rejection reasons and the layout."""
    options = {}
    reasons = {}
    for operation in request.operations:
        found, why = options_for(operation, view, request, groups)
        options[operation.name] = found
        reasons[operation.name] = why
    placed = layout(request.operations, options)
    return placed, options, reasons


def permit_action(permitted, noise):
    deviation = permitted - noise
    return 'supervisor-witnessed-start' if deviation <= 3 else 'register-with-night-duty'


def _operation_payload(operation):
    return {
        'id': operation.name,
        'wing': operation.wing,
        'work_type': operation.work_type,
        'noise_dba': operation.noise_dba,
        'declared_from': operation.declared_from.isoformat(),
        'declared_until': operation.declared_until.isoformat(),
        'duration_minutes': operation.minutes,
        'margin_minutes': operation.margin_minutes,
        'hoarding': operation.group,
    }


def _citation(item):
    operation, option = item.operation, item.option
    permitted = option.evidence.get('max_dba') or 0
    headroom = permitted - operation.noise_dba
    evidence = dict(
        option.evidence,
        proof_expires=option.proof_expires.isoformat(),
        proof_boundary=option.proof_boundary,
        permitted_for_minutes=operation.minutes,
        noise_headroom_dba=headroom,
        permit_action=permit_action(permitted, operation.noise_dba),
        scheduled_start=item.start.isoformat(),
        scheduled_end=item.end.isoformat(),
        hoarding=operation.group,
    )
    return {
        'id': operation.name,
        'label': option.label,
        'clause': option.clause_id,
        'channels': ['operation-coverage'],
        'value': operation.minutes,
        'source': option.clause_id,
        'evidence': evidence,
        'quote': option.text,
        'span': [0, len(option.text)],
        'operation': _operation_payload(operation),
        'scheduled_start': item.start.isoformat(),
        'scheduled_end': item.end.isoformat(),
        'matched_terms': [],
    }


def order_decision(request, view, groups):
    """Build the whole-order decision envelope and its review/handover data."""
    placed, options, reasons = assess(view, request, groups)
    placed_by = placed.by_operation()
    report = blockers(request.operations, options, reasons, set(placed_by))
    citations = [_citation(item) for item in placed.placed]
    feasible = placed.feasible

    operations = []
    for operation in request.operations:
        entry = dict(_operation_payload(operation), status='blocked')
        item = placed_by.get(operation.name)
        if feasible and item is not None:
            entry.update(status='scheduled', clause=item.option.clause_id,
                         scheduled_start=item.start.isoformat(), scheduled_end=item.end.isoformat())
        elif item is not None:
            # The operation itself fits, but the order is refused because
            # another operation has no valid basis.  Record the candidate clause
            # so the supervisor can see the near miss.
            entry.update(reason='order_blocked_by_other_operation', clause=item.option.clause_id)
        else:
            entry['reason'] = report.get(operation.name, 'no_live_candidate')
        operations.append(entry)

    counts = {}
    for reason in report.values():
        counts[reason] = counts.get(reason, 0) + 1
    selection = {
        'answer_type': 'documented-work-order' if feasible else 'no-permitted-clause',
        'citable_documents': len({item.option.clause_id for item in placed.placed}) if feasible else 0,
        'operations_placed': len(placed.placed),
        'operations_total': len(request.operations),
    }
    metadata = {
        'retrieval': 'operation-coverage',
        'intent': 'multi-operation-order',
        'source_tally': {'view_generation': view.generation,
                         'source_counts': {'operation-coverage': len(citations)} if citations else {},
                         'facet_cardinality': {}},
        'intake_review': {'observed': len(request.operations), 'admissible': len(placed.placed)},
        'context_used': False,
    }
    if not feasible:
        highest = min(counts, key=lambda reason: (-counts[reason], reason), default='no_live_candidate')
        metadata['intake_review'].update(
            top_blocker=highest, unresolved_fields=[],
            operator_action='请值班主管按受阻工序及其围挡时段复核',
        )

    order = {
        'order_id': order_request.order_id(request),
        'acceptance': ACCEPTANCE_CHOICE,
        'acceptance_choice': ACCEPTANCE_CHOICE,
        'feasible': feasible,
        'span': ({'opens_at': min(item.start for item in placed.placed).isoformat(),
                  'closes_at': max(item.end for item in placed.placed).isoformat()}
                 if feasible and placed.placed else None),
        'operations': operations,
        'placements': [{'operation': item.operation.name, 'clause': item.option.clause_id,
                        'hoarding': item.operation.group,
                        'scheduled_start': item.start.isoformat(),
                        'scheduled_end': item.end.isoformat(),
                        'proof_expires': item.option.proof_expires.isoformat(),
                        'margin_minutes': item.operation.margin_minutes}
                       for item in placed.placed],
        'blocked': report,
    }
    if not feasible:
        order['placements'] = []
    decision = {
        'action': 'cite-night-work-permission' if feasible and citations else 'send-to-night-supervisor',
        'mall': request.scope,
        'as_of': request.at.isoformat(),
        'generation': view.generation,
        'cursor': view.cursor,
        'safety_epoch': view.safety_epoch,
        'snapshot': view.digest,
        'permit_citations': citations if feasible else [],
        'reasons': counts,
        'selection': selection,
        'retrieval': metadata,
        'order': order,
    }
    decision['handover'] = order_review_offer(decision)
    decision['handover_check'] = verify_order_handover(decision)
    decision['decision_window'] = order_deadline(decision)
    return decision


def order_review_offer(decision):
    citations = decision['permit_citations']
    notes = []
    for citation in citations:
        evidence = citation['evidence']
        notes.append({
            'choice': citation['id'],
            'availability_basis': citation['scheduled_start'],
            'handover': {
                'fitout_duration': evidence['permitted_for_minutes'],
                'night_shift_notice': evidence['permit_action'],
                'environment_noise_margin': evidence['noise_headroom_dba'],
                'scheduled_start': evidence['scheduled_start'],
                'scheduled_end': evidence['scheduled_end'],
                'hoarding': evidence['hoarding'],
                'proof_expires': evidence['proof_expires'],
            },
        })
    ready = bool(citations) and len(notes) == len(decision['order']['operations'])
    return {'offered': len(notes), 'handover_ready': ready,
            'acceptance_choice': ACCEPTANCE_CHOICE, 'offer_notes': notes}


def verify_order_handover(decision):
    audit = decision['handover']
    choices = decision['permit_citations']
    if len(choices) != audit['offered']:
        raise OperationalResultError('receipt_choice_tally_conflict')
    if [note['choice'] for note in audit['offer_notes']] != [choice['id'] for choice in choices]:
        raise OperationalResultError('confirmation_order_differs')
    if not choices:
        return {'can_confirm': False, 'policy': 'manual_review', 'primary': ACCEPTANCE_CHOICE}
    for note in audit['offer_notes']:
        handover = note['handover']
        for field in ('fitout_duration', 'night_shift_notice', 'proof_expires'):
            if field not in handover:
                raise OperationalResultError('missing_fitout_duration_or_night_shift_notice')
    if not audit['handover_ready']:
        raise OperationalResultError('invalid_whole_order_handover')
    return {'can_confirm': True, 'policy': 'ask-permit-order', 'receipt_field': 'whole_order',
            'primary': ACCEPTANCE_CHOICE,
            'operations': [choice['id'] for choice in choices]}


def order_deadline(decision):
    by_operation = {}
    for citation in decision['permit_citations']:
        by_operation[citation['id']] = citation['evidence']['proof_expires']
    earliest = min(by_operation.values(), default=None)
    return {'earliest_recheck_at': earliest,
            'valid_by_choice': {ACCEPTANCE_CHOICE: earliest} if earliest else {},
            'valid_by_operation': by_operation}


class OperationalResultError(RuntimeError):
    """A whole-order answer and its acceptance evidence must agree."""
