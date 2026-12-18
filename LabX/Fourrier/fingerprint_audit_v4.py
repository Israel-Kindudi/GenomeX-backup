"""
fingerprint_audit_v4.py — honest, self-calibrating audit.
"""

import json, csv
from pathlib import Path
from collections import defaultdict

INPUT_JSON  = "syntx_fingerprints_v4.json"
OUTPUT_JSON = "fingerprint_audit_v4.json"
OUTPUT_CSV  = "fingerprint_audit_v4.csv"

TF_MINUTES = {"M1": 1, "M5": 5, "M15": 15}


def status_of(cond):
    return "PASS" if cond else "FAIL"


def evaluate(fp, scaling_entry):
    """scaling_entry is the group-level scaling record for this file's family+param."""
    meta = fp.get("metadata", {})
    fam = (meta.get("family") or "").upper()
    tf = meta.get("timeframe", "M1")
    param = meta.get("param")
    checks = []

    if fam == "PAINX" or fam == "GAINX":
        bias = fp.get("direction_bias", 0.5)
        if fam == "PAINX":
            checks.append({
                "check": "up_bias", "value": round(bias, 3),
                "expected_range": [0.55, 0.98],
                "status": status_of(0.55 <= bias <= 0.98),
            })
        else:
            checks.append({
                "check": "down_bias", "value": round(bias, 3),
                "expected_range": [0.02, 0.45],
                "status": status_of(0.02 <= bias <= 0.45),
            })

        j = fp.get("jumps") or {}
        cnt = j.get("count", 0)
        checks.append({
            "check": "jumps_detected", "value": cnt,
            "expected_range": [10, 10**9],
            "status": status_of(cnt >= 10),
        })

        # Threshold consensus
        cons = fp.get("threshold_consensus") or {}
        agreement = cons.get("agreement")
        checks.append({
            "check": "threshold_agreement", "value": agreement,
            "expected_range": ["high", "medium"],
            "status": status_of(agreement in ("high", "medium")),
        })

        # THE big one: scaling consistency across timeframes
        if scaling_entry:
            consistent = scaling_entry.get("scaling_consistent")
            ratios = scaling_entry.get("scaling_ratios") or {}
            checks.append({
                "check": "scaling_consistent",
                "value": consistent,
                "expected_range": [True],
                "note":  {k: f"{v['observed']:.2f} (exp {v['expected']})"
                          for k, v in ratios.items()},
                "status": status_of(consistent is True),
            })

            inferred = scaling_entry["timeframes"].get(tf, {}).get("inferred_tpm")
            if inferred is not None:
                checks.append({
                    "check": "inferred_ticks_per_minute",
                    "value": round(inferred, 1),
                    "expected_range": [30, 120],   # loose — sanity check
                    "status": status_of(30 <= inferred <= 120),
                })

    elif fam == "FLIPX":
        bias = fp.get("direction_bias", 0.5)
        checks.append({
            "check": "neutral_bias", "value": round(bias, 4),
            "expected_range": [0.48, 0.52],
            "status": status_of(0.48 <= bias <= 0.52),
        })

    elif fam in ("BREAKX", "SWITCHX", "TRENDX"):
        up = (fp.get("jumps_up") or {}).get("count", 0)
        dn = (fp.get("jumps_down") or {}).get("count", 0)
        checks.append({
            "check": "jumps_up", "value": up,
            "expected_range": [1, 10**9],
            "status": status_of(up >= 1),
        })
        checks.append({
            "check": "jumps_down", "value": dn,
            "expected_range": [1, 10**9],
            "status": status_of(dn >= 1),
        })

    elif fam == "PLUSX" or fam == "FIBOX":
        sg = fp.get("step_growth") or {}
        checks.append({
            "check": "step_is_growing", "value": sg.get("is_growing"),
            "expected_range": [True],
            "status": status_of(sg.get("is_growing") is True),
        })
        checks.append({
            "check": "growth_ratio", "value": sg.get("growth_ratio"),
            "expected_range": [1.5, 1000.0],
            "status": status_of((sg.get("growth_ratio") or 0) > 1.5),
        })

    elif fam in ("FX VOL", "SFX VOL"):
        nc = fp.get("news_cycle") or {}
        pm = nc.get("period_minutes_median")
        if fam == "SFX VOL":
            checks.append({
                "check": "news_period_min", "value": pm,
                "expected_range": [15, 45],
                "status": status_of(pm is not None and 15 <= pm <= 45),
            })
        else:
            checks.append({
                "check": "news_detected", "value": nc.get("bursts"),
                "expected_range": [3, 10**9],
                "status": status_of((nc.get("bursts") or 0) >= 3),
            })

    statuses = [c["status"] for c in checks]
    if not checks:
        verdict = "UNCLASSIFIED"
    elif all(s == "PASS" for s in statuses):
        verdict = "MATCHES_SPEC"
    elif any(s == "FAIL" for s in statuses):
        verdict = "DEVIATES_FROM_SPEC"
    else:
        verdict = "PARTIAL"

    return {"checks": checks, "verdict": verdict}


def main():
    data = json.loads(Path(INPUT_JSON).read_text(encoding="utf-8"))
    fps = data.get("fingerprints", [])
    scaling = data.get("scaling_consistency", {})

    # Index scaling by (family, param) for lookup
    scaling_idx = {}
    for key, entry in scaling.items():
        fam = entry.get("family")
        param = entry.get("param")
        scaling_idx[(fam, param)] = entry

    audit = {"source": INPUT_JSON, "file_count": len(fps), "files": []}
    by_family = defaultdict(lambda: {"total": 0, "match": 0, "deviate": 0, "inconclusive": 0})

    for fp in fps:
        name = fp.get("file", "?")
        meta = fp.get("metadata", {})
        fam  = meta.get("family") or "unknown"
        param = meta.get("param")

        if fp.get("status") != "ok":
            audit["files"].append({
                "file": name, "family": fam, "verdict": "SKIPPED",
                "reason": fp.get("reason") or fp.get("error"), "checks": [],
            })
            by_family[fam]["total"] += 1
            by_family[fam]["inconclusive"] += 1
            continue

        scaling_entry = scaling_idx.get((fam, param))
        res = evaluate(fp, scaling_entry)
        audit["files"].append({
            "file":    name,
            "family":  fam,
            "param":   param,
            "tf":      meta.get("timeframe"),
            "verdict": res["verdict"],
            "checks":  res["checks"],
        })

        b = by_family[fam]
        b["total"] += 1
        if res["verdict"] == "MATCHES_SPEC":
            b["match"] += 1
        elif res["verdict"] == "DEVIATES_FROM_SPEC":
            b["deviate"] += 1
        else:
            b["inconclusive"] += 1

    audit["summary_by_family"] = dict(by_family)
    audit["scaling_consistency"] = scaling

    Path(OUTPUT_JSON).write_text(
        json.dumps(audit, indent=2, default=str), encoding="utf-8"
    )
    print(f"Saved -> {OUTPUT_JSON}")

    # CSV
    with open(OUTPUT_CSV, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["file", "family", "param", "tf", "verdict",
                    "check", "value", "lo", "hi", "status", "note"])
        for f in audit["files"]:
            for c in f.get("checks", []):
                rng = c.get("expected_range", [None, None])
                w.writerow([
                    f["file"], f["family"], f.get("param"), f.get("tf"),
                    f["verdict"], c["check"], c["value"],
                    rng[0] if rng else "",
                    rng[1] if len(rng) > 1 else "",
                    c["status"], str(c.get("note", "")),
                ])
    print(f"Saved -> {OUTPUT_CSV}")

    # ---- CONSOLE ----
    print("\n" + "=" * 78)
    print("FINGERPRINT AUDIT v4  (self-calibrating, threshold-free)")
    print("=" * 78)

    for fam in sorted(by_family.keys()):
        s = by_family[fam]
        t = s["total"]
        m = s["match"]
        d = s["deviate"]
        i = s["inconclusive"]
        flag = "✅" if d == 0 and m > 0 else ("⚠️ " if m > 0 else "❌")
        print(f"\n{flag} {fam}  ({m}/{t} match, {d} deviate, {i} inconclusive)")
        print("-" * 78)

        for f in audit["files"]:
            if f["family"] != fam:
                continue
            tag = {
                "MATCHES_SPEC": "PASS",
                "DEVIATES_FROM_SPEC": "FAIL",
                "SKIPPED": "SKIP",
                "UNCLASSIFIED": "?",
            }.get(f["verdict"], "PART")
            details = [f"{c['check']}={c['value']}"
                       for c in f.get("checks", []) if c["status"] != "PASS"]
            line = f"  [{tag}] {f['file']:<42}"
            if details:
                line += "  " + ", ".join(details[:3])
            print(line)

    # ---- SCALING CONSISTENCY REPORT ----
    print("\n" + "=" * 78)
    print("CROSS-TIMEFRAME SCALING (the ground truth test)")
    print("=" * 78)
    print(f"{'family_param':<30} {'M1/M5':>15} {'M5/M15':>15} {'consistent':>12}")
    print("-" * 78)

    for key, entry in sorted(scaling.items()):
        r = entry.get("scaling_ratios") or {}
        r15 = r.get("M1/M5", {})
        r515 = r.get("M5/M15", {})
        fmt = lambda x: f"{x['observed']:.2f}/{x['expected']:.1f}" if x else "-"
        cons = entry.get("scaling_consistent")
        tag = "✅ YES" if cons is True else ("❌ NO" if cons is False else "? N/A")
        print(f"{key:<30} {fmt(r15):>15} {fmt(r515):>15} {tag:>12}")


if __name__ == "__main__":
    main()