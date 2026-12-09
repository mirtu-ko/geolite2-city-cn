#!/usr/bin/env python3
"""Compare one mmdb file against the other on both truth sets (34 article
samples + 93 ground-truth rows). Used to get the v2 backup's numbers on the
same sets the v3 finished file was tested on.

Usage: python3 compare_mmdb.py <mmdb-path>
Writes nothing; prints a summary table.
"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path("/home/hatch/workspace/umami-geo-cn")
WORK = ROOT / "work"
HERE = WORK / "v3"

CITY_EQUIV = {"Kunshan": {"Kunshan", "Suzhou"}}


def city_match(gt_city, got_en):
    if not got_en:
        return False
    return got_en == gt_city or got_en in CITY_EQUIV.get(gt_city, set())


def norm_city_zh(name):
    if not name or name == "0":
        return None
    s = name.strip()
    for a, b in (("恩施土家族苗族自治州", "恩施"), ("甘孜藏族自治州", "甘孜"),
                 ("果洛藏族自治州", "果洛")):
        if s == a:
            return b
    if s.endswith("市") and len(s) > 1:
        s = s[:-1]
    return s


def main():
    path = sys.argv[1]
    # ---- 34 article samples ----
    article = json.load(open(HERE / "results.json"))  # v3 run: rows carry truth
    ips34 = [r["ip"] for r in article["rows"]]
    out = subprocess.run(
        ["node", str(HERE / "lookup_mmdb.js"), path,
         str(ROOT / "data/GeoLite2-City.mmdb"), *ips34],
        capture_output=True, text=True, check=True)
    mm = json.loads(out.stdout)
    by_ip = {r["ip"]: r for r in mm["rows"]}
    n_prov = n_city = 0
    for r in article["rows"]:
        t = by_ip[r["ip"]]["merged"]
        if t["region"] == r["truth"]["province_iso"]:
            n_prov += 1
        if t["city_zh"] and norm_city_zh(t["city_zh"]) == r["truth"]["city_norm"]:
            n_city += 1
    print(f"34 article: prov {n_prov}/34, city {n_city}/34")
    # ---- 93 ground truth ----
    gt = json.load(open(WORK / "ground-truth" / "ground_truth.json"))
    ips93 = [g["ip"] for g in gt]
    out = subprocess.run(
        ["node", str(HERE / "lookup_mmdb.js"), path,
         str(ROOT / "data/GeoLite2-City.mmdb"), *ips93],
        capture_output=True, text=True, check=True)
    mm = json.loads(out.stdout)
    by_ip = {r["ip"]: r for r in mm["rows"]}
    v4 = [g for g in gt if "." in g["ip"]]
    v6 = [g for g in gt if ":" in g["ip"]]
    for name, sub in (("all93", gt), ("v4", v4), ("v6", v6)):
        po = sum(1 for g in sub if by_ip[g["ip"]]["merged"]["region"] == g["province"])
        co = sum(1 for g in sub if city_match(g["city"], by_ip[g["ip"]]["merged"]["city_en"]))
        print(f"93GT {name}: prov {po}/{len(sub)}, city {co}/{len(sub)}")
    print("metadata:", mm["metadata"]["merged"])


if __name__ == "__main__":
    main()
