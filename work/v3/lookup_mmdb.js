// Look up a list of IPs in the finished GeoLite2-City-CN.mmdb and the
// original GeoLite2-City.mmdb, using the same `maxmind` package that
// work/node_verify/verify.js uses (already installed in node_verify).
// Usage: node lookup_mmdb.js <merged.mmdb> <orig.mmdb> <ip...>  -> JSON on stdout
const maxmind = require("/home/hatch/workspace/umami-geo-cn/work/node_verify/node_modules/maxmind");

function triple(r) {
  if (!r) return { country: "", region: "", city_en: "", city_zh: "", subdiv_zh: "" };
  return {
    country: r.country?.iso_code ?? r.registered_country?.iso_code ?? "",
    region: r.subdivisions?.[0]?.iso_code ?? "",
    city_en: r.city?.names?.en ?? "",
    city_zh: r.city?.names?.["zh-CN"] ?? "",
    subdiv_zh: r.subdivisions?.[0]?.names?.["zh-CN"] ?? "",
  };
}

async function main() {
  const [mergedPath, origPath, ...ips] = process.argv.slice(2);
  const merged = await maxmind.open(mergedPath);
  const orig = await maxmind.open(origPath);
  const meta = (db) => ({
    database_type: db.metadata.databaseType,
    ip_version: db.metadata.ipVersion,
    node_count: db.metadata.nodeCount,
    build_epoch: db.metadata.buildEpoch,
  });
  const rows = ips.map((ip) => ({ ip, merged: triple(merged.get(ip)), orig: triple(orig.get(ip)) }));
  console.log(JSON.stringify({ metadata: { merged: meta(merged), orig: meta(orig) }, rows }, null, 2));
}

main().catch((e) => { console.error(e); process.exit(1); });
