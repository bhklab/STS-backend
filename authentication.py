"""
JWT authentication.

How it works:
  1. A user signs up or logs in (routes/user.py) and gets back an
     "access token": a JWT signed with our secret key that says who they are
     and when it expires.
  2. The frontend stores the token and sends it with every request in a
     header:  Authorization: Bearer <token>
  3. Any route that needs a logged-in user adds this parameter:
         current_user: User = Depends(get_current_user)
     get_current_user checks the token's signature and expiry, then loads
     that user from the database. If anything is wrong the request is
     rejected with 401 before the route runs.

Tokens are not stored anywhere on the server. The signature alone proves we
issued them, so no database table is needed.

Environment variables:
  JWT_SECRET_KEY      required: a long random string used to sign tokens.
                      Generate one with:
                      python -c "import secrets; print(secrets.token_urlsafe(48))"
                      Anyone with this key can create valid tokens, so keep it
                      secret, and use a different key for each environment.
  JWT_EXPIRE_MINUTES  optional: how long a token stays valid (default 60).
"""

import os
from datetime import UTC, datetime, timedelta

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from database_session import get_db_session
from models.tables import User

# HS256 signs tokens with one shared secret key. That's the right fit here,
# since this server both creates and checks the tokens.
JWT_ALGORITHM = "HS256"

ACCESS_TOKEN_LIFETIME = timedelta(minutes=int(os.getenv("JWT_EXPIRE_MINUTES", "1440")))

# HS256 needs a key of at least 32 bytes to be secure.
MINIMUM_SECRET_KEY_LENGTH = 32

# Reads the "Authorization: Bearer <token>" header. It also adds the
# "Authorize" button to the /docs page so protected routes can be tried out.
# auto_error=False lets us send our own 401 message when the header is missing.
bearer_scheme = HTTPBearer(auto_error=False)


def get_secret_key() -> str:
    """Read the signing key, refusing to work with a missing or weak one."""
    secret_key = os.getenv("JWT_SECRET_KEY", "")
    if len(secret_key) < MINIMUM_SECRET_KEY_LENGTH:
        raise RuntimeError(
            f"JWT_SECRET_KEY must be set and at least {MINIMUM_SECRET_KEY_LENGTH} "
            "characters long. See authentication.py for how to generate one."
        )
    return secret_key


def create_access_token(email: str) -> str:
    """Make a signed token saying 'this is <email>', valid for a limited time."""
    now = datetime.now(UTC)
    payload = {
        "sub": email,  # "subject": who the token belongs to
        "iat": now,  # "issued at"
        "exp": now + ACCESS_TOKEN_LIFETIME,  # "expires"
    }
    return jwt.encode(payload, get_secret_key(), algorithm=JWT_ALGORITHM)


def reject_request(message: str) -> HTTPException:
    """A 401 error that tells the client to send a Bearer token."""
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=message,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    session=Depends(get_db_session),
) -> User:
    """
    FastAPI dependency: return the logged-in user, or reject the request
    with 401. Add `current_user: User = Depends(get_current_user)` to any
    route that should require login.
    """
    if credentials is None:
        raise reject_request("You need to log in to do this.")

    try:
        payload = jwt.decode(
            credentials.credentials,
            get_secret_key(),
            # Only accept the algorithm we sign with. This stops a forged
            # token from claiming a different (weaker) algorithm.
            algorithms=[JWT_ALGORITHM],
            options={"require": ["sub", "iat", "exp"]},
        )
    except jwt.ExpiredSignatureError:
        raise reject_request("Your session has expired. Please log in again.") from None
    except jwt.InvalidTokenError:
        raise reject_request("Invalid login token. Please log in again.") from None

    # The token is genuine, but the account may have been deleted since.
    user = session.get(User, payload["sub"])
    if user is None:
        raise reject_request("This account no longer exists.")

    return user
