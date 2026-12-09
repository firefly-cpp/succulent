from succulent import __version__
import pandas as pd
import re
import unittest
import io
import json
import os
import shutil
import pytest
import inspect
from flask import Flask
from unittest.mock import MagicMock, Mock
from succulent.processing import Processing, UnauthorisedError
from succulent.api import SucculentAPI
from succulent.configuration import Configuration
from datetime import datetime
from werkzeug.datastructures import FileStorage

@pytest.fixture(autouse=True)
def teardown(request):
    yield
    directory = os.path.join(os.path.dirname(os.path.abspath(inspect.stack()[0].filename)), 'data')
    if os.path.exists(directory):
        shutil.rmtree(directory)

class TestProcessing(unittest.TestCase):
    """
    Test case for the Processing class.

    This test case focuses on testing the methods and functionality of the Processing class.
    """

    def setUp(self):
        # Load configuration from configuration.yml
        config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'configuration.yml')
        configuration = Configuration(config_path)
        config = configuration.load_config()
        self.processing = Processing(config=config, format='csv', unittest=True)

    def test_parameters(self):
        """
        Test the parameters() method of the Processing class.

        This test verifies that the parameters() method returns the expected string representation of the parameters.
        """
        expected_parameters = 'temperature=&humidity=&light=&time=&date='
        self.assertEqual(self.processing.parameters(), expected_parameters)

    def test_process_json(self):
        """
        Test the process() method of the Processing class with JSON data.

        This test ensures that the process() method correctly merges the JSON data with the existing DataFrame.
        """
        try:
            # Mock the request object
            request = MagicMock()
            request.is_json = True
            request.json = {
                'temperature': '25',
                'humidity': '50',
                'light': 'high',
                'time': '10:30',
                'date': '2022-01-01'
            }

            # Process the request
            self.processing.process(request)

            # Verify the data is merged correctly
            expected_data = [
                {
                    'temperature': '25',
                    'humidity': '50',
                    'light': 'high',
                    'time': '10:30',
                    'date': '2022-01-01'
                }
            ]
            actual_data = self.processing.df.to_dict(orient='records')
            self.assertEqual(actual_data, expected_data)
        except PermissionError:
            pytest.skip('Permission denied.')

    def test_process_xml(self):
        """
        Test the process() method of the Processing class with XML data.

        This test ensures that the process() method correctly merges the XML data with the existing DataFrame.
        """
        try:
            # Mock the request object
            request = MagicMock()
            request.is_json = False
            request.data = b'<data><temperature>25</temperature><humidity>50</humidity><light>high</light><time>10:30</time><date>2022-01-01</date></data>'

            # Format
            self.processing.format = 'xml'

            # Process the request
            self.processing.process(request)

            # Verify the data is merged correctly
            expected_data = [
                {
                    'temperature': '25',
                    'humidity': '50',
                    'light': 'high',
                    'time': '10:30',
                    'date': '2022-01-01'
                }
            ]
            actual_data = self.processing.df.to_dict(orient='records')
            self.assertEqual(actual_data, expected_data)
        except PermissionError:
            pytest.skip('Permission denied.')

    def test_process_args(self):
        """
        Test the process() method of the Processing class with query string arguments.

        This test ensures that the process() method correctly merges the query string arguments with the existing DataFrame.
        """
        try:
            # Mock the request object
            request = MagicMock()
            request.is_json = False
            request.args.get.side_effect = ["25", "50", "high", "10:30", "2022-01-01"]

            # Process the request
            self.processing.process(request)

            # Verify the data is merged correctly
            expected_data = [
                {'temperature': '25', 'humidity': '50', 'light': 'high', 'time': '10:30', 'date': '2022-01-01'}
            ]
            self.assertEqual(self.processing.df.to_dict(orient='records'), expected_data)
        except PermissionError:
            pytest.skip('Permission denied.')

class TestImageProcessing(unittest.TestCase):
    """
    Test case for the Processing class with the image format.

    This test case focuses on image upload, processing, and storage.
    """
    def setUp(self):
        # Load configuration from configuration.yml
        config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'image.yml')
        configuration = Configuration(config_path)
        config = configuration.load_config()
        self.processing = Processing(config=config, format='image', unittest=True)

    def test_process_image(self):
        # Temporary file to simulate an image (starts with the JPEG signature,
        # since the content of uploaded images is checked)
        image_data = b'\xff\xd8\xff\xe0' + b'Test image data'
        with open('temp_image.jpg', 'wb') as f:
            f.write(image_data)

        # Create a FileStorage object to simulate the uploaded file
        file = FileStorage(stream=open('temp_image.jpg', 'rb'), filename='test_image.jpg')

        # Send a POST request to the image upload endpoint
        request = MagicMock()
        request.files = {'image': file}

        # Process the request
        self.processing.process(request)

        # Timestamp
        timestamp = datetime.now().strftime('%Y-%m-%d_%H%M%S')

        # Assert the file exists in the data directory
        self.assertTrue(os.path.exists(os.path.join(self.processing.directory, f'{timestamp}_test_image.jpg')))

        # Clean up the temporary file
        file.close()
        os.remove('temp_image.jpg')

class TestSucculentAPI(unittest.TestCase):
    """
    Test case for the SucculentAPI class.

    This test case focuses on testing the methods and functionality of the SucculentAPI class.
    """

    def setUp(self):
        # Create an instance of the SucculentAPI class for testing
        self.app = Flask(__name__)
        self.app_context = self.app.app_context()
        self.app_context.push()
        self.client = self.app.test_client()

        config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'configuration.yml')
        self.api = SucculentAPI(host='0.0.0.0', port=8080, config=config_path, format='csv')

    def test_url(self):
        """
        Test the URL generation of the SucculentAPI.
        """
        # Make a request to the URL endpoint
        with self.api.app.test_client() as client:
            response = client.get('/measure', base_url='http://192.168.1.10:8080')
            data = response.get_json()

            # The URL must use the address the client used, not the bind address
            expected_url = 'http://192.168.1.10:8080/measure?temperature=&humidity=&light=&time=&date='
            self.assertEqual(data['url'], expected_url)

    def test_url_image_has_no_query(self):
        """
        For the 'image' format the URL has no trailing '?'.
        """
        config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'image.yml')
        api = SucculentAPI(host='0.0.0.0', port=8080, config=config_path, format='image')

        response = api.app.test_client().get('/measure', base_url='http://localhost:8080')

        self.assertEqual(response.get_json()['url'], 'http://localhost:8080/measure')

    def test_measure(self):
        # Create a mock request object
        mock_request = Mock()
        mock_request.is_json = True
        mock_request.json = {
            'temperature': 25.0,
            'humidity': 60.0,
            'light': 'high',
            'time': '10:30 AM',
            'date': '2023-05-21'
        }

        # Call the measure endpoint
        response = self.api.app.test_client().post('/measure', json=mock_request.json)

        # Assert the response and timestamp
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['message'], 'Data stored')
        # The timestamp must be a valid, recent time (tolerant to second rollover)
        returned = datetime.strptime(response.json['timestamp'], '%Y-%m-%d %H:%M:%S')
        self.assertLess(abs((datetime.now() - returned).total_seconds()), 5)

    def test_measure_timestamp_matches_stored(self):
        """
        The timestamp returned by /measure must equal the one stored with the data.
        """
        self.api.processing.timestamp = True

        response = self.api.app.test_client().post('/measure', json={
            'temperature': 25.0,
            'humidity': 60.0,
            'light': 'high',
            'time': '10:30 AM',
            'date': '2023-05-21'
        })

        self.assertEqual(response.status_code, 200)
        stored = self.api.processing.df.iloc[-1]['timestamp']
        self.assertEqual(response.json['timestamp'], stored)

    def test_upper_boundary(self):
        # Create a mock request object
        mock_request = Mock()
        mock_request.is_json = True
        mock_request.json = {
            'temperature': 100.0, # This is above the upper boundary of 50.0
            'humidity': 60.0,
            'light': 'high',
            'time': '10:30 AM',
            'date': '2023-05-21'
        }

        # Call the measure endpoint
        response = self.api.app.test_client().post('/measure', json=mock_request.json)

        # Assert the response
        self.assertEqual(response.status_code, 400)

    def test_lower_boundary(self):
        # Create a mock request object
        mock_request = Mock()
        mock_request.is_json = True
        mock_request.json = {
            'temperature': -100.0, # This is below the lower boundary of -20.0
            'humidity': 60.0,
            'light': 'high',
            'time': '10:30 AM',
            'date': '2023-05-21'
        }

        # Call the measure endpoint
        response = self.api.app.test_client().post('/measure', json=mock_request.json)

        # Assert the response
        self.assertEqual(response.status_code, 400)

    def test_boundary_missing_value(self):
        # 'temperature' has a boundary but is missing (or empty): stored as empty
        for payload in [{'humidity': 60.0}, {'temperature': None}, {'temperature': ''}]:
            with self.subTest(payload=payload):
                response = self.api.app.test_client().post('/measure', json=payload)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(pd.isna(self.api.processing.df.iloc[-1]['temperature'])
                                or self.api.processing.df.iloc[-1]['temperature'] == '')

    def test_boundary_missing_value_query_args(self):
        # Same behaviour when data is sent as query parameters (e.g. from ESP32)
        response = self.api.app.test_client().post('/measure?humidity=60')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(pd.isna(self.api.processing.df.iloc[-1]['temperature']))

    def test_column_without_boundary_accepts_anything(self):
        # 'humidity' has no min/max, so any value (or none) is accepted
        for payload in [{'temperature': 10, 'humidity': 'abc'}, {'temperature': 10}]:
            with self.subTest(payload=payload):
                response = self.api.app.test_client().post('/measure', json=payload)
                self.assertEqual(response.status_code, 200)

    def test_empty_boundary_in_config_is_ignored(self):
        # 'max:' without a value in YAML must not break validation
        processing = Processing(
            config={'data': [{'name': 'temperature', 'min': -20, 'max': None}]},
            format='csv', unittest=True)
        self.assertEqual(processing.boundaries, [{'temperature': {'min': -20}}])

        processing = Processing(
            config={'data': [{'name': 'temperature', 'min': None, 'max': None}]},
            format='csv', unittest=True)
        self.assertEqual(processing.boundaries, [])

    def test_boundary_non_numeric_value(self):
        response = self.api.app.test_client().post('/measure', json={'temperature': 'abc'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json['message'], 'temperature (abc) must be a number.')

    def test_default_max_content_length(self):
        """
        Test that MAX_CONTENT_LENGTH defaults to SucculentAPI.DEFAULT_MAX_CONTENT_LENGTH
        when not set in the configuration file.
        """
        self.assertEqual(
            self.api.app.config['MAX_CONTENT_LENGTH'],
            SucculentAPI.DEFAULT_MAX_CONTENT_LENGTH
        )

    def test_payload_too_large(self):
        """
        Test that a request exceeding MAX_CONTENT_LENGTH is rejected with a
        413 response and a consistent JSON error message, instead of
        Flask's default HTML error page.
        """
        # Lower the limit for this test to make it easy to exceed
        self.api.app.config['MAX_CONTENT_LENGTH'] = 10

        oversized_payload = {'temperature': '25' * 100}
        response = self.api.app.test_client().post('/measure', json=oversized_payload)

        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json['message'], 'Payload too large.')


class TestPassword(unittest.TestCase):
    """
    Test case for password protection (query, JSON body and headers).
    """

    def setUp(self):
        config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'password.yml')
        self.api = SucculentAPI(host='0.0.0.0', port=8080, config=config_path, format='csv')
        self.client = self.api.app.test_client()

    def test_measure_accepted_password_sources(self):
        cases = {
            'query': dict(path='/measure?temperature=20&password=s3cret'),
            'json': dict(path='/measure', json={'temperature': 20, 'password': 's3cret'}),
            'bearer': dict(path='/measure?temperature=20',
                           headers={'Authorization': 'Bearer s3cret'}),
            'api_key': dict(path='/measure', json={'temperature': 20},
                            headers={'X-API-Key': 's3cret'}),
        }
        for name, case in cases.items():
            with self.subTest(source=name):
                path = case.pop('path')
                response = self.client.post(path, **case)
                self.assertEqual(response.status_code, 200)

    def test_measure_rejected_passwords(self):
        cases = {
            'missing': {},
            'wrong_query': dict(query_string={'password': 'wrong'}),
            'wrong_bearer': dict(headers={'Authorization': 'Bearer wrong'}),
            'wrong_api_key': dict(headers={'X-API-Key': 'wrong'}),
            'empty_bearer': dict(headers={'Authorization': 'Bearer '}),
            'basic_scheme': dict(headers={'Authorization': 'Basic s3cret'}),
        }
        for name, kwargs in cases.items():
            with self.subTest(case=name):
                response = self.client.post('/measure', json={'temperature': 20}, **kwargs)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json['message'], 'Unauthorised access.')
                self.assertTrue(response.headers['WWW-Authenticate'].startswith('Bearer'))

    def test_foreign_header_does_not_hide_password(self):
        # A proxy/gateway adds its own token header; the client sends the
        # succulent password elsewhere. The request must still be accepted.
        cases = {
            'bearer_plus_query': dict(path='/measure?temperature=20&password=s3cret',
                                      headers={'Authorization': 'Bearer proxy-token'}),
            'api_key_plus_json': dict(path='/measure',
                                      json={'temperature': 20, 'password': 's3cret'},
                                      headers={'X-API-Key': 'gateway-key'}),
            'bearer_plus_api_key': dict(path='/measure', json={'temperature': 20},
                                        headers={'Authorization': 'Bearer proxy-token',
                                                 'X-API-Key': 's3cret'}),
        }
        for name, case in cases.items():
            with self.subTest(case=name):
                path = case.pop('path')
                self.assertEqual(self.client.post(path, **case).status_code, 200)

        # Only foreign values everywhere: still rejected
        response = self.client.post('/measure', json={'temperature': 20},
                                    headers={'Authorization': 'Bearer proxy-token',
                                             'X-API-Key': 'gateway-key'})
        self.assertEqual(response.status_code, 401)

    def test_password_is_not_stored(self):
        self.client.post('/measure', json={'temperature': 20, 'password': 's3cret'})
        self.assertNotIn('password', self.api.processing.df.columns)

    def test_data_and_export_with_header(self):
        self.client.post('/measure', json={'temperature': 20},
                         headers={'X-API-Key': 's3cret'})

        for endpoint in ['/data', '/export']:
            with self.subTest(endpoint=endpoint):
                response = self.client.get(endpoint)
                self.assertEqual(response.status_code, 401)
                self.assertTrue(response.headers['WWW-Authenticate'].startswith('Bearer'))
                self.assertEqual(self.client.get(
                    endpoint, headers={'Authorization': 'Bearer wrong'}).status_code, 401)
                self.assertEqual(self.client.get(
                    endpoint, headers={'Authorization': 'Bearer s3cret'}).status_code, 200)
                self.assertEqual(self.client.get(
                    endpoint, query_string={'password': 's3cret'}).status_code, 200)

    def test_numeric_password_in_config(self):
        # YAML 'password: 1234' is loaded as an int
        self.api.processing.password = 1234
        response = self.client.post('/measure', json={'temperature': 20},
                                    headers={'X-API-Key': '1234'})
        self.assertEqual(response.status_code, 200)


class TestXmlResults(unittest.TestCase):
    """
    Test case for reading and exporting data stored in the XML format.
    """

    def setUp(self):
        config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'password.yml')
        self.api = SucculentAPI(host='0.0.0.0', port=8080, config=config_path, format='xml')
        self.client = self.api.app.test_client()
        self.headers = {'X-API-Key': 's3cret', 'Content-Type': 'application/xml'}

    def test_no_data_returns_empty_table(self):
        response = self.client.get('/data', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {'data': []})

        response = self.client.get('/export', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_data(as_text=True).strip(), 'temperature,humidity')

    def test_data_and_export(self):
        for body in ['<data><temperature>21.5</temperature><humidity>40</humidity></data>',
                     '<data><temperature>22</temperature><humidity>45</humidity></data>']:
            response = self.client.post('/measure', data=body, headers=self.headers)
            self.assertEqual(response.status_code, 200)

        response = self.client.get('/data', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['data'], [
            {'temperature': 21.5, 'humidity': 40},
            {'temperature': 22.0, 'humidity': 45},
        ])

        response = self.client.get('/export', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['Content-Type'], 'text/csv')
        self.assertEqual(response.data.decode().splitlines(),
                         ['temperature,humidity', '21.5,40', '22.0,45'])


class TestXmlRequests(unittest.TestCase):
    """
    Test case for submitting data with the XML format.
    """

    def setUp(self):
        config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'password.yml')
        self.api = SucculentAPI(host='0.0.0.0', port=8080, config=config_path, format='xml')
        self.client = self.api.app.test_client()
        self.xml = {'Content-Type': 'application/xml'}
        self.key = {'X-API-Key': 's3cret'}

    def tearDown(self):
        shutil.rmtree(self.api.processing.directory, ignore_errors=True)

    def last_row(self):
        return self.api.processing.df.iloc[-1].to_dict()

    def test_malformed_xml_returns_400(self):
        for body in ['<data><temperature>21', 'hello', '<data></wrong>']:
            with self.subTest(body=body):
                response = self.client.post('/measure', data=body,
                                            headers={**self.xml, **self.key})
                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.json['message'].startswith('Invalid XML:'))

    def test_query_parameters_without_body(self):
        # ESP32-style request: no body, values in the query string
        response = self.client.post('/measure?temperature=20&humidity=40',
                                    headers=self.key)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.last_row(), {'temperature': '20', 'humidity': '40'})

    def test_xml_body_without_content_type(self):
        response = self.client.post(
            '/measure', data='<data><temperature>24</temperature></data>', headers=self.key)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.last_row()['temperature'], '24')

    def test_password_element_in_xml_body(self):
        response = self.client.post(
            '/measure', headers=self.xml,
            data='<data><temperature>22</temperature><password>s3cret</password></data>')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('password', self.api.processing.df.columns)

        response = self.client.post(
            '/measure', headers=self.xml,
            data='<data><temperature>22</temperature><password>wrong</password></data>')
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json['message'], 'Unauthorised access.')

    def test_json_body_with_xml_format(self):
        response = self.client.post('/measure', json={'temperature': 23}, headers=self.key)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.last_row()['temperature'], 23)

    def test_invalid_column_names(self):
        for name in ['my temp', '1st', 'xmlvalue', 'a/b']:
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    Processing(config={'data': [{'name': name}]}, format='xml', unittest=True)

        # Valid names, and names that are only invalid for XML in other formats
        Processing(config={'data': [{'name': n} for n in ['temp.c', 'hum-1', '_x']]},
                   format='xml', unittest=True)
        Processing(config={'data': [{'name': 'my temp'}]}, format='csv', unittest=True)


class TestJsonRequests(unittest.TestCase):
    """
    Test case for JSON request bodies that are not objects.
    """

    def test_non_object_json_returns_400(self):
        config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'configuration.yml')
        api = SucculentAPI(host='0.0.0.0', port=8080, config=config_path, format='csv')
        for body in [[1, 2], 'text', 5]:
            with self.subTest(body=body):
                response = api.app.test_client().post('/measure', json=body)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json['message'],
                                 'Invalid JSON: the request body must be a JSON object.')


class TestImageUpload(unittest.TestCase):
    """
    Test case for checking uploaded images.
    """

    JPEG = b'\xff\xd8\xff\xe0' + b'\x00' * 32
    PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32

    def setUp(self):
        self.config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'image.yml')
        self.api = SucculentAPI(host='0.0.0.0', port=8080, config=self.config_path, format='image')
        self.client = self.api.app.test_client()

    def tearDown(self):
        shutil.rmtree(self.api.processing.directory, ignore_errors=True)

    def upload(self, content, filename, field='image', client=None):
        client = client or self.client
        return client.post('/measure', data={field: (io.BytesIO(content), filename)},
                           content_type='multipart/form-data')

    def stored_files(self):
        return sorted(os.listdir(self.api.processing.directory))

    def test_signatures(self):
        self.assertEqual(Processing.image_type(self.JPEG), 'jpeg')
        self.assertEqual(Processing.image_type(self.PNG), 'png')
        self.assertEqual(Processing.image_type(b'GIF89a' + b'\x00' * 10), 'gif')
        self.assertEqual(Processing.image_type(b'BM' + b'\x00' * 10), 'bmp')
        self.assertEqual(Processing.image_type(b'RIFF\x00\x00\x00\x00WEBP'), 'webp')
        self.assertEqual(Processing.image_type(b'II*\x00' + b'\x00' * 8), 'tiff')
        self.assertEqual(Processing.image_type(b'MM\x00*' + b'\x00' * 8), 'tiff')
        self.assertIsNone(Processing.image_type(b'<?php echo 1; ?>'))

    def test_valid_images_are_stored(self):
        for content, filename in [(self.JPEG, 'a.jpg'), (self.JPEG, 'b.JPEG'), (self.PNG, 'c.png')]:
            with self.subTest(filename=filename):
                self.assertEqual(self.upload(content, filename).status_code, 200)
        self.assertEqual(len(self.stored_files()), 3)

    def test_file_without_extension_gets_one(self):
        # e.g. ESP32-CAM sends the image without a filename
        self.assertEqual(self.upload(self.JPEG, '').status_code, 200)
        self.assertEqual(self.upload(self.PNG, 'capture').status_code, 200)
        files = self.stored_files()
        self.assertTrue(any(f.endswith('_upload.jpg') for f in files), files)
        self.assertTrue(any(f.endswith('_capture.png') for f in files), files)

    def test_rejected_files(self):
        cases = {
            'executable': (b'MZ\x90\x00', 'x.exe', 'File type ".exe" is not allowed'),
            'html': (b'<script>alert(1)</script>', 'x.html', 'File type ".html" is not allowed'),
            'script as jpg': (b'<?php system($_GET[1]); ?>', 'x.jpg', 'does not match its extension'),
            'png as jpg': (self.PNG, 'x.jpg', 'does not match its extension'),
            'unknown, no extension': (b'hello', 'capture', 'not an allowed image'),
            'empty': (b'', 'x.png', 'The uploaded file is empty.'),
        }
        for name, (content, filename, message) in cases.items():
            with self.subTest(case=name):
                response = self.upload(content, filename)
                self.assertEqual(response.status_code, 400)
                self.assertIn(message, response.json['message'])
        self.assertFalse(os.path.exists(self.api.processing.directory)
                         and self.stored_files())

    def test_missing_file_field(self):
        for data in [{}, {'photo': (io.BytesIO(self.PNG), 'a.png')}]:
            with self.subTest(data=list(data)):
                response = self.client.post('/measure', data=data,
                                            content_type='multipart/form-data')
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json['message'],
                                 'No file was uploaded in the "image" field.')

    def test_same_name_is_not_overwritten(self):
        for _ in range(3):
            self.assertEqual(self.upload(self.JPEG, 'photo.jpg').status_code, 200)
        self.assertEqual(len(self.stored_files()), 3)

    def test_allowed_extensions_from_config(self):
        config = {'data': [{'key': 'image', 'allowed_extensions': ['.PNG', 'heic']}]}
        processing = Processing(config=config, format='image', unittest=True)
        self.assertEqual(processing.allowed_extensions, ['png', 'heic'])

        self.api.processing.allowed_extensions = processing.allowed_extensions
        self.assertEqual(self.upload(self.PNG, 'a.png').status_code, 200)
        # Not in the list anymore
        self.assertEqual(self.upload(self.JPEG, 'a.jpg').status_code, 400)
        # No known signature: checked by extension only
        self.assertEqual(self.upload(b'\x00\x00\x00\x18ftypheic', 'a.heic').status_code, 200)

    def test_invalid_allowed_extensions(self):
        for value in [[], 'jpg', [''], [1]]:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    Processing(config={'data': [{'key': 'image', 'allowed_extensions': value}]},
                               format='image', unittest=True)


class TestJsonErrors(unittest.TestCase):
    """
    Test that errors are returned as JSON instead of HTML pages.
    """

    def setUp(self):
        config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'configuration.yml')
        self.api = SucculentAPI(host='0.0.0.0', port=8080, config=config_path, format='csv')
        self.client = self.api.app.test_client()

    def tearDown(self):
        shutil.rmtree(self.api.processing.directory, ignore_errors=True)

    def assertJsonError(self, response, status, message):
        self.assertEqual(response.status_code, status)
        self.assertEqual(response.content_type, 'application/json')
        self.assertEqual(response.get_json(), {'message': message})

    def test_invalid_json_body(self):
        for body in ['{bad', '']:
            with self.subTest(body=body):
                response = self.client.post('/measure', data=body,
                                            content_type='application/json')
                self.assertJsonError(response, 400,
                                     'Invalid JSON: the request body could not be parsed.')

    def test_unknown_path(self):
        self.assertJsonError(self.client.get('/nope'), 404, 'Not Found.')

    def test_method_not_allowed_keeps_allow_header(self):
        response = self.client.delete('/measure')
        self.assertJsonError(response, 405, 'Method Not Allowed.')
        self.assertIn('POST', response.headers['Allow'])

    def test_unexpected_error_is_logged_and_hidden(self):
        def crash(req):
            raise RuntimeError('secret internal detail')
        self.api.processing.process = crash

        with self.assertLogs(self.api.app.logger, level='ERROR') as logs:
            response = self.client.post('/measure', json={'temperature': 20})

        self.assertJsonError(response, 500, 'Internal server error.')
        self.assertNotIn('secret', response.get_data(as_text=True))
        self.assertIn('secret internal detail', '\n'.join(logs.output))

    def test_existing_json_errors_unchanged(self):
        self.api.app.config['MAX_CONTENT_LENGTH'] = 10
        response = self.client.post('/measure', data='x' * 100, content_type='application/json')
        self.assertJsonError(response, 413, 'Payload too large.')

    def test_index_is_still_html(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content_type.startswith('text/html'))


class TestStaleData(unittest.TestCase):
    """
    Test that /data and /export do not return stale in-memory data.
    """

    def setUp(self):
        config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'password.yml')
        self.api = SucculentAPI(host='0.0.0.0', port=8080, config=config_path, format='csv')
        self.client = self.api.app.test_client()
        self.headers = {'X-API-Key': 's3cret'}

    def test_removed_data_file_is_not_served(self):
        self.client.post('/measure', json={'temperature': 20}, headers=self.headers)
        self.assertEqual(self.client.get('/data', headers=self.headers).status_code, 200)

        # Remove the stored data while the server keeps running
        os.remove(os.path.join(self.api.processing.directory, 'data.csv'))

        response = self.client.get('/data', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {'data': []})

        response = self.client.get('/export', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('20', response.get_data(as_text=True))


class TestStatusCodes(unittest.TestCase):
    """
    Test the HTTP status codes of /data and /export, and of a rejected password.
    """

    def config_path(self, name):
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), name)

    def test_disabled_results_and_export_return_403(self):
        # configuration.yml does not enable results or export
        api = SucculentAPI(config=self.config_path('configuration.yml'), format='csv')
        client = api.app.test_client()
        for endpoint, message in [
                ('/data', 'Results are not enabled in your current configuration.'),
                ('/export', 'Exporting is not enabled in your current configuration.')]:
            with self.subTest(endpoint=endpoint):
                response = client.get(endpoint)
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json['message'], message)

    def test_image_format_has_no_table(self):
        api = SucculentAPI(config=self.config_path('image.yml'), format='image')
        api.processing.enable_results = True
        api.processing.enable_export = True
        client = api.app.test_client()
        for endpoint in ['/data', '/export']:
            with self.subTest(endpoint=endpoint):
                response = client.get(endpoint)
                self.assertEqual(response.status_code, 403)
                self.assertIn('not supported', response.json['message'])

    def test_empty_export_has_timestamp_column(self):
        api = SucculentAPI(config=self.config_path('password.yml'), format='csv')
        api.processing.timestamp = True
        response = api.app.test_client().get('/export', headers={'X-API-Key': 's3cret'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_data(as_text=True).strip(),
                         'temperature,humidity,timestamp')

    def test_unauthorised_error_is_a_value_error(self):
        # Code that catches ValueError from process() keeps working
        self.assertTrue(issubclass(UnauthorisedError, ValueError))
        api = SucculentAPI(config=self.config_path('password.yml'), format='csv')
        with api.app.test_request_context('/measure?temperature=20', method='POST'):
            from flask import request
            with self.assertRaises(UnauthorisedError):
                api.processing.process(request)


class TestDataJson(unittest.TestCase):
    """
    Test that /data always returns valid (strict) JSON.
    """

    def strict_json(self, raw):
        # Like JavaScript's JSON.parse: reject NaN, Infinity and -Infinity
        def reject(constant):
            raise ValueError(f'Invalid JSON constant: {constant}')
        return json.loads(raw, parse_constant=reject)

    def test_missing_value_is_null(self):
        config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'password.yml')
        headers = {'X-API-Key': 's3cret'}

        for fmt in ['csv', 'json', 'sqlite', 'xml']:
            with self.subTest(format=fmt):
                api = SucculentAPI(host='0.0.0.0', port=8080, config=config_path, format=fmt)
                client = api.app.test_client()

                # 'humidity' is not sent, so it is stored as missing
                if fmt == 'xml':
                    client.post('/measure', data='<data><temperature>21</temperature></data>',
                                headers={**headers, 'Content-Type': 'application/xml'})
                else:
                    client.post('/measure', json={'temperature': 21}, headers=headers)

                response = client.get('/data', headers=headers)
                self.assertEqual(response.status_code, 200)

                data = self.strict_json(response.data.decode())['data']
                self.assertEqual(len(data), 1)
                self.assertIsNone(data[0]['humidity'])
                self.assertEqual(float(data[0]['temperature']), 21.0)

                shutil.rmtree(api.processing.directory, ignore_errors=True)

    def test_infinity_is_null(self):
        config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'password.yml')
        headers = {'X-API-Key': 's3cret'}
        api = SucculentAPI(host='0.0.0.0', port=8080, config=config_path, format='csv')
        client = api.app.test_client()

        # 'humidity' has no boundary, so 'inf' is accepted and read back as a float
        client.post('/measure', json={'temperature': 21, 'humidity': 'inf'}, headers=headers)

        response = client.get('/data', headers=headers)
        data = self.strict_json(response.data.decode())['data']
        self.assertIsNone(data[0]['humidity'])


class TestVersion(unittest.TestCase):
    """
    The package version must match the version in pyproject.toml.
    """

    def test_version_matches_pyproject(self):
        pyproject = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'pyproject.toml')
        with open(pyproject, encoding='utf-8') as f:
            match = re.search(r'^version = "([^"]+)"', f.read(), flags=re.MULTILINE)
        self.assertIsNotNone(match)
        self.assertEqual(__version__, match.group(1))

    def test_public_api(self):
        import succulent
        from succulent.api import SucculentAPI as FromModule

        self.assertEqual(sorted(succulent.__all__),
                         ['Configuration', 'Explorer', 'Processing', 'SucculentAPI'])
        for name in succulent.__all__:
            self.assertTrue(hasattr(succulent, name), name)
        self.assertIs(succulent.SucculentAPI, FromModule)


class TestConfiguration(unittest.TestCase):
    """
    Test case for the Configuration class.

    This test case focuses on testing the methods and functionality of the Configuration class.
    """

    def setUp(self):
        # Get the path to the configuration.yml file
        config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'configuration.yml')
        self.configuration = Configuration(config_path)

    def test_load_config(self):
        """
        Test the load_config() method of the Configuration class.

        This test verifies that the load_config() method correctly loads the configuration from the configuration.yml file.
        """
        # Load the configuration from the file
        config = self.configuration.load_config()

        # Verify the loaded configuration
        expected_config = {
            'data': [
                {'name': 'temperature', 'min': -20.0, 'max': 50.0},
                {'name': 'humidity'},
                {'name': 'light'},
                {'name': 'time'},
                {'name': 'date'}
            ]
        }
        self.assertEqual(config, expected_config)


if __name__ == '__main__':
    unittest.main()

