"""Operator/reviewer roles and non-loopback bind policy (HD-02, SE-01)."""

import hmac
import os
import re
import secrets
from pathlib import Path

LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def load_token(root: Path, name: str) -> str:
    """Return the 0600 token file `name` under root, generating it once."""
    path = Path(root) / name
    if not path.exists():
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "w") as stream:
                stream.write(secrets.token_urlsafe(32))
    return path.read_text().strip()


def bearer_matches(authorization, token) -> bool:
    """Constant-time bearer check; bytes so non-ASCII headers fail closed instead of raising."""
    return bool(authorization) and hmac.compare_digest(
        authorization.encode("utf-8", "surrogateescape"), ("Bearer " + token).encode()
    )


def role_for(authorization, operator_token, reviewer_token):
    """Constant-time role lookup: 'operator', 'reviewer' or None."""
    if not authorization:
        return None
    if bearer_matches(authorization, operator_token):
        return "operator"
    if reviewer_token and bearer_matches(authorization, reviewer_token):
        return "reviewer"
    return None


REVIEWER_WRITE = re.compile(
    r"^/api/v1/(reviews/[A-Za-z0-9_-]+/(claim|decision)|calibration/policies/[0-9a-f]{64}/approve)$"
)


def reviewer_may(method: str, path: str = "") -> bool:
    """Reviewers are read-only except recording their own review decisions and policy approvals."""
    return method in {"GET", "HEAD"} or (method == "POST" and REVIEWER_WRITE.fullmatch(path) is not None)


def restrict_bundle(bundle: dict) -> dict:
    """Reviewer copy of a bundle: raw audio bytes withheld, everything else as sealed.

    The manifest, its hash and its signature are left untouched, so the copy still verifies offline
    (``verify_bundle`` accepts an artifact marked ``withheld_for_role`` whose hash the signed manifest lists, and
    reports it as withheld rather than checked). The role view is described outside the manifest."""
    restricted = dict(bundle)
    restricted["artifacts"] = [
        {**a, "data_hex": None, "available": False, "withheld_for_role": "reviewer"}
        for a in bundle.get("artifacts", [])
    ]
    restricted["role_view"] = {"role": "reviewer", "export_type": "reviewer_restricted", "withheld": ["artifact_bytes"]}
    return restricted


def tls_options(host: str, environ=os.environ) -> dict:
    """uvicorn TLS kwargs; refuse non-loopback binds without TLS.

    A container that binds 0.0.0.0 but is published on host loopback only may set
    HARNESS_PUBLISHED_LOOPBACK_ONLY=1 to assert the exposure is loopback.
    """
    cert, key = environ.get("HARNESS_TLS_CERT"), environ.get("HARNESS_TLS_KEY")
    if cert and key:
        for path in (cert, key):
            if not Path(path).is_file():
                raise RuntimeError("TLS_FILE_MISSING: " + path)
        return {"ssl_certfile": cert, "ssl_keyfile": key}
    if host in LOOPBACK or environ.get("HARNESS_PUBLISHED_LOOPBACK_ONLY") == "1":
        return {}
    raise RuntimeError(
        "TLS_REQUIRED: non-loopback HARNESS_BIND needs HARNESS_TLS_CERT and HARNESS_TLS_KEY"
    )
