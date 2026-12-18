# FILE: C:\Users\PC\GenomeX\genx\bridge\admin_dashboard.py
# --- BEGIN FILE ---
"""
admin_dashboard.py — read-only administrative view (step 13b).

Consumes:
  * AuthService (bridge.auth_service in prod) — user/license listing.
  * ClientRegistry.all_sessions() — connected sessions.

Does NOT:
  * import bridge_server, run_all, or engine_endpoint (fed by injection).
  * write to any of the above (no user management, no session kill).
  * import MT5, operator modules, or any HTTP framework.

Dependency injection (§5.1):
  * `auth`     — AuthService duck-type; needs `list_users()` and
                 `list_licenses_for_user(user_id)` (both present in step-12b
                 auth_service pydoc read).
  * `registry` — ClientRegistry (12a).

Rendering is plain text + structured dict; no framework.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Protocol

from genx.vps_guard import guard_vps_import

# §7.1: no-op unless GENX_ROLE=vps.
guard_vps_import()


class _HasUsers(Protocol):
    def list_users(self) -> Iterable[Any]: ...
    def list_licenses_for_user(self, user_id: str) -> Iterable[Any]: ...


class _HasAllSessions(Protocol):
    def all_sessions(self) -> Iterable[Any]: ...


@dataclass
class AdminDashboard:
    auth: _HasUsers
    registry: _HasAllSessions

    # ---- users -------------------------------------------------------------

    def user_summary(self) -> list[dict]:
        """One dict per user: id, username, plan, active, license_count."""
        out: list[dict] = []
        for u in self.auth.list_users():
            user_id = getattr(u, "user_id", getattr(u, "id", ""))
            licenses = list(self.auth.list_licenses_for_user(user_id)) if user_id else []
            out.append({
                "user_id": user_id,
                "username": getattr(u, "username", ""),
                "plan": getattr(u, "plan", ""),
                "active": bool(getattr(u, "active", False)),
                "license_count": len(licenses),
            })
        return out

    # ---- sessions ----------------------------------------------------------

    def session_summary(self) -> list[dict]:
        """One dict per connected session: session_id, tier, client_id, plan."""
        out: list[dict] = []
        for s in self.registry.all_sessions():
            md = getattr(s, "metadata", {}) or {}
            out.append({
                "session_id": getattr(s, "session_id", ""),
                "tier": getattr(s, "tier", ""),
                "client_id": getattr(s, "client_id", None),
                "plan": md.get("plan", ""),
                "username": md.get("username", ""),
            })
        return out

    # ---- snapshot / render -------------------------------------------------

    def snapshot(self) -> dict:
        users = self.user_summary()
        sessions = self.session_summary()
        return {
            "users": users,
            "sessions": sessions,
            "counts": {
                "users": len(users),
                "active_users": sum(1 for u in users if u["active"]),
                "sessions": len(sessions),
            },
        }

    def render(self) -> str:
        snap = self.snapshot()
        c = snap["counts"]
        lines = [
            "=== GenX VPS — admin dashboard ===",
            f"users: {c['users']} (active: {c['active_users']})",
            f"sessions: {c['sessions']}",
            "",
            "users:",
        ]
        if not snap["users"]:
            lines.append("  (none)")
        else:
            for u in snap["users"]:
                lines.append(
                    f"  {u['username'] or u['user_id']} "
                    f"plan={u['plan'] or '?'} "
                    f"active={u['active']} "
                    f"licenses={u['license_count']}"
                )
        lines.append("")
        lines.append("sessions:")
        if not snap["sessions"]:
            lines.append("  (none)")
        else:
            for s in snap["sessions"]:
                lines.append(
                    f"  {s['session_id']} user={s['username'] or s['client_id'] or '?'} "
                    f"tier={s['tier']} plan={s['plan'] or '?'}"
                )
        return "\n".join(lines)


# --- END FILE ---