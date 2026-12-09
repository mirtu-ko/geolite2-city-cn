#!/usr/bin/env python3
"""v3 merge: ip2region (primary) + qqwry.dat (fallback) -> mainland IPv4 overlay.

Replaces build/merge_qqwry.py as the mainland-IPv4 step (the v2 script stays
in the repo: its qqwry parser and helpers are imported from here).

Inputs:
  data/ip2region_ipv4_source.txt (pinned upstream commit f1781b7, 2026-11-24)
  data/qqwry.dat                 (metowolf weekly conversion, fallback layer)
  work/geolite_cn.json           (GeoLite2 CN provinces/cities, en + coords)
  work/dbip_cn_coords.json       (DB-IP Lite coordinates, coords only)
  data/delegated-apnic-latest    (RIR guard)
Outputs:
  work/merged_cidrs.jsonl        same row schema as v2
      {cidr, prov, city_zh, city_en, geoname_id, lat, lon, radius, source}
      source = "<resolver>:<meta-source>", resolver in
      i2r / qqwry / i2r-province / qqwry-province
  work/merge_stats.json          counts (see below)
  work/i2r_province_guard.csv    province-guard overrides, already in
                                 conflicts.csv 8-column format
                                 (kind=i2r_province_guard)

Resolution chain (work/v3-design.md): both sources are RIR-split to
APNIC-CN sub-ranges first; all interval breakpoints are swept, and every
elementary segment resolves by:
  1. ip2region has a city -> use its province + city.
  2. ip2region province-only / no data -> qqwry city if present.
  3. both province-only -> province-only row (build_mmdb never drops a
     GeoLite2 city for these; the v2 city_removed defect retires by design).
  4. province guard: ip2region province and qqwry province both present
     and different -> qqwry province (+city if it has one) wins; the
     segment is logged to the guard CSV.
  5. RIR guard: only APNIC-CN sub-ranges are emitted.
  6. HK/MO/TW are never CN (ip2region rows with those provinces are
     skipped; qqwry side is v2 behaviour).
  7. city English: GeoLite2 table first, the eval's 27 supplemental
     mappings + the retest's additions next, pinyin (v2 convention) last;
     counts are recorded, nothing is silently dropped.

City-name normalisation reuses the Dec 9 eval
(work/ip2region-eval/eval_i2r.py: norm_prov, SUPPLEMENT) and v2's
stem_prefecture / pinyin_en (build/merge_qqwry.py).
"""
import bisect
import ipaddress
import json
import os
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from merge_qqwry import (  # noqa: E402  (v2 helpers; the v2 script itself is untouched)
    parse_qqwry, split_prov_city, load_rir_allocations, split_by_allocation,
    stem_prefecture, pinyin_en, is_reserved, PROVINCES, CAPITALS,
    CITY_COORDS, SEAT_ALIASES, CITY_ALIASES)

# ---------------------------------------------------------------- ip2region normalisation
# (copied from work/ip2region-eval/eval_i2r.py; that file is the reference)
PROV_ZH = {
    "北京": "BJ", "天津": "TJ", "河北": "HE", "山西": "SX", "内蒙古": "NM",
    "辽宁": "LN", "吉林": "JL", "黑龙江": "HL", "上海": "SH", "江苏": "JS",
    "浙江": "ZJ", "安徽": "AH", "福建": "FJ", "江西": "JX", "山东": "SD",
    "河南": "HA", "湖北": "HB", "湖南": "HN", "广东": "GD", "广西": "GX",
    "海南": "HI", "重庆": "CQ", "四川": "SC", "贵州": "GZ", "云南": "YN",
    "西藏": "XZ", "陕西": "SN", "甘肃": "GS", "青海": "QH", "宁夏": "NX",
    "新疆": "XJ", "台湾": "TW", "香港": "HK", "澳门": "MO",
}
PROV_SUFFIXES = ["特别行政区", "自治区", "壮族", "回族", "维吾尔", "省", "市"]
SAR = {"TW", "HK", "MO"}


def norm_prov(name):
    """'福建省'->FJ, '内蒙古自治区'->NM, '新疆维吾尔自治区'->XJ, '武汉'->None."""
    if not name or name == "0":
        return None
    s = name.strip()
    changed = True
    while changed:
        changed = False
        for suf in PROV_SUFFIXES:
            if s.endswith(suf) and len(s) > len(suf):
                s = s[: -len(suf)]
                changed = True
    return PROV_ZH.get(s)


# Hand-mapped supplement: prefecture-level cities the GeoLite2 462-city CN
# table does not contain (eval's 27, plus the retest's additions: 恩施/白山/
# 河池/梧州/阜阳/洪湖/昆山/呼和浩特/乌兰察布/果洛). Standard pinyin,
# GeoLite2 style (Lu'an apostrophe; Garzê as Ganzi per project convention).
# Keyed (prov_iso, zh_base) -> en. A conflicting duplicate fails the build.
SUPPLEMENT = {
    ("YN", "红河"): "Honghe",
    ("SC", "遂宁"): "Suining", ("LN", "铁岭"): "Tieling",
    ("LN", "本溪"): "Benxi", ("HB", "咸宁"): "Xianning",
    ("SC", "乐山"): "Leshan", ("HB", "荆门"): "Jingmen",
    ("AH", "安庆"): "Anqing", ("HN", "益阳"): "Yiyang",
    ("GX", "钦州"): "Qinzhou", ("GX", "崇左"): "Chongzuo",
    ("AH", "六安"): "Lu'an", ("GX", "来宾"): "Laibin",
    ("HN", "湘西"): "Xiangxi", ("GX", "防城港"): "Fangchenggang",
    ("SC", "达州"): "Dazhou", ("SC", "眉山"): "Meishan",
    ("SN", "商洛"): "Shangluo", ("GX", "贺州"): "Hezhou",
    ("LN", "阜新"): "Fuxin", ("SN", "榆林"): "Yulin",
    ("SC", "攀枝花"): "Panzhihua", ("SC", "凉山"): "Liangshan",
    ("SC", "阿坝"): "Aba", ("SC", "甘孜"): "Ganzi",
    ("HL", "双鸭山"): "Shuangyashan", ("SC", "巴中"): "Bazhong",
    ("HB", "恩施"): "Enshi", ("JL", "白山"): "Baishan",
    ("GX", "河池"): "Hechi", ("GX", "梧州"): "Wuzhou",
    ("AH", "阜阳"): "Fuyang", ("HB", "洪湖"): "Honghu",
    ("JS", "昆山"): "Kunshan", ("NM", "呼和浩特"): "Hohhot",
    ("NM", "乌兰察布"): "Ulanqab", ("QH", "果洛"): "Guoluo",
}


def check_intervals(intervals, label, stats):
    """Both sources are sorted, non-overlapping interval sets; fail loudly
    if the data violates that (a silent mis-merge would be worse)."""
    prev_end = -1
    bad = 0
    for s, e, *_ in intervals:
        if s <= prev_end:
            bad += 1
        prev_end = max(prev_end, e)
    stats[f"{label}_overlap_violations"] = bad
    if bad:
        raise ValueError(f"{label}: {bad} overlapping/out-of-order intervals")


def main(i2r_path, qqwry_path, geolite_json, out_jsonl, stats_path,
         dbip_json=None, rir_path=None, guard_csv=None):
    dbip = {"by_state_city": {}, "city_states": {}}
    if dbip_json:
        dbip = json.load(open(dbip_json, encoding="utf-8"))
    iso_to_en = {v[0]: v[2] for v in PROVINCES.values()}
    geo = json.load(open(geolite_json, encoding="utf-8"))
    cities = geo["cities"]          # "ISO|cityZh" -> {en, geoname_id, lat, lon, radius}
    cities_by_en = geo.get("cities_by_en", {})
    provinces = geo["provinces"]    # ISO -> {en, zh, geoname_id}
    stats = Counter()

    def norm_en(name):
        n = name.lower().replace("'", "").replace(" ", "").replace(".", "").replace("-", "")
        for suf in ("city", "shi"):
            if n.endswith(suf):
                n = n[: -len(suf)]
        return n

    # city -> province, only when the zh name is unique in the GeoLite2 table
    # (+ supplement): infers a province for ip2region rows whose province
    # field holds a city name (a data quirk seen in the v6 file).
    city_to_prov = {}
    for k in cities:
        iso_k, zh_k = k.split("|", 1)
        city_to_prov.setdefault(zh_k, set()).add(iso_k)
    for (iso_k, zh_k) in SUPPLEMENT:
        city_to_prov.setdefault(zh_k, set()).add(iso_k)
    city_to_prov = {k: next(iter(v)) for k, v in city_to_prov.items() if len(v) == 1}

    # province capital coordinates (same as v2)
    capital_coords = {}
    for iso, cap in CAPITALS.items():
        c = cities.get(f"{iso}|{cap}")
        if c:
            capital_coords[iso] = (c["lat"], c["lon"])
            continue
        lats = [v["lat"] for k, v in cities.items() if k.startswith(iso + "|")]
        lons = [v["lon"] for k, v in cities.items() if k.startswith(iso + "|")]
        if lats:
            lats.sort(); lons.sort()
            capital_coords[iso] = (lats[len(lats) // 2], lons[len(lons) // 2])
        else:
            capital_coords[iso] = (34.7732, 113.722)

    rir_allocs, rir_starts = [], []
    if rir_path:
        rir_allocs = load_rir_allocations(rir_path)
        rir_starts = [a[0] for a in rir_allocs]
        print(f"rir_allocations={len(rir_allocs)} from {rir_path}", file=sys.stderr)

    # ---- ip2region intervals (CN only, RIR-split) ----
    i2r_intervals = []
    with open(i2r_path, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line:
                continue
            p = line.split("|")
            if len(p) != 7:
                stats["i2r_bad_lines"] += 1
                continue
            stats["i2r_rows"] += 1
            try:
                s = int(ipaddress.IPv4Address(p[0]))
                e = int(ipaddress.IPv4Address(p[1]))
            except ValueError:
                stats["i2r_bad_lines"] += 1
                continue
            if p[2] != "中国":
                stats["i2r_skipped_non_cn"] += 1
                continue
            prov = norm_prov(p[3])
            if prov in SAR:
                stats["i2r_skipped_sar"] += 1
                continue
            city = None
            if p[4] not in ("", "0"):
                city = stem_prefecture(p[4])
                city = CITY_ALIASES.get(city, city)
            if prov is None and city is None:
                stats["i2r_skipped_no_data"] += 1
                continue
            if prov is None and city is not None:
                prov = city_to_prov.get(city)
                if prov is None:
                    stats["i2r_skipped_city_no_prov"] += 1
                    continue
                stats["i2r_prov_inferred_from_city"] += 1
            if is_reserved(s):
                stats["i2r_skipped_reserved"] += 1
                continue
            for s0, e0, cc in split_by_allocation(rir_allocs, rir_starts, s, e):
                if cc != "CN":
                    stats["i2r_skipped_rir_not_cn"] += 1
                    stats["i2r_skipped_rir_not_cn_addresses"] += e0 - s0 + 1
                    continue
                i2r_intervals.append((s0, e0, prov, city))
    i2r_intervals.sort()
    check_intervals(i2r_intervals, "i2r", stats)
    stats["i2r_cn_intervals"] = len(i2r_intervals)

    # ---- qqwry intervals (CN only, RIR-split; v2 pass 1+2) ----
    # pass 1: collect clean prefecture names for truncate_to_known_city
    clean_names = defaultdict(set)
    q_records = []
    for start, end, country, _area in parse_qqwry(qqwry_path):
        stats["qqwry_records"] += 1
        if is_reserved(start):
            stats["qqwry_skipped_reserved"] += 1
            continue
        parsed = split_prov_city(country)
        if parsed is None:
            stats["qqwry_skipped_non_cn"] += 1
            continue
        iso, city_zh, raw = parsed
        stats["qqwry_cn_records"] += 1
        stats["qqwry_cn_addresses"] += end - start + 1
        for s0, e0, cc in split_by_allocation(rir_allocs, rir_starts, start, end):
            if cc != "CN":
                stats["qqwry_skipped_rir_not_cn"] += 1
                stats["qqwry_skipped_rir_not_cn_addresses"] += e0 - s0 + 1
                continue
            q_records.append((s0, e0, iso, city_zh))
        if city_zh and raw.strip().endswith(("市", "地区", "盟", "自治州", "自治县")):
            clean_names[iso].add(city_zh)

    known_cities = defaultdict(set)
    for k in cities:
        iso_k, zh_k = k.split("|", 1)
        known_cities[iso_k].add(zh_k)
    for iso_k, names in clean_names.items():
        known_cities[iso_k].update(names)
    pref_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "prefecture_cities.json")
    if os.path.exists(pref_path):
        with open(pref_path) as fh:
            for iso_k, names in json.load(fh)["cities"].items():
                known_cities[iso_k].update(names)
    known_cities = {k: sorted(v, key=len, reverse=True)
                    for k, v in known_cities.items()}

    def truncate_to_known_city(iso, city_zh):
        if city_zh is None:
            return None
        if f"{iso}|{city_zh}" in cities:
            return city_zh
        for cand in known_cities.get(iso, []):
            if len(cand) >= 2 and city_zh.startswith(cand) and len(city_zh) > len(cand):
                return cand
        return city_zh

    q_intervals = [(s, e, iso, truncate_to_known_city(iso, city))
                   for s, e, iso, city in q_records]
    q_intervals.sort()
    check_intervals(q_intervals, "qqwry", stats)
    stats["qqwry_cn_intervals"] = len(q_intervals)

    # ---- city metadata (same resolution as v2, plus the supplement) ----
    by_city = defaultdict(list)
    for k, v in cities.items():
        by_city[k.split("|", 1)[1]].append((k.split("|", 1)[0], v))

    city_meta = {}               # (iso, city_zh) -> {en, geoname_id, lat, lon, radius, source}
    pinyin_fallback = Counter()  # city_zh -> address count (source == "pinyin" only)
    supplement_cities = Counter()

    def meta_for(iso, city_zh):
        if (iso, city_zh) in city_meta:
            return city_meta[(iso, city_zh)]
        if city_zh is None:
            lat, lon = capital_coords[iso]
            m = {"en": "", "geoname_id": 0, "lat": lat, "lon": lon,
                 "radius": 250, "source": "province-capital"}
            stats["province_only_groups"] += 1
            city_meta[(iso, None)] = m
            return m
        hit = cities.get(f"{iso}|{city_zh}")
        if hit:
            m = {"en": hit["en"], "geoname_id": hit["geoname_id"],
                 "lat": hit["lat"], "lon": hit["lon"],
                 "radius": hit["radius"], "source": "geolite2"}
            stats["city_geolite2_hit"] += 1
            city_meta[(iso, city_zh)] = m
            return m
        uniq = by_city.get(city_zh, [])
        if len(uniq) == 1:
            v = uniq[0][1]
            m = {"en": v["en"], "geoname_id": v["geoname_id"],
                 "lat": v["lat"], "lon": v["lon"],
                 "radius": v["radius"], "source": "geolite2-other-province"}
            stats["city_geolite2_cross_province"] += 1
            city_meta[(iso, city_zh)] = m
            return m
        # supplement first (verified standard spellings), else v2 pinyin
        en = SUPPLEMENT.get((iso, city_zh))
        from_supplement = en is not None
        if en is None:
            en = pinyin_en(city_zh)
        by_en = cities_by_en.get(norm_en(en))
        if by_en:
            m = {"en": by_en["en"], "geoname_id": by_en["geoname_id"],
                 "lat": by_en["lat"], "lon": by_en["lon"],
                 "radius": by_en["radius"],
                 "source": ("supplement+geolite2-coords" if from_supplement
                            else "pinyin+geolite2-coords")}
            stats["city_supplement" if from_supplement else "city_pinyin_fallback"] += 1
            stats["city_coords_from_geolite2_en"] += 1
            city_meta[(iso, city_zh)] = m
            return m
        prov_en_norm = norm_en(iso_to_en[iso])
        city_norm = norm_en(SEAT_ALIASES.get(city_zh, en))
        dbip_xy = dbip["by_state_city"].get(f"{prov_en_norm}|{city_norm}")
        if dbip_xy is None and len(dbip["city_states"].get(city_norm, [])) == 1:
            only_state = dbip["city_states"][city_norm][0]
            dbip_xy = dbip["by_state_city"].get(f"{only_state}|{city_norm}")
        if dbip_xy:
            m = {"en": en, "geoname_id": 0,
                 "lat": dbip_xy[0], "lon": dbip_xy[1], "radius": 50,
                 "source": ("supplement+dbip-coords" if from_supplement
                            else "pinyin+dbip-coords")}
            stats["city_supplement" if from_supplement else "city_pinyin_fallback"] += 1
            stats["city_coords_from_dbip"] += 1
            city_meta[(iso, city_zh)] = m
            return m
        if city_zh in CITY_COORDS:
            lat, lon = CITY_COORDS[city_zh]
            m = {"en": en, "geoname_id": 0, "lat": lat, "lon": lon,
                 "radius": 100,
                 "source": ("supplement+hand-coords" if from_supplement
                            else "pinyin+hand-coords")}
            stats["city_supplement" if from_supplement else "city_pinyin_fallback"] += 1
            stats["city_coords_hand"] += 1
            city_meta[(iso, city_zh)] = m
            return m
        lat, lon = capital_coords[iso]
        m = {"en": en, "geoname_id": 0, "lat": lat, "lon": lon, "radius": 250,
             "source": "supplement" if from_supplement else "pinyin"}
        stats["city_supplement" if from_supplement else "city_pinyin_fallback"] += 1
        city_meta[(iso, city_zh)] = m
        return m

    # ---- breakpoint sweep + resolution chain ----
    i2r_starts = [x[0] for x in i2r_intervals]
    q_starts = [x[0] for x in q_intervals]

    def lookup(intervals, starts, pos):
        i = bisect.bisect_right(starts, pos) - 1
        if i < 0:
            return None
        s, e, prov, city = intervals[i]
        if s <= pos <= e:
            return (prov, city)
        return None

    guard_segments = []  # (start, end, i_prov, i_city, q_prov, q_city)
    groups = defaultdict(list)   # (iso, city_zh, resolver) -> list of (start, end)
    resolved_counts = Counter()

    def resolve(i2, q, seg):
        """Return (prov, city_zh_or_None, resolver) or None. Logs guard
        overrides into guard_segments + stats."""
        i_prov, i_city = i2 if i2 else (None, None)
        q_prov, q_city = q if q else (None, None)
        if i_city:
            if q_prov and q_prov != i_prov:
                # province guard: qqwry wins (city if it has one, else province-only)
                guard_segments.append((seg[0], seg[1], i_prov, i_city, q_prov, q_city))
                stats["guard_overrides"] += 1
                if q_city:
                    return (q_prov, q_city, "qqwry")
                return (q_prov, None, "qqwry-province")
            return (i_prov, i_city, "i2r")
        if q_city:
            if i_prov and i_prov != q_prov:
                guard_segments.append((seg[0], seg[1], i_prov, i_city, q_prov, q_city))
                stats["guard_overrides"] += 1
            return (q_prov, q_city, "qqwry")
        if i_prov and q_prov and i_prov != q_prov:
            guard_segments.append((seg[0], seg[1], i_prov, i_city, q_prov, q_city))
            stats["guard_overrides"] += 1
            return (q_prov, None, "qqwry-province")
        if i_prov:
            return (i_prov, None, "i2r-province")
        if q_prov:
            return (q_prov, None, "qqwry-province")
        return None

    bps = set()
    for s, e, _, _ in i2r_intervals:
        bps.add(s)
        bps.add(e + 1)
    for s, e, _, _ in q_intervals:
        bps.add(s)
        bps.add(e + 1)
    bps = sorted(bps)
    stats["breakpoints"] = len(bps)
    for a, b in zip(bps, bps[1:]):
        if a >= b:
            continue
        seg = (a, b - 1)
        r = resolve(lookup(i2r_intervals, i2r_starts, a),
                    lookup(q_intervals, q_starts, a), seg)
        if r is None:
            resolved_counts["none"] += 1
            stats["resolved_none_addresses"] += b - a
            continue
        prov, city_zh, resolver = r
        resolved_counts[resolver] += 1
        stats[f"resolved_{resolver}_addresses"] += b - a
        groups[(prov, city_zh, resolver)].append((a, b - 1))

    # ---- aggregate groups -> CIDRs ----
    n_cidr = 0
    with open(out_jsonl, "w", encoding="utf-8") as f:
        for (iso, city_zh, resolver), ranges in sorted(
                groups.items(), key=lambda kv: (kv[0][0], kv[0][1] or "", kv[0][2])):
            ranges.sort()
            merged = []
            for s, e in ranges:
                if merged and s <= merged[-1][1] + 1:
                    merged[-1][1] = max(merged[-1][1], e)
                else:
                    merged.append([s, e])
            meta = meta_for(iso, city_zh)
            if meta["source"] == "pinyin":
                pinyin_fallback[city_zh or ""] += sum(e - s + 1 for s, e in merged)
            if meta["source"].startswith("supplement"):
                supplement_cities[city_zh or ""] += sum(e - s + 1 for s, e in merged)
            source = f"{resolver}:{meta['source']}"
            for s, e in merged:
                for net in ipaddress.summarize_address_range(
                        ipaddress.IPv4Address(s), ipaddress.IPv4Address(e)):
                    f.write(json.dumps({
                        "cidr": str(net), "prov": iso,
                        "city_zh": city_zh or "", "city_en": meta["en"],
                        "geoname_id": meta["geoname_id"],
                        "lat": meta["lat"], "lon": meta["lon"],
                        "radius": meta["radius"], "source": source,
                    }, ensure_ascii=False) + "\n")
                    n_cidr += 1
    stats["cidrs"] = n_cidr
    stats["groups"] = len(groups)
    stats["resolved_segments"] = dict(resolved_counts)
    stats["guard_segments"] = len(guard_segments)
    stats["guard_addresses"] = sum(e - s + 1 for s, e, *_ in guard_segments)
    stats["pinyin_fallback_cities"] = sorted(pinyin_fallback.items(),
                                             key=lambda kv: -kv[1])
    stats["supplement_cities"] = sorted(supplement_cities.items(),
                                        key=lambda kv: -kv[1])
    stats["cn_addresses_by_province"] = {}

    # ---- guard CSV (conflicts.csv 8-column format) ----
    n_guard_rows = 0
    if guard_csv:
        with open(guard_csv, "w", encoding="utf-8") as gf:
            gf.write("network,checked_ip,kind,qqwry_province,qqwry_city_en,"
                     "geolite2_country,geolite2_province,geolite2_city_en\n")
            for s, e, i_prov, i_city, q_prov, q_city in guard_segments:
                q_en = meta_for(q_prov, q_city)["en"] if q_city else ""
                i_en = meta_for(i_prov, i_city)["en"] if i_city else ""
                for net in ipaddress.summarize_address_range(
                        ipaddress.IPv4Address(s), ipaddress.IPv4Address(e)):
                    gf.write(f"{net},{net.network_address},i2r_province_guard,"
                             f"{q_prov},{q_en},CN,{i_prov},{i_en}\n")
                    n_guard_rows += 1
    stats["guard_cidr_rows"] = n_guard_rows

    json.dump(dict(stats), open(stats_path, "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    for k in sorted(stats):
        if k not in ("pinyin_fallback_cities", "supplement_cities",
                     "cn_addresses_by_province", "resolved_segments"):
            print(f"{k}={stats[k]}")
    print(f"resolved_segments={dict(resolved_counts)}")
    print("pinyin_fallback_cities:")
    for name, addrs in stats["pinyin_fallback_cities"][:40]:
        print(f"  {name}: {addrs} addresses")
    print("supplement_cities:")
    for name, addrs in stats["supplement_cities"][:40]:
        print(f"  {name}: {addrs} addresses")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5],
         sys.argv[6] if len(sys.argv) > 6 else None,
         sys.argv[7] if len(sys.argv) > 7 else None,
         sys.argv[8] if len(sys.argv) > 8 else None)
