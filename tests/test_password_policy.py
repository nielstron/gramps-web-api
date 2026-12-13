"""Tests for the rules for passwords that users choose."""

from gramps_webapi.auth.password_policy import (
    MIN_PASSWORD_LENGTH,
    PASSWORD_TOO_COMMON,
    PASSWORD_TOO_SHORT,
    _common_passwords,
    password_policy_error,
)


def test_length():
    assert MIN_PASSWORD_LENGTH == 12
    assert password_policy_error("x7#kQ9!mZ2a") == PASSWORD_TOO_SHORT
    assert password_policy_error("x7#kQ9!mZ2aB") is None


def test_common_passwords_any_case():
    assert len(_common_passwords()) > 1000
    for password in ("password1234", "Password1234", "QWERTYUIOP123"):
        assert password_policy_error(password) == PASSWORD_TOO_COMMON
    assert password_policy_error("correct horse battery staple") is None
