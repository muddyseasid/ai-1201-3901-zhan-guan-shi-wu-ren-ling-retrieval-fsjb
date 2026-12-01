from dataclasses import replace

from .contracts import SearchPolicy
from .rewrite import build, query


def compile_index(rows, rules, previous, changed):
    policy = SearchPolicy.load(rules)
    return build(rows, policy, previous, changed)


def retrieve(snapshot, request):
    if not snapshot.rows:
        return []
    return query(snapshot.index, snapshot.rows, request)


def consolidate_by_counter(hits):
    """Split anchor cards from loose variants.

    A variant never receives its own claim card. It is admitted only as
    supplementary ``corroboration`` evidence on an anchor card of the same
    counter (``attributes.entity``); variants whose counter has no anchor are
    dropped entirely, so similar-but-unbacked lost items cannot crowd the front.
    """
    anchors = [hit for hit in hits if hit.tier == 'anchor']
    counters_with_anchor = {hit.counter for hit in anchors}
    support = {}
    corroborating, dropped = 0, 0
    for hit in hits:
        if hit.tier == 'anchor':
            continue
        if hit.counter not in counters_with_anchor:
            dropped += 1
            continue
        corroborating += 1
        support.setdefault(hit.counter, []).append(
            {'type': 'corroboration', 'key': hit.key, 'counter': hit.counter,
             'anchor': hit.anchor, 'source': hit.source,
             'relevance': round(hit.relevance, 7), 'title': hit.row['title']})
    cards = []
    for hit in anchors:
        notes = tuple(support.get(hit.counter, ()))
        cards.append(replace(hit, evidence=(*hit.evidence, *notes)) if notes else hit)
    return cards, {'variants_corroborating': corroborating,
                   'variants_without_anchor': dropped}


def inspect_query(snapshot, request):
    from .contracts import term_evidence
    raw = retrieve(snapshot, request)
    results, variant_report = consolidate_by_counter(raw)
    return results, {'methods': term_evidence(raw), 'catalog_generation': snapshot.version,
                     **variant_report, **candidate_groups(results)}


def candidate_groups(results):
    counters = {}
    for entry in results:
        category = entry.row['group']
        if category not in counters:
            counters[category] = 0
        counters[category] += 1
    return {'match_groups':len(counters),'largest_match_group':max(counters.values(),default=0),
            'multiple_match_groups':sum(count>1 for count in counters.values())}
