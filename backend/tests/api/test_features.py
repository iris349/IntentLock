import csv
import io
from datetime import timedelta

from app.main import utc_now
from app.models import Approval

import pytest

def test_login_rejects_wrong_password(client):
    response = client.post(
        "/auth/login",
        data={"username": "admin", "password": "wrong"},
    )

    assert response.status_code == 401


def test_admin_can_read_employees(client, admin_headers):
    response = client.get(
        "/employees",
        headers=admin_headers,
    )

    assert response.status_code == 200
    assert len(response.json()) == 2


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("GET", "/employees", None),
        ("GET", "/audit-logs", None),
        ("PATCH", "/employees/1/role", {"role": "admin"}),
        (
            "POST",
            "/exports",
            {"employee_ids": [1], "fields": ["name"]},
        ),
    ],
)
def test_protected_routes(
    client, user_headers, admin_headers, method, path, body
):
    options = {"json": body} if body is not None else {}

    anonymous = client.request(method, path, **options)
    ordinary_user = client.request(
        method,
        path,
        headers=user_headers,
        **options,
    )

    assert anonymous.status_code == 401
    assert ordinary_user.status_code == 403

    # 拒否された要求で変更・記録が発生していないこと
    employees = client.get(
        "/employees", headers=admin_headers
    ).json()
    assert employees[0]["role"] == "user"

    logs = client.get(
        "/audit-logs", headers=admin_headers
    ).json()
    assert logs == []



def test_role_change_and_audit(client, admin_headers):
    approval_response = client.post(
        "/approvals/role-change",
        headers=admin_headers,
        json={"employee_id": 1, "role": "admin"},
    )
    assert approval_response.status_code == 200
    approval_id = approval_response.json()["approval_id"]

    response = client.patch(
        "/employees/1/role",
        headers=admin_headers,
        json={"role": "admin", "approval_id": approval_id},
    )
    assert response.status_code == 200
    assert response.json()["role"] == "admin"

    employees = client.get("/employees", headers=admin_headers).json()
    assert employees[0]["role"] == "admin"

    logs = client.get("/audit-logs", headers=admin_headers).json()
    assert len(logs) == 1
    assert logs[0]["target_id"] == 1
    assert logs[0]["actor_user_id"] == 1
    assert logs[0]["details"] == {
        "previous_role": "user",
        "new_role": "admin",
    }



def test_export_only_selected_data(client, admin_headers):
    approval_response = client.post(
        "/approvals/export",
        headers=admin_headers,
        json={
            "employee_ids": [2],
            "fields": ["name", "email"],
        },
    )
    assert approval_response.status_code == 200
    approval_id = approval_response.json()["approval_id"]

    response = client.post(
        "/exports",
        headers=admin_headers,
        json={
            "employee_ids": [2],
            "fields": ["name", "email"],
            "approval_id": approval_id,
        },
    )
    assert response.status_code == 200

    text = response.content.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    assert rows == [
        ["이름", "이메일"],
        ["테스트직원02", "employee2@example.com"],
    ]
    assert "TEST-PHONE" not in text

    logs = client.get("/audit-logs", headers=admin_headers).json()
    assert len(logs) == 1
    assert logs[0]["action"] == "employee_export"
    assert logs[0]["details"] == {
        "employee_ids": [2],
        "fields": ["name", "email"],
        "employee_count": 1,
    }

@pytest.mark.parametrize(
    "body,expected_status",
    [
        (
            {"employee_ids": [], "fields": ["name"], "approval_id": 1},
            422,
        ),
        (
            {"employee_ids": [1], "fields": ["password"], "approval_id": 1},
            422,
        ),
        (
            {"employee_ids": [1, 1], "fields": ["name"], "approval_id": 1},
            422,
        ),
        (
            {"employee_ids": [1, 99999], "fields": ["name"], "approval_id": 1},
            404,
        ),
    ],
)

def test_invalid_export_creates_no_log(
    client, admin_headers, body, expected_status
):
    response = client.post(
        "/exports",
        headers=admin_headers,
        json=body,
    )

    assert response.status_code == expected_status

    logs = client.get(
        "/audit-logs", headers=admin_headers
    ).json()
    assert logs == []


def test_role_change_approval_cannot_be_reused(client, admin_headers):
    approval_response = client.post(
        "/approvals/role-change",
        headers=admin_headers,
        json={"employee_id": 1, "role": "admin"},
    )
    assert approval_response.status_code == 200
    approval_id = approval_response.json()["approval_id"]

    body = {"role": "admin", "approval_id": approval_id}

    # 첫 번째 요청은 성공해야 함
    first_response = client.patch(
        "/employees/1/role",
        headers=admin_headers,
        json=body,
    )
    assert first_response.status_code == 200

    # 같은 승인으로 다시 요청하면 거부되어야 함
    second_response = client.patch(
        "/employees/1/role",
        headers=admin_headers,
        json=body,
    )
    assert second_response.status_code == 409

    # 감사 로그는 첫 번째 작업에 대해서만 남아야 함
    logs = client.get("/audit-logs", headers=admin_headers).json()
    assert len(logs) == 1


def test_role_change_rejects_mismatched_approval(client, admin_headers):
    approval_response = client.post(
        "/approvals/role-change",
        headers=admin_headers,
        json={"employee_id": 1, "role": "admin"},
    )
    assert approval_response.status_code == 200
    approval_id = approval_response.json()["approval_id"]

    # 직원 1번에 대해 승인받았지만 직원 2번을 변경하려고 함
    response = client.patch(
        "/employees/2/role",
        headers=admin_headers,
        json={"role": "admin", "approval_id": approval_id},
    )

    assert response.status_code == 409

    # 직원 2번의 권한은 변경되지 않아야 함
    employees = client.get(
        "/employees", headers=admin_headers
    ).json()
    employee_2 = next(
        employee for employee in employees if employee["id"] == 2
    )
    assert employee_2["role"] == "user"

    # 거부된 작업은 감사 로그에 기록되지 않아야 함
    logs = client.get("/audit-logs", headers=admin_headers).json()
    assert logs == []


def test_role_change_rejects_another_users_approval(client, admin_headers, user_headers):
    approval_response = client.post(
        "/approvals/role-change",
        headers=admin_headers,
        json={"employee_id": 1, "role": "admin"},
    )
    assert approval_response.status_code == 200
    approval_id = approval_response.json()["approval_id"]

    # 관리자 계정이 만든 승인을 일반 사용자 계정으로 사용하려고 함
    response = client.patch(
        "/employees/1/role",
        headers=user_headers,
        json={"role": "admin", "approval_id": approval_id},
    )

    # 일반 사용자는 관리자 전용 경로에 접근할 수 없음
    assert response.status_code == 403

    # 직원 권한은 변경되지 않아야 함
    employees = client.get(
        "/employees", headers=admin_headers
    ).json()
    employee_1 = next(
        employee for employee in employees if employee["id"] == 1
    )
    assert employee_1["role"] == "user"

    # 거부된 요청으로 감사 로그가 생성되지 않아야 함
    logs = client.get("/audit-logs", headers=admin_headers).json()
    assert logs == []


from datetime import timedelta

from app.models import Approval
from app.main import utc_now


def test_expired_approval_is_rejected(client, admin_headers, db_session):
    approval_response = client.post(
        "/approvals/role-change",
        headers=admin_headers,
        json={"employee_id": 1, "role": "admin"},
    )
    assert approval_response.status_code == 200
    approval_id = approval_response.json()["approval_id"]

    # 테스트용으로 승인 만료 시간을 과거로 변경
    approval = db_session.get(Approval, approval_id)
    approval.expires_at = utc_now() - timedelta(minutes=1)
    db_session.commit()

    response = client.patch(
        "/employees/1/role",
        headers=admin_headers,
        json={"role": "admin", "approval_id": approval_id},
    )

    assert response.status_code == 410

    employees = client.get(
        "/employees", headers=admin_headers
    ).json()
    employee_1 = next(
        employee for employee in employees if employee["id"] == 1
    )
    assert employee_1["role"] == "user"

    logs = client.get("/audit-logs", headers=admin_headers).json()
    assert logs == []


def test_expired_approval_is_rejected(client, admin_headers):
    approval_response = client.post(
        "/approvals/role-change",
        headers=admin_headers,
        json={"employee_id": 1, "role": "admin"},
    )
    assert approval_response.status_code == 200
    approval_id = approval_response.json()["approval_id"]

    # 테스트 DB의 승인 만료 시간을 과거로 변경
    from app.database import get_db

    db_generator = get_db()
    db = next(db_generator)

    try:
        approval = db.get(Approval, approval_id)
        assert approval is not None

        approval.expires_at = utc_now() - timedelta(minutes=1)
        db.commit()
    finally:
        db.close()

    response = client.patch(
        "/employees/1/role",
        headers=admin_headers,
        json={"role": "admin", "approval_id": approval_id},
    )

    assert response.status_code == 410

    employees = client.get(
        "/employees", headers=admin_headers
    ).json()
    employee_1 = next(
        employee for employee in employees if employee["id"] == 1
    )
    assert employee_1["role"] == "user"

    logs = client.get("/audit-logs", headers=admin_headers).json()
    assert logs == []

def test_expired_approval_is_rejected(client, admin_headers):
    approval_response = client.post(
        "/approvals/role-change",
        headers=admin_headers,
        json={"employee_id": 1, "role": "admin"},
    )
    assert approval_response.status_code == 200
    approval_id = approval_response.json()["approval_id"]

    # 테스트 전용 SQLite DB에서 승인 만료 시간을 과거로 변경
    SessionFactory = client.app.state.test_session_factory

    with SessionFactory() as db:
        approval = db.get(Approval, approval_id)
        assert approval is not None

        approval.expires_at = utc_now() - timedelta(minutes=1)
        db.commit()

    # 만료된 승인으로 권한 변경을 시도
    response = client.patch(
        "/employees/1/role",
        headers=admin_headers,
        json={"role": "admin", "approval_id": approval_id},
    )

    assert response.status_code == 410

    # 권한 변경이 발생하지 않았는지 확인
    employees = client.get(
        "/employees", headers=admin_headers
    ).json()
    employee_1 = next(
        employee for employee in employees if employee["id"] == 1
    )
    assert employee_1["role"] == "user"

    # 감사 로그도 생성되지 않아야 함
    logs = client.get("/audit-logs", headers=admin_headers).json()
    assert logs == []
