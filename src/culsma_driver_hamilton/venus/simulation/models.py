"""Injected local-model contract; no driver implementation or persistence import."""


class VenusHttpError(OSError):
    """Bounded vendor response facts, independent of the HTTP implementation."""
    def __init__(self, method, endpoint, status, body, truncated=False):
        super().__init__(f'VENUS {method} {endpoint} returned HTTP {status}')
        self.details = {'method': method, 'endpoint': endpoint, 'status': status,
                        'body': body, 'body_truncated': truncated}
