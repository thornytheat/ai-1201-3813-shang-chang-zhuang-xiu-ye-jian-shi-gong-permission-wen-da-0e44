from dataclasses import replace


def test_citation_matches_authorized_source_text_and_current_edition(desk, payload, principal, opening):
    current = desk.query(payload, principal)
    quote = current['permit_citations'][0]
    record = next(change for change in opening['changes'] if change['id']==quote['id'])
    first, last = quote['span']
    assert quote['quote'] == record['body']['text'][first:last]
    assert current['generation'] == 1
    visitor = replace(principal,subject='visitor',groups=frozenset())
    blocked = desk.query(dict(payload,subject='visitor',request_id='outside-scope'),visitor)
    assert blocked['permit_citations'] == []
    assert quote['quote'] not in str(blocked)
    assert quote['id'] not in str(blocked)
