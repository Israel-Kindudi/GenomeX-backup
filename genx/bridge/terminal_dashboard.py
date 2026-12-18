# FILE: C:\Users\PC\GenomeX\genx\bridge\terminal_dashboard.py
# --- BEGIN FILE ---
"""
terminal_dashboard.py — read-only text/structured view of the running VPS (step 13a).

Consumes:
  * ClientRegistry.all_sessions() / iter_clients_for_tier() — connected clients.
  * BusConsumer._stats (ConsumedStats) — dispatch counters.
  * EngineEndpoint's three sink dicts (hello/account/positions) — latest engine state.

Does NOT:
  * import bridge_server, run_all, or engine_endpoint (fed by injection).
  * write to any of the above.
  * assume key names inside the sinks (renders generically by iterating keys).
  * import MT5, operator modules, or any HTTP framework.

Dependency injection (§5.1):
  * `registry`       — ClientRegistry (12a)
  * `consumer_stats` — BusConsumer._stats (11)
  * `sinks`          — {"hello": {...}, "account": {...}, "positions": {...}}
                       (any subset; missing sinks are shown as "(not wired)")

Design note (13 kickoff, recorded):
  Sink keys are not assumed. `render()` and `snapshot()` iterate whatever is
  present. Step 14 wires richer sinks; step 13 does not guess their shape.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Optional, Protocol

from genx.vps_guard import guard_vps_import

# §7.1: no-op unless GENX_ROLE=vps.
guard_vps_import()


class _HasIterClients(Protocol):
    def iter_clients_for_tier(self, tier: str) -> Iterable[Any]: ...
    def all_sessions(self) -> Iterable[Any]: ...


@dataclass
class TerminalDashboard:
    registry: _HasIterClients
    consumer_stats: Any  # ConsumedStats — duck-typed (.popped, .dispatched, ...)
    sinks: dict[str, dict] = field(default_factory=dict)

    # ---- snapshot ----------------------------------------------------------

    def snapshot(self) -> dict:
        """Structured view of the running state. Pure function of injected deps."""
        sessions = list(self.registry.all_sessions())
        tier_counts: dict[str, int] = {}
        for s in sessions:
            tier = getattr(s, "tier", "") or "?"
            tier_counts[tier] = tier_counts.get(tier, 0) + 1

        return {
            "sessions": {
                "total": len(sessions),
                "by_tier": tier_counts,
            },
            "consumer": {
                "popped": getattr(self.consumer_stats, "popped", 0),
                "dispatched": getattr(self.consumer_stats, "dispatched", 0),
                "skipped_no_clients": getattr(
                    self.consumer_stats, "skipped_no_clients", 0
                ),
                "send_errors": getattr(self.consumer_stats, "send_errors", 0),
            },
            "engine": {
                name: self._sink_snapshot(self.sinks.get(name))
                for name in ("hello", "account", "positions")
            },
        }

    @staticmethod
    def _sink_snapshot(sink: Optional[dict]) -> dict:
        """Generic view of a sink: present?, item count, stringified values."""
        if sink is None:
            return {"wired": False, "items": 0, "data": {}}
        # Sinks may be flat state ({"status": "online"}) or a single latest
        # message nested under one key — render generically without assuming.
        return {
            "wired": True,
            "items": len(sink),
            "data": {str(k): str(v) for k, v in sink.items()},
        }

    # ---- render ------------------------------------------------------------

    def render(self) -> str:
        snap = self.snapshot()
        s = snap["sessions"]
        c = snap["consumer"]
        lines = [
            "=== GenX VPS — terminal dashboard ===",
            f"sessions: {s['total']}" + (
                " " + str(s["by_tier"]) if s["by_tier"] else ""
            ),
            f"consumer: popped={c['popped']} dispatched={c['dispatched']} "
            f"skipped={c['skipped_no_clients']} errors={c['send_errors']}",
            "",
        ]
        for name in ("hello", "account", "positions"):
            e = snap["engine"][name]
            if not e["wired"]:
                lines.append(f"{name}: (not wired)")
            else:
                lines.append(f"{name}: {e['items']} item(s)")
                for k, v in e["data"].items():
                    lines.append(f"  {k} = {v}")
        return "\n".join(lines)


# --- END FILE ---