import io
import json
import os
import re
import shutil
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timedelta

import pandas as pd
import yaml

from succulent.api import SucculentAPI
from succulent.explore import Explorer, LoginThrottle


PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32


def strict_json(response):
    """Parse a response like JavaScript's JSON.parse (no NaN/Infinity)."""
    def reject(constant):
        raise ValueError(f'Invalid JSON constant: {constant}')
    return json.loads(response.get_data(as_text=True), parse_constant=reject)


def csrf_token(client, path='/explore/login'):
    """Read the form token from a page, as a browser would submit it."""
    html = client.get(path).get_data(as_text=True)
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


def login(client, password, **kwargs):
    """Submit the password prompt like a browser (with its form token)."""
    return client.post('/explore/login',
                       data={'password': password, 'csrf_token': csrf_token(client)}, **kwargs)


class ExploreTestCase(unittest.TestCase):
    """Base class: builds an API from a configuration dictionary."""

    def make_api(self, config, format='csv'):
        handle, path = tempfile.mkstemp(suffix='.yml')
        with os.fdopen(handle, 'w') as f:
            yaml.safe_dump(config, f)
        self.addCleanup(os.remove, path)
        api = SucculentAPI(config=path, format=format)
        self.addCleanup(shutil.rmtree, api.processing.directory, True)
        shutil.rmtree(api.processing.directory, ignore_errors=True)
        return api, api.app.test_client()


TABLE_CONFIG = {
    'timestamp': True,
    'data': [
        {'name': 'temperature', 'min': 15, 'max': 30},
        {'name': 'humidity'},
        {'name': 'status'},
    ],
    'results': [{'enable': True}, {'export': True}],
    'explore': [{'enable': True}, {'refresh': 5}],
}


class TestExploreConfiguration(ExploreTestCase):

    def test_disabled_by_default(self):
        config = dict(TABLE_CONFIG)
        del config['explore']
        api, client = self.make_api(config)
        self.assertIsNone(api.explorer)
        response = client.get('/explore')
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.get_json(), {'message': 'Not Found.'})

    def test_enable_false(self):
        config = dict(TABLE_CONFIG, explore=[{'enable': False}])
        api, client = self.make_api(config)
        self.assertEqual(client.get('/explore').status_code, 404)

    def test_mapping_style_and_refresh(self):
        config = dict(TABLE_CONFIG, explore={'enable': True, 'refresh': 0})
        api, client = self.make_api(config)
        self.assertEqual(api.explorer.refresh, 0)
        self.assertIn(b'data-refresh="0"', client.get('/explore').data)

    def test_invalid_settings(self):
        for value in [[{'enable': True}, {'refresh': -1}], [{'enable': True}, {'refresh': 'fast'}], 'yes']:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    Explorer.settings(value) if isinstance(value, str) else Explorer(None, value)

    def test_existing_endpoints_unchanged(self):
        api, client = self.make_api(TABLE_CONFIG)
        self.assertEqual(client.post('/measure', json={'temperature': 20}).status_code, 200)
        self.assertEqual(client.get('/data').status_code, 200)
        self.assertEqual(client.get('/').status_code, 200)


class TestExplorePage(ExploreTestCase):

    def setUp(self):
        self.api, self.client = self.make_api(TABLE_CONFIG)

    def test_page_and_assets(self):
        response = self.client.get('/explore')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content_type.startswith('text/html'))
        html = response.get_data(as_text=True)
        self.assertIn('/explore/static/explore.js', html)
        self.assertIn('/explore/export', html)
        self.assertNotIn('style=', html)

        for asset in ['explore.js', 'explore.css']:
            with self.subTest(asset=asset):
                response = self.client.get(f'/explore/static/{asset}')
                self.assertEqual(response.status_code, 200)
                expected = 'application/javascript' if asset.endswith('.js') else 'text/css'
                self.assertTrue(response.content_type.startswith(expected))

    def test_security_headers(self):
        response = self.client.get('/explore')
        policy = response.headers['Content-Security-Policy']
        self.assertIn("script-src 'self'", policy)
        self.assertIn("style-src 'self'", policy)
        self.assertNotIn('unsafe-inline', policy)
        self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(response.headers['Cache-Control'], 'no-store')

    def test_no_export_button_when_export_disabled(self):
        config = dict(TABLE_CONFIG, results=[{'enable': True}])
        api, client = self.make_api(config)
        self.assertNotIn('/explore/export', client.get('/explore').get_data(as_text=True))
        self.assertEqual(client.get('/explore/export').status_code, 403)


class TestExploreData(ExploreTestCase):

    def setUp(self):
        self.api, self.client = self.make_api(TABLE_CONFIG)

    def write_rows(self, rows):
        os.makedirs(self.api.processing.directory, exist_ok=True)
        pd.DataFrame(rows).to_csv(os.path.join(self.api.processing.directory, 'data.csv'), index=False)

    def test_no_data(self):
        data = strict_json(self.client.get('/explore/api/data'))
        self.assertEqual(data['count'], 0)
        self.assertEqual(data['table']['rows'], [])
        self.assertEqual([c['name'] for c in data['columns']], ['temperature', 'humidity', 'status'])

    def test_summary(self):
        # /measure rejects values outside min/max, so the out-of-range row is
        # written directly (as for data stored before the limits were set)
        now = datetime.now()

        def stamp(minutes):
            return (now - timedelta(minutes=minutes)).strftime('%Y-%m-%d %H:%M:%S')

        self.write_rows([
            {'temperature': 20, 'humidity': 40, 'status': 'ok', 'timestamp': stamp(20)},
            {'temperature': 35, 'humidity': 41, 'status': 'ok', 'timestamp': stamp(10)},
        ])
        body = {'temperature': 22, 'status': '<script>alert(1)</script>'}
        self.assertEqual(self.client.post('/measure', json=body).status_code, 200)

        response = self.client.get('/explore/api/data')
        self.assertEqual(response.status_code, 200)
        data = strict_json(response)
        columns = {c['name']: c for c in data['columns']}

        self.assertEqual(data['count'], 3)
        self.assertTrue(data['timestamp'])
        self.assertEqual(data['refresh'], 5)
        self.assertEqual(columns['temperature']['min'], 15.0)
        self.assertEqual(columns['temperature']['max'], 30.0)
        self.assertEqual(columns['temperature']['outside'], 1)
        self.assertTrue(columns['temperature']['numeric'])
        self.assertFalse(columns['status']['numeric'])

        # Missing in the last measurement: last is null, previous value is kept
        self.assertIsNone(columns['humidity']['last'])
        self.assertEqual(columns['humidity']['last_valid'], 41)
        self.assertEqual(columns['humidity']['missing'], 1)

        # Device values are returned as plain data (rendered as text by the page)
        self.assertEqual(columns['status']['last'], '<script>alert(1)</script>')

        self.assertEqual(data['series']['values']['humidity'], [40, 41, None])
        self.assertNotIn('status', data['series']['values'])
        self.assertEqual(data['table']['columns'], ['timestamp', 'temperature', 'humidity', 'status'])
        self.assertEqual([r['temperature'] for r in data['table']['rows']], [22, 35, 20])

    def test_ranges(self):
        now = datetime.now().replace(microsecond=0)
        self.write_rows([
            {'temperature': 20, 'humidity': 1, 'status': 'a',
             'timestamp': (now - timedelta(days=10)).strftime('%Y-%m-%d %H:%M:%S')},
            {'temperature': 21, 'humidity': 2, 'status': 'b',
             'timestamp': (now - timedelta(hours=5)).strftime('%Y-%m-%d %H:%M:%S')},
            {'temperature': 22, 'humidity': 3, 'status': 'c',
             'timestamp': (now - timedelta(minutes=10)).strftime('%Y-%m-%d %H:%M:%S')},
        ])
        counts = {r: strict_json(self.client.get(f'/explore/api/data?range={r}'))['count']
                  for r in ['1h', '24h', '7d', '30d', 'all']}
        self.assertEqual(counts, {'1h': 1, '24h': 2, '7d': 2, '30d': 3, 'all': 3})

        data = strict_json(self.client.get('/explore/api/data?range=all'))
        self.assertEqual(data['ranges'], ['1h', '24h', '7d', '30d', 'all'])

        response = self.client.get('/explore/api/data?range=year')
        self.assertEqual(response.status_code, 400)
        self.assertIn('Invalid range', response.get_json()['message'])

    def test_without_timestamps(self):
        config = dict(TABLE_CONFIG, timestamp=False)
        api, client = self.make_api(config)
        client.post('/measure', json={'temperature': 20})
        client.post('/measure', json={'temperature': 21})
        data = strict_json(client.get('/explore/api/data'))
        self.assertFalse(data['timestamp'])
        self.assertEqual(data['ranges'], [])
        self.assertEqual(data['series']['x'], [1, 2])
        self.assertEqual(data['table']['columns'], ['temperature', 'humidity', 'status'])

    def test_long_series_are_averaged(self):
        self.api.explorer.MAX_POINTS = 10
        start = datetime.now() - timedelta(hours=10)
        self.write_rows([{'temperature': i, 'humidity': 1, 'status': 'x',
                          'timestamp': (start + timedelta(minutes=i)).strftime('%Y-%m-%d %H:%M:%S')}
                         for i in range(100)])
        data = strict_json(self.client.get('/explore/api/data?range=all'))
        self.assertEqual(data['count'], 100)
        self.assertEqual(data['bucket'], 10)
        self.assertEqual(len(data['series']['values']['temperature']), 10)
        self.assertEqual(data['series']['values']['temperature'][0], 4.5)
        self.assertEqual(len(data['table']['rows']), 10)
        self.assertEqual(data['interval'], 60.0)
        # Lowest and highest value per averaged point
        self.assertEqual(data['series']['low']['temperature'][0], 0)
        self.assertEqual(data['series']['high']['temperature'][0], 9)

    def test_short_spike_is_kept_when_averaged(self):
        # One value above max (30) among normal ones: the average stays in
        # range, but the highest value of that point shows the spike
        self.api.explorer.MAX_POINTS = 10
        start = datetime.now() - timedelta(hours=10)
        self.write_rows([{'temperature': 99 if i == 42 else 20, 'humidity': 1, 'status': 'x',
                          'timestamp': (start + timedelta(minutes=i)).strftime('%Y-%m-%d %H:%M:%S')}
                         for i in range(100)])
        data = strict_json(self.client.get('/explore/api/data?range=all'))
        temperature = {c['name']: c for c in data['columns']}['temperature']
        self.assertEqual(temperature['outside'], 1)
        self.assertLessEqual(max(data['series']['values']['temperature']), 30)
        self.assertEqual(data['series']['high']['temperature'][4], 99)

    def test_no_low_high_without_averaging(self):
        self.client.post('/measure', json={'temperature': 20})
        data = strict_json(self.client.get('/explore/api/data'))
        self.assertEqual(data['bucket'], 1)
        self.assertNotIn('low', data['series'])
        self.assertNotIn('high', data['series'])

    def test_rows_without_timestamp(self):
        # 'timestamp' enabled later: older rows have no time
        now = datetime.now().replace(microsecond=0)
        self.write_rows([
            {'temperature': 18, 'humidity': 1, 'status': 'old', 'timestamp': None},
            {'temperature': 19, 'humidity': None, 'status': 'old', 'timestamp': None},
            {'temperature': 20, 'humidity': None, 'status': 'new',
             'timestamp': (now - timedelta(minutes=20)).strftime('%Y-%m-%d %H:%M:%S')},
            {'temperature': 21, 'humidity': None, 'status': 'new',
             'timestamp': (now - timedelta(minutes=10)).strftime('%Y-%m-%d %H:%M:%S')},
        ])
        for selected, count in [('all', 4), ('24h', 2), ('1h', 2)]:
            with self.subTest(range=selected):
                response = self.client.get(f'/explore/api/data?range={selected}')
                self.assertEqual(response.status_code, 200)
                data = strict_json(response)
                self.assertEqual(data['count'], count)
                self.assertEqual(data['last_time'], (now - timedelta(minutes=10)).strftime('%Y-%m-%d %H:%M:%S'))
                # Newest first: the rows with a timestamp come first
                self.assertEqual(data['table']['rows'][0]['temperature'], 21)

        data = strict_json(self.client.get('/explore/api/data?range=all'))
        humidity = {c['name']: c for c in data['columns']}['humidity']
        # The last humidity value is in a row without a timestamp
        self.assertEqual(humidity['last_valid'], 1)
        self.assertIsNone(humidity['last_valid_time'])
        self.assertEqual([r['timestamp'] for r in data['table']['rows']][-1], None)
        self.assertEqual(data['series']['x'][:2], [None, None])

    def test_only_rows_without_timestamp(self):
        self.write_rows([{'temperature': 18, 'humidity': 1, 'status': 'a', 'timestamp': None}])
        response = self.client.get('/explore/api/data?range=all')
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(strict_json(response)['last_time'])

    def test_export(self):
        self.client.post('/measure', json={'temperature': 20})
        response = self.client.get('/explore/export')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['Content-Type'], 'text/csv')
        self.assertTrue(response.get_data(as_text=True).startswith('temperature,humidity,status,timestamp'))

    def test_image_endpoints_not_available(self):
        self.assertEqual(self.client.get('/explore/api/images').status_code, 400)


class TestExplorePassword(ExploreTestCase):

    def setUp(self):
        self.api, self.client = self.make_api(dict(TABLE_CONFIG, password='s3cret'))
        self.client.post('/measure', json={'temperature': 20}, headers={'X-API-Key': 's3cret'})

    def test_requires_login(self):
        response = self.client.get('/explore')
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers['Location'].endswith('/explore/login'))
        self.assertEqual(self.client.get('/explore/api/data').status_code, 401)
        self.assertEqual(self.client.get('/explore/export').status_code, 401)

    def test_query_password_is_not_accepted(self):
        # The password must not end up in URLs (browser history, logs)
        self.assertEqual(self.client.get('/explore/api/data?password=s3cret').status_code, 401)

    def test_wrong_password(self):
        response = login(self.client, 'wrong')
        self.assertEqual(response.status_code, 401)
        self.assertIn('Wrong password', response.get_data(as_text=True))
        self.assertEqual(self.client.get('/explore/api/data').status_code, 401)

    def test_login_and_logout(self):
        self.assertEqual(self.client.get('/explore/login').status_code, 200)
        response = login(self.client, 's3cret')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get('/explore').status_code, 200)
        self.assertEqual(self.client.get('/explore/api/data').status_code, 200)

        self.client.post('/explore/logout', data={'csrf_token': csrf_token(self.client, '/explore')})
        self.assertEqual(self.client.get('/explore/api/data').status_code, 401)

    def test_header_for_scripts(self):
        for headers in [{'X-API-Key': 's3cret'}, {'Authorization': 'Bearer s3cret'}]:
            with self.subTest(headers=headers):
                self.assertEqual(self.client.get('/explore/api/data', headers=headers).status_code, 200)
        self.assertEqual(self.client.get('/explore/api/data', headers={'X-API-Key': 'x'}).status_code, 401)

    def test_numeric_password(self):
        api, client = self.make_api(dict(TABLE_CONFIG, password=1234))
        self.assertEqual(login(client, '1234').status_code, 302)

    def test_session_cookie_flags(self):
        response = login(self.client, 's3cret')
        cookie = response.headers['Set-Cookie']
        self.assertIn('HttpOnly', cookie)
        self.assertIn('SameSite=Lax', cookie)

    def test_own_samesite_setting_is_kept(self):
        from succulent.explore import Explorer
        api, client = self.make_api(dict(TABLE_CONFIG, password='s3cret', explore=[{'enable': False}]))
        api.app.config['SESSION_COOKIE_SAMESITE'] = 'Strict'
        Explorer(api.processing, [{'enable': True}]).register(api.app)
        cookie = login(client, 's3cret').headers['Set-Cookie']
        self.assertIn('SameSite=Strict', cookie)

    def test_secret_key_from_config(self):
        api, client = self.make_api(dict(TABLE_CONFIG, password='x', secret_key='fixed-key'))
        self.assertEqual(api.app.secret_key, 'fixed-key')

    def test_session_works_across_processes(self):
        # Several gunicorn workers each create their own app: a session from
        # one must be accepted by another
        other, other_client = self.make_api(dict(TABLE_CONFIG, password='s3cret'))
        self.assertEqual(self.api.app.secret_key, other.app.secret_key)

        login(self.client, 's3cret')
        cookie = self.client.get_cookie('session')
        other_client.set_cookie('session', cookie.value)
        self.assertEqual(other_client.get('/explore/api/data').status_code, 200)

    def test_new_password_ends_sessions(self):
        changed, changed_client = self.make_api(dict(TABLE_CONFIG, password='new'))
        self.assertNotEqual(self.api.app.secret_key, changed.app.secret_key)

        login(self.client, 's3cret')
        changed_client.set_cookie('session', self.client.get_cookie('session').value)
        self.assertEqual(changed_client.get('/explore/api/data').status_code, 401)

    def test_key_is_not_the_password(self):
        self.assertNotIn('s3cret', self.api.app.secret_key)
        self.assertEqual(len(self.api.app.secret_key), 64)


class TestExploreLoginProtection(ExploreTestCase):
    """CSRF tokens on the login/logout forms and limits on wrong passwords."""

    def setUp(self):
        self.api, self.client = self.make_api(dict(TABLE_CONFIG, password='s3cret'))
        self.throttle = self.api.explorer.throttle

    def test_login_without_token_is_rejected(self):
        response = self.client.post('/explore/login', data={'password': 's3cret'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('expired', response.get_data(as_text=True))
        self.assertEqual(self.client.get('/explore/api/data').status_code, 401)

    def test_token_of_another_session_is_rejected(self):
        other = self.api.app.test_client()
        response = self.client.post('/explore/login',
                                    data={'password': 's3cret', 'csrf_token': csrf_token(other)})
        self.assertEqual(response.status_code, 400)

    def test_logout_requires_token(self):
        login(self.client, 's3cret')
        self.assertEqual(self.client.post('/explore/logout').status_code, 400)
        self.assertEqual(self.client.get('/explore/api/data').status_code, 200)

        token = csrf_token(self.client, '/explore')
        self.assertEqual(self.client.post('/explore/logout', data={'csrf_token': token}).status_code, 302)
        self.assertEqual(self.client.get('/explore/api/data').status_code, 401)

    def test_wrong_password_page_can_be_resubmitted(self):
        html = login(self.client, 'wrong').get_data(as_text=True)
        self.assertIn('name="csrf_token"', html)
        self.assertEqual(login(self.client, 's3cret').status_code, 302)

    def test_too_many_wrong_passwords(self):
        for _ in range(self.throttle.max_failures):
            self.assertEqual(login(self.client, 'wrong').status_code, 401)

        # Locked: even the correct password is not checked
        response = login(self.client, 's3cret')
        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response.headers['Retry-After']), 0)
        self.assertIn('Too many wrong passwords', response.get_data(as_text=True))
        self.assertEqual(self.client.get('/explore/api/data').status_code, 401)

        # Another address is not affected
        other = self.api.app.test_client()
        response = login(other, 's3cret', environ_base={'REMOTE_ADDR': '10.0.0.2'})
        self.assertEqual(response.status_code, 302)

    def test_lock_ends_after_window(self):
        clock = [1000.0]
        with unittest.mock.patch('succulent.explore.time.monotonic', lambda: clock[0]):
            for _ in range(self.throttle.max_failures):
                login(self.client, 'wrong')
            self.assertEqual(login(self.client, 's3cret').status_code, 429)
            clock[0] += self.throttle.window
            self.assertEqual(login(self.client, 's3cret').status_code, 302)

    def test_success_clears_failures(self):
        for _ in range(self.throttle.max_failures - 1):
            login(self.client, 'wrong')
        self.assertEqual(login(self.client, 's3cret').status_code, 302)
        self.assertEqual(self.throttle.failures, {})

    def test_remembered_clients_are_bounded(self):
        throttle = LoginThrottle(max_failures=1, max_clients=2)
        for client in ['a', 'b', 'c']:
            throttle.failed(client)
        self.assertEqual(list(throttle.failures), ['b', 'c'])
        self.assertEqual(throttle.retry_after('a'), 0)
        self.assertGreater(throttle.retry_after('c'), 0)


class TestExploreImages(ExploreTestCase):

    def setUp(self):
        self.api, self.client = self.make_api(
            {'data': [{'key': 'image'}], 'explore': [{'enable': True}]}, format='image')

    def upload(self, name):
        return self.client.post('/measure', data={'image': (io.BytesIO(PNG), name)},
                                content_type='multipart/form-data')

    def test_gallery(self):
        self.assertIn(b'data-gallery="true"', self.client.get('/explore').data)

        data = strict_json(self.client.get('/explore/api/images'))
        self.assertEqual(data['count'], 0)

        self.assertEqual(self.upload('a.png').status_code, 200)
        self.assertEqual(self.upload('b.png').status_code, 200)

        data = strict_json(self.client.get('/explore/api/images'))
        self.assertEqual(data['count'], 2)
        self.assertEqual(data['count_24h'], 2)
        self.assertEqual(data['bytes'], 2 * len(PNG))

        image = self.client.get(data['images'][0]['url'])
        self.assertEqual(image.status_code, 200)
        self.assertEqual(image.data, PNG)
        self.assertIn('sandbox', image.headers['Content-Security-Policy'])

        self.assertEqual(self.client.get('/explore/api/data').status_code, 400)

    def test_only_stored_images_are_served(self):
        self.upload('a.png')
        os.makedirs(self.api.processing.directory, exist_ok=True)
        with open(os.path.join(self.api.processing.directory, 'notes.txt'), 'w') as f:
            f.write('secret')
        for name in ['notes.txt', '..%2Fapi.py', 'missing.png']:
            with self.subTest(name=name):
                self.assertEqual(self.client.get(f'/explore/images/{name}').status_code, 404)
        names = [f['name'] for f in strict_json(self.client.get('/explore/api/images'))['images']]
        self.assertNotIn('notes.txt', names)


if __name__ == '__main__':
    unittest.main()
