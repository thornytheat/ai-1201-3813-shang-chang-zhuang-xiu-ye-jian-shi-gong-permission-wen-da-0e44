from .handover import attach_handover, validity_evidence
from .contracts import Finding, clean_time, number, private_groups, supports
from ..works_retrieval.contracts import reachable


def admit(candidate, view, request, groups):
    row = candidate.row
    if candidate.identity in view.masked:
        return Finding(candidate, False, 'operational_hold')
    if not reachable(row, request):
        return Finding(candidate, False, 'outside_effective_scope')
    required = private_groups(row)
    if required and required.isdisjoint(groups):
        return Finding(candidate, False, 'restricted_material')
    attributes = row.get('attributes', {})
    reason, value, evidence = check(attributes, request.facts, request.at)
    if reason:
        return Finding(candidate, False, reason)
    return attach_handover(Finding(candidate, True, 'admissible', value, 'catalog', evidence), request)


def evaluate(candidates, view, request, groups):
    return [validity_evidence(admit(candidate, view, request, groups), request) for candidate in candidates]


def check(permit, work, at):
    zone = work.get('wing')
    if not zone or not supports(permit, zone, 'wings'):
        return 'fitout_zone_unverified', None, None
    activity = work.get('work_type')
    if not activity or not supports(permit, activity, 'work_types'):
        return 'activity_not_authorized', None, None
    cut = clean_time(permit.get('work_ends'), 'work_ends')
    opens = clean_time(permit.get('work_starts'), 'work_starts')
    desired = work.get('proposed_at', at)
    if opens is None or cut is None or not opens <= desired < cut:
        return 'outside_night_work_window', None, None
    permitted = number(permit, 'max_dba', minimum=0, maximum=130)
    if permitted is None or not 0 <= work.get('noise_dba', 131) <= permitted:
        return 'sound_limit_requires_supervisor', None, None
    return None, (cut - desired).total_seconds() / 60, {'wing': zone, 'work_ends': cut.isoformat(), 'max_dba': permitted}



def duty_review(findings, request):
    count = {}
    for finding in findings:
        if not finding.eligible:
            count[finding.reason] = count.get(finding.reason, 0) + 1
    result = {'observed':len(findings), 'admissible':len(findings)-sum(count.values())}
    if result['admissible']:
        return result
    missing = []
    intake = request.facts
    if 'wing' not in intake:
        missing.append('wing')
    if 'work_type' not in intake:
        missing.append('work_type')
    if 'noise_dba' not in intake:
        missing.append('noise_dba')
    highest = min(count, key=lambda reason: (-count[reason], reason), default='no_live_candidate')
    result.update(top_blocker=highest, unresolved_fields=missing, operator_action='请向当班岗补齐施工区域、作业内容及设备声级')
    return result
