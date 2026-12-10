# Try to import httptools, else fallback to urllib.parse
try:
    import httptools
    from httptools.parser import errors
    _has_httptools = True
except ImportError:
    from urllib.parse import urlparse
    _has_httptools = False

from urllib.parse import unquote_to_bytes


cdef class InvalidURL(Exception):
    def __init__(self, str message):
        super().__init__(message)


class InvalidQueryStringError(ValueError):
    """Raised when a query string cannot be parsed using strict rules."""


_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def _validate_percent_escapes(str value):
    cdef int index = 0
    cdef int length = len(value)
    while True:
        index = value.find("%", index)
        if index == -1:
            return
        if (
            index + 3 > length
            or value[index + 1] not in _HEX_DIGITS
            or value[index + 2] not in _HEX_DIGITS
        ):
            raise InvalidQueryStringError(
                f"Invalid percent-escape sequence at position {index} in: {value!r}"
            )
        index += 3


def _unquote_plus_strict(str value) -> str:
    """
    Decodes a query string component: `+` becomes a space and percent-escapes
    are decoded as UTF-8. Unlike `urllib.parse.unquote_plus`, malformed
    percent-escape sequences and invalid UTF-8 are rejected with an error
    instead of being silently kept or replaced.
    """
    if not value or ("%" not in value and "+" not in value):
        return value
    value = value.replace("+", " ")
    if "%" not in value:
        return value
    _validate_percent_escapes(value)
    try:
        return unquote_to_bytes(value).decode("utf-8", "strict")
    except UnicodeDecodeError as decode_error:
        raise InvalidQueryStringError(
            f"Invalid percent-encoded UTF-8 in: {value!r}"
        ) from decode_error


class QueryParams(dict):
    """
    A dictionary of query string parameters, mapping keys to lists of values.

    Keys keep their original case and insertion order, so parsing the same
    query string always yields the same fields in the same order. Lookups
    (`[]`, `get`, `in`) first try an exact match and then fall back to a
    case-insensitive match, so `?Page=1` and `?page=1` are both found.
    """

    @staticmethod
    def _fold(key):
        return key.lower() if isinstance(key, str) else key

    def __getitem__(self, key):
        try:
            return dict.__getitem__(self, key)
        except KeyError:
            folded = self._fold(key)
            for existing_key in self:
                if self._fold(existing_key) == folded:
                    return dict.__getitem__(self, existing_key)
            raise

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default

    def __contains__(self, key):
        if dict.__contains__(self, key):
            return True
        folded = self._fold(key)
        for existing_key in self:
            if self._fold(existing_key) == folded:
                return True
        return False


def parse_query_string(str query) -> QueryParams:
    """
    Parses a URL query string into a `QueryParams` mapping of keys to lists
    of values.

    The parser is strict and deterministic:
    - repeated keys are collected into lists, preserving their order;
    - keys with empty values (`?a=` and `?a`) are kept with an empty string;
    - `+` is decoded as a space and `%XX` escapes as UTF-8;
    - malformed percent-escapes and invalid UTF-8 raise
      `InvalidQueryStringError` instead of being silently discarded.
    """
    cdef dict params = {}
    if query:
        for pair in query.split("&"):
            if not pair:
                continue
            name, _, value = pair.partition("=")
            name = _unquote_plus_strict(name)
            value = _unquote_plus_strict(value)
            if name in params:
                params[name].append(value)
            else:
                params[name] = [value]
    return QueryParams(params)


cdef inline valid_schema(bytes schema):
    if schema and schema != b'https' and schema != b'http':
        raise InvalidURL(f'Expected http or https schema; got instead {schema.decode()}')


cdef class URL:

    def __init__(self, bytes value):
        cdef bytes schema
        cdef object port
        if not value:
            raise InvalidURL("Input empty or null.")
        try:
            # if the value starts with a dot, prepend a slash;
            # urllib.parse urlparse handles those, while httptools raises
            # an exception
            if value and value[0] == 46:
                value = b"/" + value
            if _has_httptools:
                parsed = httptools.parse_url(value)
                schema = parsed.schema
                valid_schema(schema)
                self.value = value or b''
                self.schema = schema
                self.host = parsed.host
                self.port = parsed.port or 0
                self.path = parsed.path
                self.query = parsed.query
                self.fragment = parsed.fragment
                self.is_absolute = parsed.schema is not None
            else:
                # urllib.parse.urlparse expects str, not bytes
                parsed = urlparse(value.decode())
                schema = parsed.scheme.encode() if parsed.scheme else None
                valid_schema(schema)
                self.value = value or b''
                self.schema = schema
                self.host = parsed.hostname.encode() if parsed.hostname else None
                self.port = parsed.port or 0
                self.path = parsed.path.encode() if parsed.path else b''
                self.query = parsed.query.encode() if parsed.query else None
                self.fragment = parsed.fragment.encode() if parsed.fragment else None
                self.is_absolute = bool(parsed.scheme)
        except Exception as exc:
            # Handle both httptools and urllib.parse exceptions
            raise InvalidURL(f'The value cannot be parsed as URL ({value.decode()}): {exc}')

    def __repr__(self):
        return f'<URL {self.value}>'

    def __str__(self):
        return self.value.decode()

    cpdef URL join(self, URL other):
        if other.is_absolute:
            raise ValueError(f'Cannot concatenate to an absolute URL ({self.value} + {other.value})')
        if self.query or self.fragment:
            raise ValueError('Cannot concatenate a URL with query or fragment to another URL portion')
        first_part = self.value
        other_part = other.value
        if first_part and other_part and first_part[-1] == 47 and other_part[0] == 47:
            return URL(first_part[:-1] + other_part)
        return URL(first_part + other_part)

    cpdef URL base_url(self):
        if not self.is_absolute:
            raise ValueError('This URL is relative. Cannot extract a base URL (without path).')
        cdef bytes base_url

        base_url = self.schema + b'://' + self.host

        if self.port != 0:
            if (self.schema == b'http' and self.port != 80) or (self.schema == b'https' and self.port != 443):
                base_url = base_url + b':' + str(self.port).encode()

        return URL(base_url)

    cpdef URL with_host(self, bytes host):
        cdef bytes query, fragment
        if not self.is_absolute:
            raise TypeError("Cannot generate a URL from a partial URL")
        query = b"?" + self.query if self.query else b""
        fragment = b"#" + self.fragment if self.fragment else b""
        return URL(self.schema + b"://" + host + self.path + query + fragment)

    cpdef URL with_query(self, bytes query):
        cdef bytes fragment
        query = b"?" + query if query else b""
        fragment = b"#" + self.fragment if self.fragment else b""
        if self.is_absolute:
            return URL(self.schema + b"://" + self.host + self.path + query + fragment)
        return URL(self.path + query + fragment)

    cpdef URL with_scheme(self, bytes schema):
        valid_schema(schema)

        if not self.is_absolute:
            raise TypeError("Cannot generate a URL from a partial URL")

        return URL(schema + self.value[len(self.schema):])

    def __add__(self, other):
        if isinstance(other, bytes):
            return self.join(URL(other))

        if isinstance(other, URL):
            return self.join(other)
        return NotImplemented

    def __eq__(self, other):
        if isinstance(other, URL):
            return self.value == other.value
        return NotImplemented


cpdef URL build_absolute_url(
    bytes scheme,
    bytes host,
    bytes base_path,
    bytes path
):
    valid_schema(scheme)
    return URL(
        scheme
        + b"://"
        + host
        + (b"/" if base_path else b"") + base_path.lstrip(b"/").rstrip(b"/")
        + (b"/" if path else b"") + path.lstrip(b"/")
    )


cpdef str join_prefix(
    str prefix,
    str path
):
    if not prefix:
        return path

    if not prefix.startswith("/"):
        prefix = "/" + prefix

    if not path:
        return prefix + "/"

    if prefix[-1] == "/" and path[0] == "/":
        return prefix + path[1:]

    if prefix[-1] != "/" and path[0] != "/":
        return prefix + "/" + path

    return prefix + path
