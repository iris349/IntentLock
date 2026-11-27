import pytest
from pydantic import ValidationError

from app.schemas import TransactionVerifyRequest


@pytest.fixture
def valid_transaction():
    return {
        "chain_id": 1,
        "to": "0x" + "a" * 40,
        "value": "1000000000000000",
        "data": "0x",
    }


def test_valid_transaction_is_accepted(valid_transaction):
    request = TransactionVerifyRequest(**valid_transaction)

    assert request.chain_id == 1
    assert request.to == "0x" + "a" * 40
    assert request.value == "1000000000000000"
    assert request.data == "0x"


@pytest.mark.parametrize(
    "field,value",
    [
        ("chain_id", 0),
        ("chain_id", -1),
        ("to", "not-an-address"),
        ("to", "0x1234"),
        ("value", "-1"),
        ("value", "1.5"),
        ("value", "abc"),
        ("data", "0x1"),
        ("data", "0xGG"),
    ],
)
def test_invalid_transaction_fields_are_rejected(
    valid_transaction, field, value
):
    payload = {**valid_transaction, field: value}

    with pytest.raises(ValidationError):
        TransactionVerifyRequest(**payload)


def test_unknown_field_is_rejected(valid_transaction):
    payload = {**valid_transaction, "admin": True}

    with pytest.raises(ValidationError):
        TransactionVerifyRequest(**payload)


def test_missing_field_is_rejected(valid_transaction):
    payload = {**valid_transaction}
    del payload["to"]

    with pytest.raises(ValidationError):
        TransactionVerifyRequest(**payload)
