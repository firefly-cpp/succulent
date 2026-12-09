import json
import numpy as np
import pandas as pd
from flask import Flask, Request, jsonify, request, url_for, make_response
from werkzeug.exceptions import BadRequest, HTTPException
from succulent.configuration import Configuration
from succulent.processing import Processing, UnauthorisedError
from succulent.explore import Explorer


class SucculentRequest(Request):
    """Request class with a clear error message for invalid JSON bodies."""

    def on_json_loading_failed(self, e):
        """Raise a 400 error that says the JSON body could not be parsed.

        Args:
            e (ValueError or None): The error raised while parsing.

        Raises:
            BadRequest: Always.
        """
        raise BadRequest('Invalid JSON: the request body could not be parsed.')


class SucculentAPI:
    """Succulent API server.

    Args:
        host (str): The host address to run the API server.
        port (int): The port number to run the API server.
        config (str): Path to the configuration file.
        format (str, optional): The format of the data ('csv', 'json', 'sqlite', 'xml', or 'image').

    Attributes:
        host (str): The host address to run the API server.
        port (int): The port number to run the API server.
        config (dict): Configuration file.
        format (str): The format of the data ('csv', 'json', 'sqlite', 'xml', or 'image').
        app (Flask): Flask application.
        processing (Processing): Instance of the Processing class.

    Configuration:
        max_content_length (int, optional): Maximum accepted size (in bytes)
            of an incoming request body. Defaults to
            ``DEFAULT_MAX_CONTENT_LENGTH`` (5 MB) when not set in the
            configuration file. Requests exceeding this size are rejected
            with a 413 response before being processed, to protect the
            server against oversized or flooding POST requests.
    """

    # Default maximum size (in bytes) accepted for a single request body.
    DEFAULT_MAX_CONTENT_LENGTH = 5 * 1024 * 1024  # 5 MB

    def __init__(self, config, host='0.0.0.0', port=8080, format='csv'):
        self.host = host
        self.port = port
        self.format = format

        # Configuration file
        conf = Configuration(config)
        self.config = conf.load_config()

        # Initialise processing
        self.processing = Processing(config=self.config, format=self.format)

        # Initialise Flask
        self.app = Flask(__name__, static_url_path='/succulent/static')
        self.app.request_class = SucculentRequest

        # Limit the maximum accepted size of incoming request bodies to
        # protect the server against oversized or flooding POST requests.
        # Can be overridden via the 'max_content_length' (bytes) setting
        # in the configuration file.
        self.app.config['MAX_CONTENT_LENGTH'] = int(
            self.config.get('max_content_length', self.DEFAULT_MAX_CONTENT_LENGTH))

        self.app.add_url_rule('/', 'index', self.index, methods=['GET'])
        self.app.add_url_rule('/measure', 'url', self.url, methods=['GET'])
        self.app.add_url_rule('/measure', 'measure',
                              self.measure, methods=['POST'])
        self.app.add_url_rule('/data', 'data', self.data, methods=['GET'])
        self.app.add_url_rule('/export', 'export',
                              self.export, methods=['GET'])
        self.app.register_error_handler(
            413, self.payload_too_large)

        # Return every other error as JSON ({"message": ...}) instead of
        # Flask's default HTML error page, like the API's own errors
        self.app.register_error_handler(HTTPException, self.http_error)
        self.app.register_error_handler(Exception, self.internal_error)

        # Optional web dashboard (/explore), enabled in the configuration.
        # It only reads the stored data and is separate from the API above.
        if self.config.get('secret_key'):
            self.app.secret_key = str(self.config['secret_key'])
        self.explorer = None
        if Explorer.enabled(self.config):
            self.explorer = Explorer(self.processing, self.config.get('explore'))
            self.explorer.register(self.app)

    def index(self):
        """Generate index HTML page with information about the API.

        Returns:
            Response: HTML response with the index page.
        """
        img_url = url_for('static', filename='logo.png')

        return f"""
        <div style="font-family: Arial;">
            <center>
                <h1>succulent - Collect POST requests easily</h1>
                <img src="{img_url}" alt="succulent" style="width:500px;">
                <p>The service is currently up and running.</p>
                <p><i>For more information, see the <a href='https://succulent.readthedocs.io/en/latest' target='_blank'>documentation</a>.</i></p>
            </center>
        </div>
        """

    def url(self):
        """Generate URL with parameters for measurements.

        The URL is built from the address the client used to reach the
        server (e.g. ``http://192.168.1.10:8080/measure?...``), so it can be
        used directly, unlike the bind address (e.g. ``0.0.0.0``).

        Returns:
            Response: JSON response with the generated URL.
        """
        # Absolute URL of the measure endpoint, as seen by the client
        url = url_for('measure', _external=True)

        # Append query parameters (none for the 'image' format)
        parameters = self.processing.parameters()
        if parameters:
            url = f'{url}?{parameters}'

        # Send response
        return jsonify({'url': url}), 200

    @staticmethod
    def unauthorised(message='Unauthorised access.'):
        """Build a 401 response that names the expected authentication scheme.

        Args:
            message (str): The error message.

        Returns:
            Response: JSON response with status 401 and a
            ``WWW-Authenticate: Bearer`` header.
        """
        response = jsonify({'message': message})
        response.status_code = 401
        response.headers['WWW-Authenticate'] = 'Bearer realm="succulent"'
        return response

    def failed(self, result):
        """Turn a failed result of :meth:`Processing.data` or ``export`` into a response.

        Args:
            result (dict): The result, with ``message`` and ``code``.

        Returns:
            Response: JSON response with the error message.
        """
        code = result.get('code', 400)
        if code == 401:
            return self.unauthorised(result['message'])
        return jsonify({'message': result['message']}), code

    def measure(self):
        """Process the incoming request and store the timestamp.

        Returns:
            Response: JSON response with a success message and timestamp;
            401 if the password is missing or wrong, 400 if the data is
            invalid.
        """
        try:
            # Process request; returns the timestamp used for storage
            processed_at = self.processing.process(request)
        except UnauthorisedError as err:
            return self.unauthorised(str(err))
        except ValueError as err:
            # Invalid data or file
            return jsonify({'message': str(err)}), 400

        # Send response
        timestamp = processed_at.strftime('%Y-%m-%d %H:%M:%S')
        return jsonify({'message': 'Data stored', 'timestamp': timestamp}), 200

    def data(self):
        """Display the stored data.

        Returns:
            Response: JSON response with the stored data (an empty list if
            nothing is stored yet).
        """
        data = self.processing.data(request)
        if not data['valid']:
            return self.failed(data)

        # Missing values (NaN) and infinities are not valid JSON, so send them
        # as null, which every JSON client (e.g. JavaScript) can read
        df = data['data'].replace([np.inf, -np.inf], np.nan)
        df = df.astype(object).where(pd.notna(df), None)

        return jsonify({'data': df.to_dict(orient='records')}), 200

    def export(self):
        """Export the stored data to a CSV file.

        Returns:
            Response: The CSV file (only the header row if nothing is
            stored yet).
        """
        data = self.processing.export(request)
        if not data['valid']:
            return self.failed(data)

        # Convert DataFrame to CSV
        csv_data = data['data'].to_csv(index=False)

        # Create a response with CSV content
        response = make_response(csv_data)
        response.headers["Content-Disposition"] = "attachment; filename=data.csv"
        response.headers["Content-Type"] = "text/csv"

        return response, 200

    def payload_too_large(self, error):
        """Handle requests whose body exceeds 'MAX_CONTENT_LENGTH'.

        Args:
            error (HTTPException): The raised 413 error.

        Returns:
            Response: JSON response with an error message.
        """
        return jsonify({'message': 'Payload too large.'}), 413

    def http_error(self, error):
        """Return an HTTP error (e.g. 400, 404, 405) as JSON.

        Headers of the error are kept, e.g. ``Allow`` for 405 responses.

        Args:
            error (HTTPException): The raised HTTP error.

        Returns:
            Response: JSON response with an error message.
        """
        # Short message (e.g. "Not Found.") instead of Werkzeug's generic
        # description; a specific description (e.g. invalid JSON) is kept
        if error.description and error.description != type(error).description:
            message = error.description
        else:
            message = f'{error.name}.'

        response = error.get_response()
        response.data = json.dumps({'message': message})
        response.content_type = 'application/json'
        return response

    def internal_error(self, error):
        """Return an unexpected error as a JSON 500 response.

        The error is logged with its traceback. Its details are not sent to
        the client.

        Args:
            error (Exception): The unexpected error.

        Returns:
            Response: JSON response with an error message.
        """
        self.app.logger.exception('Unexpected error on %s %s', request.method, request.path)
        return jsonify({'message': 'Internal server error.'}), 500

    def start(self):
        """Start the Flask application on the specified host and port.

        Returns:
            None
        """
        self.app.run(host=self.host, port=self.port)
