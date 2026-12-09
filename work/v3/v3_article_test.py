#!/usr/bin/env python3
"""Independent ground-truth test of GeoLite2-City-CN using the 34 IP samples
published in the Tencent Cloud article <1万条 IP+GPS 测7家IP地址库的准确性和
成本> (2026-11-13). Sample truth = GPS reverse-geocode (Baidu) province/city/
district from the article; our DB is city-level, so only province and city are
compared (district recorded for reference only).

Sources queried per sample:
  (a) finished  GeoLite2-City-CN.mmdb  (node maxmind, same package as verify.js)
  (b) original  data/GeoLite2-City.mmdb (same)
  (c) qqwry     data/qqwry.dat (build/merge_qqwry.py parse_qqwry)
  (d) ip2region work/ip2region-eval/ipv4_source.txt (eval_i2r.py I2R class)

Comparison spaces (explicit, nothing silently equated):
  - province: ISO 3166-2 codes everywhere.
  - city: Chinese base names. Normalisation norm_city_zh(): explicit alias
    table for the three autonomous prefectures in this sample set, then strip
    one trailing "市". "州" is NOT stripped (台州/惠州/德州 are real names).
    English names are recorded for reference only; the one truth city with no
    GeoLite2 English mapping (果洛) is compared in Chinese space like the rest.
All files read-only except results.json written next to this script.
"""
import bisect
import ipaddress
import json
import math
import subprocess
import sys
from pathlib import Path

ROOT = Path("/home/hatch/workspace/umami-geo-cn")
WORK = ROOT / "work"
HERE = WORK / "v3"  # v3 copy: same test, writes next to this script

sys.path.insert(0, str(ROOT / "build"))
sys.path.insert(0, str(WORK / "ip2region-eval"))
from merge_qqwry import parse_qqwry  # noqa: E402
from eval_i2r import I2R, PROV_ZH, norm_prov  # noqa: E402

# ---------------- samples: 30 from article section 3 + 4 from section 2.1 ----
# (sec2.1 rows 7, 8, 14, 19). Format: ip, truth province, city, district.
SAMPLES = [
    ("39.182.151.228", "浙江", "温州", "龙港市", "s3"),
    ("223.98.43.4", "山东", "德州", "夏津县", "s3"),
    ("117.188.57.124", "贵州", "遵义", "红花岗区", "s3"),
    ("39.172.12.160", "浙江", "嘉兴", "海盐县", "s3"),
    ("111.58.2.68", "广西", "玉林", "北流市", "s3"),
    ("39.182.112.200", "浙江", "丽水", "缙云县", "s3"),
    ("39.128.8.172", "云南", "昆明", "呈贡区", "s3"),
    ("39.162.143.37", "河南", "郑州", "金水区", "s3"),
    ("117.153.166.72", "湖北", "恩施土家族苗族自治州", "咸丰县", "s3"),
    ("111.44.238.133", "青海", "西宁", "城西区", "s3"),
    ("223.78.226.231", "山东", "潍坊", "寿光市", "s3"),
    ("117.150.226.116", "湖北", "荆门", "掇刀区", "s3"),
    ("39.157.102.214", "北京", "北京", "大兴区", "s3"),
    ("183.198.214.76", "河北", "张家口", "怀来县", "s3"),
    ("120.213.4.237", "河南", "新乡", "长垣市", "s3"),
    ("111.2.144.144", "浙江", "温州", "苍南县", "s3"),
    ("223.79.205.170", "山东", "潍坊", "青州市", "s3"),
    ("117.147.7.139", "浙江", "杭州", "钱塘区", "s3"),
    ("120.229.156.88", "广东", "惠州", "惠东县", "s3"),
    ("111.41.98.16", "黑龙江", "鹤岗", "工农区", "s3"),
    ("112.45.172.36", "四川", "自贡", "贡井区", "s3"),
    ("120.230.253.133", "广东", "云浮", "罗定市", "s3"),
    ("117.174.225.3", "四川", "甘孜藏族自治州", "石渠县", "s3"),
    ("223.102.82.234", "辽宁", "大连", "甘井子区", "s3"),
    ("117.189.17.244", "贵州", "贵阳", "花溪区", "s3"),
    ("39.182.55.100", "浙江", "台州", "天台县", "s3"),
    ("117.188.55.224", "贵州", "遵义", "红花岗区", "s3"),
    ("183.199.86.178", "河北", "邯郸", "磁县", "s3"),
    ("183.206.17.140", "江苏", "南京", "江宁区", "s3"),
    ("39.166.34.99", "江西", "抚州", "临川区", "s3"),
    ("223.88.72.109", "河南", "郑州", "惠济区", "s2"),
    ("112.32.0.147", "安徽", "合肥", "瑶海区", "s2"),
    ("223.104.194.136", "山东", "济南", "历城区", "s2"),
    ("111.44.149.67", "青海", "果洛藏族自治州", "玛沁县", "s2"),
]

# ---------------- normalisation ----------------
CITY_ALIAS = {
    "恩施土家族苗族自治州": "恩施",
    "甘孜藏族自治州": "甘孜",
    "果洛藏族自治州": "果洛",
}


def norm_city_zh(name):
    """Chinese city name -> base name. Alias first, then strip one trailing 市.
    '州' is never stripped: 台州/惠州/德州 are complete names."""
    if not name or name == "0":
        return None
    s = name.strip()
    if s in CITY_ALIAS:
        return CITY_ALIAS[s]
    if s.endswith("市") and len(s) > 1:
        s = s[:-1]
    return s


def wilson(k, n, z=1.96):
    """Wilson 95% score interval for k/n; returns (lo, hi) as fractions."""
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    m = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return ((c - m) / d, (c + m) / d)


def main():
    ips = [s[0] for s in SAMPLES]

    # ---- (a)+(b) mmdb via node (same maxmind package as verify.js) ----
    out = subprocess.run(
        ["node", str(HERE / "lookup_mmdb.js"),
         str(ROOT / "GeoLite2-City-CN.mmdb"), str(ROOT / "data/GeoLite2-City.mmdb"), *ips],
        capture_output=True, text=True, check=True)
    mm = json.loads(out.stdout)
    mmdb = {r["ip"]: r for r in mm["rows"]}

    # ---- (c) qqwry ----
    recs = list(parse_qqwry(str(ROOT / "data/qqwry.dat")))
    starts = [r[0] for r in recs]

    def qqwry_lookup(ip):
        n = int(ipaddress.IPv4Address(ip))
        i = bisect.bisect_right(starts, n) - 1
        if i < 0 or n > recs[i][1]:
            return None
        return recs[i]  # (start, end, country_str, area_str)

    # ---- (d) ip2region (text data, same I2R class as the Dec 9 eval) ----
    i2r = I2R(WORK / "ip2region-eval/ipv4_source.txt", v6=False)

    rows = []
    for ip, prov_zh, city_zh, district_zh, section in SAMPLES:
        t_prov = PROV_ZH[prov_zh]
        t_city = norm_city_zh(city_zh)
        row = {"ip": ip, "section": section,
               "truth": {"province_zh": prov_zh, "city_zh": city_zh,
                         "district_zh": district_zh, "province_iso": t_prov,
                         "city_norm": t_city},
               "sources": {}}

        # ---- (a) finished + (b) original mmdb ----
        for key, label in (("merged", "finished"), ("orig", "geolite2_orig")):
            t = mmdb[ip][key]
            city_zh_v = t["city_zh"] or None
            has_city = bool(city_zh_v or t["city_en"])
            has_prov = bool(t["region"])
            # ZH-space comparison; if zh-CN were missing but EN present the
            # row would score False here and city_en is kept for review
            # (in practice both mmdb files always carry zh-CN with EN).
            city_ok = bool(city_zh_v) and norm_city_zh(city_zh_v) == t_city
            row["sources"][label] = {
                "raw": t, "country": t["country"] or None,
                "province_iso": t["region"] or None,
                "city_zh": city_zh_v, "city_en": t["city_en"] or None,
                "city_norm": norm_city_zh(city_zh_v) if city_zh_v else None,
                "has_province": has_prov,
                "has_city": has_city,
                "province_ok": has_prov and t["region"] == t_prov,
                "city_ok": city_ok,
            }

        # ---- (c) qqwry ----
        q = qqwry_lookup(ip)
        if q is None:
            row["sources"]["qqwry"] = {"raw": None, "has_province": False,
                                       "has_city": False, "province_ok": False,
                                       "city_ok": False}
        else:
            _, _, country, area = q
            parts = country.split("–")
            q_prov = norm_prov(parts[1]) if len(parts) >= 2 else None
            q_city_raw = parts[2] if len(parts) >= 3 else None
            row["sources"]["qqwry"] = {
                "raw": {"country": country, "area": area},
                "province_iso": q_prov, "city_zh": q_city_raw,
                "city_norm": norm_city_zh(q_city_raw) if q_city_raw else None,
                "has_province": q_prov is not None,
                "has_city": q_city_raw is not None,
                "province_ok": q_prov == t_prov,
                "city_ok": q_city_raw is not None and norm_city_zh(q_city_raw) == t_city,
            }

        # ---- (d) ip2region ----
        rec = i2r.lookup(ip)
        if rec is None:
            row["sources"]["ip2region"] = {"raw": None, "has_province": False,
                                           "has_city": False, "province_ok": False,
                                           "city_ok": False}
        else:
            country, p_zh, c_zh, isp, iso = rec
            p_iso = norm_prov(p_zh)
            row["sources"]["ip2region"] = {
                "raw": {"country": country, "province_zh": p_zh, "city_zh": c_zh,
                        "isp": isp, "iso": iso},
                "province_iso": p_iso, "city_zh": c_zh if c_zh != "0" else None,
                "city_norm": norm_city_zh(c_zh) if c_zh not in ("", "0") else None,
                "has_province": p_iso is not None,
                "has_city": c_zh not in ("", "0"),
                "province_ok": p_iso == t_prov,
                "city_ok": c_zh not in ("", "0") and norm_city_zh(c_zh) == t_city,
            }
        rows.append(row)

    # ---------------- summary ----------------
    n = len(rows)
    summary = {}
    for label in ("finished", "geolite2_orig", "qqwry", "ip2region"):
        hp = sum(r["sources"][label]["has_province"] for r in rows)
        po = sum(r["sources"][label]["province_ok"] for r in rows)
        hc = sum(r["sources"][label]["has_city"] for r in rows)
        co = sum(r["sources"][label]["city_ok"] for r in rows)
        wlo, whi = wilson(co, n)
        summary[label] = {
            "n": n,
            "province_coverage": hp, "province_agreement": po,
            "province_agreement_rate_of_n": round(po / n, 4),
            "province_agreement_rate_of_covered": round(po / hp, 4) if hp else None,
            "city_coverage": hc, "city_agreement": co,
            "city_agreement_rate_of_n": round(co / n, 4),
            "city_agreement_rate_of_covered": round(co / hc, 4) if hc else None,
            "city_agreement_wilson95_of_n": [round(wlo, 4), round(whi, 4)],
            "province_mismatch_ips": [r["ip"] for r in rows
                                      if not r["sources"][label]["province_ok"]],
            "city_mismatch_or_missing_ips": [r["ip"] for r in rows
                                             if not r["sources"][label]["city_ok"]],
        }

    # finished vs original GeoLite2 cross-tab (city level)
    fixed = regressed = both_ok = both_wrong = 0
    for r in rows:
        f = r["sources"]["finished"]["city_ok"]
        o = r["sources"]["geolite2_orig"]["city_ok"]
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

    results = {
        "meta": {
            "article": "1万条 IP+GPS 测7家IP地址库的准确性和成本",
            "article_url": "https://developer.cloud.tencent.com/article/2783322?policyId=1003",
            "article_date": "2026-11-13",
            "n_samples": n,
            "samples_from_section3": sum(1 for s in SAMPLES if s[4] == "s3"),
            "samples_from_section2_1_only": sum(1 for s in SAMPLES if s[4] == "s2"),
            "truth": "GPS (WGS-84) reverse-geocoded by Baidu Maps to province/city/district; "
                     "only province and city are compared (DB is city-level)",
            "sources": {
                "finished": {"file": "GeoLite2-City-CN.mmdb",
                             "metadata": mm["metadata"]["merged"]},
                "geolite2_orig": {"file": "data/GeoLite2-City.mmdb",
                                  "metadata": mm["metadata"]["orig"]},
                "qqwry": {"file": "data/qqwry.dat",
                          "note": "metowolf weekly conversion; local copy "
                                  "sha256 8198d80f… (see build/SOURCES.sha256); "
                                  "records=" + str(len(recs))},
                "ip2region": {"file": "work/ip2region-eval/ipv4_source.txt",
                              "note": "raw text data, last upstream commit 2026-11-24 "
                                      "per Dec 9 eval; ranges=" + str(len(i2r.starts))},
            },
            "normalisation": {
                "province": "ISO 3166-2 codes everywhere",
                "city": "Chinese base names; alias table "
                        "{恩施土家族苗族自治州: 恩施, 甘孜藏族自治州: 甘孜, "
                        "果洛藏族自治州: 果洛}; then strip one trailing 市; "
                        "州 is never stripped (台州/惠州/德州 are complete names). "
                        "English names recorded for reference only.",
                "district": "recorded, not compared",
            },
        },
        "summary": summary,
        "rows": rows,
    }
    with open(HERE / "results.json", "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)

    print(f"n={n}")
    for label in ("finished", "geolite2_orig", "qqwry", "ip2region"):
        s = summary[label]
        print(f"{label}: prov {s['province_agreement']}/{n} "
              f"(cov {s['province_coverage']}), city {s['city_agreement']}/{n} "
              f"(cov {s['city_coverage']}, of-covered {s['city_agreement_rate_of_covered']}), "
              f"wilson95 {s['city_agreement_wilson95_of_n']}")
    print("finished vs orig city:", summary["finished_vs_orig_city"])
    print("wrote results.json")


if __name__ == "__main__":
    main()
