from dataclasses import replace

from hallclaim.alias_editor.service import compile_index, retrieve, inspect_query
from hallclaim.alias_editor.rewrite import rewrite
from hallclaim.handover_book.contracts import Snapshot
from hallclaim.model import ContractError, Request, record
from tests.fixture import Base, QUERY, REGISTRY, SAMPLE


def make_row(key, title, tags, entity, *, alias_anchor=False):
    return record({'key': key, 'revision': 1, 'title': title, 'body': title, 'region': 'central',
                   'group': 'g', 'roles': [], 'tags': tags, 'facets': {},
                   'starts': 0, 'ends': 10**9, 'attributes': {'entity': entity}})


VARIANT_POLICY = {'aliases': {'小梅门伞': '梅厅雨伞'}, 'selection': {}, 'guard': {},
                  'signal': {}, 'operation': {}}


class TestAnchorVariantTiers(Base):
    def setUp(self):
        super().setUp()
        self.rows = {
            'first': make_row('first', '梅厅雨伞失物登记', ['梅厅雨伞'], 'counter-1'),
            'v1': make_row('v1', '梅厅雨刷登记', ['梅厅雨具'], 'counter-1'),
            'lone': make_row('lone', '梅厅雨棚登记', ['梅厅雨棚'], 'counter-2'),
        }
        index = compile_index(self.rows, VARIANT_POLICY, {}, set(self.rows))
        self.snapshot = Snapshot(1, 1, 0, 'd', index, VARIANT_POLICY, {}, self.rows)
        self.request = Request.parse({'query': '小梅门伞', 'at': 5000, 'limit': 10})

    def test_anchor_and_variant_are_distinct_tiers(self):
        hits = {hit.key: hit for hit in retrieve(self.snapshot, self.request)}
        self.assertEqual(hits['first'].tier, 'anchor')
        self.assertEqual(hits['v1'].tier, 'variant')
        self.assertEqual(hits['lone'].tier, 'variant')

    def test_variant_without_same_counter_anchor_never_becomes_card(self):
        cards, receipt = inspect_query(self.snapshot, self.request)
        self.assertNotIn('lone', {card.key for card in cards})
        self.assertEqual(receipt['variants_without_anchor'], 1)
        self.assertEqual(receipt['variants_corroborating'], 1)

    def test_same_counter_variant_is_attached_only_as_corroboration(self):
        cards, _ = inspect_query(self.snapshot, self.request)
        anchor = next(card for card in cards if card.key == 'first')
        notes = [piece for piece in anchor.evidence if piece['type'] == 'corroboration']
        self.assertEqual([note['key'] for note in notes], ['v1'])
        self.assertTrue(all(card.tier == 'anchor' for card in cards))

    def test_rewrite_evidence_lands_on_raw_symbol_characters(self):
        raw = '【🎪】小梅门伞！'
        canonical, marks = rewrite(raw, {'小梅门伞': '梅厅雨伞'})
        # Punctuation is NFKC-folded in the lookup string, but evidence offsets
        # must still slice the untouched, symbol-bearing source characters.
        self.assertEqual(canonical, '【🎪】梅厅雨伞!')
        span = marks[0]
        self.assertEqual(raw[span.start:span.end], '小梅门伞')
        self.assertEqual(span.canon, '梅厅雨伞')


class TestRetrieval(Base):
    def test_query_hits_curated_seed(self):
        self.publish()
        view = self.desk.catalog.read()
        hits = retrieve(view, Request.parse(QUERY))
        self.assertIn('first', {entry.key for entry in hits})
        self.assertTrue(all(hit.relevance > 0 for hit in hits))

    def test_empty_request_distinct_from_dirty_row(self):  # TRAP-43
        self.publish()
        self.assertEqual(retrieve(self.desk.catalog.read(), Request('', 12000)), [])

    def test_index_never_scores_unavailable_keys(self):
        self.publish()
        state = self.desk.catalog.read()
        hidden = replace(state, rows={'first':state.rows['first']})
        hits = retrieve(hidden, Request.parse(QUERY))
        self.assertEqual([hit.key for hit in hits], ['first'])

    def test_dictionary_cycle_keeps_active_generation(self):
        self.publish()
        with self.assertRaisesRegex(ContractError, 'ALIAS_CYCLE'):
            self.desk.catalog.promote({'expected_epoch':1,'policy':{'aliases':{'x':'y','y':'x'}}})
        self.assertEqual(self.desk.catalog.read().version, 1)

    def test_order_of_index_input_preserves_scores(self):
        self.publish()
        baseline = self.desk.catalog.read()
        shuffled = dict(reversed(list(baseline.rows.items())))
        rebuilt = compile_index(shuffled, baseline.policy, {}, set(shuffled))
        query = Request.parse(QUERY)
        define = lambda entries: {hit.key: round(hit.relevance, 12) for hit in entries}
        self.assertEqual(define(retrieve(baseline, query)), define(retrieve(replace(baseline, index=rebuilt), query)))

    def test_upstream_dictionary_replacement(self):  # TRAP-54
        self.publish()
        before = self.desk.catalog.read()
        query = Request.parse(QUERY)
        self.assertTrue(retrieve(before, query))
        self.desk.catalog.promote({'expected_epoch': 1, 'policy': {'aliases': {QUERY['query']:'unmatched query'}}})
        after = self.desk.catalog.read()
        self.assertEqual(after.version, 2)
        self.assertEqual(retrieve(after, replace(query, facets={})), [])

    def test_rewrite_offsets(self):  # TRAP-45

        from hallclaim.alias_editor.rewrite import rewrite
        q = '🎪 ＡＢ门'
        converted, evidence = rewrite(q, {'ab门':'东门'})
        self.assertEqual(converted, '🎪 东门')
        self.assertEqual(q[evidence[0].start:evidence[0].end], 'ＡＢ门')
        self.assertEqual(evidence[0].canon, '东门')
