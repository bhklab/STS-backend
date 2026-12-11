"""
User accounts: sign up, log in, and look up the logged-in user.

Signup and login both return an access token (a JWT). The frontend sends it
back on later requests as "Authorization: Bearer <token>". See
authentication.py for how tokens are made and checked.

Passwords are never stored as plain text. We store a scrypt hash instead,
in the form "scrypt$<salt in hex>$<hash in hex>". scrypt comes with Python's
built-in hashlib, so no extra package is needed.
"""

import hashlib
import hmac
import secrets

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.exc import IntegrityError

from authentication import create_access_token, get_current_user
from database_session import get_db_session
from models.tables import User

router = APIRouter(prefix="/user", tags=["User"])

# scrypt settings. These are the commonly recommended values: hashing one
SCRYPT_COST = 2**14  # "n": how much work each hash takes
SCRYPT_BLOCK_SIZE = 8
SCRYPT_PARALLELISM = 1
SALT_BYTES = 16
HASH_BYTES = 64


class SignupRequest(BaseModel):
    email: EmailStr
    firstName: str = Field(min_length=1, max_length=100)
    lastName: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class UserResponse(BaseModel):
    """What we send back about a user. Never includes the password."""

    email: str
    firstName: str
    lastName: str


class AuthResponse(BaseModel):
    """
    Sent back after signup or login. The field names access_token and
    token_type are the standard ones most frontend auth libraries expect.
    """

    access_token: str
    token_type: str = "bearer"
    user: UserResponse


def hash_password(password: str) -> str:
    """Turn a plain password into a salted scrypt hash for storing."""
    # A new random salt per user, so two users with the same password
    # still get different hashes.
    salt = secrets.token_bytes(SALT_BYTES)
    password_hash = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_COST,
        r=SCRYPT_BLOCK_SIZE,
        p=SCRYPT_PARALLELISM,
        dklen=HASH_BYTES,
    )
    return f"scrypt${salt.hex()}${password_hash.hex()}"


def verify_password(password: str, stored_value: str) -> bool:
    """Check a plain password against a value made by hash_password."""
    parts = stored_value.split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        # Not a hash we created, so it can't match.
        return False

    salt = bytes.fromhex(parts[1])
    expected_hash = bytes.fromhex(parts[2])
    password_hash = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_COST,
        r=SCRYPT_BLOCK_SIZE,
        p=SCRYPT_PARALLELISM,
        dklen=len(expected_hash),
    )
    # compare_digest takes the same time whether the hashes match early or
    # late, so response timing gives nothing away.
    return hmac.compare_digest(password_hash, expected_hash)


# Used when the email doesn't exist, so a login for an unknown email takes
# as long as one with a wrong password. Otherwise the response time would
# reveal which emails have accounts.
DUMMY_PASSWORD_HASH = hash_password(secrets.token_hex(16))


def normalize_email(email: str) -> str:
    """Store and look up emails in one form, so 'A@x.com' and 'a@x.com' match."""
    return email.strip().lower()


def to_user_response(user: User) -> UserResponse:
    return UserResponse(
        email=user.email, firstName=user.firstName, lastName=user.lastName
    )


def to_auth_response(user: User) -> AuthResponse:
    """Log the user in: give them a fresh token along with their details."""
    return AuthResponse(
        access_token=create_access_token(user.email),
        user=to_user_response(user),
    )


# Plain "def" (not async) so FastAPI runs these in a thread: hashing and the
# database calls are blocking.
@router.post(
    "/signup",
    summary="Create a new user account and log it in",
    status_code=status.HTTP_201_CREATED,
    response_model=AuthResponse,
)
def signup(request: SignupRequest, session=Depends(get_db_session)):
    email = normalize_email(request.email)

    existing_user = session.get(User, email)
    if existing_user is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )

    new_user = User(
        email=email,
        firstName=request.firstName.strip(),
        lastName=request.lastName.strip(),
        password=hash_password(request.password),
    )
    session.add(new_user)
    try:
        session.commit()
    except IntegrityError:
        # Two signups for the same email arrived at the same moment and the
        # other one was saved first.
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        ) from None

    # Signing up also logs the user in, so they don't have to log in again.
    return to_auth_response(new_user)


@router.post(
    "/login", summary="Log in with email and password", response_model=AuthResponse
)
def login(request: LoginRequest, session=Depends(get_db_session)):
    email = normalize_email(request.email)
    user = session.get(User, email)

    if user is None:
        # Do the same amount of work as a real check (see DUMMY_PASSWORD_HASH).
        verify_password(request.password, DUMMY_PASSWORD_HASH)
        password_is_correct = False
    else:
        password_is_correct = verify_password(request.password, user.password)

    if not password_is_correct:
        # Same message for "no such email" and "wrong password"
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password.",
        )

    return to_auth_response(user)


# An example of a protected route. Requests without a valid token get a 401
# before this function runs. Protect any other route the same way, by adding
# the current_user parameter.
@router.get("/me", summary="Get the logged-in user", response_model=UserResponse)
def get_me(current_user: User = Depends(get_current_user)):
    return to_user_response(current_user)
