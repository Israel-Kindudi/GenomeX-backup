"""
fingerprint_audit_v2.py
Audit v2 fingerprints against spec, with correct units (ticks vs bars).
"""

import json, csv
from pathlib import Path
from collections import defaultdict

INPUT_JSON  = "syntx_fingerprints_v2.json"
OUTPUT_JSON = "fingerprint_audit_v2.json"
OUTPUT_CSV  = "fingerprint_audit_v2.csv"

# Approximate ticks-per-bar (from your sample: 60 ticks/min on M1)
TICKS_PER_MINUTE = 60
TF_MINUTES = {"M1": 1, "M5": 5, "M15": 15}


def ticks_to_bars(ticks: int, tf: str) -> float:
    """Convert a tick count to bars at this timeframe."""
    minutes = ticks / TICKS_PER_MINUTE
    return minutes / TF_MINUTES.get(tf, 1)


def check_present(value, lo=5, hi=1e9):
    return "PASS" if value is not None and lo <= value <= hi else "FAIL"


def check_range(value, lo, hi):
    return "PASS" if value is not None and lo <= value <= hi else "FAIL"


def rule_jump_interval(fp, param_ticks, tf, tol=0.35):
    """
    Spec: jumps every N TICKS. Measured: intervals in BARS.
    Expected bars = (N / ticks_per_minute) / tf_minutes.
    """
    expected_bars = ticks_to_bars(param_ticks, tf)
    lo, hi = expected_bars * (1 - tol), expected_bars * (1 + tol)
    j = fp.get("jumps") or {}
    measured = j.get("interval_median")
    status = check_range(measured, lo, hi)
    return {
        "check": "jump_interval_bars",
        "value": measured,
        "expected_range": [round(lo, 2), round(hi, 2)],
        "unit": "bars",
        "note": f"spec={param_ticks} ticks → {expected_bars:.2f} bars @{tf}",
        "status": status,
    }


def evaluate(fp):
    meta = fp.get("metadata", {})
    fam = (meta.get("family") or "").upper()
    param = meta.get("param")
    tf = meta.get("timeframe", "M1")

    checks = []

    if fam == "PAINX":
        bias = fp.get("direction_bias", 0)
        checks.append({"check": "up_bias", "value": round(bias, 3),
                       "expected_range": [0.55, 0.98], "unit": "",
                       "status": check_range(bias, 0.55, 0.98)})
        cnt = (fp.get("jumps") or {}).get("count", 0)
        checks.append({"check": "jumps_present", "value": cnt,
                       "expected_range": [3, 1e9], "unit": "events",
                       "status": check_present(cnt, 3)})
        if isinstance(param, int):
            checks.append(rule_jump_interval(fp, param, tf))

    elif fam == "GAINX":
        bias = fp.get("direction_bias", 0.5)
        checks.append({"check": "down_bias", "value": round(bias, 3),
                       "expected_range": [0.02, 0.45], "unit": "",
                       "status": check_range(bias, 0.02, 0.45)})
        cnt = (fp.get("jumps") or {}).get("count", 0)
        checks.append({"check": "jumps_present", "value": cnt,
                       "expected_range": [3, 1e9], "unit": "events",
                       "status": check_present(cnt, 3)})
        if isinstance(param, int):
            checks.append(rule_jump_interval(fp, param, tf))

    elif fam == "FLIPX":
        bias = fp.get("direction_bias", 0.5)
        checks.append({"check": "neutral_bias", "value": round(bias, 4),
                       "expected_range": [0.48, 0.52], "unit": "",
                       "status": check_range(bias, 0.48, 0.52)})

    elif fam in ("BREAKX", "SWITCHX", "TRENDX"):
        up = (fp.get("jumps_up") or {}).get("count", 0)
        dn = (fp.get("jumps_down") or {}).get("count", 0)
        checks.append({"check": "jumps_up", "value": up,
                       "expected_range": [1, 1e9], "unit": "events",
                       "status": check_present(up, 1)})
        checks.append({"check": "jumps_down", "value": dn,
                       "expected_range": [1, 1e9], "unit": "events",
                       "status": check_present(dn, 1)})

    elif fam == "PLUSX":
        ss = fp.get("step_sequence") or {}
        kind = ss.get("kind")
        checks.append({"check": "arithmetic", "value": kind,
                       "expected_range": ["arithmetic"], "unit": "",
                       "status": "PASS" if kind == "arithmetic" else "FAIL"})

    elif fam == "FIBOX":
        ss = fp.get("step_sequence") or {}
        kind = ss.get("kind")
        ratio = ss.get("median_ratio")
        checks.append({"check": "fibonacci_kind", "value": kind,
                       "expected_range": ["fibonacci"], "unit": "",
                       "status": "PASS" if kind == "fibonacci" else "FAIL"})
        checks.append({"check": "fib_ratio", "value": ratio,
                       "expected_range": [1.55, 1.70], "unit": "",
                       "status": check_range(ratio, 1.55, 1.70)})

    elif fam in ("FX VOL", "SFX VOL"):
        nc = fp.get("news_cycle") or {}
        pm = nc.get("period_minutes_median")
        # FX Vol has no news spec; SFX Vol does.
        if fam == "SFX VOL":
            checks.append({"check": "news_period_min", "value": pm,
                           "expected_range": [15, 45], "unit": "min",
                           "status": check_range(pm, 15, 45)})
        else:
            # Just sanity: should be non-null
            checks.append({"check": "news_detected", "value": nc.get("bursts"),
                           "expected_range": [3, 1e9], "unit": "bursts",
                           "status": check_present(nc.get("bursts"), 3)})

    statuses = [c["status"] for c in checks]
    if all(s == "PASS" for s in statuses):
        verdict = "MATCHES_SPEC"
    elif any(s == "FAIL" for s in statuses):
        verdict = "DEVIATES_FROM_SPEC"
    elif not checks:
        verdict = "UNCLASSIFIED"
    else:
        verdict = "PARTIAL"

    return {"checks": checks, "verdict": verdict}


def main():
    data = json.loads(Path(INPUT_JSON).read_text(encoding="utf-8"))
    fingerprints = data.get("fingerprints", [])

    audit = {"source": INPUT_JSON, "file_count": len(fingerprints), "files": []}
    by_family = defaultdict(lambda: {"total": 0, "match": 0, "deviate": 0})

    for fp in fingerprints:
        name = fp.get("file", "?")
        meta = fp.get("metadata", {})
        fam  = meta.get("family") or "unknown"

        if fp.get("status") != "ok":
            audit["files"].append({"file": name, "family": fam,
                                   "verdict": "SKIPPED",
                                   "reason": fp.get("reason") or fp.get("error"),
                                   "checks": []})
            by_family[fam]["total"] += 1
            continue

        r = evaluate(fp)
        audit["files"].append({"file": name, "family": fam,
                               "param": meta.get("param"),
                               "tf": meta.get("timeframe"),
                               "verdict": r["verdict"], "checks": r["checks"]})
        by_family[fam]["total"] += 1
        if r["verdict"] == "MATCHES_SPEC":
            by_family[fam]["match"] += 1
        else:
            by_family[fam]["deviate"] += 1

    audit["summary_by_family"] = dict(by_family)
    Path(OUTPUT_JSON).write_text(json.dumps(audit, indent=2, default=str), encoding="utf-8")
    print(f"Saved -> {OUTPUT_JSON}")

    # CSV
    with open(OUTPUT_CSV, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["file","family","param","tf","verdict","check","value",
                    "lo","hi","unit","status","note"])
        for f in audit["files"]:
            for c in f.get("checks", []):
                rng = c.get("expected_range", [None, None])
                w.writerow([f["file"], f["family"], f.get("param"), f.get("tf"),
                            f["verdict"], c["check"], c["value"],
                            rng[0] if rng else "", rng[1] if len(rng) > 1 else "",
                            c.get("unit",""), c["status"], c.get("note","")])
    print(f"Saved -> {OUTPUT_CSV}")

    # Console
    print("\n" + "="*78)
    print("FINGERPRINT AUDIT v2")
    print("="*78)
    for fam in sorted(by_family):
        s = by_family[fam]
        flag = "✅" if s["deviate"] == 0 and s["match"] > 0 else \
               ("⚠️ " if s["match"] > 0 else "❌")
        print(f"\n{flag} {fam}  ({s['match']}/{s['total']} match, {s['deviate']} deviate)")
        print("-"*78)
        for f in audit["files"]:
            if f["family"] != fam: continue
            tag = {"MATCHES_SPEC":"PASS","DEVIATES_FROM_SPEC":"FAIL",
                   "SKIPPED":"SKIP"}.get(f["verdict"], "PART")
            details = [f"{c['check']}={c['value']}" for c in f.get("checks",[])
                       if c["status"] != "PASS"]
            line = f"  [{tag}] {f['file']:<40}"
            if details: line += "  " + ", ".join(details[:3])
            print(line)


if __name__ == "__main__":
    main()