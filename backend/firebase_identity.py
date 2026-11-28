"""Verify Firebase ID tokens using Google's public signing certificates.

No service-account private key is required. Cookies and caller-supplied UIDs do
not authorize these endpoints. Revocation is bounded by the ID token lifetime;
this verifier does not perform an administrator account-status lookup.
"""
import threading

import cachecontrol
import requests
from django.conf import settings
from google.auth import exceptions
from google.auth.transport.requests import Request
from google.oauth2.id_token import verify_firebase_token

_local = threading.local()


class VerificationUnavailable(Exception):
    pass


def certificate_request():
    if not hasattr(_local, "request"):
        _local.request = Request(session=cachecontrol.CacheControl(requests.Session()))
    transport = _local.request

    def bounded_request(url, method="GET", body=None, headers=None, **kwargs):
        return transport(url=url, method=method, body=body, headers=headers, timeout=8)
    return bounded_request


def firebase_uid(request):
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer ") or not 32 <= len(header[7:]) <= 8192:
        return None
    try:
        claims = verify_firebase_token(
            header[7:], certificate_request(), audience=settings.FIREBASE_PROJECT_ID,
            clock_skew_in_seconds=5,
        )
        uid = claims.get("sub")
        if claims.get("iss") != "https://securetoken.google.com/" + settings.FIREBASE_PROJECT_ID:
            return None
        if not isinstance(uid, str) or not 1 <= len(uid) <= 128:
            return None
        return uid
    except exceptions.TransportError as error:
        raise VerificationUnavailable from error
    except (ValueError, exceptions.GoogleAuthError):
        return None
