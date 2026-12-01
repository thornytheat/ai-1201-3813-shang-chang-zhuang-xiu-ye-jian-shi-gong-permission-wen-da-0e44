from .contracts import Selection, eligible, list_rejections


def selected_item(finding, *, citation=False):
    value = finding.candidate
    row = value.row
    output = {'id': value.identity, 'label': row['label'], 'channels': list(value.channels),
              'value': finding.operational, 'source': finding.source, 'evidence': finding.facts or {},
              'matched_terms': sorted(value.terms)}
    if citation:
        output['quote'] = row.get('text', '')
        output['span'] = row.get('attributes', {}).get('span')
    return output


def choose(findings, request, metadata, runtime):
    rejections = list_rejections(findings)
    approved = eligible(findings)
    ordered, measures = rank(approved, request, metadata, runtime)
    unique = []
    keys = set()
    for item in ordered:
        if item.candidate.identity in keys:
            continue
        keys.add(item.candidate.identity)
        unique.append(item)
        if len(unique) == request.limit:
            break
    evidence = dict(measures, eligible_count=len(approved), unique_selected=len(unique))
    return Selection(tuple(unique), rejections, evidence)


def decision_envelope(selection, request, view, retrieval):
    listed = [selected_item(finding, citation=True) for finding in selection.ordered]
    result = {
        'action': 'cite-night-work-permission' if listed else 'send-to-night-supervisor',
        'mall': request.scope,
        'as_of': request.at.isoformat(),
        'generation': view.generation,
        'cursor': view.cursor,
        'safety_epoch': view.safety_epoch,
        'snapshot': view.digest,
        'permit_citations': listed,
        'reasons': selection.reasons,
        'selection': selection.evidence,
        'retrieval': retrieval,
    }
    return result


def rank(citations, request, metadata, runtime):
    by_document = {}
    for passage in citations:
        identity = passage.candidate.identity
        previous = by_document.get(identity)
        if previous is None or passage.candidate.strength > previous.candidate.strength:
            by_document[identity] = passage
    ordered = sorted(by_document.values(), key=lambda item: (-item.candidate.strength, item.operational, item.candidate.identity))
    return ordered[:2], {'answer_type': 'documented-work-window' if ordered else 'no-permitted-clause',
                        'citable_documents': len(by_document)}


def review_offer(selection, request):
    offers = selection.ordered
    if not offers:
        return {'offered': 0, 'handover_ready': False, 'requires_review': sorted(selection.reasons)}
    inspected = set()
    duplicate_ids = set()
    state = []
    for selected in offers:
        evidence = selected.facts or {}
        bank = selected.candidate.identity
        if bank in inspected:
            duplicate_ids.add(bank)
        inspected.add(bank)
        operational_data = {}
        if 'permitted_for_minutes' in evidence:
            operational_data['fitout_duration'] = evidence['permitted_for_minutes']
        if 'permit_action' in evidence:
            operational_data['night_shift_notice'] = evidence['permit_action']
        if 'noise_headroom_dba' in evidence:
            operational_data['environment_noise_margin'] = evidence['noise_headroom_dba']
        state.append({'choice':bank, 'availability_basis':selected.source, 'handover':operational_data})
    return {'offered':len(inspected), 'handover_ready':not duplicate_ids and all(item['handover'] for item in state),
            'first_action': state[0]['handover'].get('environment_noise_margin'), 'offer_notes':state}



def verify_handover(decision):
    audit = decision['handover']
    choices = decision['permit_citations']
    if len(choices) != audit['offered']:
        raise OperationalResultError('receipt_choice_tally_conflict')
    records = audit.get('offer_notes', [])
    if [offer['choice'] for offer in records] != [choice['id'] for choice in choices]:
        raise OperationalResultError('confirmation_order_differs')
    if not choices:
        return {'can_confirm':False, 'policy': 'manual_review'}
    first = records[0]['handover']
    if 'fitout_duration' not in first or 'night_shift_notice' not in first:
        raise OperationalResultError('missing_fitout_duration_or_night_shift_notice')
    if not audit['handover_ready']:
        raise OperationalResultError('invalid_environment_noise_margin_handover')
    return {'can_confirm':True, 'policy':'ask-permit', 'receipt_field':'fitout_duration',
            'primary':choices[0]['id'], 'environment_noise_margin':first.get('environment_noise_margin')}


class OperationalResultError(RuntimeError):
    """A choice and its acceptance evidence must agree before a receipt can be filed."""



def approval_deadline(decision):
    choices = decision['permit_citations']
    offer_limits = {}
    for item in choices:
        evidence = item.get('evidence', {})
        close = evidence.get('proof_expires')
        if not isinstance(close, str) or close <= decision['as_of']:
            raise OperationalResultError('clause_proof_has_no_live_window')
        offer_limits[item['id']] = close
    return {'earliest_recheck_at':min(offer_limits.values(), default=None), 'valid_by_choice':offer_limits}
