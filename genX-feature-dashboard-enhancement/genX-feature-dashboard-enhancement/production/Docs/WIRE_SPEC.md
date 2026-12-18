# GenX — Engine ↔ VPS Wire Specification

**Version:** 1.0
**Status:** Draft — Step 1 of the topology reframe
**Owner:** Operator PC (`engine_uploader.py`) and VPS (`bridge_server.py`)

---

## 1. Purpose

This document defines the contract between the **operator PC** (Windows, runs
the strategy engine and master MT5) and the **VPS** (Linux, aggregates state
and broadcasts to customers).

It is the *only* file either side must read to understand the wire. The
`Order` dataclass lives in `signal_bus.py` and is treated as canonical; this
document describes how it travels over a WebSocket without losing fidelity.

---

## 2. Topology
