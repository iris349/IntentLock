

import pytest
from fastapi.testclient import TestClient

from app.main import app


client = TestClient(app)


def test_transaction_verify_requires_authentication():
    response = client.post(
        "/transactions/verify",
        json={
            "chain_id": 1,
            "to": "0x" + "a" * 40,
            "value": "1000000000000000",
            "data": "0x",
        },
    )

    assert response.status_code == 401


def test_transaction_verify_with_authentication(user_headers):
    response = client.post(
        "/transactions/verify",
        headers=user_headers,
        json={
            "chain_id": 1,
            "to": "0x" + "a" * 40,
            "value": "1000000000000000",
            "data": "0x",
        },
    )

    assert response.status_code == 200

    body = response.json()
    assert body["status"] == "review_required"
    assert body["format_valid"] is True
    assert body["chain_supported"] is True
    assert "onchain_verification_not_performed" in body["risk_flags"]
