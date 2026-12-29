from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from thevoid.bug_reports import audit_bug_reports_channel
from thevoid.changelog import audit_changelog_channel
from thevoid.channel_core import ChannelError
from thevoid.config import Credentials, Manifest, inspect_credentials
from thevoid.discord_client import DiscordAPIError
from thevoid.permissions import (
    ADMINISTRATOR,
    GATEWAY_GUILD_MEMBERS,
    GATEWAY_GUILD_MEMBERS_LIMITED,
    GATEWAY_MESSAGE_CONTENT,
    GATEWAY_MESSAGE_CONTENT_LIMITED,
    LEAST_PRIVILEGE,
)

# Ref: docs/adr/0001-least-privilege-discord-control-plane.md

DOCS_SETUP = "docs/DISCORD_BOT_SETUP.md"
REMEDIATION_APP_BASICS = f"{DOCS_SETUP} §1 Application Basics"
REMEDIATION_INTENTS = f"{DOCS_SETUP} §2 Privileged Gateway Intents"
REMEDIATION_INSTALL = f"{DOCS_SETUP} §3 Default Install Settings (install_params)"
REMEDIATION_INSTALL_AUTH = f"{DOCS_SETUP} §4 Install / Re-Authorize the Bot"
REMEDIATION_HIERARCHY = f"{DOCS_SETUP} §5 Role Hierarchy and Anti-Lockout"
REMEDIATION_CHANGELOG = "`theVoid changelog ensure`"
REMEDIATION_BUG_REPORTS = "`theVoid bug-reports ensure`"


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    detail: str
    remediation: str | None = None


@dataclass
class DoctorReport:
    checks: list[Check] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.checks) and all(check.passed for check in self.checks)

    def add(
        self,
        name: str,
        passed: bool,
        detail: str,
        remediation: str | None = None,
    ) -> None:
        self.checks.append(
            Check(
                name=name,
                passed=bool(passed),
                detail=detail,
                remediation=None if passed else remediation,
            )
        )


def _flags(application: dict[str, Any]) -> int:
    try:
        return int(application.get("flags", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _int_permissions(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def credential_check(path: Any) -> Check:
    info = inspect_credentials(path)
    if info["valid"]:
        return Check(
            name="credentials",
            passed=True,
            detail=f"{info['path']} exists with mode {info['mode']} and bot token present",
        )
    return Check(
        name="credentials",
        passed=False,
        detail=str(info.get("error") or "credential file is not valid"),
        remediation=REMEDIATION_APP_BASICS,
    )


def _check_application(report: DoctorReport, application: dict[str, Any]) -> None:
    bot_public = application.get("bot_public")
    report.add(
        "bot_public",
        bot_public is False,
        "bot_public == false" if bot_public is False else f"bot_public is {bot_public!r}; expected false",
        REMEDIATION_APP_BASICS,
    )

    flags = _flags(application)
    message_content_mask = (
        GATEWAY_MESSAGE_CONTENT | GATEWAY_MESSAGE_CONTENT_LIMITED
    )
    report.add(
        "message_content_intent",
        bool(flags & message_content_mask),
        "Message Content Intent enabled"
        if flags & message_content_mask
        else "Message Content Intent disabled (flags bits 18/19 unset)",
        REMEDIATION_INTENTS,
    )
    server_members_mask = GATEWAY_GUILD_MEMBERS | GATEWAY_GUILD_MEMBERS_LIMITED
    report.add(
        "server_members_intent",
        bool(flags & server_members_mask),
        "Server Members Intent enabled"
        if flags & server_members_mask
        else "Server Members Intent disabled (flags bits 14/15 unset)",
        REMEDIATION_INTENTS,
    )

    install_params = application.get("install_params")
    if not isinstance(install_params, dict):
        if bot_public is False:
            # Discord disallows a Default Install Link on private apps, leaving install_params absent.
            detail = (
                "N/A for private bot (bot_public == false; install_params absent; "
                "effective permissions audited in bot_role_permissions)"
            )
            report.add("install_scopes", True, detail)
            report.add("install_permissions", True, detail)
            return
        report.add(
            "install_scopes",
            False,
            "install_params is missing",
            REMEDIATION_INSTALL,
        )
        report.add(
            "install_permissions",
            False,
            "install_params is missing",
            REMEDIATION_INSTALL,
        )
        return

    scopes = install_params.get("scopes")
    required_scopes = ("bot", "applications.commands")
    if isinstance(scopes, list):
        scope_set = {str(scope) for scope in scopes}
        missing_scopes = [scope for scope in required_scopes if scope not in scope_set]
        report.add(
            "install_scopes",
            not missing_scopes,
            f"install_params scopes: {sorted(scope_set)}"
            if not missing_scopes
            else f"install_params scopes missing: {missing_scopes}",
            REMEDIATION_INSTALL,
        )
    else:
        report.add(
            "install_scopes",
            False,
            f"install_params.scopes is invalid: {scopes!r}",
            REMEDIATION_INSTALL,
        )

    actual_permissions = _int_permissions(install_params.get("permissions"))
    if actual_permissions is None:
        report.add(
            "install_permissions",
            False,
            f"install_params.permissions is invalid: {install_params.get('permissions')!r}",
            REMEDIATION_INSTALL,
        )
    else:
        passed = actual_permissions == LEAST_PRIVILEGE
        report.add(
            "install_permissions",
            passed,
            f"install_params.permissions == {LEAST_PRIVILEGE} (Least-Privilege)"
            if passed
            else (
                f"install_params.permissions is {actual_permissions}; "
                f"expected exactly {LEAST_PRIVILEGE}"
            ),
            REMEDIATION_INSTALL,
        )


def _role_permissions(role: dict[str, Any]) -> int:
    return _int_permissions(role.get("permissions")) or 0


def _member_role_ids(member: dict[str, Any]) -> list[str]:
    roles = member.get("roles", [])
    if not isinstance(roles, list):
        return []
    return [str(role_id) for role_id in roles]


def _member_display(member: dict[str, Any]) -> str:
    user = member.get("user") if isinstance(member.get("user"), dict) else {}
    return str(user.get("username") or user.get("id") or member.get("id") or "unknown")


def _check_bot_role_and_hierarchy(
    report: DoctorReport,
    manifest: Manifest,
    guild: dict[str, Any],
    roles: list[dict[str, Any]],
    member: dict[str, Any],
    members: list[dict[str, Any]] | None,
    fetch_member: Callable[[str, str], dict[str, Any]] | None,
) -> None:
    roles_by_id = {str(role["id"]): role for role in roles if isinstance(role, dict) and "id" in role}
    assigned_ids = _member_role_ids(member)
    bot_roles = [roles_by_id[role_id] for role_id in assigned_ids if role_id in roles_by_id]
    if not bot_roles:
        report.add(
            "bot_role_permissions",
            False,
            "bot member has no server role assigned; create a dedicated Least-Privilege role",
            REMEDIATION_HIERARCHY,
        )
        report.add(
            "role_hierarchy",
            False,
            "bot member has no server role to position in the hierarchy",
            REMEDIATION_HIERARCHY,
        )
        return

    bot_role = max(bot_roles, key=lambda role: int(role.get("position", 0) or 0))
    role_permissions = _role_permissions(bot_role)
    union_permissions = 0
    for role in bot_roles:
        union_permissions |= _role_permissions(role)
    everyone_role = roles_by_id.get(str(guild.get("id", "")))
    if everyone_role is not None:
        union_permissions |= _role_permissions(everyone_role)

    has_admin = bool(role_permissions & ADMINISTRATOR) or bool(
        union_permissions & ADMINISTRATOR
    )
    if has_admin:
        detail = (
            f"bot role {bot_role.get('name')!r} ({bot_role.get('id')}) has ADMINISTRATOR; "
            "Least-Privilege forbids it"
        )
        passed = False
    elif role_permissions != LEAST_PRIVILEGE:
        detail = (
            f"bot role {bot_role.get('name')!r} ({bot_role.get('id')}) permissions="
            f"{role_permissions}; expected exactly {LEAST_PRIVILEGE}"
        )
        passed = False
    else:
        detail = (
            f"bot role {bot_role.get('name')!r} ({bot_role.get('id')}) has exact "
            f"Least-Privilege permissions {LEAST_PRIVILEGE}"
        )
        passed = True
    report.add("bot_role_permissions", passed, detail, REMEDIATION_HIERARCHY)

    bot_position = int(bot_role.get("position", 0) or 0)
    if bot_position <= 0:
        report.add(
            "role_hierarchy",
            False,
            f"bot role position is {bot_position}; it must sit above @everyone (position > 0)",
            REMEDIATION_HIERARCHY,
        )
        return

    owner_id = manifest.owner_id or guild.get("owner_id")
    if not owner_id:
        report.add(
            "role_hierarchy",
            False,
            "owner_id is not set in .thevoid.json and guild response has no owner_id",
            REMEDIATION_HIERARCHY,
        )
        return
    owner_id = str(owner_id)
    guild_owner_id = str(guild.get("owner_id")) if guild.get("owner_id") else None
    owner_member: dict[str, Any] | None = None
    for candidate in members or []:
        if isinstance(candidate, dict) and str(candidate.get("user", {}).get("id", "")) == owner_id:
            owner_member = candidate
            break
    if owner_member is None and fetch_member is not None:
        try:
            owner_member = fetch_member(str(manifest.guild_id), owner_id)
        except DiscordAPIError as exc:
            if exc.status != 404:
                raise
            owner_member = None

    if owner_member is None:
        if owner_id == guild_owner_id:
            suffix = _format_roles_above_suffix(roles_by_id, bot_role)
            report.add(
                "role_hierarchy",
                True,
                (
                    f"bot role position {bot_position} is above @everyone and below the "
                    f"server owner {owner_id} (guild owner){suffix}"
                ),
            )
            return
        report.add(
            "role_hierarchy",
            False,
            f"owner_id {owner_id} is not a guild member; cannot certify vertical hierarchy",
            REMEDIATION_HIERARCHY,
        )
        return
    owner_roles = [
        roles_by_id[role_id]
        for role_id in _member_role_ids(owner_member)
        if role_id in roles_by_id
    ]
    owner_position = max(
        (int(role.get("position", 0) or 0) for role in owner_roles), default=0
    )
    if owner_position <= bot_position:
        if owner_id == guild_owner_id and owner_position == 0:
            suffix = _format_roles_above_suffix(roles_by_id, bot_role)
            report.add(
                "role_hierarchy",
                True,
                (
                    f"bot role position {bot_position} is above @everyone and below the "
                    f"server owner {owner_id} (guild owner without explicit role){suffix}"
                ),
            )
            return
        report.add(
            "role_hierarchy",
            False,
            (
                f"bot role position {bot_position} is not below owner {owner_id} "
                f"top role position {owner_position}"
            ),
            REMEDIATION_HIERARCHY,
        )
        return
    owner_top_role_ids = {
        str(role["id"])
        for role in owner_roles
        if int(role.get("position", 0) or 0) == owner_position
    }
    suffix = _format_roles_above_suffix(
        roles_by_id,
        bot_role,
        exclude_ids=owner_top_role_ids,
    )
    report.add(
        "role_hierarchy",
        True,
        (
            f"bot role position {bot_position} is above @everyone and below "
            f"owner {owner_id} role position {owner_position}{suffix}"
        ),
    )


def _roles_above_bot(
    roles_by_id: dict[str, dict[str, Any]],
    bot_role: dict[str, Any],
    *,
    exclude_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    bot_position = int(bot_role.get("position", 0) or 0)
    excluded = set(exclude_ids or ())
    excluded.add(str(bot_role.get("id", "")))
    above = [
        role
        for role_id, role in roles_by_id.items()
        if role_id not in excluded
        and int(role.get("position", 0) or 0) > bot_position
    ]
    return sorted(above, key=lambda role: int(role.get("position", 0) or 0), reverse=True)


def _format_roles_above_suffix(
    roles_by_id: dict[str, dict[str, Any]],
    bot_role: dict[str, Any],
    *,
    exclude_ids: set[str] | None = None,
    limit: int = 5,
) -> str:
    above = _roles_above_bot(roles_by_id, bot_role, exclude_ids=exclude_ids)
    if not above:
        return ""
    shown = ", ".join(
        f"{role.get('name')!r} (pos {int(role.get('position', 0) or 0)})"
        for role in above[:limit]
    )
    remaining = len(above) - limit
    if remaining > 0:
        shown = f"{shown}, +{remaining} more"
    return f"; roles above bot (not manageable via API): {shown}"


def _changelog_admin_bypass_suffix(
    manifest: Manifest,
    guild: dict[str, Any],
    admin_members: list[dict[str, Any]],
) -> str:
    if not manifest.changelog_channel_id:
        return ""
    owner_id = str(manifest.owner_id or guild.get("owner_id") or "").strip()
    extra_admins = [
        member
        for member in admin_members
        if str(member.get("user", {}).get("id", "")) != owner_id
    ]
    if not extra_admins:
        return ""
    listing = ", ".join(
        f"{_member_display(member)} ({member.get('user', {}).get('id')})"
        for member in extra_admins
    )
    return (
        f"; WARNING: Administrator bypasses #changelog overwrites for members "
        f"other than owner_id {owner_id or '(unset)'}: {listing}"
    )


def _administrator_members(
    roles: list[dict[str, Any]], members: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    admin_role_ids = {
        str(role["id"])
        for role in roles
        if isinstance(role, dict)
        and "id" in role
        and (_role_permissions(role) & ADMINISTRATOR)
    }
    admin_members: list[dict[str, Any]] = []
    for member in members:
        if not isinstance(member, dict):
            continue
        role_ids = set(_member_role_ids(member))
        if role_ids & admin_role_ids:
            admin_members.append(member)
    return admin_members


def _check_administrator_members(
    report: DoctorReport,
    manifest: Manifest,
    guild: dict[str, Any],
    roles: list[dict[str, Any]],
    members: list[dict[str, Any]],
    admin_members: list[dict[str, Any]] | None = None,
) -> None:
    if admin_members is None:
        admin_members = _administrator_members(roles, members)

    guild_owner_id = str(guild.get("owner_id")) if guild.get("owner_id") else None
    owner_id = str(manifest.owner_id or guild_owner_id) if (manifest.owner_id or guild_owner_id) else None
    allowed_ids = {value for value in (owner_id, guild_owner_id) if value}
    unauthorized = [
        member
        for member in admin_members
        if str(member.get("user", {}).get("id", "")) not in allowed_ids
    ]
    if unauthorized:
        listing = ", ".join(
            f"{_member_display(member)} ({member.get('user', {}).get('id')})"
            for member in unauthorized
        )
        report.add(
            "administrator_members",
            False,
            f"members holding Administrator besides owner: {listing}"
            f"{_changelog_admin_bypass_suffix(manifest, guild, admin_members)}",
            REMEDIATION_HIERARCHY,
        )
        return

    names = ", ".join(
        f"{_member_display(member)} ({member.get('user', {}).get('id')})"
        for member in admin_members
    )
    if not admin_members and not (owner_id and owner_id == guild_owner_id):
        report.add(
            "administrator_members",
            False,
            "owner_id break-glass account has no Administrator role and is not the guild owner",
            REMEDIATION_HIERARCHY,
        )
        return
    report.add(
        "administrator_members",
        True,
        f"Administrator members restricted to break-glass owner: {names or guild_owner_id}"
        f"{_changelog_admin_bypass_suffix(manifest, guild, admin_members)}",
    )


def _check_changelog(
    report: DoctorReport,
    manifest: Manifest,
    client: Any,
    *,
    bot_user_id: str,
    guild: dict[str, Any],
    admin_members: list[dict[str, Any]] | None,
) -> None:
    if not manifest.changelog_channel_id:
        report.add(
            "changelog",
            True,
            "changelog_channel_id is not configured; private #changelog audit skipped "
            "(run `theVoid changelog ensure`)",
        )
        return

    try:
        audit = audit_changelog_channel(
            client, manifest, bot_user_id=bot_user_id
        )
    except (DiscordAPIError, ChannelError) as exc:
        detail = f"changelog audit failed: {exc}"
        report.add("changelog_channel", False, detail, REMEDIATION_CHANGELOG)
        report.add(
            "changelog_dual_mark",
            False,
            "cannot verify [OOC] dual-mark because changelog audit failed",
            REMEDIATION_CHANGELOG,
        )
        report.add(
            "changelog_overwrites",
            False,
            "cannot verify overwrites because changelog audit failed",
            REMEDIATION_CHANGELOG,
        )
    else:
        channel_id = audit["channel_id"]
        report.add(
            "changelog_channel",
            audit["exists_ok"],
            (
                f"channel {channel_id} exists as text channel #{audit.get('name')} "
                f"in guild {manifest.guild_id}"
                if audit["exists_ok"]
                else "; ".join(audit["existence_issues"])
            ),
            REMEDIATION_CHANGELOG,
        )
        report.add(
            "changelog_dual_mark",
            audit["dual_mark_ok"],
            (
                f"channel {channel_id} has [OOC] topic and localized pinned notice "
                f"for locale {manifest.locale!r}"
                if audit["dual_mark_ok"]
                else "; ".join(audit["dual_mark_issues"])
            ),
            REMEDIATION_CHANGELOG,
        )
        report.add(
            "changelog_overwrites",
            audit["overwrites_ok"],
            (
                f"channel {channel_id} enforces strict #changelog overwrites "
                "(@everyone denied VIEW, bot allowed, owner read-only)"
                if audit["overwrites_ok"]
                else "; ".join(audit["overwrite_issues"])
            ),
            REMEDIATION_CHANGELOG,
        )

    if admin_members is None:
        report.add(
            "changelog_administrator_bypass",
            False,
            "cannot audit Administrator bypass of #changelog overwrites: "
            "guild member list unavailable",
            REMEDIATION_INTENTS,
        )
        return
    owner_id = str(manifest.owner_id or guild.get("owner_id") or "").strip()
    extra_admins = [
        member
        for member in admin_members
        if str(member.get("user", {}).get("id", "")) != owner_id
    ]
    if extra_admins:
        listing = ", ".join(
            f"{_member_display(member)} ({member.get('user', {}).get('id')})"
            for member in extra_admins
        )
        report.add(
            "changelog_administrator_bypass",
            False,
            f"WARNING: Administrator members other than owner_id "
            f"{owner_id or '(unset)'} bypass #changelog channel overwrites: {listing}",
            REMEDIATION_HIERARCHY,
        )
        return
    report.add(
        "changelog_administrator_bypass",
        True,
        f"no Administrator members besides owner_id {owner_id or '(unset)'} bypass "
        "#changelog overwrites",
    )


def _check_bug_reports(
    report: DoctorReport,
    manifest: Manifest,
    client: Any,
    *,
    bot_user_id: str,
) -> None:
    if not callable(getattr(client, "get_guild_channels", None)):
        return
    try:
        audit = audit_bug_reports_channel(
            client, manifest, bot_user_id=bot_user_id
        )
    except (DiscordAPIError, ChannelError) as exc:
        report.add(
            "bug_reports_channel",
            False,
            f"bug-reports audit failed: {exc}",
            REMEDIATION_BUG_REPORTS,
        )
        return
    if not audit["found"]:
        report.add(
            "bug_reports_channel",
            True,
            "#bug-reports is not configured; baseline audit skipped "
            "(run `theVoid bug-reports ensure`)",
        )
        return
    issues = (
        audit["existence_issues"] + audit["topic_issues"] + audit["overwrite_issues"]
    )
    report.add(
        "bug_reports_channel",
        audit["ok"],
        (
            f"channel {audit['channel_id']} (#{audit['name']}) is top-level [OOC], "
            "always writable, and keeps bot overwrite (ADR-0001)"
            if audit["ok"]
            else "; ".join(issues)
        ),
        REMEDIATION_BUG_REPORTS,
    )


def run_doctor(
    manifest: Manifest,
    credentials: Credentials,
    client: Any,
) -> DoctorReport:
    report = DoctorReport()
    credentials_ok = credential_check(credentials.path)
    report.checks.append(credentials_ok)
    if not credentials_ok.passed:
        return report

    guild_id = manifest.guild_id
    if not guild_id:
        report.add(
            "guild_id",
            False,
            "manifest is missing 'guild_id'; cannot certify guild checks",
            REMEDIATION_INSTALL_AUTH,
        )
        return report

    try:
        application = client.get_current_application()
    except DiscordAPIError as exc:
        report.add(
            "application",
            False,
            f"GET /applications/@me failed: {exc}",
            REMEDIATION_APP_BASICS,
        )
        return report
    if not isinstance(application, dict):
        report.add(
            "application",
            False,
            "GET /applications/@me returned a non-object response",
            REMEDIATION_APP_BASICS,
        )
        return report
    _check_application(report, application)

    try:
        current_user = client.get_current_user()
    except DiscordAPIError as exc:
        report.add(
            "bot_user",
            False,
            f"GET /users/@me failed: {exc}",
            REMEDIATION_APP_BASICS,
        )
        return report
    raw_id = current_user.get("id") if isinstance(current_user, dict) else None
    bot_user_id = (
        str(raw_id).strip()
        if isinstance(raw_id, (str, int)) and not isinstance(raw_id, bool)
        else ""
    )
    if not bot_user_id:
        detail = (
            "GET /users/@me returned a non-object response"
            if not isinstance(current_user, dict)
            else f"GET /users/@me returned a missing or invalid 'id': {raw_id!r}"
        )
        report.add("bot_user", False, detail, REMEDIATION_APP_BASICS)
        return report

    try:
        guild = client.get_guild(guild_id)
        roles = client.get_guild_roles(guild_id)
        member = client.get_guild_member(guild_id, bot_user_id)
    except DiscordAPIError as exc:
        report.add(
            "guild_access",
            False,
            f"guild/roles/member query failed: {exc}",
            REMEDIATION_INSTALL_AUTH,
        )
        return report
    if not isinstance(guild, dict) or not isinstance(roles, list) or not isinstance(member, dict):
        report.add(
            "guild_access",
            False,
            "guild/roles/member response has an unexpected shape",
            REMEDIATION_INSTALL_AUTH,
        )
        return report

    members: list[dict[str, Any]] | None
    members_error: DiscordAPIError | None = None
    try:
        fetched = client.get_guild_members(guild_id)
        members = fetched if isinstance(fetched, list) else []
    except DiscordAPIError as exc:
        members = None
        members_error = exc

    fetch_member = getattr(client, "get_guild_member", None)
    _check_bot_role_and_hierarchy(
        report,
        manifest,
        guild,
        roles,
        member,
        members,
        fetch_member,
    )

    admin_members: list[dict[str, Any]] | None = None
    if members_error is not None or members is None:
        report.add(
            "administrator_members",
            False,
            f"GET /guilds/{guild_id}/members failed; cannot audit Administrator members: "
            f"{members_error or 'empty response'}",
            REMEDIATION_INTENTS,
        )
    else:
        admin_members = _administrator_members(roles, members)
        _check_administrator_members(
            report, manifest, guild, roles, members, admin_members
        )

    _check_changelog(
        report,
        manifest,
        client,
        bot_user_id=bot_user_id,
        guild=guild,
        admin_members=admin_members,
    )

    _check_bug_reports(
        report,
        manifest,
        client,
        bot_user_id=bot_user_id,
    )

    return report


def report_to_dict(report: DoctorReport) -> dict[str, Any]:
    checks = [
        {
            "name": check.name,
            "status": "PASS" if check.passed else "FAIL",
            "detail": check.detail,
        }
        for check in report.checks
    ]
    passed = sum(1 for check in report.checks if check.passed)
    total = len(report.checks)
    return {
        "checks": checks,
        "passed": passed,
        "total": total,
        "ok": report.ok,
    }


def format_report(report: DoctorReport) -> str:
    lines: list[str] = []
    for check in report.checks:
        status = "PASS" if check.passed else "FAIL"
        line = f"[{status}] {check.name}: {check.detail}"
        if not check.passed and check.remediation:
            line += f" — see {check.remediation}"
        lines.append(line)
    passed = sum(1 for check in report.checks if check.passed)
    total = len(report.checks)
    if report.ok:
        lines.append(f"doctor: OK ({passed}/{total} checks passed)")
    else:
        lines.append(f"doctor: FAILED ({passed}/{total} checks passed)")
    return "\n".join(lines)
