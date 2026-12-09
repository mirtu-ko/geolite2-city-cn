#!/usr/bin/env python3
"""v3 validation: query the finished GeoLite2-City-CN.mmdb (and the original
GeoLite2-City.mmdb) against the 93 independent ground-truth rows
(work/ground-truth/ground_truth.json) and compare province/city.

Read-only except results written next to this script (work/v3/).
Comparison is in English space: GT city is English, mmdb city.names.en is
compared directly (Kunshan county-level city under Suzhou is accepted as
either, same as the ground-truth retest). Municipalities compare by city
name (Beijing/Shanghai/Tianjin/Chongqing).

Also reads work/ground-truth/retest_results.json (read-only) to put the
finished mmdb next to its two IPv4 sources (qqwry .dat, ip2region txt)
on the same truth set.
"""
import json
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path("/home/hatch/workspace/umami-geo-cn")
WORK = ROOT / "work"
HERE = WORK / "v3"
GT = json.load(open(WORK / "ground-truth" / "ground_truth.json"))
RETEST = json.load(open(WORK / "ground-truth" / "retest_results.json"))

CITY_EQUIV = {"Kunshan": {"Kunshan", "Suzhou"}}


def city_match(gt_city, got_en):
    if not got_en:
        return False
    if got_en == gt_city:
        return True
    return got_en in CITY_EQUIV.get(gt_city, set())


def main():
    ips = [g["ip"] for g in GT]
    out = subprocess.run(
        ["node", str(HERE / "lookup_mmdb.js"),
         str(ROOT / "GeoLite2-City-CN.mmdb"), str(ROOT / "data/GeoLite2-City.mmdb"),
         *ips],
        capture_output=True, text=True, check=True)
    mm = json.loads(out.stdout)
    by_ip = {r["ip"]: r for r in mm["rows"]}

    rows = []
    for g in GT:
        t = by_ip[g["ip"]]
        row = {"ip": g["ip"], "gt_prov": g["province"], "gt_city": g["city"],
               "source": g["source"], "confidence": g["confidence"],
               "kind": g["kind"]}
        for key, label in (("merged", "finished"), ("orig", "geolite2_orig")):
            v = t[key]
            row[label] = {
                "country": v["country"] or None,
                "province_iso": v["region"] or None,
                "city_en": v["city_en"] or None,
                "city_zh": v["city_zh"] or None,
                "has_province": bool(v["region"]),
                "has_city": bool(v["city_en"]),
                "province_ok": v["region"] == g["province"],
                "city_ok": city_match(g["city"], v["city_en"]),
            }
        rows.append(row)

    def agg(sub, label):
        n = len(sub)
        if not n:
            return {"n": 0}
        po = sum(r[label]["province_ok"] for r in sub)
        co = sum(r[label]["city_ok"] for r in sub)
        hc = sum(r[label]["has_city"] for r in sub)
        hp = sum(r[label]["has_province"] for r in sub)
        return {"n": n, "province_coverage": hp, "province_agreement": po,
                "province_rate": round(po / n, 4),
                "city_coverage": hc, "city_agreement": co,
                "city_rate": round(co / n, 4),
                "city_rate_of_covered": round(co / hc, 4) if hc else None}

    v4 = [r for r in rows if "." in r["ip"]]
    v6 = [r for r in rows if ":" in r["ip"]]
    summary = {}
    for name, sub in (("all", rows), ("v4", v4), ("v6", v6)):
        summary[name] = {label: agg(sub, label)
                         for label in ("finished", "geolite2_orig")}
    for conf in ("high", "medium"):
        sub = [r for r in v4 if r["confidence"] == conf]
        summary[f"v4_{conf}"] = {label: agg(sub, label)
                                 for label in ("finished", "geolite2_orig")}
    by_source = {}
    for src in sorted({r["source"] for r in rows}):
        sub = [r for r in rows if r["source"] == src]
        by_source[src] = {label: agg(sub, label)
                          for label in ("finished", "geolite2_orig")}
    summary["by_source"] = by_source

    # finished vs original GeoLite2 cross-tab (city level, all rows)
    fixed = regressed = both_ok = both_wrong = 0
    for r in rows:
        f = r["finished"]["city_ok"]
        o = r["geolite2_orig"]["city_ok"]
        if f and not o:
            fixed += 1
        elif o and not f:
            regressed += 1
        elif f and o:
            both_ok += 1
        else:
            both_wrong += 1
    summary["finished_vs_orig_city"] = {
        "fixed_by_merge": fixed, "regressed_by_merge": regressed,
        "both_ok": both_ok, "both_wrong_or_missing": both_wrong}

    # the two IPv4 sources on the same truth set (from the ground-truth
    # retest, read-only): finished mmdb vs its inputs, v4 only.
    src_rows = {r["ip"]: r for r in RETEST["retest_rows"]}
    summary["sources_v4_from_retest"] = {
        "qqwry": {
            "province": sum(1 for r in v4 if src_rows[r["ip"]]["qqwry_prov_ok"]),
            "city": sum(1 for r in v4 if src_rows[r["ip"]]["qqwry_city_ok"]),
            "n": len(v4)},
        "ip2region": {
            "province": sum(1 for r in v4 if src_rows[r["ip"]]["i2r_prov_ok"]),
            "city": sum(1 for r in v4 if src_rows[r["ip"]]["i2r_city_ok"]),
            "n": len(v4)},
    }

    results = {
        "meta": {
            "ground_truth": "work/ground-truth/ground_truth.json (93 rows)",
            "finished": mm["metadata"]["merged"],
            "geolite2_orig": mm["metadata"]["orig"],
            "note": "city compared in English space; Kunshan accepted as "
                    "Kunshan or Suzhou (same as the ground-truth retest)",
        },
        "summary": summary,
        "rows": rows,
    }
    with open(HERE / "ground_truth_results.json", "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)

    print(f"n={len(rows)} (v4 {len(v4)}, v6 {len(v6)})")
    for name in ("all", "v4", "v6"):
        for label in ("finished", "geolite2_orig"):
            s = summary[name][label]
            print(f"{name} {label}: prov {s['province_agreement']}/{s['n']} "
                  f"(cov {s['province_coverage']}), city {s['city_agreement']}/{s['n']} "
                  f"(cov {s['city_coverage']})")
    print("finished vs orig city:", summary["finished_vs_orig_city"])
    print("sources v4 (retest):", summary["sources_v4_from_retest"])
    print("wrote ground_truth_results.json")


if __name__ == "__main__":
    main()
