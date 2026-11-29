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
"""Tests for shareable invitation links (`/users/-/invite-links/`, `/users/-/join/`)."""

import os
import unittest
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from gramps.cli.clidbman import CLIDbManager
from gramps.gen.dbstate import DbState

from gramps_webapi.api.resources.invitations import _now
from gramps_webapi.api.tasks import send_email_invitation, send_email_magic_login
from gramps_webapi.app import create_app
from gramps_webapi.auth import (
    UserInvitation,
    UserInviteLink,
    add_user,
    get_user_details,
    user_db,
)
from gramps_webapi.auth.const import (
    ROLE_ADMIN,
    ROLE_DISABLED,
    ROLE_EDITOR,
    ROLE_GUEST,
    ROLE_MEMBER,
    ROLE_OWNER,
)
from gramps_webapi.const import ENV_CONFIG_FILE, TEST_AUTH_CONFIG

from . import BASE_URL

LINKS = BASE_URL + "/users/-/invite-links/"
JOIN = BASE_URL + "/users/-/join/"
ACCEPT = BASE_URL + "/users/-/invite/"


class TestInviteLinks(unittest.TestCase):
    """Owners share a link; recipients add their own e-mail address."""

    def setUp(self):
        self.name = "Test Web API"
        self.dbman = CLIDbManager(DbState())
        dbpath, _ = self.dbman.create_new_db_cli(self.name, dbid="sqlite")
        self.tree = os.path.basename(dbpath)
        dbpath2, _ = self.dbman.create_new_db_cli("Test Web API 2", dbid="sqlite")
        self.tree2 = os.path.basename(dbpath2)
        with patch.dict("os.environ", {ENV_CONFIG_FILE: TEST_AUTH_CONFIG}):
            self.app = create_app(
                config={"TESTING": True, "RATELIMIT_ENABLED": False},
                config_from_env=False,
            )
        self.client = self.app.test_client()
        with self.app.app_context():
            user_db.create_all()
            for name, role, tree in [
                ("member", ROLE_MEMBER, self.tree),
                ("owner", ROLE_OWNER, self.tree),
                ("owner2", ROLE_OWNER, self.tree2),
                ("admin", ROLE_ADMIN, self.tree),
            ]:
                add_user(
                    name=name,
                    password="123",
                    email=f"{name}@example.com",
                    role=role,
                    tree=tree,
                )
            add_user(
                name="disabled",
                password="123",
                email="disabled@example.com",
                role=ROLE_DISABLED,
                tree=self.tree,
            )
        self.ctx = self.app.test_request_context()
        self.ctx.push()

    def tearDown(self):
        self.ctx.pop()
        self.dbman.remove_database(self.name)
        self.dbman.remove_database("Test Web API 2")

    def _header(self, user="owner"):
        response = self.client.post(
            BASE_URL + "/token/", json={"username": user, "password": "123"}
        )
        assert response.status_code == 200, response.text
        return {"Authorization": f"Bearer {response.json['access_token']}"}

    def _create(self, user="owner", **args):
        response = self.client.post(
            LINKS, headers=self._header(user), json={"role": ROLE_MEMBER, **args}
        )
        assert response.status_code == 201, response.text
        token = parse_qs(urlparse(response.json["url"]).query)["token"][0]
        return response.json, token

    def _join(self, token, email):
        with (
            patch("gramps_webapi.api.resources.invitations.run_task") as invite,
            patch("gramps_webapi.api.resources.invite_links.run_task") as magic,
        ):
            response = self.client.post(JOIN, json={"token": token, "email": email})
        return response, invite, magic

    def test_link_joins_after_the_recipient_confirms_their_email(self):
        link, token = self._create(role=ROLE_EDITOR, max_uses=2, expires_in_days=3)
        assert link["uses"] == 0 and link["max_uses"] == 2 and link["role"] == 3
        assert link["url"].startswith("http://localhost/api/users/-/join/?token=")
        # The secret is shown once and is never stored or listed in plain text.
        listed = self.client.get(LINKS, headers=self._header()).json
        assert listed == [{key: value for key, value in link.items() if key != "url"}]
        with self.app.app_context():
            stored = user_db.session.get(UserInviteLink, link["id"])
            assert token not in (stored.token_hash, stored.id)
        page = self.client.get(JOIN + "?token=" + token)
        assert page.status_code == 200
        assert 'id="join-form"' in page.text and "Join Test Web API" in page.text
        assert page.headers["Referrer-Policy"] == "no-referrer"
        assert token not in page.text

        response, invite, magic = self._join(token, " New.Person@Example.com ")
        assert response.status_code == 202, response.text
        magic.assert_not_called()
        assert invite.call_args.args[0] is send_email_invitation
        assert invite.call_args.kwargs["email"] == "new.person@example.com"
        assert invite.call_args.kwargs["tree_id"] == self.tree
        # No account exists until the e-mailed invitation is accepted.
        assert get_user_details("new.person@example.com") is None
        header = {"Authorization": f"Bearer {invite.call_args.kwargs['token']}"}
        with patch(
            "gramps_webapi.api.resources.invitations._match_invited_home_person",
            return_value=None,
        ):
            accepted = self.client.post(
                ACCEPT, headers=header, json={"full_name": "New Person"}
            )
        assert accepted.status_code == 201, accepted.text
        details = get_user_details("new.person@example.com")
        assert details["role"] == ROLE_EDITOR and details["tree"] == self.tree
        assert self.client.get(LINKS, headers=self._header()).json[0]["uses"] == 1

    def test_uses_are_limited_and_resends_do_not_consume_them(self):
        _link, token = self._create()
        response, invite, _magic = self._join(token, "first@example.com")
        assert response.status_code == 202
        first_token = invite.call_args.kwargs["token"]
        # The same address again re-sends (and replaces) its pending invitation.
        response, invite, _magic = self._join(token, "first@example.com")
        assert response.status_code == 202
        assert invite.call_args.kwargs["token"] != first_token
        with self.app.app_context():
            assert user_db.session.query(UserInvitation).count() == 1
        # A different address cannot use a link that has no uses left.
        response, invite, _magic = self._join(token, "second@example.com")
        assert response.status_code == 410
        assert "already been used" in response.json["error"]["message"]
        invite.assert_not_called()
        # The page stays usable, so whoever joined can have theirs sent again.
        assert 'id="join-form"' in self.client.get(JOIN + "?token=" + token).text
        response, invite, _magic = self._join(token, "First@Example.com")
        assert response.status_code == 202
        assert invite.call_args.kwargs["email"] == "first@example.com"

    def test_existing_members_get_a_sign_in_link_with_the_same_response(self):
        _link, token = self._create(max_uses=5)
        new, _invite, _magic = self._join(token, "someone@example.com")
        existing, invite, magic = self._join(token, "MEMBER@example.com")
        disabled, invite_disabled, magic_disabled = self._join(
            token, "disabled@example.com"
        )
        assert existing.status_code == new.status_code == disabled.status_code == 202
        assert existing.json == new.json == disabled.json
        invite.assert_not_called()
        assert magic.call_args.args[0] is send_email_magic_login
        assert magic.call_args.kwargs["email"] == "member@example.com"
        invite_disabled.assert_not_called()
        magic_disabled.assert_not_called()
        assert self.client.get(LINKS, headers=self._header()).json[0]["uses"] == 1

    def test_expired_revoked_and_unknown_links_are_rejected(self):
        expired, expired_token = self._create(max_uses=5)
        with self.app.app_context():
            stored = user_db.session.get(UserInviteLink, expired["id"])
            stored.expires_at = _now() - timedelta(seconds=1)
            user_db.session.commit()
        revoked, revoked_token = self._create(max_uses=5)
        assert (
            self.client.delete(
                LINKS + revoked["id"] + "/", headers=self._header()
            ).status_code
            == 200
        )
        for token in (expired_token, revoked_token, "unknown-token-value-1234"):
            response, invite, _magic = self._join(token, "late@example.com")
            assert response.status_code == 410
            invite.assert_not_called()
            page = self.client.get(JOIN + "?token=" + token)
            assert page.status_code == 200 and 'id="join-form"' not in page.text
        assert self.client.get(JOIN).status_code == 200

    def test_permissions_roles_and_tree_boundaries(self):
        member = self.client.post(
            LINKS, headers=self._header("member"), json={"role": ROLE_GUEST}
        )
        assert member.status_code == 403
        assert self.client.get(LINKS, headers=self._header("member")).status_code == 403
        # Links can be forwarded, so they never grant owner or admin rights.
        for role in (ROLE_OWNER, ROLE_ADMIN, -1):
            response = self.client.post(
                LINKS, headers=self._header("admin"), json={"role": role}
            )
            assert response.status_code == 422, role
        for args in ({"max_uses": 0}, {"max_uses": 101}, {"expires_in_days": 31}):
            response = self.client.post(
                LINKS, headers=self._header(), json={"role": ROLE_MEMBER, **args}
            )
            assert response.status_code == 422, args
        other_tree = self.client.post(
            LINKS, headers=self._header(), json={"role": ROLE_MEMBER, "tree": self.tree2}
        )
        assert other_tree.status_code == 403
        link, _token = self._create(user="owner2")
        assert link["tree"] == self.tree2
        assert self.client.get(LINKS, headers=self._header()).json == []
        assert (
            self.client.delete(LINKS + link["id"] + "/", headers=self._header()).status_code
            == 403
        )
        admin_view = self.client.get(LINKS, headers=self._header("admin")).json
        assert [item["id"] for item in admin_view] == [link["id"]]
