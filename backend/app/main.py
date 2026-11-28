import csv
import io
from datetime import datetime, timedelta, timezone

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import Response
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session
from sqlalchemy import select,update
from app.database import get_db
from app.models import Approval, AuditLog, Employee, User
from app.schemas import (
    ApprovalResponse,
    AuditLogResponse,
    EmployeeResponse,
    ExportApprovalRequest,
    ExportRequest,
    RoleChangeApprovalRequest,
    RoleChangeRequest,
    TokenResponse,
    UserResponse,
    TransactionVerifyRequest,
    TransactionVerifyResponse
)
from app.security import (
    DUMMY_HASH,
    create_access_token,
    get_current_user,
    require_admin,
    verify_password,
)

app = FastAPI(title="IntentLock 실습 서비스")
APPROVAL_TTL_MINUTES = 5


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def validate_approval(
    db: Session,
    approval_id: int,
    current_user: User,
    action: str,
    expected_payload: dict,
) -> Approval:
    approval = db.scalar(
        select(Approval)
        .where(Approval.id == approval_id)
        .with_for_update()
    )

    if approval is None:
        raise HTTPException(status_code=404, detail="승인을 찾을 수 없습니다.")

    if approval.actor_user_id != current_user.id:
        raise HTTPException(status_code=403, detail="다른 사용자의 승인입니다.")

    if approval.action != action or approval.payload != expected_payload:
        raise HTTPException(status_code=409, detail="승인 내용이 요청과 일치하지 않습니다.")

    if approval.consumed_at is not None:
        raise HTTPException(status_code=409, detail="이미 사용된 승인입니다.")

    expires_at = approval.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    if utc_now() >= expires_at:
        raise HTTPException(status_code=410, detail="승인이 만료되었습니다.")

    return approval

def consume_approval_once(
    db: Session,
    approval: Approval,
    current_user: User,
    action: str,
) -> None:
    now = utc_now()

    # 아직 사용되지 않았고, 만료되지 않은 승인만 선점한다.
    result = db.execute(
        update(Approval)
        .where(
            Approval.id == approval.id,
            Approval.actor_user_id == current_user.id,
            Approval.action == action,
            Approval.consumed_at.is_(None),
            Approval.expires_at > now,
        )
        .values(consumed_at=now)
        .execution_options(synchronize_session=False)
    )

    # 승인 소비에 성공한 요청은 하나여야 한다.
    if result.rowcount == 1:
        return

    # 선점에 실패했다면 현재 DB 상태를 다시 확인한다.
    latest = db.execute(
        select(
            Approval.consumed_at,
            Approval.expires_at,
        ).where(Approval.id == approval.id)
    ).one_or_none()

    if latest is None:
        raise HTTPException(
            status_code=404,
            detail="승인을 찾을 수 없습니다.",
        )

    consumed_at, expires_at = latest

    if consumed_at is not None:
        raise HTTPException(
            status_code=409,
            detail="이미 사용된 승인입니다.",
        )

    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    if utc_now() >= expires_at:
        raise HTTPException(
            status_code=410,
            detail="승인이 만료되었습니다.",
        )

    raise HTTPException(
        status_code=409,
        detail="승인이 더 이상 유효하지 않습니다.",
    )
@app.get("/health")
def health_check():
    return {"status": "ok"}


@app.post("/auth/login", response_model=TokenResponse)
def login(
    form: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    user = db.scalar(
        select(User).where(User.username == form.username)
    )

    stored_hash = user.password_hash if user else DUMMY_HASH
    password_valid = verify_password(form.password, stored_hash)

    if user is None or not password_valid:
        raise HTTPException(
            status_code=401,
            detail="아이디 또는 비밀번호가 올바르지 않습니다.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return TokenResponse(
        access_token=create_access_token(user.id)
    )

SUPPORTED_CHAIN_IDS = {1, 11155111}


@app.post(
    "/transactions/verify",
    response_model=TransactionVerifyResponse,
)
def verify_transaction(
    body: TransactionVerifyRequest,
    current_user: User = Depends(get_current_user),
):
    risk_flags = []

    chain_supported = body.chain_id in SUPPORTED_CHAIN_IDS

    if not chain_supported:
        risk_flags.append("unsupported_chain")

    if body.data != "0x":
        risk_flags.append("contract_call_requires_review")

    risk_flags.append("onchain_verification_not_performed")

    return TransactionVerifyResponse(
        status="review_required",
        format_valid=True,
        chain_supported=chain_supported,
        risk_flags=risk_flags,
        message="입력 형식만 확인했습니다. 실제 트랜잭션의 안전성은 검증되지 않았습니다.",
    )

@app.get("/auth/me", response_model=UserResponse)
def read_me(
    current_user: User = Depends(get_current_user),
):
    return current_user


@app.get("/employees", response_model=list[EmployeeResponse])
def get_employees(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    statement = select(Employee).order_by(Employee.id)
    return db.scalars(statement).all()
@app.post("/approvals/role-change", response_model=ApprovalResponse)
def create_role_change_approval(
    body: RoleChangeApprovalRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    employee = db.get(Employee, body.employee_id)

    if employee is None:
        raise HTTPException(status_code=404, detail="직원을 찾을 수 없습니다.")

    if employee.role == body.role:
        raise HTTPException(status_code=409, detail="이미 해당 권한입니다.")

    expires_at = utc_now() + timedelta(minutes=APPROVAL_TTL_MINUTES)
    approval = Approval(
        actor_user_id=current_user.id,
        action="employee_role_change",
        payload={
            "employee_id": employee.id,
            "previous_role": employee.role,
            "new_role": body.role,
        },
        expires_at=expires_at,
    )
    db.add(approval)
    db.commit()
    db.refresh(approval)

    return ApprovalResponse(
        approval_id=approval.id,
        action=approval.action,
        expires_at=approval.expires_at,
    )


@app.post("/approvals/export", response_model=ApprovalResponse)
def create_export_approval(
    body: ExportApprovalRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    statement = select(Employee.id).where(Employee.id.in_(body.employee_ids))
    existing_ids = set(db.scalars(statement).all())
    missing_ids = [
        employee_id
        for employee_id in body.employee_ids
        if employee_id not in existing_ids
    ]

    if missing_ids:
        raise HTTPException(
            status_code=404,
            detail={
                "message": "존재하지 않는 직원이 포함되어 있습니다.",
                "missing_employee_ids": missing_ids,
            },
        )

    expires_at = utc_now() + timedelta(minutes=APPROVAL_TTL_MINUTES)
    approval = Approval(
        actor_user_id=current_user.id,
        action="employee_export",
        payload={
            "employee_ids": body.employee_ids,
            "fields": body.fields,
        },
        expires_at=expires_at,
    )
    db.add(approval)
    db.commit()
    db.refresh(approval)

    return ApprovalResponse(
        approval_id=approval.id,
        action=approval.action,
        expires_at=approval.expires_at,
    )

@app.patch(
    "/employees/{employee_id}/role",
    response_model=EmployeeResponse,
)
def change_employee_role(
    employee_id: int,
    body: RoleChangeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    employee = db.get(Employee, employee_id)

    if employee is None:
        raise HTTPException(
            status_code=404,
            detail="직원을 찾을 수 없습니다.",
        )

    previous_role = employee.role

    approval = validate_approval(
        db=db,
        approval_id=body.approval_id,
        current_user=current_user,
        action="employee_role_change",
        expected_payload={
            "employee_id": employee.id,
            "previous_role": previous_role,
            "new_role": body.role,
        },
    )

    if previous_role == body.role:
        raise HTTPException(
            status_code=409,
            detail="이미 해당 권한입니다.",
        )

    consume_approval_once(
        db,
        approval,
        current_user,
        "employee_role_change",
    )

    employee.role = body.role

    log = AuditLog(
        actor_user_id=current_user.id,
        action="employee_role_change",
        target_id=employee.id,
        details={
            "previous_role": previous_role,
            "new_role": body.role,
        },
    )
    db.add(log)
    db.commit()
    db.refresh(employee)
    return employee

@app.get(
    "/audit-logs",
    response_model=list[AuditLogResponse],
)
def get_audit_logs(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    statement = select(AuditLog).order_by(
        AuditLog.created_at.desc(),
        AuditLog.id.desc(),
    )

    return db.scalars(statement).all()

@app.post(
    "/exports",
    response_class=Response,
    responses={
        200: {
            "description": "선택한 직원 개인정보 CSV",
            "content": {"text/csv": {}},
        }
    },
)
def export_employees(
    body: ExportRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    statement = select(Employee).where(
        Employee.id.in_(body.employee_ids)
    )

    employees = db.scalars(statement).all()
    employees_by_id = {
        employee.id: employee for employee in employees
    }

    missing_ids = [
        employee_id
        for employee_id in body.employee_ids
        if employee_id not in employees_by_id
    ]

    if missing_ids:
        raise HTTPException(
            status_code=404,
            detail={
                "message": "존재하지 않는 직원이 포함되어 있습니다.",
                "missing_employee_ids": missing_ids,
            },
        )
    approval = validate_approval(
        db=db,
        approval_id=body.approval_id,
        current_user=current_user,
        action="employee_export",
        expected_payload={
            "employee_ids": body.employee_ids,
            "fields": body.fields,
        },
    )
    consume_approval_once(
    db,
    approval,
    current_user,
    "employee_export",
    )
    # 사용자에게 익숙한 CSV 열 이름
    field_labels = {
        "name": "이름",
        "email": "이메일",
        "phone": "전화번호",
        "department": "부서",
    }

    output = io.StringIO(newline="")
    writer = csv.writer(output)

    writer.writerow([
        field_labels[field] for field in body.fields
    ])

    for employee_id in body.employee_ids:
        employee = employees_by_id[employee_id]

        row = []

        for field in body.fields:
            value = str(getattr(employee, field))

            # 스프레드시트에서 수식으로 해석될 수 있는 값 처리
            if value.lstrip().startswith(("=", "+", "-", "@")):
                value = "'" + value

            row.append(value)

        writer.writerow(row)

    # BOM을 포함해 한글 CSV를 생성
    csv_bytes = output.getvalue().encode("utf-8-sig")
    db.add(
        AuditLog(
            actor_user_id=current_user.id,
            action="employee_export",
            target_id=None,
            details={
                "employee_ids": body.employee_ids,
                "fields": body.fields,
                "employee_count": len(employees),
            },
        )
    )

    db.commit()

    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition":
                'attachment; filename="employees.csv"',
            "Cache-Control": "no-store",
        },
    )