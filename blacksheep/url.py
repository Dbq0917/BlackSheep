from urllib.parse import unquote_to_bytes, urlparse


class InvalidURL(Exception):
    def __init__(self, message: str):
        super().__init__(message)


class InvalidQueryStringError(ValueError):
    """Raised when a query string cannot be parsed using strict rules."""


_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def _validate_percent_escapes(value: str) -> None:
    index = 0
    length = len(value)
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


def _unquote_plus_strict(value: str) -> str:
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
    def _fold(key) -> str:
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


def parse_query_string(query: str) -> QueryParams:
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
    params: dict[str, list[str]] = {}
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


def valid_schema(schema: str) -> None:
    if schema and schema != "https" and schema != "http":
        raise InvalidURL(f"Expected http or https schema; got instead {schema}")


class URL:
    def __init__(self, value: bytes):
        if not value:
            raise InvalidURL("Input empty or null.")
        try:
            if value and value[0] == 46:  # ord('.') == 46
                value = b"/" + value
            s = value.decode()
            parsed = urlparse(s)
        except Exception:
            raise InvalidURL(f"The value cannot be parsed as URL ({value.decode()})")
        schema = parsed.scheme
        valid_schema(schema)
        self.value = value or b""
        self.schema = schema.encode() if schema else None
        self.host = parsed.hostname.encode() if parsed.hostname else None
        self.port = parsed.port or 0
        self.path = parsed.path.encode() or b""
        self.query = parsed.query.encode() if parsed.query else None
        self.fragment = parsed.fragment.encode() if parsed.fragment else None
        self.is_absolute = bool(parsed.scheme)

    def __repr__(self) -> str:
        return f"<URL {self.value!r}>"

    def __str__(self) -> str:
        return self.value.decode()

    def join(self, other: "URL") -> "URL":
        if isinstance(other, bytes):
            other = URL(other)
        if other.is_absolute:
            raise ValueError(
                f"Cannot concatenate to an absolute URL ({self.value!r} + {other.value!r})"
            )
        if self.query or self.fragment:
            raise ValueError(
                "Cannot concatenate a URL with query or fragment to another URL portion"
            )
        first_part = self.value
        other_part = other.value
        if first_part and other_part and first_part[-1] == 47 and other_part[0] == 47:
            return URL(first_part[:-1] + other_part)
        return URL(first_part + other_part)

    def base_url(self) -> "URL":
        if not self.is_absolute:
            raise ValueError(
                "This URL is relative. Cannot extract a base URL (without path)."
            )
        base_url = f"{self.schema.decode()}://{self.host.decode()}"  # type: ignore
        if self.port != 0:
            if (self.schema == b"http" and self.port != 80) or (
                self.schema == b"https" and self.port != 443
            ):
                base_url = f"{base_url}:{self.port}"
        return URL(base_url.encode())

    def with_host(self, host: bytes) -> "URL":
        if not self.is_absolute:
            raise TypeError("Cannot generate a URL from a partial URL")
        query = b"?" + self.query if self.query else b""
        fragment = b"#" + self.fragment if self.fragment else b""
        url = f"{self.schema!r}://{host.decode()}{self.path!r}{query.decode()}{fragment.decode()}"
        return URL(url.encode())

    def with_query(self, query: bytes) -> "URL":
        query = b"?" + query if query else b""
        fragment = b"#" + self.fragment if self.fragment else b""
        if self.is_absolute:
            url = f"{self.schema!r}://{self.host!r}{self.path!r}{query.decode()}{fragment.decode()}"
            return URL(url.encode())
        url = f"{self.path!r}{query.decode()}{fragment.decode()}"
        return URL(url.encode())

    def with_scheme(self, schema: bytes) -> "URL":
        s = self.value.decode()
        if isinstance(schema, bytes):
            schema_str = schema.decode()
        else:
            schema_str = schema
        idx = s.find("://")
        if idx == -1:
            raise InvalidURL("Malformed URL for scheme replacement")
        # Ensure s is str, schema_str is str
        new_url = str(schema_str) + str(s[idx:])
        return URL(new_url.encode())

    def __add__(self, other: "URL | bytes") -> "URL":
        if isinstance(other, bytes):
            return self.join(URL(other))
        if isinstance(other, URL):
            return self.join(other)
        return NotImplemented

    def __eq__(self, other) -> bool:
        if isinstance(other, URL):
            return self.value == other.value
        return NotImplemented


def build_absolute_url(
    scheme: bytes | str | bytearray | memoryview,
    host: bytes,
    base_path: bytes,
    path: bytes,
):
    scheme_str: str
    if isinstance(scheme, (bytes, bytearray, memoryview)):
        scheme_str = bytes(scheme).decode()
    else:
        scheme_str = scheme
    valid_schema(scheme_str)
    url = (
        str(scheme_str)
        + "://"
        + host.decode()
        + ("/" if base_path else "")
        + base_path.lstrip(b"/").rstrip(b"/").decode()
        + ("/" if path else "")
        + path.lstrip(b"/").decode()
    )
    return URL(url.encode())


def join_prefix(prefix: str, path: str) -> str:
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
