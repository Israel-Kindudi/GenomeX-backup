"""GenX v2 — clean-room rebuild of the operator → VPS → client pipeline.

Top-level package. Sub-packages:
  genx.operator  — runs on the operator PC (engine + MM + uploader, A1 supervisor)
  genx.bridge    — runs on the VPS (bridge server, auth, dashboards, engine endpoint)
  genx.client    — runs on each client PC (bridge client)
  genx.shared    — constants both sides need (no MT5, no asyncio)
"""

__version__ = "2.0.0-step1"