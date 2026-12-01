from dataclasses import dataclass
from difflib import SequenceMatcher
import unicodedata

from ..model import Candidate
from .contracts import normalized


@dataclass(frozen=True)
class Mark:
    start: int
    end: int
    canon: str


def with_offsets(text):
    pieces = []
    owner = []
    start = 0
    while start < len(text):
        end = start + 1
        while end < len(text) and (unicodedata.combining(text[end]) or text[end] in '\ufe0e\ufe0f'):
            end += 1
        part = unicodedata.normalize('NFKC', text[start:end]).casefold()
        pieces.append(part)
        owner.extend([(start, end)] * len(part))
        start = end
    return ''.join(pieces), owner


def rewrite(phrase, alias_map):
    canonical, source = with_offsets(phrase)
    order = sorted(alias_map, key=lambda alias: (-len(alias), alias))
    tokens, spans = [], []
    offset = 0
    while offset < len(canonical):
        matched = next((alias for alias in order if canonical.startswith(alias, offset)), '')
        if not matched:
            tokens.append(canonical[offset])
            offset += 1
            continue
        end = offset + len(matched)
        start_raw, end_raw = source[offset][0], source[end - 1][1]
        tokens.append(alias_map[matched])
        spans.append(Mark(start_raw, end_raw, alias_map[matched]))
        offset = end
        while offset < len(source) and source[offset][0] < end_raw:
            offset += 1
    return ''.join(tokens).strip(), spans


def shingles(term):
    run = ''.join(letter for letter in term if letter.isalnum())
    return {run[i:i+2] for i in range(len(run)-1)} or ({run} if run else set())


def build(rows, policy, previous, changed):
    table = {}
    for key, row in rows.items():
        terms = [normalized(row['title']), *(normalized(tag) for tag in row['tags'])]
        signatures = set().union(*(shingles(term) for term in terms))
        table[key] = {'terms': terms, 'shingles': sorted(signatures)}
    return {'table': table, 'aliases': policy.aliases, 'cap': policy.term_cap,
            'counter_cap': policy.counter_cap}


def contextual_overlap(phrase, prior, limit):
    fragments = sorted(shingles(phrase))
    if not fragments:
        return 0
    return len(set(fragments[:limit]).intersection(prior)) / min(limit, len(fragments))


def lexical_proof(raw, folded, entry):
    token_order = sorted(shingles(folded))
    declared = frozenset(entry['shingles'])
    represented = [token for token in token_order if token in declared]
    # A whole-string match is stronger than isolated bigrams spread over several labels.
    lengths = [len(term) for term in entry['terms'] if folded in term]
    containing = min(lengths) if lengths else None
    return {'type':'phrase_match','matched_bigrams':len(represented),'search_bigrams':len(token_order),
            'whole_phrase': containing is not None, 'shortest_label':containing, 'characters':len(raw)}


def rewrite_evidence(marks, raw_query):
    # Every span is sliced straight from the original (possibly full-width / emoji
    # / symbol-bearing) query, so the proof always lands on real source characters.
    return tuple({'type': 'rewrite', 'start': span.start, 'end': span.end,
                  'source': raw_query[span.start:span.end], 'canonical': span.canon}
                 for span in marks)


def query(index, rows, request):
    lookup, marks = rewrite(request.query, index['aliases'])
    grams = shingles(lookup)
    effective = index['cap']
    if not grams:
        return []
    anchor_terms = frozenset(mark.canon for mark in marks)
    evidence = rewrite_evidence(marks, request.query)
    output = []
    for key, entry in index['table'].items():
        if key not in rows:
            continue
        overlap = len(grams.intersection(entry['shingles'])) / len(grams)
        if overlap < .5:
            continue
        explanation = lexical_proof(request.query, lookup, entry)
        exact = explanation['whole_phrase']
        # An anchor is either a literal whole-phrase hit, or a colloquial-name
        # rewrite whose canonical term actually appears in this entry's labels.
        # A loose bigram neighbour without that backing is a variant and may never
        # open its own claim card -- it can only corroborate a same-counter anchor.
        if not marks:
            anchored = exact
        else:
            anchored = exact and any(any(anchor in term for term in entry['terms'])
                                     for anchor in anchor_terms)
        if anchored:
            confidence, method, tier, anchor = 1.0, 'phrase', 'anchor', next(iter(anchor_terms), '')
        else:
            closeness = max(SequenceMatcher(None, lookup, term, autojunk=False).ratio() for term in entry['terms'])
            confirmation = contextual_overlap(request.follow_up, entry['shingles'], effective)
            confidence = min(.98, .61 * overlap + .35 * closeness + .04*confirmation)
            method, tier, anchor = 'near_phrase', 'variant', next(iter(anchor_terms), '')
        result = Candidate(key, rows[key], confidence, (*evidence, explanation),
                           source=method, tier=tier, anchor=anchor)
        output.append(result)
    return output
