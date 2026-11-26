"""Bounded transport to the installed local official VENUS WebAPI."""
import json
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from ..simulation.models import VenusHttpError


class NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        return None


class VenusLocalApiAdapter:
    max_error_bytes = 16 * 1024

    def __init__(self, timeout=5):
        self.timeout = timeout
        self.opener = build_opener(ProxyHandler({}), NoRedirectHandler())

    def exchange(self, port, method, endpoint, body=None):
        if (type(port) is not int or not 1 <= port <= 65535 or (method, endpoint) not in
                {('GET', 'run-state'), ('POST', 'analyze'), ('PUT', 'load'), ('POST', 'start')}):
            raise ValueError('Unsupported local vendor API operation')
        payload = json.dumps(body).encode() if body is not None else None
        request = Request(f'http://127.0.0.1:{port}/api/v1/vector/execution/{endpoint}',
                          data=payload, method=method, headers={'Content-Type': 'application/json'})
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                content = response.read(1024 * 1024 + 1)
        except HTTPError as error:
            with error:
                content = error.read(self.max_error_bytes + 1)
            raise VenusHttpError(method, endpoint, error.code,
                content[:self.max_error_bytes].decode('utf-8', errors='replace'),
                len(content) > self.max_error_bytes) from error
        if len(content) > 1024 * 1024:
            raise ValueError('Vendor response too large')
        return json.loads(content)
