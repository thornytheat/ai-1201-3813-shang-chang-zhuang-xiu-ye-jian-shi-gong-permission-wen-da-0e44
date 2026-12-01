from collections import Counter, defaultdict
from .contracts import Candidate, bm25, content, rank_fuse, reachable, text_counts
from ..fitout_dialogue.service import eligible_terms


def universe(view, request, groups):
    for entry in view.records:
        if entry['kind'] != 'clause' or not reachable(entry, request) or entry['id'] in view.masked:
            continue
        allowed = entry.get('groups', ())
        if allowed and not set(allowed).intersection(groups):
            continue
        yield entry


def query_terms(request):
    included, excluded = eligible_terms(request)
    include = set(text_counts(' '.join(included)))
    exclude = set(text_counts(' '.join(excluded)))
    return include - exclude, exclude


def postings(entries, banned):
    by_id = {}
    keyword_index = defaultdict(dict)
    lengths = {}
    for entry in entries:
        counts = text_counts(content(entry))
        if banned & counts.keys():
            continue
        identity = entry['id']
        by_id[identity] = entry
        lengths[identity] = sum(counts.values())
        for word, count in counts.items():
            keyword_index[word][identity] = count
    return by_id, keyword_index, lengths


def lexical(entries, query, banned):
    index, inverted, lengths = postings(entries, banned)
    if not query or not lengths:
        return []
    mean_length = sum(lengths.values()) / len(lengths)
    frequencies = {term: len(inverted.get(term, {})) for term in query}
    matches = defaultdict(set)
    for term in query:
        for identity in inverted.get(term, {}):
            matches[identity].add(term)
    result = []
    for identity, on in matches.items():
        bag = text_counts(content(index[identity]))
        score = bm25(sorted(on), bag, frequencies, len(lengths), mean_length)
        result.append(Candidate(index[identity], score, ('postings',), frozenset(on)))
    return sorted(result, key=lambda hit: (-hit.strength, hit.identity))


def fuse(lists):
    # Preserve rank rather than combining incompatible scores.
    details = {hit.identity: hit.row for hits in lists.values() for hit in hits}
    evidence = defaultdict(set)
    for hits in lists.values():
        for hit in hits:
            evidence[hit.identity].update(hit.terms)
    fused = rank_fuse({source: (hit.identity for hit in hits) for source, hits in lists.items()})
    return sorted((Candidate(details[identity], score, channels, frozenset(evidence[identity]))
                   for identity, (score, channels) in fused.items()), key=lambda x: (-x.strength, x.identity))


import re


def retrieve(view, request, groups):
    query, excluded = query_terms(request)
    passages = []
    for directive in universe(view, request, groups):
        body = directive.get('text', '')
        for paragraph in re.finditer(r'[^。！？\n]+[。！？]?', body):
            counts = text_counts(paragraph.group())
            overlap = set(counts) & query
            if not overlap or excluded.intersection(counts):
                continue
            attributes = dict(directive.get('attributes', {}), span=[paragraph.start(), paragraph.end()])
            fragment = dict(directive, text=paragraph.group(), attributes=attributes)
            density = len(overlap) / (1 + sum(counts.values()) / 20)
            passages.append(Candidate(fragment, density, ('permit-passage',), frozenset(overlap)))
    return sorted(passages, key=lambda hit: (-hit.strength, hit.identity, hit.row['attributes']['span'][0])), {'retrieval': 'paragraph'}


def recall_channel_receipt(candidates, view):
    sources = Counter()
    admission_pairs = set()
    for hit in candidates:
        for channel in hit.channels:
            channel_key = (hit.identity, channel)
            if channel_key in admission_pairs:
                continue
            admission_pairs.add(channel_key)
            sources[channel] += 1
    facets = {}
    for hit in candidates:
        attributes = hit.row.get('attributes', {})
        permit_title = attributes.get('granted_under')
        if isinstance(permit_title, str):
            facets.setdefault('granted_under', set()).add(permit_title)
        zone_class = attributes.get('fitout_area')
        if isinstance(zone_class, str):
            facets.setdefault('fitout_area', set()).add(zone_class)
    return {'view_generation':view.generation, 'source_counts':dict(sorted(sources.items())),
            'facet_cardinality':{key:len(values) for key,values in sorted(facets.items())}}
