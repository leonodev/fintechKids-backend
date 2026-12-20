from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import List, Optional, Tuple
from uuid import UUID
from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_premium_user
from app.core.audit import record_activity
from app.core.errors import AppHTTPException, ErrorCode, api_error_responses
from app.db.session import get_db
from app.models.family_member import FamilyMember
from app.models.member_balance import MemberBalance
from app.models.user import User
from app.schemas.member_balance import (
    MemberBalanceCreate,
    MemberBalanceResponse,
    MemberBalanceTransferRequest,
    MemberBalanceTransferResponse,
    MemberBalanceUpdate,
)

router = APIRouter()

_TIME_UNIT_MULTIPLIERS: List[Tuple[Tuple[str, ...], int]] = [
    (("month", "mes", "mois", "mesi"), 720),
    (("week", "seman", "semain", "settim"), 168),
    (("day", "día", "dia", "jour", "giorn"), 24),
    (("hour", "ora", "heur", "ore"), 1),
]


def _parse_hours_from_balance(raw_time: str) -> int:
    """Convert stored balance time strings ('00:00:00', '5 hours', '2 days') into integer hours."""
    text = (raw_time or "").strip().lower()
    if not text:
        return 0
    if ":" in text:
        first_part = text.split(":", 1)[0]
        return int(first_part) if first_part.isdigit() else 0

    digits_match = re.search(r"\d+", text)
    if not digits_match:
        return 0
    value = int(digits_match.group(0))

    for keywords, multiplier in _TIME_UNIT_MULTIPLIERS:
        if any(keyword in text for keyword in keywords):
            return value * multiplier
    return value


def _get_or_init_member_balance(
    db: Session,
    member_uuid_str: str,
    parent_id: int,
    *,
    commit_if_created: bool = True,
) -> MemberBalance:
    """Return existing MemberBalance or initialize a 0-balance record for the family member."""
    balance = (
        db.query(MemberBalance)
        .filter(
            MemberBalance.member_id == member_uuid_str,
            MemberBalance.parent_id == parent_id,
        )
        .first()
    )
    if not balance:
        balance = MemberBalance(
            member_id=member_uuid_str,
            coins_obtained=0,
            time_obtained="00:00:00",
            parent_id=parent_id,
        )
        db.add(balance)
        if commit_if_created:
            db.commit()
            db.refresh(balance)
        else:
            db.flush()
    return balance


@router.post(
    "",
    response_model=MemberBalanceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create / Register a family member's balance",
    description=(
        "Registers the coin (`coins_obtained`) and time (`time_obtained`) balance of a family member "
        "identified by `member_id` (UUID). The `created_at` field is auto-generated in UTC. "
        "If the member already has a registered balance, updates its values and returns the record (JWT Protected)."
    ),
    responses=api_error_responses(ErrorCode.INVALID_OR_EXPIRED_TOKEN, ErrorCode.FAMILY_MEMBER_NOT_FOUND),
)
def create_member_balance(
    balance_in: MemberBalanceCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MemberBalance:
    member_uuid_str = str(balance_in.member_id)

    family_member = (
        db.query(FamilyMember)
        .filter(
            FamilyMember.identification_uuid == member_uuid_str,
            FamilyMember.parent_id == current_user.id,
        )
        .first()
    )
    if not family_member:
        raise AppHTTPException(error_code=ErrorCode.FAMILY_MEMBER_NOT_FOUND)

    existing_balance = (
        db.query(MemberBalance)
        .filter(
            MemberBalance.member_id == member_uuid_str,
            MemberBalance.parent_id == current_user.id,
        )
        .first()
    )
    if existing_balance:
        existing_balance.coins_obtained = balance_in.coins_obtained
        existing_balance.time_obtained = balance_in.time_obtained
        existing_balance.updated_at = datetime.now(timezone.utc)
        db.add(existing_balance)
        db.commit()
        db.refresh(existing_balance)
        return existing_balance

    balance = MemberBalance(
        member_id=member_uuid_str,
        coins_obtained=balance_in.coins_obtained,
        time_obtained=balance_in.time_obtained,
        parent_id=current_user.id,
    )
    db.add(balance)
    db.commit()
    db.refresh(balance)

    record_activity(
        db,
        parent_id=current_user.id,
        email_parent=current_user.email_parent,
        member_id=balance.member_id,
        action="CREATE_MEMBER_BALANCE",
        entity_type="member_balances",
        entity_id=balance.member_id,
        details=f"Balance registrado: coins_obtained={balance.coins_obtained}, time_obtained='{balance.time_obtained}'",
    )
    return balance


@router.get(
    "",
    response_model=List[MemberBalanceResponse],
    summary="List balances of all family members",
    description=(
        "Retrieves the coin and time balances of all family members belonging to the authenticated parent, "
        "with an optional filter by `member_id` (UUID)."
    ),
    responses=api_error_responses(ErrorCode.INVALID_OR_EXPIRED_TOKEN, ErrorCode.ACCOUNT_INACTIVE),
)
def list_member_balances(
    member_id: Optional[UUID] = Query(
        default=None,
        description="Optionally filter by a specific family member's UUID",
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> List[MemberBalance]:
    query = db.query(MemberBalance).filter(MemberBalance.parent_id == current_user.id)
    if member_id is not None:
        query = query.filter(MemberBalance.member_id == str(member_id))
    return query.order_by(MemberBalance.created_at.desc()).all()


@router.get(
    "/{member_id}",
    response_model=MemberBalanceResponse,
    summary="Get the balance of a specific family member",
    description=(
        "Returns the balance object (`coins_obtained` and `time_obtained`) of a specific family member "
        "by `member_id` (`identification_uuid`), validating that it belongs to the authenticated parent's "
        "`email_parent`. If the member exists but has no balance record yet, initializes and returns "
        "a default balance with `0` coins and `00:00:00`."
    ),
    responses=api_error_responses(
        ErrorCode.INVALID_OR_EXPIRED_TOKEN,
        ErrorCode.PARENT_EMAIL_MISMATCH,
        ErrorCode.FAMILY_MEMBER_NOT_FOUND,
    ),
)
def get_member_balance(
    member_id: UUID,
    email_parent: Optional[str] = Query(
        default=None,
        description="Parent email (`email_parent`). Optional since it is also validated automatically from the JWT token.",
        examples=["parent@fhk.app"],
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MemberBalance:
    if email_parent and email_parent.lower() != current_user.email_parent.lower():
        raise AppHTTPException(error_code=ErrorCode.PARENT_EMAIL_MISMATCH)

    member_uuid_str = str(member_id)
    family_member = (
        db.query(FamilyMember)
        .filter(
            FamilyMember.identification_uuid == member_uuid_str,
            FamilyMember.parent_id == current_user.id,
        )
        .first()
    )
    if not family_member:
        raise AppHTTPException(error_code=ErrorCode.FAMILY_MEMBER_NOT_FOUND)

    balance = _get_or_init_member_balance(
        db,
        member_uuid_str,
        current_user.id,
        commit_if_created=True,
    )

    return balance


@router.post(
    "/transfer",
    response_model=MemberBalanceTransferResponse,
    summary="Transfer coins and/or hours between two family members (Premium Plan Only)",
    description=(
        "Atomically transfers `coins` and/or `hours` from `from_member_id` to `to_member_id` within the same family. "
        "Requires the authenticated family account to have an active `premium` subscription plan (`403 PREMIUM_PLAN_REQUIRED` "
        "on `free` accounts) and sufficient balance in the source member (`400 INSUFFICIENT_BALANCE`)."
    ),
    responses=api_error_responses(
        ErrorCode.INVALID_OR_EXPIRED_TOKEN,
        ErrorCode.ACCOUNT_INACTIVE,
        ErrorCode.PREMIUM_PLAN_REQUIRED,
        ErrorCode.SAME_MEMBER_TRANSFER_NOT_ALLOWED,
        ErrorCode.FAMILY_MEMBER_NOT_FOUND,
        ErrorCode.INSUFFICIENT_BALANCE,
    ),
)
def transfer_member_balance(
    transfer_in: MemberBalanceTransferRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_premium_user),
) -> MemberBalanceTransferResponse:
    from_uuid_str = str(transfer_in.from_member_id)
    to_uuid_str = str(transfer_in.to_member_id)

    if from_uuid_str == to_uuid_str:
        raise AppHTTPException(error_code=ErrorCode.SAME_MEMBER_TRANSFER_NOT_ALLOWED)

    members = (
        db.query(FamilyMember)
        .filter(
            FamilyMember.parent_id == current_user.id,
            FamilyMember.identification_uuid.in_([from_uuid_str, to_uuid_str]),
        )
        .all()
    )
    members_by_uuid = {m.identification_uuid: m for m in members}
    if from_uuid_str not in members_by_uuid or to_uuid_str not in members_by_uuid:
        raise AppHTTPException(error_code=ErrorCode.FAMILY_MEMBER_NOT_FOUND)

    from_balance = _get_or_init_member_balance(
        db,
        from_uuid_str,
        current_user.id,
        commit_if_created=False,
    )
    to_balance = _get_or_init_member_balance(
        db,
        to_uuid_str,
        current_user.id,
        commit_if_created=False,
    )

    transfer_coins = transfer_in.coins or 0
    transfer_hours = transfer_in.hours or 0

    if transfer_coins > 0 and from_balance.coins_obtained < transfer_coins:
        raise AppHTTPException(
            error_code=ErrorCode.INSUFFICIENT_BALANCE,
            detail=(
                f"Insufficient coins: source member has {from_balance.coins_obtained} coins, "
                f"tried to transfer {transfer_coins}."
            ),
        )

    from_hours = _parse_hours_from_balance(from_balance.time_obtained)
    if transfer_hours > 0 and from_hours < transfer_hours:
        raise AppHTTPException(
            error_code=ErrorCode.INSUFFICIENT_BALANCE,
            detail=(
                f"Insufficient time balance: source member has {from_hours} hours, "
                f"tried to transfer {transfer_hours}."
            ),
        )

    now_utc = datetime.now(timezone.utc)
    if transfer_coins > 0:
        from_balance.coins_obtained -= transfer_coins
        to_balance.coins_obtained += transfer_coins

    if transfer_hours > 0:
        to_hours = _parse_hours_from_balance(to_balance.time_obtained)
        from_balance.time_obtained = f"{from_hours - transfer_hours} hours"
        to_balance.time_obtained = f"{to_hours + transfer_hours} hours"

    from_balance.updated_at = now_utc
    to_balance.updated_at = now_utc

    db.add(from_balance)
    db.add(to_balance)
    db.commit()
    db.refresh(from_balance)
    db.refresh(to_balance)

    from_name = members_by_uuid[from_uuid_str].member_name
    to_name = members_by_uuid[to_uuid_str].member_name
    record_activity(
        db,
        parent_id=current_user.id,
        email_parent=current_user.email_parent,
        member_id=from_uuid_str,
        action="TRANSFER_MEMBER_BALANCE",
        entity_type="member_balances",
        entity_id=to_uuid_str,
        details=(
            f"Transferencia de '{from_name}' a '{to_name}': "
            f"coins={transfer_coins}, hours={transfer_hours}"
        ),
    )

    return MemberBalanceTransferResponse(
        transferred_coins=transfer_coins,
        transferred_hours=transfer_hours,
        from_balance=MemberBalanceResponse.model_validate(from_balance),
        to_balance=MemberBalanceResponse.model_validate(to_balance),
    )


@router.patch(
    "/{member_id}",
    response_model=MemberBalanceResponse,
    summary="Update a family member's balance by UUID",
    description=(
        "Updates `coins_obtained` and/or `time_obtained` of a family member's balance "
        "identified by `member_id` (UUID) (JWT Protected)."
    ),
    responses=api_error_responses(ErrorCode.INVALID_OR_EXPIRED_TOKEN, ErrorCode.MEMBER_BALANCE_NOT_FOUND),
)
def update_member_balance(
    member_id: UUID,
    balance_in: MemberBalanceUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MemberBalance:
    member_uuid_str = str(member_id)
    balance = (
        db.query(MemberBalance)
        .filter(
            MemberBalance.member_id == member_uuid_str,
            MemberBalance.parent_id == current_user.id,
        )
        .first()
    )
    if not balance:
        raise AppHTTPException(error_code=ErrorCode.MEMBER_BALANCE_NOT_FOUND)

    if balance_in.coins_obtained is not None:
        balance.coins_obtained = balance_in.coins_obtained
    if balance_in.time_obtained is not None:
        balance.time_obtained = balance_in.time_obtained

    balance.updated_at = datetime.now(timezone.utc)
    db.add(balance)
    db.commit()
    db.refresh(balance)

    record_activity(
        db,
        parent_id=current_user.id,
        email_parent=current_user.email_parent,
        member_id=balance.member_id,
        action="UPDATE_MEMBER_BALANCE",
        entity_type="member_balances",
        entity_id=balance.member_id,
        details=f"Balance actualizado: coins_obtained={balance.coins_obtained}, time_obtained='{balance.time_obtained}'",
    )
    return balance
