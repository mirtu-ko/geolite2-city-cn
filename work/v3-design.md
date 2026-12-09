# v3 设计说明：IPv4 主源从纯真 .dat 切换为 ip2region

决策：用户 2026-12-09 定夺“直接切到 ip2region 作主源”。本文件只定实现，不再论证。

## 数据源与版本（全部固定，可复现）

| 数据 | 版本 | 用途 |
|---|---|---|
| ip2region `ipv4_source.txt` | 上游提交 `f1781b7`（2026-11-24），516,934 行，SHA256 `67fa8390…1ec02f5`；已验证：固定提交下载与评测用文件字节相同；`data/ip2region.xdb` 在 139 个样本 IP 上与 txt 五字段全同，但构建输入只用 txt | 大陆 IPv4 主源 |
| qqwry.dat（metowolf，周更） | 构建时下载最新版（与 v2 相同） | 回退层：ip2region 无市时补城市；省守卫的仲裁方 |
| GeoLite2-City.mmdb | 构建时下载最新版 | 全球基线（不变） |
| GeoCN.mmdb + qqwry.ipdb | 与 v2 相同 | IPv6 层，不动；ip2region v6 任何层级都不用 |
| DB-IP Lite City | 与 v2 相同 | 只取经纬度 |
| APNIC 分配数据 | 每次构建下载 | RIR 守卫（不变） |

更新不规律：ip2region 免费数据不定期更新（本次 v4 2026-11-24、v6 2026-11-12），无更新承诺；月度重建时以固定提交为准，版本变化需重跑评测。

## 合并规则（按基本段解析）

两源区间先按 RIR 分配切分为仅 CN 的子段，再取全部断点扫出基本段，每段按以下链解析：

1. ip2region 有市 → 用其省 + 市，覆盖 GeoLite2 的城市。
2. ip2region 无市 / 只有省 / 无数据（`中国|0|0`）→ 回退纯真 .dat 的城市（有则用）。
3. 两边都只有省 → 写省-only 行；**build_mmdb 永不丢 GeoLite2 的城市**（见下），1,548 条 `city_removed` 缺陷按此设计退役。
4. 省守卫：ip2region 省与纯真省同时存在且不一致 → 用纯真的省 + 市，记入 `conflicts.csv`（kind=`i2r_province_guard`；评测曾发现 8 处 ip2region 可证实的省错误）。
5. RIR 守卫不变：只叠加 APNIC 登记为 CN 的网段。
6. 港澳台永不并入 CN：ip2region 省为香港/澳门/台湾的行直接跳过（纯真侧与 v2 相同）。
7. 城市英文：GeoLite2 462 城市表优先，评测的 27 条手工补充映射其次，对不上用无声调拼音（v2 惯例）；拼音回退数量记入统计，不静默丢弃。自治州全名按评测映射处理（恩施/甘孜/果洛等）。

## 实现（只改三处，不改 workflow）

- 新增 `build/merge_ip2region.py`：解析 ip2region txt + qqwry.dat，断点扫 + 解析链，输出 `work/merged_cidrs.jsonl`（与 v2 同格式，`source` 字段记解析来源如 `i2r:geolite2`）、`work/merge_stats.json`、`work/i2r_province_guard.csv`（已是 conflicts.csv 的 8 列格式）。
- 改 `build/cmd/build_mmdb/main.go`：插入前先在网段起点 + 中点探测原 GeoLite2 记录；若该行会删掉 GeoLite2 已有的城市（`city_removed`，或 `province_differs` 且原库有城市）→ 跳过插入，记 `city_kept` 行备查，`build_stats.json` 记 `skipped_city_kept`。其余行为与 v2 相同。
- 改 `build/build.sh`：新增固定提交的 ip2region txt 下载（`fetch` + SHA256 校验）；第 2 步改跑 `merge_ip2region.py`；构建后把守卫行追加进 `conflicts.csv`；`SHA256SUMS` 加 `build/merge_ip2region.py`。workflow 只跑 `build.sh`，无需改动。
- IPv6 层（`merge_ipv6.py` + build_mmdb 的 fill-gaps-only）一字不动。

## 验证门槛（全过才能推）

§5.2 真值 11/11；§5.3 大陆城市率 ≥90%；海外 20,000 + IPv6 5,000 回归与 v2 对照（v2 为 12 处差异：2 个 IPv4 纠错 + 10 个 IPv6 新增）；34 条 GPS 真值与 93 条独立真值在新成品上重跑，对照 v2（成品 55.9% / ip2region 82.4%；v4 79 条上纯真 .dat 市 49.4% / ip2region 69.6%）。结果写 `work/v3/REPORT.md`。

## 回滚

v2 成品备份：GitHub Release `build-20261201`（`GeoLite2-City-CN.mmdb` + `SHA256SUMS`）；本地构建前另存一份到 `work/v3/GeoLite2-City-CN-v2.mmdb`。回滚 = 用备份文件覆盖 + 恢复 `build/` 与 README 到 v2 提交（GitHub 为准）。
