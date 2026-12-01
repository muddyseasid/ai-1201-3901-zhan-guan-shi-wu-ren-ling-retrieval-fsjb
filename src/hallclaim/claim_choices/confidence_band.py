from collections import defaultdict
from dataclasses import dataclass

from ..model import number, integer
from .contracts import canonical_order, render


@dataclass(frozen=True)
class Acceptance:
    minimum: float
    gap: float
    identity_field: str
    pool_cap: int
    score_tolerance: float
    confirmations: int
    counter_cap: int


def configure(rule):
    source = rule.settings
    field = source.get('identity_field', 'entity')
    if not isinstance(field, str) or not field:
        raise ValueError('INVALID_IDENTITY_FIELD')
    return Acceptance(number(source.get('minimum', .13), 'acceptance minimum', 0, 20),
                      number(source.get('gap', .04), 'acceptance gap', 0, 20), field,
                      integer(source.get('pool_cap', 20), 'confidence pool', 2, 100),
                      number(source.get('secondary_tolerance', .12), 'secondary gap', 0, 5),
                      integer(source.get('manual_confirmation', 0), 'manual confirmation', 0, 6),
                      integer(getattr(rule, 'counter_cap', 20), 'counter cap', 1, 100))


def distinct(pool, field, maximum, counter_cap=None):
    """Group into counters and rank counters by their anchor leader's own score.

    Copies only count as supporting entries; they never add score, so a counter
    holding many copies cannot overtake a stronger counter. Each counter is
    truncated at ``counter_cap`` regardless of how many copies it holds.
    """
    cap = counter_cap if counter_cap is not None else maximum
    grouped = defaultdict(list)
    for hit in canonical_order(pool)[:maximum]:
        identity = hit.row['attributes'].get(field)
        identity = identity if isinstance(identity, str) and identity else hit.counter
        grouped[identity].append(hit)
    leaders = []
    for members in grouped.values():
        # The card keeps the anchor's own score; copies are reported, never added.
        prime = members[0]
        shown = members[:cap]
        leaders.append((prime.score, prime, len(members), len(shown), shown))
    # Counter ordering is decided solely by the anchor leader's own score.
    return sorted(leaders, key=lambda item: (-item[0], item[1].key))


def confirmations(entry):
    signals = [piece for piece in entry.evidence if piece['type']=='operator_check']
    count = 0
    for confirmation in signals:
        if confirmation.get('agreeing_fields'):
            count += len(confirmation['agreeing_fields'])
        if 'point_watts' in confirmation and confirmation.get('dwell_minutes',0)>0:
            count += 1
    return count


def confidence_review(leaders, margin, rule):
    return {
        'tested_entities': len(leaders),
        'gap_spread': round(margin,7) if margin is not None else None,
        'nearby_matches': sum(leaders[0][0]-score <= rule.score_tolerance for score, *_ in leaders[1:]),
        'required_confirmations': rule.confirmations,
        'observed_confirmations': confirmations(leaders[0][1]),
    }


def render_cards(capped, bounded, rule):
    """Render the bounded cards, keeping each counter's leader metadata."""
    leader_by_counter = {leader[1].counter: leader for leader in capped}
    display = []
    for position, card in enumerate(bounded, start=1):
        score, _, copies, shown_count, _ = leader_by_counter[card.counter]
        result = render(card)
        checks = confirmations(card)
        if score < rule.minimum:
            verdict = 'LOW_CONFIDENCE'
        elif checks < rule.confirmations:
            verdict = 'MANUAL_VERIFICATION'
        elif copies > 1:
            verdict = 'MULTIPLE_REPORTS'
        else:
            verdict = 'READY_FOR_REVIEW'
        result['acceptance_strength'] = round(score, 7)
        result['supporting_entries'] = copies
        result['counter_cards'] = shown_count
        result['position'] = position
        result['verification_code'] = verdict
        display.append(result)
    return display


def decide(snapshot, request, cohort, entries, limit, rule):
    leaders = distinct(entries, rule.identity_field, rule.pool_cap, rule.counter_cap)
    if not leaders:
        return {'items': [], 'decision': 'EMPTY_CANDIDATES'}
    if leaders[0][0] < rule.minimum:
        return {'items': [], 'decision': 'INSUFFICIENT_CONFIDENCE', 'observed': round(leaders[0][0], 7)}
    gap = leaders[0][0] - leaders[1][0] if len(leaders) > 1 else None
    review = confidence_review(leaders, gap, rule)
    manual = (gap is not None and gap < rule.gap) or review['observed_confirmations'] < rule.confirmations
    decision = 'NEEDS_REVIEW' if manual else 'SUGGESTED'
    # Apply the per-counter ceiling first, then the overall request limit.
    # Counter ordering was fixed solely by the anchor leaders' own scores and is
    # preserved here, regardless of how many copies each counter holds.
    bounded, counters_shown = [], set()
    for score, prime, copies, shown_count, shown in leaders:
        cards = shown[:rule.counter_cap]
        for card in cards:
            if len(bounded) >= limit:
                break
            bounded.append(card)
            counters_shown.add(prime.counter)
        if len(bounded) >= limit:
            break
    items = render_cards(leaders, bounded, rule)
    review['available_groups'] = sorted({entry['group'] for entry in items})
    review['sample_size'] = sum(leader[2] for leader in leaders)
    review['counters_shown'] = len(counters_shown)
    return {'items': items, 'decision': decision, 'margin': review['gap_spread'], 'verification': review}
