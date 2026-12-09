import os
import re
import hmac
import json
import time
import sqlite3
import inspect
from contextlib import contextmanager
import xml.etree.ElementTree as ET
import pandas as pd
from datetime import datetime
from werkzeug.utils import secure_filename


class UnauthorisedError(ValueError):
    """The request did not carry the configured password.

    A subclass of :class:`ValueError`, so code that catches ``ValueError``
    from :meth:`Processing.process` keeps working; the API answers it with
    ``401 Unauthorized`` instead of ``400 Bad Request``.
    """


class Processing:
    """Class for processing and storing data.

    Args:
        format (str): The format of the data ('csv', 'json', 'sqlite', 'image', or 'xml').
        config (dict): The configuration settings for data processing.
        unittest (bool, optional): If True, the class is being used for unit testing. Default is False.

    Attributes:
        directory (str): The path to storage location.
        format (str): The format of the data ('csv', 'json', 'sqlite', 'image', or 'xml').
        columns (list): List of feature names in the data.
        boundaries (list): List of minimum and maximum boundaries for each feature in the data.
        password (str): The password for data access. Default is None.
        timestamp (bool): Enable timestamp storage for the data collection.
        enable_results (bool): Enable access to the collected data via the API.
        enable_export (bool): Enable collected data export via the API.
        df (pandas.DataFrame): The data for the table formats: after a measurement, the stored row
            (all data only when the file had to be rewritten); after /data or /export, all data.
        key (str): The key to retrieve the image file from the request (for 'image' format).
        allowed_extensions (list): File extensions accepted for uploaded images (for 'image' format).

    Raises:
        ValueError: Invalid format is provided.
    """

    # Image types recognised by their content (file signature), mapped to
    # the file extensions that may be used for them.
    IMAGE_TYPES = {
        'jpeg': ('jpg', 'jpeg'),
        'png': ('png',),
        'gif': ('gif',),
        'bmp': ('bmp',),
        'webp': ('webp',),
        'tiff': ('tif', 'tiff'),
    }

    # Extensions accepted for the 'image' format when 'allowed_extensions'
    # is not set in the configuration.
    DEFAULT_IMAGE_EXTENSIONS = ['jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp', 'tif', 'tiff']

    def __init__(self, format, config, unittest=False):
        # Validate format and configuration, with a clear message for mistakes
        if format not in ['csv', 'json', 'sqlite', 'image', 'xml']:
            raise ValueError(f'Invalid format: {format} (use csv, json, sqlite, xml or image).')
        self.validate_config(config, format)

        # Initialise attributes
        index = 1 if unittest else 2
        self.directory = os.path.join(os.path.dirname(
            os.path.abspath(inspect.stack()[index].filename)), 'data')
        self.format = format
        self.password = None
        self.timestamp = False
        self.enable_results = False
        self.enable_export = False

        if 'password' in config:
            self.password = config['password']

        if format in ['csv', 'json', 'sqlite', 'xml']:
            self.columns = [configuration['name']
                            for configuration in config['data']]
            if 'timestamp' in self.columns:
                raise ValueError(
                    '\"timestamp\" is a reserved keyword and cannot be used as a column name.')
            if 'password' in self.columns:
                raise ValueError(
                    '\"password\" is a reserved keyword and cannot be used as a column name.')
            if format == 'xml':
                for column in self.columns:
                    if not self.valid_xml_name(column):
                        raise ValueError(
                            f'"{column}" cannot be used as a column name with the XML format '
                            '(use letters, digits, "_", "-" or "."; start with a letter or "_"; '
                            'no spaces; must not start with "xml").')
            self.boundaries = [{
                configuration['name']: {
                    key: configuration[key]
                    for key in ['min', 'max']
                    if configuration.get(key) is not None
                }
            } for configuration in config['data'] if configuration.get('min') is not None or configuration.get('max') is not None]

            if 'timestamp' in config:
                # Only the YAML value true enables it (not e.g. the string 'false')
                if config['timestamp'] == True:  # noqa: E712
                    self.timestamp = True

            if 'results' in config:
                # A list of settings (as in the docs) or a plain mapping
                results_settings = config['results']
                if isinstance(results_settings, dict):
                    results_settings = [results_settings]
                for results in results_settings or []:
                    if 'enable' in results:
                        self.enable_results = results['enable']
                    if 'export' in results:
                        self.enable_export = results['export']

            self.df = pd.DataFrame()  # Initialize df attribute

        if format == 'image':
            self.key = config['data'][0]['key']

            allowed = config['data'][0].get(
                'allowed_extensions', self.DEFAULT_IMAGE_EXTENSIONS)
            if (not isinstance(allowed, list) or not allowed
                    or not all(isinstance(ext, str) and ext.strip('. ') for ext in allowed)):
                raise ValueError(
                    '"allowed_extensions" must be a non-empty list of file extensions, '
                    'e.g. [\'jpg\', \'png\'].')
            self.allowed_extensions = [ext.strip().lstrip('.').lower() for ext in allowed]

    @staticmethod
    def validate_config(config, format):
        """Check the configuration and explain any mistake.

        Args:
            config (dict): The configuration (as loaded from YAML).
            format (str): The data format.

        Raises:
            ValueError: The configuration is incomplete or invalid. The
            message says what to change.

        Returns:
            None
        """
        def fail(message):
            raise ValueError(f'Invalid configuration: {message}')

        if config is None:
            fail('the configuration file is empty. Define at least "data", '
                 'e.g. data: [{name: temperature}].')
        if not isinstance(config, dict):
            fail('the configuration must be a set of settings (key: value), '
                 'e.g. data: [{name: temperature}].')

        if 'data' not in config:
            fail('"data" is missing. Define the measurements, e.g. data: [{name: temperature}]'
                 + (', or for images data: [{key: image}].' if format == 'image' else '.'))
        entries = config['data']
        if not isinstance(entries, list) or not entries:
            fail('"data" must be a list with at least one entry, e.g. data: [{name: temperature}].')
        for number, entry in enumerate(entries, start=1):
            if not isinstance(entry, dict):
                fail(f'entry {number} in "data" must be a set of settings, e.g. {{name: temperature}}.')

        if format == 'image':
            key = entries[0].get('key')
            if not isinstance(key, str) or not key.strip():
                fail('the first entry in "data" needs a "key": the name of the file field '
                     'in the upload, e.g. data: [{key: image}].')
            return

        names = []
        for number, entry in enumerate(entries, start=1):
            if 'name' not in entry:
                fail(f'entry {number} in "data" needs a "name", e.g. {{name: temperature}}.')
            name = entry['name']
            if not isinstance(name, str) or not name.strip():
                fail(f'the "name" of entry {number} in "data" must be text '
                     f'(got {name!r}; put it in quotes, e.g. name: \'{name}\').')
            if name in names:
                fail(f'"{name}" is used more than once in "data"; each name must be unique.')
            names.append(name)

            bounds = {}
            for key in ['min', 'max']:
                value = entry.get(key)
                if value is None:
                    continue
                try:
                    if isinstance(value, bool):
                        raise ValueError
                    bounds[key] = float(value)
                except (TypeError, ValueError):
                    fail(f'"{key}" of "{name}" must be a number (got {value!r}).')
            if 'min' in bounds and 'max' in bounds and bounds['min'] > bounds['max']:
                fail(f'"min" of "{name}" ({entry["min"]}) is larger than its "max" ({entry["max"]}).')

        results = config.get('results')
        if results is not None and not (
                isinstance(results, dict)
                or (isinstance(results, list) and all(isinstance(r, dict) for r in results))):
            fail('"results" must be a list of settings, e.g. results: [{enable: true}, {export: true}].')

    @staticmethod
    def valid_xml_name(name):
        """Check whether a column name can be used as an XML element name.

        Args:
            name (str): The column name.

        Returns:
            bool: True if the name is a valid XML element name.
        """
        return (isinstance(name, str)
                and re.fullmatch(r'[A-Za-z_][\w.\-]*', name, flags=re.ASCII) is not None
                and not name.lower().startswith('xml'))

    @classmethod
    def image_type(cls, header):
        """Detect the image type from the first bytes of a file.

        Args:
            header (bytes): The first bytes (at least 12) of the file.

        Returns:
            str or None: One of the keys of ``IMAGE_TYPES``, or None if the
            content is not a recognised image.
        """
        if header.startswith(b'\xff\xd8\xff'):
            return 'jpeg'
        if header.startswith(b'\x89PNG\r\n\x1a\n'):
            return 'png'
        if header[:6] in (b'GIF87a', b'GIF89a'):
            return 'gif'
        if header.startswith(b'BM'):
            return 'bmp'
        if header[:4] == b'RIFF' and header[8:12] == b'WEBP':
            return 'webp'
        if header[:4] in (b'II*\x00', b'MM\x00*'):
            return 'tiff'
        return None

    def check_image(self, file, filename):
        """Check that an uploaded file is an allowed image.

        The extension must be in ``allowed_extensions``. For known image
        types (see ``IMAGE_TYPES``), the content must also match: a script
        renamed to ``.jpg`` is rejected. Extensions without a known
        signature (e.g. ``heic``), if allowed in the configuration, are
        checked by extension only. A file without an extension is accepted
        if its content is an allowed image type, and the matching extension
        is added (some cameras, e.g. ESP32-CAM, send no filename).

        Args:
            file (FileStorage): The uploaded file.
            filename (str): The sanitised filename.

        Raises:
            ValueError: The file is empty, its extension is not allowed, or
            its content does not match an allowed image type.

        Returns:
            str: The filename to store the file under.
        """
        header = file.stream.read(16)
        file.stream.seek(0)
        if not header:
            raise ValueError('The uploaded file is empty.')

        detected = self.image_type(header)
        name, dot, extension = filename.rpartition('.')
        extension = extension.lower() if dot and name else ''

        allowed = ', '.join(self.allowed_extensions)

        # No extension: name the file after its detected content
        if not extension:
            for candidate in self.IMAGE_TYPES.get(detected, ()):
                if candidate in self.allowed_extensions:
                    return f'{filename}.{candidate}'
            raise ValueError(
                f'The uploaded file is not an allowed image (allowed: {allowed}).')

        if extension not in self.allowed_extensions:
            raise ValueError(
                f'File type ".{extension}" is not allowed (allowed: {allowed}).')

        # Known image extension: the content must be of that type
        expected = [kind for kind, extensions in self.IMAGE_TYPES.items()
                    if extension in extensions]
        if expected and detected not in expected:
            raise ValueError(
                f'The content of the uploaded file does not match its extension (.{extension}).')

        return filename

    def parameters(self):
        """Generate URL parameters based on data columns.

        Returns:
            str: URL parameters as a string.
        """
        if self.format != 'image':
            parameters = [f'{column}=' for column in self.columns]
            parameters = '&'.join(parameters)
        return parameters if self.format != 'image' else ''

    def boundary(self, value, boundary, column):
        """Check if the value is within the specified boundary for a column.

        Args:
            value (float): The value to check.
            boundary (dict): A dictionary containing 'min' and/or 'max' boundaries for the column.
            column (str): The name of the column being checked.

        A missing or empty value is not checked and is stored as empty, so a
        device can still send a measurement when one sensor has no reading.

        Raises:
            ValueError: Value is not numeric or is outside the specified boundary.

        Returns:
            float: The original value (within the boundary, or empty).
        """
        if value is None or (isinstance(value, str) and value.strip() == ''):
            return value
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError(
                f'{column} ({value}) must be a number.') from None

        if 'min' in boundary and number < float(boundary['min']):
            raise ValueError(
                f'{column} ({value}) is lower than the specified minimum ({boundary["min"]}).')
        if 'max' in boundary and number > float(boundary['max']):
            raise ValueError(
                f'{column} ({value}) is greater than the specified maximum ({boundary["max"]}).')
        return value

    def xml_values(self, req):
        """Parse an XML request body into a dictionary.

        Each direct child of the root element is one field, e.g.
        ``<data><temperature>21.5</temperature></data>``. The name of the
        root element is not checked.

        Args:
            req (Request): The incoming request object.

        Raises:
            ValueError: The body is not well-formed XML.

        Returns:
            dict: Field names mapped to their text values.
        """
        try:
            root = ET.fromstring(req.data)
        except ET.ParseError as err:
            raise ValueError(f'Invalid XML: {err}.') from None

        return {child.tag: child.text for child in root}

    def request_values(self, req):
        """Extract the submitted values from the request.

        Values are read from a JSON object body, from an XML body (for the
        'xml' format), or otherwise from the query parameters. An XML-format
        request without a body (e.g. ``POST /measure?temperature=21`` from
        an ESP32) is read from the query parameters, as for other formats.

        Args:
            req (Request): The incoming request object.

        Raises:
            ValueError: The body is not a JSON object, or not well-formed XML.

        Returns:
            dict: Field names mapped to their values.
        """
        if req.is_json:
            if not isinstance(req.json, dict):
                raise ValueError('Invalid JSON: the request body must be a JSON object.')
            return req.json

        if self.format == 'xml' and req.data:
            return self.xml_values(req)

        return {column: req.args.get(column, default=None) for column in self.columns}

    def request_passwords(self, req):
        """Collect all passwords supplied with the request.

        A password can be sent in any of the following places:

        - ``Authorization: Bearer <password>`` header,
        - ``X-API-Key: <password>`` header,
        - ``password`` field in a JSON body or ``<password>`` element in an
          XML body,
        - ``password`` query parameter (kept for backward compatibility;
          prefer a header, since URLs are often written to server logs).

        All of them are returned, so a header added by a proxy or API gateway
        does not hide a password sent in another place.

        Args:
            req (Request): The incoming request object.

        Returns:
            list: The supplied passwords (empty if none was given).
        """
        passwords = []

        authorization = req.headers.get('Authorization', '')
        scheme, _, token = authorization.partition(' ')
        if scheme.lower() == 'bearer' and token.strip():
            passwords.append(token.strip())

        api_key = req.headers.get('X-API-Key')
        if api_key:
            passwords.append(api_key)

        if req.is_json:
            if isinstance(req.json, dict) and req.json.get('password') is not None:
                passwords.append(req.json['password'])
        elif self.format == 'xml' and req.data:
            try:
                xml_password = self.xml_values(req).get('password')
            except ValueError:
                xml_password = None
            if xml_password is not None:
                passwords.append(xml_password)

        query_password = req.args.get('password', default=None)
        if query_password is not None:
            passwords.append(query_password)

        return passwords

    def authorised(self, req):
        """Check whether the request carries the configured password.

        The request is accepted if the password matches in any of the places
        listed in :meth:`request_passwords`. Each comparison uses
        :func:`hmac.compare_digest`, which takes the same time regardless of
        where the strings differ, to prevent timing attacks.

        Args:
            req (Request): The incoming request object.

        Returns:
            bool: True if no password is configured or a supplied one matches.
        """
        if not self.password:
            return True

        expected = str(self.password).encode('utf-8')

        # Compare every candidate (no early exit) to keep timing uniform
        matches = [
            hmac.compare_digest(str(supplied).encode('utf-8'), expected)
            for supplied in self.request_passwords(req)
        ]
        return any(matches)

    @contextmanager
    def storage_lock(self, timeout=30):
        """Lock the stored data while it is written or read.

        Uses a lock file next to the data file, so it works between threads
        and between processes (e.g. several gunicorn workers), on Linux,
        macOS and Windows.

        Args:
            timeout (float): Seconds to wait for the lock (Windows only;
                elsewhere the wait is not limited).

        Raises:
            TimeoutError: The lock was not released in time.

        Yields:
            None
        """
        os.makedirs(self.directory, exist_ok=True)
        lock_path = os.path.join(self.directory, f'.data.{self.format}.lock')
        with open(lock_path, 'a+b') as handle:
            if os.name == 'nt':
                import msvcrt
                deadline = time.monotonic() + timeout
                while True:
                    try:
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if time.monotonic() > deadline:
                            raise TimeoutError('The stored data is locked by another request.') from None
                        time.sleep(0.02)
                try:
                    yield
                finally:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(handle, fcntl.LOCK_UN)

    def load(self, path):
        """Read all stored data of a table format.

        Args:
            path (str): Path to the data file.

        Returns:
            pandas.DataFrame: The stored data (empty if there is none).
        """
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            return pd.DataFrame()
        if self.format == 'csv':
            return pd.read_csv(path, sep=',')
        if self.format == 'json':
            return pd.read_json(path, orient='records')
        if self.format == 'xml':
            return pd.read_xml(path)
        if self.format == 'sqlite':
            conn = sqlite3.connect(path)
            try:
                return pd.read_sql_query('SELECT * FROM data', conn)
            finally:
                conn.close()
        raise ValueError(f'Invalid file type: {self.format}')

    def rewrite(self, path, row):
        """Store a row by reading all data and writing the whole file again.

        Used when a file is new, when the stored columns do not include all
        configured columns (e.g. after a column was added to the
        configuration), or when a json or xml file does not look as expected.

        Args:
            path (str): Path to the data file.
            row (pandas.DataFrame): The new row.

        Returns:
            None
        """
        existing = self.load(path)
        if existing.empty and not len(existing.columns):
            existing = pd.DataFrame(columns=self.columns)
        self.df = pd.concat([existing, row], ignore_index=True)

        if self.format == 'csv':
            self.df.to_csv(path, sep=',', index=False)
        elif self.format == 'json':
            self.df.to_json(path, orient='records', indent=4)
        elif self.format == 'xml':
            self.df.to_xml(path, index=False)
        elif self.format == 'sqlite':
            conn = sqlite3.connect(path)
            try:
                self.df.to_sql('data', conn, if_exists='replace', index=False)
            finally:
                conn.close()

    def append_csv(self, path, row):
        """Append a row to the CSV file without reading the stored data.

        Only the header is read. If the file is new or empty, it is created
        with a header. If the header lacks a configured column, the file is
        rewritten once with the new column (see :meth:`rewrite`).

        Args:
            path (str): Path to the CSV file.
            row (pandas.DataFrame): The new row.

        Returns:
            None
        """
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            row.to_csv(path, sep=',', index=False)
            self.df = row.reset_index(drop=True)
            return

        try:
            header = list(pd.read_csv(path, sep=',', nrows=0).columns)
        except (pd.errors.EmptyDataError, pd.errors.ParserError):
            header = []
        if not header or not set(row.columns) <= set(header) or len(set(header)) != len(header):
            self.rewrite(path, row)
            return

        # Same order as the file; stored columns no longer configured stay empty
        row = row.reindex(columns=header)

        # Make sure the new row starts on its own line
        with open(path, 'rb') as f:
            f.seek(-1, os.SEEK_END)
            ends_with_newline = f.read(1) == b'\n'
        if not ends_with_newline:
            with open(path, 'a', newline='') as f:
                f.write(os.linesep)

        row.to_csv(path, sep=',', index=False, header=False, mode='a')
        self.df = row.reset_index(drop=True)

    @staticmethod
    def quote_identifier(name):
        """Quote a column name for use in an SQL statement.

        Args:
            name (str): The column name.

        Returns:
            str: The quoted name.
        """
        return '"' + str(name).replace('"', '""') + '"'

    @staticmethod
    def sqlite_value(value):
        """Convert a value to a type SQLite can store.

        Args:
            value: A value from the request.

        Returns:
            The value as None, int, float, str or bytes.
        """
        if value is None:
            return None
        if isinstance(value, float) and value != value:
            return None
        if isinstance(value, (bool, int, float, str, bytes)):
            return value
        if isinstance(value, (list, dict)):
            return json.dumps(value)
        if pd.isna(value):
            return None
        return str(value)

    def append_sqlite(self, path, row):
        """Insert a row into the SQLite table without reading the stored data.

        If the table is new, it is created. If it lacks a configured column,
        the column is added (``ALTER TABLE``). New columns have no declared
        type, so each value keeps the type it was sent with (a first
        measurement with a missing value does not make the column text).

        Args:
            path (str): Path to the SQLite database.
            row (pandas.DataFrame): The new row.

        Returns:
            None
        """
        conn = sqlite3.connect(path, timeout=30)
        try:
            columns = [info[1] for info in conn.execute('PRAGMA table_info(data)')]
            with conn:
                if not columns:
                    names = ', '.join(self.quote_identifier(c) for c in row.columns)
                    conn.execute(f'CREATE TABLE data ({names})')
                    columns = list(row.columns)
                for column in row.columns:
                    if column not in columns:
                        conn.execute(f'ALTER TABLE data ADD COLUMN {self.quote_identifier(column)}')
                names = ', '.join(self.quote_identifier(c) for c in row.columns)
                marks = ', '.join('?' for _ in row.columns)
                values = [self.sqlite_value(v) for v in row.iloc[0].tolist()]
                conn.execute(f'INSERT INTO data ({names}) VALUES ({marks})', values)
            self.df = row.reset_index(drop=True)
        finally:
            conn.close()

    # Bytes read from the start of a JSON or XML file to find the stored
    # columns, and from its end to find where the next row goes
    HEAD_LIMIT = 1024 * 1024
    TAIL_BYTES = 4096

    def stored_tail(self, path, closing):
        """Find where a new row can be inserted at the end of a JSON or XML file.

        Only the last bytes of the file are read.

        Args:
            path (str): Path to the data file.
            closing (bytes): The closing text of the file (``]`` or ``</data>``).

        Returns:
            tuple or None: The position of ``closing`` and the bytes after it,
            or None if the end of the file does not look as expected.
        """
        size = os.path.getsize(path)
        start = max(0, size - self.TAIL_BYTES)
        with open(path, 'rb') as f:
            f.seek(start)
            tail = f.read()
        position = tail.rfind(closing)
        if position < 0 or tail[position + len(closing):].strip():
            return None
        return start + position, tail[position + len(closing):]

    def json_columns(self, path):
        """Read the column names of a JSON file from its first record.

        Only the start of the file is read.

        Args:
            path (str): Path to the JSON file.

        Returns:
            list or None: The keys of the first record, or None if the file
            does not start with a JSON array of objects.
        """
        decoder = json.JSONDecoder()
        size = 65536
        while True:
            with open(path, 'rb') as f:
                head = f.read(size)
            try:
                text = head.decode('utf-8')
            except UnicodeDecodeError as err:
                # A multi-byte character cut at the end of the chunk
                text = head[:err.start].decode('utf-8', errors='ignore')
            index = len(text) - len(text.lstrip())
            if not text[index:index + 1] == '[':
                return None
            index += 1
            while index < len(text) and text[index].isspace():
                index += 1
            try:
                record, _ = decoder.raw_decode(text, index)
            except json.JSONDecodeError:
                if len(head) < size or size >= self.HEAD_LIMIT:
                    return None
                size *= 4
                continue
            return list(record) if isinstance(record, dict) else None

    def xml_columns(self, path):
        """Read the column names of an XML file from its first row.

        The file is parsed incrementally and only up to the first row.

        Args:
            path (str): Path to the XML file.

        Returns:
            list or None: The element names of the first row, or None if the
            file is not a ``<data>`` element with ``<row>`` elements.
        """
        try:
            with open(path, 'rb') as f:
                depth = 0
                for event, element in ET.iterparse(f, events=('start', 'end')):
                    if event == 'start':
                        if depth == 0 and element.tag != 'data':
                            return None
                        depth += 1
                        continue
                    depth -= 1
                    if depth == 1:
                        return [child.tag for child in element] if element.tag == 'row' else None
        except ET.ParseError:
            return None
        return None

    def append_json(self, path, row):
        """Append a row to the JSON file without reading the stored data.

        The new record is written in the same format as before (as by
        ``DataFrame.to_json(orient='records', indent=4)``) just before the
        closing ``]``, so the file stays a valid JSON array and is the same
        as if it had been written again. Only the first record and the end
        of the file are read. If the file is new, its columns differ, or it
        does not look as expected, it is written again (see :meth:`rewrite`).

        Args:
            path (str): Path to the JSON file.
            row (pandas.DataFrame): The new row.

        Returns:
            None
        """
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            self.rewrite(path, row)
            return

        columns = self.json_columns(path)
        tail = self.stored_tail(path, b']')
        if (columns is None or tail is None or not set(row.columns) <= set(columns)
                or len(set(columns)) != len(columns)):
            self.rewrite(path, row)
            return

        position, after = tail
        with open(path, 'rb') as f:
            f.seek(max(0, position - 64))
            before = f.read(position - max(0, position - 64)).rstrip()
        if not before.endswith(b'}'):
            self.rewrite(path, row)
            return

        row = row.reindex(columns=columns)
        # '[\n' + record + '\n]' for a single row
        record = row.to_json(orient='records', indent=4)[2:-2]
        self.insert_before(path, position, b',\n' + record.encode('utf-8') + b'\n', b']' + after,
                           strip_before=True)
        self.df = row.reset_index(drop=True)

    def append_xml(self, path, row):
        """Append a row to the XML file without reading the stored data.

        The new ``<row>`` is written in the same format as before (as by
        ``DataFrame.to_xml(index=False)``) just before the closing
        ``</data>``, so the file stays valid XML and is the same as if it had
        been written again. Only the first row and the end of the file are
        read. If the file is new, its columns differ, or it does not look as
        expected, it is written again (see :meth:`rewrite`).

        Args:
            path (str): Path to the XML file.
            row (pandas.DataFrame): The new row.

        Returns:
            None
        """
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            self.rewrite(path, row)
            return

        columns = self.xml_columns(path)
        tail = self.stored_tail(path, b'</data>')
        if (columns is None or tail is None or not set(row.columns) <= set(columns)
                or len(set(columns)) != len(columns)):
            self.rewrite(path, row)
            return

        position, after = tail
        with open(path, 'rb') as f:
            f.seek(max(0, position - 64))
            before = f.read(position - max(0, position - 64)).rstrip()
        if not before.endswith(b'</row>'):
            self.rewrite(path, row)
            return

        row = row.reindex(columns=columns)
        text = row.to_xml(index=False)
        block = text[text.index('<data>') + len('<data>\n'):text.rindex('\n</data>')]
        self.insert_before(path, position, b'\n' + block.encode('utf-8') + b'\n', b'</data>' + after,
                           strip_before=True)
        self.df = row.reset_index(drop=True)

    @staticmethod
    def insert_before(path, position, text, ending, strip_before=False):
        """Write ``text`` and ``ending`` at ``position`` of a file.

        Everything from ``position`` on is replaced. With ``strip_before``,
        whitespace just before ``position`` is replaced as well, so the new
        text follows the previous content directly. Line endings in ``text``
        follow the file (``\\r\\n`` if the file uses them).

        Args:
            path (str): Path to the file.
            position (int): Where to write.
            text (bytes): The text to insert.
            ending (bytes): The text that ends the file.
            strip_before (bool): Also replace whitespace before ``position``.

        Returns:
            None
        """
        with open(path, 'r+b') as f:
            start = max(0, position - 64)
            f.seek(start)
            chunk = f.read(position - start)
            if strip_before:
                position = start + len(chunk.rstrip())
            # Use the file's line endings (e.g. \r\n if it was written on Windows)
            if b'\r\n' in chunk:
                text = text.replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')
            f.seek(position)
            f.write(text + ending)
            f.truncate()

    def process(self, req):
        """Process the incoming request and store the data accordingly.

        Args:
            req (Request): The incoming request object.

        Raises:
            UnauthorisedError: The password is missing or wrong.
            ValueError: The submitted data or file is invalid.

        Returns:
            datetime: The moment the request was processed. The same value is
            stored in the ``timestamp`` column (if enabled) and used in the
            image filename (for the 'image' format).
        """
        # Single timestamp for this request, reused for storage and response
        now = datetime.now()

        # Directory preparation
        # exist_ok: several processes may create it at the same time
        os.makedirs(self.directory, exist_ok=True)

        # Password check
        if not self.authorised(req):
            raise UnauthorisedError('Unauthorised access.')

        if self.format in ['csv', 'json', 'sqlite', 'xml']:
            # Define paths
            path = os.path.join(
                self.directory, f'data.{self.format}'
            )

            # Parse data from request (once, before checking the columns)
            values = self.request_values(req)

            data = {}
            for column in self.columns:
                value = values.get(column)

                # Boundary check
                if column in [list(boundaries.keys())[0] for boundaries in self.boundaries]:
                    index = [list(boundaries.keys())[0]
                             for boundaries in self.boundaries].index(column)
                    data[column] = self.boundary(
                        value, self.boundaries[index][column], column)
                else:
                    data[column] = value

            # Convert data to Series (object dtype, so values are stored as
            # sent, e.g. 21 stays 21 instead of becoming 21.0)
            data = pd.Series(data, index=self.columns, dtype=object)

            # Timestamp
            if self.timestamp:
                data['timestamp'] = now.strftime('%Y-%m-%d %H:%M:%S')

            # Store data to device: append the new row instead of rewriting
            # the whole file, so storing takes the same time
            # however much data is stored. Concurrent requests and readers
            # are serialised by a lock.
            row = data.to_frame().T
            with self.storage_lock():
                if self.format == 'csv':
                    self.append_csv(path, row)
                elif self.format == 'sqlite':
                    self.append_sqlite(path, row)
                elif self.format == 'json':
                    self.append_json(path, row)
                else:
                    self.append_xml(path, row)

        if self.format == 'image':
            # Retrieve image from request
            file = req.files.get(self.key)
            if file is None:
                raise ValueError(f'No file was uploaded in the "{self.key}" field.')

            filename = secure_filename(file.filename or '')
            if not filename:
                filename = 'upload'

            # Allowed extension and matching content
            filename = self.check_image(file, filename)

            # Timestamp
            timestamp = now.strftime('%Y-%m-%d_%H%M%S')

            # Build the destination path and verify it stays within the target
            # directory. ``secure_filename`` already prevents traversal; this
            # check is defence in depth in case that behaviour ever changes.
            directory = os.path.abspath(self.directory)
            destination = os.path.abspath(
                os.path.join(directory, f'{timestamp}_{filename}'))
            if os.path.commonpath([directory, destination]) != directory:
                raise ValueError('Invalid file path.')

            # Do not overwrite an image uploaded with the same name in the
            # same second; add a counter instead (e.g. ..._photo_1.jpg)
            base, extension = os.path.splitext(destination)
            counter = 1
            while os.path.exists(destination):
                destination = f'{base}_{counter}{extension}'
                counter += 1

            # Store image to device
            file.save(destination)

        return now

    def empty_table(self):
        """Create an empty table with the stored columns.

        Returns:
            pandas.DataFrame: No rows; the configured columns (and
            ``timestamp`` if enabled).
        """
        columns = list(self.columns) + (['timestamp'] if self.timestamp else [])
        return pd.DataFrame(columns=columns)

    def stored(self, req, enabled, action, verb):
        """Read the stored data for ``/data`` or ``/export``.

        Args:
            req (Request): The incoming request object.
            enabled (bool): Whether the endpoint is enabled in the configuration.
            action (str): ``'Results'`` or ``'Exporting'``, used in messages.
            verb (str): ``'are'`` or ``'is'``, to match ``action``.

        Returns:
            dict: ``{'valid': True, 'data': DataFrame}``, or
            ``{'valid': False, 'code': ..., 'message': ...}`` with code
            403 (not enabled or not supported for the format) or 401
            (missing or wrong password). Without stored data, the table is
            empty (with the configured columns), not an error.
        """
        if not enabled:
            return {'valid': False, 'code': 403,
                    'message': f'{action} {verb} not enabled in your current configuration.'}

        if self.format not in ['csv', 'json', 'sqlite', 'xml']:
            return {'valid': False, 'code': 403,
                    'message': f'{action} {verb} not supported for the chosen file type ({self.format}).'}

        # Password check
        if not self.authorised(req):
            return {'valid': False, 'code': 401, 'message': 'Unauthorised access.'}

        path = os.path.join(self.directory, f'data.{self.format}')

        # Load existing data (empty if the file was removed: do not
        # reuse stale data), locked so a row being written is not read
        with self.storage_lock():
            self.df = self.load(path)

        if self.df.empty and not len(self.df.columns):
            self.df = self.empty_table()

        return {'valid': True, 'data': self.df}

    def data(self, req):
        """Generate results based on the stored data.

        Args:
            req (Request): The incoming request object.

        Returns:
            dict: The results as a dictionary (see :meth:`stored`).
        """
        return self.stored(req, self.enable_results, 'Results', 'are')

    def export(self, req):
        """Export the stored data.

        Args:
            req (Request): The incoming request object.

        Returns:
            dict: The exported data as a dictionary (see :meth:`stored`).
        """
        return self.stored(req, self.enable_export, 'Exporting', 'is')
