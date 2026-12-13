#
# Gramps Web API - A RESTful API for the Gramps genealogy program
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.
#

"""Rules for passwords that users choose themselves.

Applied by every endpoint that sets a password a person typed. Passwords the
server generates (OIDC and imported accounts) are long random strings and are
not checked.
"""

from functools import lru_cache
from pathlib import Path

MIN_PASSWORD_LENGTH = 12

# The entries of at least MIN_PASSWORD_LENGTH characters of the NCSC list of the
# 100,000 most used passwords (SecLists, Passwords/Common-Credentials), lower
# case. Shorter ones are already refused by the length rule.
COMMON_PASSWORDS_FILE = (
    Path(__file__).resolve().parent.parent / "data" / "common_passwords.txt"
)

PASSWORD_TOO_SHORT = (
    f"The password must be at least {MIN_PASSWORD_LENGTH} characters long."
)
PASSWORD_TOO_COMMON = (
    "This password is on a list of commonly used passwords. Choose another one."
)


@lru_cache(maxsize=1)
def _common_passwords() -> frozenset[str]:
    with open(COMMON_PASSWORDS_FILE, encoding="utf-8") as f:
        return frozenset(line.strip() for line in f if line.strip())


def password_policy_error(password: str) -> str | None:
    """Return why a password is not allowed, or None if it is."""
    if len(password) < MIN_PASSWORD_LENGTH:
        return PASSWORD_TOO_SHORT
    if password.lower() in _common_passwords():
        return PASSWORD_TOO_COMMON
    return None
