"""Shareable invitation links: the recipient enters their own e-mail address.

A link never creates an account by itself. Each join request e-mails a regular,
single-use invitation to the address that was entered, and the account is only
created when that invitation is accepted. Accounts are passwordless and sign in
by e-mail, so this proves the new member controls the address they gave.
"""

import secrets
import uuid
from datetime import timedelta
from hashlib import sha256

import sqlalchemy as sa
from flask import current_app, jsonify, render_template, request
from flask_jwt_extended import get_jwt_identity
from sqlalchemy.exc import IntegrityError

from ...auth import User, UserInvitation, UserInviteLink, get_tree_config, user_db
from ...auth.const import (
    PERM_ADD_OTHER_TREE_USER,
    PERM_ADD_USER,
    PERM_DEL_OTHER_TREE_USER,
    PERM_DEL_USER,
    PERM_VIEW_OTHER_TREE_USER,
    PERM_VIEW_OTHER_USER,
    ROLE_GUEST,
)
from ...const import TREE_MULTI
from ..auth import has_permissions, require_permissions
from ..blueprint import api_blueprint
from ..ratelimiter import limiter
from ..tasks import run_task, send_email_magic_login
from ..util import (
    abort_with_message,
    get_config,
    get_db_manager,
    get_tree_from_jwt,
    tree_exists,
)
from . import ProtectedResource, Resource
from .invitations import _now, _send_invitation
from .magic_login import _issue_token
from .schemas import InviteLinkArgs, JoinInviteLinkArgs

# Expired links stay listed for a while so owners can see who used them.
EXPIRED_RETENTION = timedelta(days=30)
INVALID_LINK = "This invitation link is no longer valid. Ask for a new one."
USED_UP_LINK = (
    "This invitation link has already been used by as many people as it allows. "
    "Ask for a new one."
)
# One response for every outcome: it must not reveal who already has an account.
JOIN_ACCEPTED = {
    "message": "If the address is valid, an invitation link has been sent to it."
}


def _hash(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def _details(link: UserInviteLink) -> dict:
    return {
        "id": link.id,
        "role": link.role,
        "tree": link.tree,
        "max_uses": link.max_uses,
        "uses": link.uses,
        "expires_at": link.expires_at.isoformat() + "Z",
        "created_at": link.created_at.isoformat() + "Z",
    }


def _join_url(token: str) -> str:
    return f"{get_config('BASE_URL').rstrip('/')}/api/users/-/join/?token={token}"


def _tree_name(tree: str | None) -> str:
    if not tree:
        return "Gramps Web"
    return get_tree_config(tree).get("frontend.appTitle") or get_db_manager(tree).name


def _active_link(token: str) -> UserInviteLink | None:
    """Return the link for a token until it expires or is revoked.

    A used-up link stays active: its uses only limit new invitations, so
    people who joined through it can still have theirs sent again.
    """
    if not token:
        return None
    link = (
        user_db.session.query(UserInviteLink)
        .filter_by(token_hash=_hash(token))
        .one_or_none()
    )
    if (
        link is None
        or link.expires_at <= _now()
        or (link.tree and not tree_exists(link.tree))
    ):
        return None
    return link


def _purge_old_links() -> None:
    user_db.session.execute(
        sa.delete(UserInviteLink).where(
            UserInviteLink.expires_at < _now() - EXPIRED_RETENTION
        )
    )
    user_db.session.commit()


class UserInviteLinksResource(ProtectedResource):
    """List the shareable invitation links and create a new one."""

    def get(self):
        """List invitation links; their secret URLs are only shown when created."""
        _purge_old_links()
        query = user_db.session.query(UserInviteLink)
        if not has_permissions([PERM_VIEW_OTHER_TREE_USER]):
            require_permissions([PERM_VIEW_OTHER_USER])
            query = query.filter_by(tree=get_tree_from_jwt())
        links = query.order_by(UserInviteLink.created_at.desc())
        return jsonify([_details(link) for link in links])

    @api_blueprint.arguments(InviteLinkArgs, location="json")
    def post(self, args):
        """Create a shareable link; the secret URL is returned only once."""
        tree = args.get("tree") or get_tree_from_jwt()
        require_permissions(
            [PERM_ADD_USER if tree == get_tree_from_jwt() else PERM_ADD_OTHER_TREE_USER]
        )
        if tree and not tree_exists(tree):
            abort_with_message(422, "Tree does not exist")
        if not tree and current_app.config["TREE"] == TREE_MULTI:
            abort_with_message(422, "Tree is required")
        token = secrets.token_urlsafe(24)
        now = _now()
        link = UserInviteLink(
            id=str(uuid.uuid4()),
            token_hash=_hash(token),
            role=args["role"],
            tree=tree,
            max_uses=args["max_uses"],
            uses=0,
            expires_at=now + timedelta(days=args["expires_in_days"]),
            created_at=now,
            created_by=str(get_jwt_identity()),
        )
        user_db.session.add(link)
        user_db.session.commit()
        return jsonify({**_details(link), "url": _join_url(token)}), 201


class UserInviteLinkResource(ProtectedResource):
    """Revoke a shareable invitation link."""

    def delete(self, link_id):
        """Revoke a link. Invitations already e-mailed through it stay pending."""
        link = user_db.session.get(UserInviteLink, link_id)
        if link is None:
            abort_with_message(404, "Invitation link does not exist")
        require_permissions(
            [
                (
                    PERM_DEL_USER
                    if link.tree == get_tree_from_jwt()
                    else PERM_DEL_OTHER_TREE_USER
                )
            ]
        )
        user_db.session.delete(link)
        user_db.session.commit()
        return "", 200


class JoinInviteLinkResource(Resource):
    """Public landing page of a link, and the request that e-mails an invitation."""

    def get(self):
        """Show the page where a link recipient enters their e-mail address."""
        link = _active_link(request.args.get("token", ""))
        return (
            render_template(
                "join_invite_link.html",
                valid=link is not None,
                tree_name=_tree_name(link.tree) if link else "",
            ),
            200,
            {"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"},
        )

    @limiter.limit("5/minute;20/hour")
    @api_blueprint.arguments(JoinInviteLinkArgs, location="json")
    def post(self, args):
        """E-mail an invitation for this link to the address that was entered."""
        link = _active_link(args["token"])
        if link is None:
            abort_with_message(410, INVALID_LINK)
        email = args["email"].strip().lower()
        existing_users = (
            user_db.session.query(User)
            .filter(sa.func.lower(User.email) == email, User.tree == link.tree)
            .all()
        )
        if existing_users:
            # Members get a sign-in link instead; disabled accounts get nothing.
            active = [user for user in existing_users if user.role >= ROLE_GUEST]
            if len(active) == 1:
                token = _issue_token(active[0])
                run_task(send_email_magic_login, email=active[0].email, token=token)
            return jsonify(JOIN_ACCEPTED), 202
        pending = (
            user_db.session.query(UserInvitation)
            .filter_by(email=email, tree=link.tree)
            .one_or_none()
        )
        if pending is not None:
            # Re-sending an existing invitation does not use up the link.
            _send_invitation(pending)
            return jsonify(JOIN_ACCEPTED), 202
        if link.uses >= link.max_uses:
            abort_with_message(410, USED_UP_LINK)
        consumed = user_db.session.execute(
            sa.update(UserInviteLink)
            .where(
                UserInviteLink.id == link.id,
                UserInviteLink.uses < UserInviteLink.max_uses,
                UserInviteLink.expires_at > _now(),
            )
            .values(uses=UserInviteLink.uses + 1)
        )
        if consumed.rowcount != 1:
            user_db.session.rollback()
            abort_with_message(410, USED_UP_LINK)
        invitation = UserInvitation(
            id=str(uuid.uuid4()), email=email, role=link.role, tree=link.tree
        )
        user_db.session.add(invitation)
        try:
            # Commits the used-up slot and the invitation together.
            _send_invitation(invitation)
        except IntegrityError:
            # A concurrent request invited the same address: re-send that one.
            user_db.session.rollback()
            pending = (
                user_db.session.query(UserInvitation)
                .filter_by(email=email, tree=link.tree)
                .one_or_none()
            )
            if pending is None:
                raise
            _send_invitation(pending)
        return jsonify(JOIN_ACCEPTED), 202
