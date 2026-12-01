from dataclasses import replace
from .contracts import clean_time


def handover_facts(finding, request):
    catalog = finding.candidate.row['attributes']

    threshold = catalog['max_dba']
    deviation = threshold - request.facts['noise_dba']
    work = request.facts.get('proposed_at', request.at)
    clearing = clean_time(catalog['work_ends'], 'work_ends')
    permitted_for = (clearing - work).total_seconds()/60
    language = 'supervisor-witnessed-start' if deviation <= 3 else 'register-with-night-duty'
    quoted = finding.candidate.row.get('text', '')
    return dict(finding.facts, permitted_for_minutes=permitted_for, noise_headroom_dba=deviation,
                permit_action=language, permit_line_characters=len(quoted))



def attach_handover(finding, request):
    if not finding.eligible:
        return finding
    facts = handover_facts(finding, request)
    return replace(finding, facts=facts)


def explain_limits(findings):
    descriptions = []
    for inspected in findings:
        if not inspected.eligible:
            descriptions.append(inspected.reason)
    return tuple(sorted(set(descriptions)))


from datetime import timedelta


def proof_end(row, request):
    anchor = request.at
    expires = anchor + timedelta(minutes=20)
    event = 'desk-recheck-period'
    that = row.get('attributes', {})
    stops = [('valid_until', row.get('valid_until'), 'published-effective-window')]
    stops.append(('work_ends', that.get('work_ends'), 'documented-work-cutoff'))
    for field, raw, explanation in stops:
        if raw is None:
            continue
        time = clean_time(raw, field)
        if time is None:
            return None, 'invalid_proof_expiry'
        if time < expires:
            expires, event = time, explanation
    if expires <= anchor:
        return None, event
    return expires, event


def validity_evidence(finding, request):
    if not finding.eligible:
        return finding
    closes, explanation = proof_end(finding.candidate.row, request)
    if closes is None:
        return replace(finding, eligible=False, reason=explanation, facts=None)
    payload = dict(finding.facts or {}, proof_expires=closes.isoformat(), proof_boundary=explanation)
    return replace(finding, facts=payload)
