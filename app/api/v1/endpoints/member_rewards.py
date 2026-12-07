from __future__ import annotations

from datetime import datetime, timezone
import secrets
from typing import List, Optional
from uuid import UUID
from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session, joinedload

from app.api.deps import get_current_user, verify_parent_ownership
from app.core.audit import record_activity
from app.core.email import send_golden_ticket_email
from app.core.errors import AppHTTPException, ErrorCode, api_error_responses
from app.db.session import get_db
from app.models.family_member import FamilyMember
from app.models.member_reward import MemberReward
from app.models.reward import Reward
from app.models.task import Task
from app.models.user import User
from app.schemas.family_member import FamilyMemberResponse
from app.schemas.member_reward import (
    MemberRewardCreate,
    MemberRewardDeleteResponse,
    MemberRewardRedeemResponse,
    MemberRewardResponse,
    MemberRewardStateEnum,
    MemberRewardUpdate,
)

router = APIRouter()


def _serialize_member_reward(member_reward: MemberReward) -> MemberRewardResponse:
    """Build MemberRewardResponse resolving live task name and nested family member object."""
    resolved_name_task = member_reward.task.name if member_reward.task is not None else member_reward.name_task
    return MemberRewardResponse(
        id=member_reward.id,
        created_at=member_reward.created_at,
        reward_id=member_reward.reward_id,
        task_id=member_reward.task_id,
        ticket_code=member_reward.ticket_code,
        parent_email=member_reward.parent_email,
        name_reward=member_reward.name_reward,
        name_task=resolved_name_task,
        claimed_value=member_reward.claimed_value,
        state=MemberRewardStateEnum(member_reward.state),
        parent_id=member_reward.parent_id,
        updated_at=member_reward.updated_at,
        member=FamilyMemberResponse.model_validate(member_reward.member),
    )


def _get_loaded_member_reward(db: Session, member_reward_id: int, parent_id: int) -> Optional[MemberReward]:
    return (
        db.query(MemberReward)
        .options(joinedload(MemberReward.member), joinedload(MemberReward.task))
        .filter(
            MemberReward.id == member_reward_id,
            MemberReward.parent_id == parent_id,
        )
        .first()
    )


def _persist_member_reward(
    member_reward_in: MemberRewardCreate,
    db: Session,
    current_user: User,
    *,
    ticket_code: Optional[str] = None,
    activity_action: str = "CLAIM_MEMBER_REWARD",
) -> MemberRewardResponse:
    """Validate parent/member/task/reward ownership, persist MemberReward, and record audit activity."""
    parent_user = verify_parent_ownership(db, member_reward_in.parent_email, current_user)

    member_uuid_str = str(member_reward_in.member_id)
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

    task = (
        db.query(Task)
        .filter(
            Task.id == member_reward_in.task_id,
            Task.parent_id == current_user.id,
        )
        .first()
    )
    if not task:
        raise AppHTTPException(error_code=ErrorCode.TASK_NOT_FOUND)

    resolved_name_reward = member_reward_in.name_reward
    resolved_reward_id = member_reward_in.reward_id

    if resolved_reward_id is not None:
        parent_reward = (
            db.query(Reward)
            .filter(Reward.id == resolved_reward_id, Reward.parent_id == current_user.id)
            .first()
        )
        if not parent_reward:
            raise AppHTTPException(error_code=ErrorCode.REWARD_NOT_FOUND)
        if not resolved_name_reward:
            resolved_name_reward = parent_reward.name

    if not resolved_name_reward:
        raise AppHTTPException(error_code=ErrorCode.REWARD_NAME_OR_ID_REQUIRED)

    member_reward = MemberReward(
        reward_id=resolved_reward_id,
        task_id=task.id,
        ticket_code=ticket_code,
        member_id=member_uuid_str,
        parent_email=parent_user.email_parent,
        name_reward=resolved_name_reward,
        name_task=task.name,
        claimed_value=member_reward_in.claimed_value,
        state=member_reward_in.state.value,
        parent_id=parent_user.id,
    )
    db.add(member_reward)
    db.commit()
    db.refresh(member_reward)

    record_activity(
        db,
        parent_id=current_user.id,
        email_parent=current_user.email_parent,
        member_id=member_reward.member_id,
        action=activity_action,
        entity_type="member_rewards",
        entity_id=member_reward.id,
        details=(
            f"Recompensa reclamada: '{member_reward.name_reward}' "
            f"(task='{task.name}', claimed_value='{member_reward.claimed_value}', state={member_reward.state})"
        ),
    )

    loaded_reward = _get_loaded_member_reward(db, member_reward.id, current_user.id)
    assert loaded_reward is not None
    return _serialize_member_reward(loaded_reward)


def _generate_golden_ticket_code() -> str:
    random_digits = "".join(str(secrets.randbelow(10)) for _ in range(15))
    return f"FHK-{random_digits}"


@router.post(
    "",
    response_model=MemberRewardResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a reward claimed by a family member",
    description=(
        "Registers a reward selected by a family member with initial state `PENDING`. "
        "Requires `task_id` (the completed task from `/api/v1/tasks`) so the backend resolves and returns "
        "`name_task` alongside the nested `member` object. You can also send `reward_id` so the backend "
        "automatically resolves `name_reward` from the parent's `rewards` table, or send `name_reward` directly "
        "(JWT Protected)."
    ),
    responses=api_error_responses(
        ErrorCode.INVALID_OR_EXPIRED_TOKEN,
        ErrorCode.PARENT_EMAIL_NOT_FOUND,
        ErrorCode.PARENT_EMAIL_MISMATCH,
        ErrorCode.FAMILY_MEMBER_NOT_FOUND,
        ErrorCode.TASK_NOT_FOUND,
        ErrorCode.REWARD_NOT_FOUND,
        ErrorCode.REWARD_NAME_OR_ID_REQUIRED,
    ),
)
def create_member_reward(
    member_reward_in: MemberRewardCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MemberRewardResponse:
    return _persist_member_reward(member_reward_in, db, current_user)


@router.post(
    "/redeem",
    response_model=MemberRewardRedeemResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Redeem a completed task for a reward and send Golden Ticket email to parent",
    description=(
        "Exchanges a completed task (`task_id`) for a reward (`reward_id` or `name_reward`), persists it "
        "in `member_rewards` as `PENDING` (pending delivery/payment by the parent) with a generated "
        "15-digit Golden Ticket code (`FHK-...`) and Code128 barcode URL, and sends the Golden Ticket "
        "HTML email to `parent_email` via Resend (JWT Protected)."
    ),
    responses=api_error_responses(
        ErrorCode.INVALID_OR_EXPIRED_TOKEN,
        ErrorCode.PARENT_EMAIL_NOT_FOUND,
        ErrorCode.PARENT_EMAIL_MISMATCH,
        ErrorCode.FAMILY_MEMBER_NOT_FOUND,
        ErrorCode.TASK_NOT_FOUND,
        ErrorCode.REWARD_NOT_FOUND,
        ErrorCode.REWARD_NAME_OR_ID_REQUIRED,
    ),
)
def redeem_task_for_reward(
    member_reward_in: MemberRewardCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MemberRewardRedeemResponse:
    ticket_code = _generate_golden_ticket_code()
    barcode_url = (
        "https://bwipjs-api.metafloor.com/?bcid=code128"
        f"&text={ticket_code}&includetext=false&scale=3&height=10&backgroundcolor=ffffff"
    )
    now = datetime.now(timezone.utc)
    formatted_date = f"{now.strftime('%B')} {now.day}, {now.year} Time: {now.strftime('%H:%M')}"

    persisted_reward = _persist_member_reward(
        member_reward_in,
        db,
        current_user,
        ticket_code=ticket_code,
        activity_action="REDEEM_MEMBER_REWARD",
    )

    email_sent = send_golden_ticket_email(
        to_email=persisted_reward.parent_email,
        recipient_name=persisted_reward.member.member_name,
        task_description=persisted_reward.name_task or "",
        reward_name=persisted_reward.name_reward,
        ticket_code=ticket_code,
        formatted_date=formatted_date,
        barcode_url=barcode_url,
    )

    return MemberRewardRedeemResponse(
        ticket_code=ticket_code,
        formatted_date=formatted_date,
        barcode_url=barcode_url,
        email_sent=email_sent,
        member_reward=persisted_reward,
    )


@router.get(
    "",
    response_model=List[MemberRewardResponse],
    summary="List claimed/collected member rewards",
    description=(
        "Retrieves rewards claimed by family members (including `name_task` and nested `member` object), "
        "with optional filters by `member_id` (UUID) and `state` (`PENDING` or `COLLECTED`) (JWT Protected)."
    ),
    responses=api_error_responses(ErrorCode.INVALID_OR_EXPIRED_TOKEN, ErrorCode.ACCOUNT_INACTIVE),
)
def list_member_rewards(
    member_id: Optional[UUID] = Query(
        default=None,
        description="Optionally filter by a specific family member's UUID",
    ),
    state: Optional[MemberRewardStateEnum] = Query(
        default=None,
        description="Optionally filter by state (`PENDING` or `COLLECTED`)",
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> List[MemberRewardResponse]:
    query = (
        db.query(MemberReward)
        .options(joinedload(MemberReward.member), joinedload(MemberReward.task))
        .filter(MemberReward.parent_id == current_user.id)
    )
    if member_id is not None:
        query = query.filter(MemberReward.member_id == str(member_id))
    if state is not None:
        query = query.filter(MemberReward.state == state.value)
    records = query.order_by(MemberReward.created_at.desc()).all()
    return [_serialize_member_reward(record) for record in records]


@router.patch(
    "/{member_reward_id}",
    response_model=MemberRewardResponse,
    summary="Update claimed reward state (from PENDING to COLLECTED)",
    description=(
        "Allows the parent to change the `state` of a claimed reward (for example, from `PENDING` to "
        "`COLLECTED` once the reward has been delivered to the family member), returning `name_task` "
        "and the nested `member` object (JWT Protected)."
    ),
    responses=api_error_responses(ErrorCode.INVALID_OR_EXPIRED_TOKEN, ErrorCode.MEMBER_REWARD_NOT_FOUND),
)
def update_member_reward_state(
    member_reward_id: int,
    update_in: MemberRewardUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MemberRewardResponse:
    member_reward = _get_loaded_member_reward(db, member_reward_id, current_user.id)
    if not member_reward:
        raise AppHTTPException(error_code=ErrorCode.MEMBER_REWARD_NOT_FOUND)

    member_reward.state = update_in.state.value
    if update_in.claimed_value is not None:
        member_reward.claimed_value = update_in.claimed_value

    member_reward.updated_at = datetime.now(timezone.utc)
    db.add(member_reward)
    db.commit()
    db.refresh(member_reward)

    record_activity(
        db,
        parent_id=current_user.id,
        email_parent=current_user.email_parent,
        member_id=member_reward.member_id,
        action="UPDATE_MEMBER_REWARD_STATE",
        entity_type="member_rewards",
        entity_id=member_reward.id,
        details=f"Estado de recompensa '{member_reward.name_reward}' cambiado a {member_reward.state}",
    )

    loaded_reward = _get_loaded_member_reward(db, member_reward.id, current_user.id)
    assert loaded_reward is not None
    return _serialize_member_reward(loaded_reward)


@router.delete(
    "/{member_reward_id}",
    response_model=MemberRewardDeleteResponse,
    summary="Delete a claimed/collected member reward",
    description=(
        "Permanently deletes a claimed/collected reward by `member_reward_id`, "
        "verifying ownership by the authenticated parent (JWT Protected)."
    ),
    responses=api_error_responses(ErrorCode.INVALID_OR_EXPIRED_TOKEN, ErrorCode.MEMBER_REWARD_NOT_FOUND),
)
def delete_member_reward(
    member_reward_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MemberRewardDeleteResponse:
    member_reward = (
        db.query(MemberReward)
        .filter(
            MemberReward.id == member_reward_id,
            MemberReward.parent_id == current_user.id,
        )
        .first()
    )
    if not member_reward:
        raise AppHTTPException(error_code=ErrorCode.MEMBER_REWARD_NOT_FOUND)

    deleted_member_id = member_reward.member_id
    deleted_reward_name = member_reward.name_reward
    db.delete(member_reward)
    db.commit()

    record_activity(
        db,
        parent_id=current_user.id,
        email_parent=current_user.email_parent,
        member_id=deleted_member_id,
        action="DELETE_MEMBER_REWARD",
        entity_type="member_rewards",
        entity_id=member_reward_id,
        details=f"Recompensa reclamada eliminada: '{deleted_reward_name}'",
    )

    return MemberRewardDeleteResponse(
        message="Recompensa reclamada eliminada correctamente.",
        member_reward_id=member_reward_id,
    )
