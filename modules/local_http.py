"""HTTP opener for local-only services."""
from __future__ import annotations

from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def build_local_opener():
    return build_opener(ProxyHandler({}), _NoRedirect())
