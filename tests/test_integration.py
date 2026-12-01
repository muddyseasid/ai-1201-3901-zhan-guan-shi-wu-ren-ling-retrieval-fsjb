import json
import subprocess
import sys
import threading
from urllib.error import HTTPError
from urllib.request import Request as Call, urlopen

from hallclaim.http_api import Server
from tests.fixture import Base, DEGRADED, QUERY, REGISTRY


class TestEntryPoint(Base):
    def test_cli_demo_applies_correction_with_quarantine(self):
        output = subprocess.check_output([sys.executable,'-m','hallclaim','demo','--degraded'], text=True)
        result = json.loads(output)
        self.assertEqual(result['previous']['version'], 1)
        self.assertEqual(result['decision']['version'], 2)
        self.assertGreater(len(result['update']['rejected']), 0)
        self.assertNotIn('private', [item['key'] for item in result['decision']['items']])
        self.assertTrue(result['previous']['items'])

    def test_http_same_state_then_reopen(self):
        with Server(('127.0.0.1', 0), self.home) as server:
            runner = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .02})
            runner.start()
            try:
                base = f'http://127.0.0.1:{server.server_port}'
                def request(path, payload=None):
                    body = json.dumps(payload).encode() if payload is not None else None
                    req = Call(base+path, data=body, headers={'Content-Type':'application/json'})
                    with urlopen(req, timeout=3) as res:
                        self.assertEqual(res.status, 200)
                        return json.load(res)

                self.assertIn('/find-claim', request('/routes')['POST'])
                self.assertEqual(request('/healthz')['epoch'], 0)
                one = request('/releases', REGISTRY)
                first = request('/find-claim', QUERY)
                self.assertEqual((one['version'], first['version']), (1,1))
                self.assertTrue(first['items'])
                self.assertEqual(request('/find-claim', QUERY), first)
                two = request('/releases', DEGRADED)
                self.assertEqual(len(two['rejected']), 1)
                with self.assertRaises(HTTPError) as error:
                    request('/releases', DEGRADED)
                self.assertEqual(error.exception.code, 409)
                error.exception.close()
                self.assertEqual(request('/activity')['generation']['version'], 2)
            finally:
                server.shutdown()
                runner.join(timeout=3)
        self.assertEqual(self.restart().status()['version'], 2)


class TestGenerationInvalidation(Base):
    def _row(self, key, entity):
        return {
            'key': key, 'revision': 1, 'title': '梅厅雨伞失物登记', 'body': '梅厅雨伞',
            'region': 'central', 'group': 'umbrella', 'roles': [], 'tags': ['梅厅雨伞'],
            'facets': {'class': '雨具'}, 'starts': 0, 'ends': 10**9,
            'attributes': {'entity': entity},
        }

    def test_same_alias_registration_forces_redecision_under_new_epoch(self):
        policy = {'aliases': {'展厅小梅门伞': '梅厅雨伞'}, 'selection': {},
                  'guard': {}, 'signal': {}, 'operation': {}}
        self.desk.catalog.promote({'expected_epoch': 0,
                                   'records': [self._row('first', 'counter-1')], 'policy': policy})
        request = {'query': '展厅小梅门伞', 'actor': 'desk', 'at': 12000,
                   'limit': 10, 'request_id': 'shift-1'}
        before = self.desk.find(request)
        self.assertEqual(before['epoch'], 1)
        self.assertEqual([item['key'] for item in before['items']], ['first'])

        # A new registration carrying the same colloquial name opens a new epoch.
        self.desk.catalog.promote({'expected_epoch': 1,
                                   'records': [self._row('second', 'counter-2')]})
        after = self.desk.find(request)
        self.assertEqual(after['epoch'], 2)
        self.assertEqual({item['key'] for item in after['items']}, {'first', 'second'})
        self.assertNotEqual(after, before)

        # Within the same epoch the identical request still replays idempotently.
        self.assertEqual(self.desk.find(request), after)

    def test_only_claim_cards_are_delivered(self):
        policy = {'aliases': {'展厅小梅门伞': '梅厅雨伞'}, 'selection': {},
                  'guard': {}, 'signal': {}, 'operation': {}}
        # A loose variant with no anchor on its counter must never surface as a card.
        variant = self._row('lone', 'counter-9')
        variant['title'] = '梅厅雨棚登记'
        variant['tags'] = ['梅厅雨棚']
        self.desk.catalog.promote({'expected_epoch': 0,
                                   'records': [self._row('first', 'counter-1'), variant],
                                   'policy': policy})
        result = self.desk.find({'query': '展厅小梅门伞', 'actor': 'desk', 'at': 12000,
                                 'limit': 10, 'request_id': 'cards-only'})
        self.assertEqual([item['key'] for item in result['items']], ['first'])
        self.assertTrue(all('attributes' not in item for item in result['items']))
