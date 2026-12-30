import asyncio
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import List, Optional

import bcrypt
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Request,
    Response,
    status,
)
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models import User
from app.schemas import Token, UserCreate, UserResponse, UserUpdate, UserUpdateResponse
from app.tokens import create_access_token, identity_from_token

logger = logging.getLogger(__name__)

router = APIRouter()

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/users/login", auto_error=False)

# Re-exported: token minting lives in app.tokens now, but this has long been
# its import site for callers and tests.
__all__ = ["create_access_token", "get_current_user", "require_current_user"]

# bcrypt only inspects the first 72 bytes of input and bcrypt>=4.1 raises
# (rather than silently truncating) on longer input. We use the `bcrypt`
# library directly because passlib 1.7.4 (last released 2020) is incompatible
# with bcrypt 5.x — it can't read the version and mis-handles the backend.
_BCRYPT_MAX_BYTES = 72


def _truncate_password(password: str) -> bytes:
    """Encode to UTF-8 and cap at bcrypt's 72-byte limit (boundary-safe)."""
    encoded = password.encode("utf-8")
    if len(encoded) <= _BCRYPT_MAX_BYTES:
        return encoded
    # Truncate without splitting a multi-byte character mid-sequence.
    return encoded[:_BCRYPT_MAX_BYTES].decode("utf-8", "ignore").encode("utf-8")


# Placeholder address given to guest rows (the column is NOT NULL and unique).
_GUEST_EMAIL_DOMAIN = "@guests.example.com"

# How stale a guest's "last seen" may get before a request refreshes it. Far
# finer than the retention period it is compared with, and it keeps an active
# guest to one extra write per interval instead of one per request.
_GUEST_SEEN_INTERVAL = timedelta(minutes=15)

# bcrypt is deliberately slow, and on the event loop it froze every live
# conversation for as long as it ran. Threads of its own, and few of them, so
# that a flood of sign-ins queues here rather than occupying the shared pool
# that speech synthesis and file I/O depend on.
_password_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="bcrypt")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    if not plain_password or not hashed_password:
        return False
    try:
        return bcrypt.checkpw(_truncate_password(plain_password), hashed_password.encode("utf-8"))
    except (ValueError, TypeError):
        # Malformed hash (e.g. the empty-hash demo user) — treat as no match.
        return False


def get_password_hash(password: str) -> str:
    return bcrypt.hashpw(_truncate_password(password), bcrypt.gensalt()).decode("utf-8")


async def verify_password_async(plain_password: str, hashed_password: str) -> bool:
    return await asyncio.get_running_loop().run_in_executor(
        _password_pool, verify_password, plain_password, hashed_password
    )


async def get_password_hash_async(password: str) -> str:
    return await asyncio.get_running_loop().run_in_executor(
        _password_pool, get_password_hash, password
    )


def _sign_in(response: Response, user: User) -> str:
    """Issue a token for `user`, set it as the auth cookie, and return it."""
    hours = settings.guest_token_hours if user.is_guest else settings.JWT_EXPIRATION_HOURS
    token = create_access_token(
        data={"sub": user.id, "ver": user.token_version},
        expires_delta=timedelta(hours=hours),
    )
    _set_auth_cookie(response, token, max_age=hours * 3600)
    return token


async def _close_sockets(user_id: str) -> None:
    """
    Drop the user's open WebSockets, which were authenticated by a token that
    no longer counts. The close code is a retryable one: whoever holds a
    current token is back within a second, anyone else is refused.
    """
    from app.websocket import WS_CLOSE_REAUTHENTICATE, websocket_manager

    await websocket_manager.close_user(user_id, WS_CLOSE_REAUTHENTICATE)


def _set_auth_cookie(response: Response, token: str, max_age: int) -> None:
    """Store the JWT in an httpOnly cookie so JS can't read it (XSS-safe)."""
    response.set_cookie(
        key=settings.AUTH_COOKIE_NAME,
        value=token,
        max_age=max_age,
        httponly=True,
        secure=settings.AUTH_COOKIE_SECURE,
        samesite=settings.AUTH_COOKIE_SAMESITE,
        domain=settings.AUTH_COOKIE_DOMAIN,
        path="/",
    )


def _clear_auth_cookie(response: Response) -> None:
    response.delete_cookie(
        key=settings.AUTH_COOKIE_NAME,
        domain=settings.AUTH_COOKIE_DOMAIN,
        path="/",
    )


async def get_current_user(
    request: Request,
    token: Optional[str] = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> Optional[User]:
    """
    Resolve the current user from (in priority order):
      1. the `Authorization: Bearer` header (API clients, cross-origin)
      2. the httpOnly auth cookie (browser sessions — XSS-safe)
    Returns None when neither yields a valid, known user, or when the token
    predates the user's last password change.
    """
    if token is None:
        token = request.cookies.get(settings.AUTH_COOKIE_NAME)
    if token is None:
        return None
    identity = identity_from_token(token)
    if identity is None:
        return None

    result = await db.execute(select(User).where(User.id == identity.user_id))
    user = result.scalar_one_or_none()
    if user is None or user.token_version != identity.version:
        return None
    return user


async def _note_guest_activity(user: User, db: AsyncSession) -> None:
    """
    Record that a guest is still here, for the retention sweep.

    Rows a guest creates do not tell the whole story: someone who only
    replays an old conversation, or manages voices, leaves none behind and
    used to be deleted while using the app.
    """
    now = datetime.now(timezone.utc)
    seen = user.updated_at or user.created_at
    if seen is not None:
        if seen.tzinfo is None:  # SQLite drops the offset
            seen = seen.replace(tzinfo=timezone.utc)
        if now - seen < _GUEST_SEEN_INTERVAL:
            return
    await db.execute(
        update(User)
        .where(User.id == user.id)
        .values(updated_at=now)
        .execution_options(synchronize_session=False)
    )
    await db.commit()


async def require_current_user(
    user: Optional[User] = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Require an authenticated user"""
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Inactive user")
    if user.is_guest:
        await _note_guest_activity(user, db)
    return user


@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def register_user(user_data: UserCreate, db: AsyncSession = Depends(get_db)):
    """Register a new user"""
    try:
        # Check if email already exists
        result = await db.execute(select(User).where(User.email == user_data.email))
        if result.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="Email already registered"
            )

        # Check if username already exists
        result = await db.execute(select(User).where(User.username == user_data.username))
        if result.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="Username already taken"
            )

        await db.commit()  # give the connection back before hashing
        hashed_password = await get_password_hash_async(user_data.password)

        user = User(
            email=user_data.email,
            username=user_data.username,
            full_name=user_data.full_name,
            hashed_password=hashed_password,
        )

        db.add(user)
        await db.commit()
        await db.refresh(user)

        logger.info(f"User registered: {user.id}")
        return user

    except HTTPException:
        raise
    except IntegrityError:
        # The same registration sent twice at once: both passed the checks
        # above, and the unique index let only one of them through.
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Email or username already registered"
        )
    except Exception as e:
        logger.error(f"Failed to register user: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to register user"
        )


@router.post("/login", response_model=Token)
async def login(
    response: Response,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: AsyncSession = Depends(get_db),
):
    """
    Authenticate and issue a JWT. The token is BOTH returned in the body
    (for API clients) AND set as an httpOnly cookie (for browser sessions —
    not readable by JS, so XSS can't steal it).
    """
    try:
        # Registration lower-cases the address before storing it, so the
        # lookup has to match — otherwise typing your email back with the
        # capitalisation you signed up with would fail to find the account.
        email = form_data.username.strip().lower()
        result = await db.execute(select(User).where(User.email == email))
        user = result.scalar_one_or_none()
        await db.commit()  # give the connection back before hashing

        # Reject empty passwords explicitly — the demo user is seeded with an
        # empty hash and would otherwise become a passwordless backdoor.
        if (
            not form_data.password
            or not user
            or not user.hashed_password
            or not await verify_password_async(form_data.password, user.hashed_password)
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Incorrect email or password",
                headers={"WWW-Authenticate": "Bearer"},
            )

        if not user.is_active:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Inactive user")

        access_token = _sign_in(response, user)
        return Token(access_token=access_token, token_type="bearer")

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Login failed: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Login failed"
        )


@router.post("/guest", response_model=Token, status_code=status.HTTP_201_CREATED)
async def create_guest(response: Response, db: AsyncSession = Depends(get_db)):
    """
    Mint a throwaway account for "Continue as Guest" and return its JWT.

    Guests get a real (if anonymous) user row rather than sharing one global
    account. That is what makes the UI's promise true: every ownership check
    in the API compares against this row, so one guest can never see
    another's avatars, sessions or transcripts.

    The row carries an unusable password hash, so the account can only ever
    be reached through the token issued here — there is no password to guess
    and no way to log into it later. Guests are reaped by the
    `cleanup_guest_accounts` task once idle past GUEST_RETENTION_HOURS.
    """
    if not settings.GUEST_ACCOUNTS_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Guest access is disabled on this deployment",
        )

    # Collision-proof identifiers: the `guest-` prefix is what the reaper and
    # the UI both key off, and the uuid4 suffix keeps email/username unique.
    marker = uuid.uuid4().hex
    user = User(
        id=f"guest-{marker}",
        email=f"guest-{marker}{_GUEST_EMAIL_DOMAIN}",
        username=f"guest-{marker[:12]}",
        full_name="Guest",
        # "*" is not a valid bcrypt hash, so verify_password can never match
        # it — the account is unreachable via /login by construction.
        hashed_password="*",
        is_guest=True,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)

    access_token = _sign_in(response, user)
    logger.info(f"Guest account created: {user.id}")
    return Token(access_token=access_token, token_type="bearer")


@router.post("/refresh", response_model=Token)
async def refresh_guest(response: Response, user: User = Depends(require_current_user)):
    """
    Renew a guest's token and cookie for the same account.

    A guest has no password to come back with, so an expired token lost them
    everything however recently they had been here. Guests only: for an
    account that can sign in again, renewal would just let a stolen token be
    kept alive forever.
    """
    if not user.is_guest:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Only guest sessions can be refreshed"
        )
    if not settings.GUEST_ACCOUNTS_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Guest access is disabled on this deployment",
        )
    return Token(access_token=_sign_in(response, user), token_type="bearer")


@router.post("/logout")
async def logout(response: Response):
    """Clear the auth cookie. Stateless JWTs can't be server-revoked, so this
    just removes the browser's cookie; bearer-token clients simply drop theirs."""
    _clear_auth_cookie(response)
    return {"detail": "Logged out"}


@router.get("/me", response_model=UserResponse)
async def get_current_user_profile(user: User = Depends(require_current_user)):
    """Get current user profile"""
    return user


@router.put("/me", response_model=UserUpdateResponse)
async def update_current_user(
    update_data: UserUpdate,
    response: Response,
    background_tasks: BackgroundTasks,
    user: User = Depends(require_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Update current user profile.

    A new password signs out every other session. The caller stays signed in
    through the replacement token in the response (and the cookie).
    """
    try:
        # Forms resend the address they were loaded with; only a real change
        # counts as one.
        email_changes = update_data.email is not None and (update_data.email != user.email.lower())
        password_changes = update_data.password is not None

        # Changing a password needs the current one. Without it, anyone
        # holding a live session — a borrowed laptop, a stolen cookie — could
        # set a new password and take the account for good. The email is the
        # sign-in name, so changing it takes the account just as surely.
        # Guests are exempt: they have no password, and setting one is how
        # they keep their data.
        if not user.is_guest and (email_changes or password_changes):
            await db.commit()  # give the connection back before hashing
            if not (
                update_data.current_password
                and await verify_password_async(update_data.current_password, user.hashed_password)
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Current password is incorrect",
                )

        # A guest who now has both an email and a password is a real account.
        # Left flagged as a guest it was still swept by the retention task:
        # the user "signed up", and 48 idle hours later the account and
        # everything in it were deleted.
        #
        # "Has an email" means one they supplied. Every guest row already
        # carries a placeholder address, so checking only that the column is
        # non-empty promoted a guest on a password alone — to a permanent
        # account nobody could ever sign in to, since sign-in is by email.
        promotes_guest = user.is_guest and password_changes
        if promotes_guest and (update_data.email or user.email).endswith(_GUEST_EMAIL_DOMAIN):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="An email is required to create an account",
            )

        new_hash = None
        if update_data.password is not None:
            await db.commit()
            new_hash = await get_password_hash_async(update_data.password)

        if update_data.email is not None:
            result = await db.execute(
                select(User).where(User.email == update_data.email, User.id != user.id)
            )
            if result.scalar_one_or_none():
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT, detail="Email already registered"
                )

        if update_data.username is not None:
            result = await db.execute(
                select(User).where(User.username == update_data.username, User.id != user.id)
            )
            if result.scalar_one_or_none():
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT, detail="Username already taken"
                )

        # Nothing on the row changes until every check has passed: the commits
        # above would otherwise save half of a refused update.
        if update_data.email is not None:
            user.email = update_data.email
        if update_data.username is not None:
            user.username = update_data.username
        if update_data.full_name is not None:
            user.full_name = update_data.full_name
        if new_hash is not None:
            user.hashed_password = new_hash
            # Counted in the database, so two simultaneous changes cannot
            # both land on the same version.
            user.token_version = User.token_version + 1
        if promotes_guest:
            user.is_guest = False

        await db.commit()
        await db.refresh(user)

        body = UserUpdateResponse.model_validate(user)
        if new_hash is not None:
            body.access_token = _sign_in(response, user)
            await db.commit()  # closing the sockets below can take seconds
            # After the response, so the caller's own tabs reconnect with the
            # new token rather than be told the old one is no good.
            background_tasks.add_task(_close_sockets, user.id)

        logger.info(f"User updated: {user.id}")
        return body

    except HTTPException:
        raise
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Email or username already registered"
        )
    except Exception as e:
        logger.error(f"Failed to update user: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to update user"
        )


@router.get("/", response_model=List[UserResponse])
async def list_users(
    skip: int = 0,
    limit: int = 100,
    current_user: User = Depends(require_current_user),
    db: AsyncSession = Depends(get_db),
):
    """List all users — superuser only"""
    if not current_user.is_superuser:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized")
    try:
        result = await db.execute(select(User).offset(skip).limit(min(limit, 200)))
        return result.scalars().all()

    except Exception as e:
        logger.error(f"Failed to list users: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to list users"
        )


@router.get("/{user_id}", response_model=UserResponse)
async def get_user(
    user_id: str,
    current_user: User = Depends(require_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get user by ID — own profile or superuser only"""
    if str(current_user.id) != user_id and not current_user.is_superuser:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized")
    try:
        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()

        if not user:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

        return user

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get user: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to get user"
        )
