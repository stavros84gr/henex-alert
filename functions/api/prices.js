export async function onRequestGet(context) {
  const url = new URL(context.request.url);
  const dateParam = url.searchParams.get("date");
  const monthParam = url.searchParams.get("month"); // π.χ. 2026-12

  const nowGrStr = new Date().toLocaleString("en-CA", {
    timeZone: "Europe/Athens",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  });

  // =========================================================================
  // ΛΕΙΤΟΥΡΓΙΑ Α: ΜΗΝΙΑΙΑ ΣΤΑΤΙΣΤΙΚΑ (?month=YYYY-MM)
  // =========================================================================
  if (monthParam) {
    try {
      const [yearStr, monStr] = monthParam.split("-");
      const year = parseInt(yearStr, 10);
      const month = parseInt(monStr, 10);

      const firstDay = `${yearStr}-${monStr}-01`;
      const lastDayNum = new Date(Date.UTC(year, month, 0)).getUTCDate();
      const lastDay = `${yearStr}-${monStr}-${String(lastDayNum).padStart(2, "0")}`;

      const prevDay = new Date(Date.UTC(year, month - 1, 0)).toISOString().split("T")[0];
      const nextDay = new Date(Date.UTC(year, month, 2)).toISOString().split("T")[0];

      const apiUrl = `https://api.energy-charts.info/price?bzn=GR&start=${prevDay}T00:00Z&end=${nextDay}T23:59Z`;
      const res = await fetch(apiUrl, {
        headers: {
          "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
          "Accept": "application/json",
        },
      });

      if (!res.ok) throw new Error(`EnergyCharts HTTP ${res.status}`);
      const data = await res.json();
      const unixSeconds = data.unix_seconds || [];
      const prices = data.price || [];

      const fmtDate = new Intl.DateTimeFormat("en-CA", {
        timeZone: "Europe/Athens",
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
      });
      const fmtTime = new Intl.DateTimeFormat("el-GR", {
        timeZone: "Europe/Athens",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      });

      // Ομαδοποίηση ανά ημέρα του μήνα
      const daysMap = new Map();
      for (let i = 0; i < unixSeconds.length; i++) {
        const p = prices[i];
        if (p === null || p === undefined) continue;
        const dt = new Date(unixSeconds[i] * 1000);
        const dStr = fmtDate.format(dt);
        if (!dStr.startsWith(monthParam)) continue;

        const tStr = fmtTime.format(dt);
        const hNum = parseInt(tStr.split(":")[0], 10);

        if (!daysMap.has(dStr)) daysMap.set(dStr, []);
        daysMap.get(dStr).push({
          timestamp: unixSeconds[i],
          date: dStr,
          time: tStr,
          hour: hNum,
          mcp_mwh: Number(p.toFixed(2)),
          mcp_kwh: Number((p / 1000).toFixed(5)),
          is_park_hours: hNum >= 6 && hNum <= 20,
        });
      }

      const days = [...daysMap.entries()]
        .sort((a, b) => a[0].localeCompare(b[0]))
        .map(([date, slots]) => {
          slots.sort((a, b) => a.timestamp - b.timestamp);
          let slotHours = 1.0;
          if (slots.length >= 2) {
            const diff = slots[1].timestamp - slots[0].timestamp;
            if (diff > 0) slotHours = diff / 3600;
          }
          return { date, slot_hours: slotHours, slots };
        });

      return new Response(
        JSON.stringify({
          ok: true,
          month: monthParam,
          source: "ENTSO-E / Energy-Charts (Μηνιαία Σύνοψη GR)",
          days,
        }),
        {
          headers: {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "public, max-age=600",
          },
        }
      );
    } catch (err) {
      return new Response(
        JSON.stringify({ ok: false, month: monthParam, error: err.message, days: [] }),
        { status: 500, headers: { "Content-Type": "application/json; charset=utf-8" } }
      );
    }
  }

  // =========================================================================
  // ΛΕΙΤΟΥΡΓΙΑ Β: ΗΜΕΡΗΣΙΑ ΤΙΜΗ (?date=YYYY-MM-DD)
  // =========================================================================
  const targetDate = dateParam || nowGrStr;
  const yyyymmdd = targetDate.replace(/-/g, "");
  const errors = [];

  try {
    const enexSlots = await fetchFromEnexGroup(yyyymmdd, targetDate);
    if (enexSlots && enexSlots.length > 0) {
      return jsonResponse(targetDate, 0.25, "EnEx Group (Επίσημο Αρχείο)", enexSlots);
    }
  } catch (e) {
    errors.push(`EnEx: ${e.message}`);
  }

  try {
    const base = new Date(`${targetDate}T00:00:00Z`);
    const prevDay = new Date(base.getTime() - 86400000).toISOString().split("T")[0];
    const nextDay = new Date(base.getTime() + 86400000).toISOString().split("T")[0];

    const apiUrl = `https://api.energy-charts.info/price?bzn=GR&start=${prevDay}T00:00Z&end=${nextDay}T23:59Z`;
    const res = await fetch(apiUrl, {
      headers: {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json",
      },
    });

    if (!res.ok) {
      errors.push(`EnergyCharts HTTP ${res.status}`);
    } else {
      const data = await res.json();
      const unixSeconds = data.unix_seconds || [];
      const prices = data.price || [];

      const fmtDate = new Intl.DateTimeFormat("en-CA", {
        timeZone: "Europe/Athens",
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
      });
      const fmtTime = new Intl.DateTimeFormat("el-GR", {
        timeZone: "Europe/Athens",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      });

      const slots = [];
      for (let i = 0; i < unixSeconds.length; i++) {
        const p = prices[i];
        if (p === null || p === undefined) continue;
        const dt = new Date(unixSeconds[i] * 1000);
        if (fmtDate.format(dt) === targetDate) {
          const tStr = fmtTime.format(dt);
          const hNum = parseInt(tStr.split(":")[0], 10);
          slots.push({
            timestamp: unixSeconds[i],
            time: tStr,
            hour: hNum,
            mcp_mwh: Number(p.toFixed(2)),
            mcp_kwh: Number((p / 1000).toFixed(5)),
            is_park_hours: hNum >= 6 && hNum <= 20,
          });
        }
      }

      if (slots.length > 0) {
        let slotHours = 1.0;
        if (slots.length >= 2) {
          const diff = slots[1].timestamp - slots[0].timestamp;
          if (diff > 0) slotHours = diff / 3600;
        }
        return jsonResponse(targetDate, slotHours, "ENTSO-E / Energy-Charts (GR)", slots);
      } else {
        return jsonResponse(targetDate, 0.25, "Pending", []);
      }
    }
  } catch (e) {
    errors.push(`EnergyCharts: ${e.message}`);
  }

  return new Response(
    JSON.stringify({ ok: false, date: targetDate, error: errors.join(" | "), slots: [] }),
    { status: 500, headers: { "Content-Type": "application/json; charset=utf-8" } }
  );
}

function jsonResponse(date, slotHours, source, slots) {
  return new Response(
    JSON.stringify({ ok: true, date, slot_hours: slotHours, source, slots }),
    {
      headers: {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": slots.length > 0 ? "public, max-age=300" : "no-cache",
      },
    }
  );
}

async function fetchFromEnexGroup(yyyymmdd, targetDate) {
  const headers = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Accept": "*/*",
  };

  let xlsxBuffer = null;

  try {
    const rssUrl = "https://www.enexgroup.gr/el/web/guest/markets-publications-el-day-ahead-market/-/asset_publisher/6eBaUXF5VIb7/rss";
    const rssRes = await fetch(rssUrl, { headers });
    if (rssRes.ok) {
      const xml = await rssRes.text();
      const regex = new RegExp(`href="([^"]*${yyyymmdd}_EL-DAM_Results_EN_v(\\d+)[^"]*)"|<link>([^<]*${yyyymmdd}_EL-DAM_Results_EN_v(\\d+)[^<]*)</link>`, "gi");
      let match;
      const candidates = [];
      while ((match = regex.exec(xml)) !== null) {
        const link = (match[1] || match[3] || "").replace(/&amp;/g, "&");
        const ver = parseInt(match[2] || match[4] || "1", 10);
        if (link) candidates.push({ ver, link });
      }
      candidates.sort((a, b) => b.ver - a.ver);
      for (const c of candidates) {
        const fullUrl = c.link.startsWith("http") ? c.link : `https://www.enexgroup.gr${c.link}`;
        const fileRes = await fetch(fullUrl, { headers });
        if (fileRes.ok) {
          const buf = await fileRes.arrayBuffer();
          if (buf.byteLength > 2000) {
            xlsxBuffer = buf;
            break;
          }
        }
      }
    }
  } catch (_) {}

  if (!xlsxBuffer) {
    for (let ver = 3; ver >= 1; ver--) {
      const vStr = String(ver).padStart(2, "0");
      const legacyUrl = `https://www.enexgroup.gr/documents/20126/200106/${yyyymmdd}_EL-DAM_Results_EN_v${vStr}.xlsx`;
      try {
        const res = await fetch(legacyUrl, { headers });
        if (res.ok) {
          const buf = await res.arrayBuffer();
          if (buf.byteLength > 2000) {
            xlsxBuffer = buf;
            break;
          }
        }
      } catch (_) {}
    }
  }

  if (!xlsxBuffer) return null;

  const files = await unzipXlsx(new Uint8Array(xlsxBuffer));
  const sheetXml = files["xl/worksheets/sheet1.xml"];
  if (!sheetXml) return null;

  const sharedStrings = [];
  if (files["xl/sharedStrings.xml"]) {
    const ssMatches = files["xl/sharedStrings.xml"].matchAll(/<si>([\s\S]*?)<\/si>/g);
    for (const m of ssMatches) {
      const texts = [...m[1].matchAll(/<t[^>]*>([\s\S]*?)<\/t>/g)].map(t => t[1]);
      sharedStrings.push(texts.join(""));
    }
  }

  const rows = [];
  for (const rowMatch of sheetXml.matchAll(/<row[^>]*>([\s\S]*?)<\/row>/g)) {
    const cells = {};
    for (const cMatch of rowMatch[1].matchAll(/<c\s+([^>]*)>([\s\S]*?)<\/c>/g)) {
      const attrs = cMatch[1];
      const inner = cMatch[2];
      const refMatch = attrs.match(/r="([A-Z]+)\d+"/);
      const typeMatch = attrs.match(/t="([^"]+)"/);
      const valMatch = inner.match(/<v>([\s\S]*?)<\/v>/);
      if (!refMatch || !valMatch) continue;
      const col = refMatch[1];
      let val = valMatch[1];
      if (typeMatch && typeMatch[1] === "s") {
        val = sharedStrings[parseInt(val, 10)] || "";
      }
      cells[col] = val;
    }
    rows.push(cells);
  }

  if (rows.length < 2) return null;

  const header = rows[0];
  let colZone = null, colMtu = null, colMcp = null, colDday = null;
  for (const [col, name] of Object.entries(header)) {
    const u = String(name).toUpperCase().trim();
    if (u === "BIDDING_ZONE" || u === "BIDDING_ZONE_DESCR") colZone = col;
    if (u === "DELIVERY_MTU") colMtu = col;
    if (u === "MCP") colMcp = col;
    if (u === "DDAY") colDday = col;
  }

  if (!colMtu || !colMcp) return null;

  const grouped = new Map();
  for (let i = 1; i < rows.length; i++) {
    const r = rows[i];
    if (colZone && r[colZone]) {
      const z = String(r[colZone]).toUpperCase();
      if (!z.includes("GR") && !z.includes("GREECE")) continue;
    }
    if (colDday && r[colDday] && String(r[colDday]).trim() !== yyyymmdd) continue;

    const mcp = parseFloat(r[colMcp]);
    const mtuRaw = r[colMtu];
    if (isNaN(mcp) || !mtuRaw) continue;

    let dtUtc;
    if (!isNaN(Number(mtuRaw))) {
      const ms = (Number(mtuRaw) - 25569) * 86400 * 1000 + 3600 * 1000;
      dtUtc = new Date(ms);
    } else {
      const parsed = Date.parse(mtuRaw.replace(" ", "T") + "Z");
      if (isNaN(parsed)) continue;
      dtUtc = new Date(parsed + 3600 * 1000);
    }

    const key = dtUtc.toISOString();
    if (!grouped.has(key) || mcp < grouped.get(key).mcp) {
      grouped.set(key, { dt: dtUtc, mcp });
    }
  }

  const sorted = [...grouped.values()].sort((a, b) => a.dt - b.dt);
  return sorted.map(item => {
    const hh = String(item.dt.getUTCHours()).padStart(2, "0");
    const mm = String(item.dt.getUTCMinutes()).padStart(2, "0");
    const hNum = item.dt.getUTCHours();
    return {
      timestamp: Math.floor(item.dt.getTime() / 1000),
      time: `${hh}:${mm}`,
      hour: hNum,
      mcp_mwh: Number(item.mcp.toFixed(2)),
      mcp_kwh: Number((item.mcp / 1000).toFixed(5)),
      is_park_hours: hNum >= 6 && hNum <= 20,
    };
  });
}

async function unzipXlsx(bytes) {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const decoder = new TextDecoder("utf-8");
  const out = {};
  let offset = 0;

  while (offset + 30 < bytes.length) {
    const sig = view.getUint32(offset, true);
    if (sig !== 0x04034b50) break;

    const method = view.getUint16(offset + 8, true);
    const compSize = view.getUint32(offset + 18, true);
    const nameLen = view.getUint16(offset + 26, true);
    const extraLen = view.getUint16(offset + 28, true);

    const name = decoder.decode(bytes.subarray(offset + 30, offset + 30 + nameLen));
    const dataStart = offset + 30 + nameLen + extraLen;
    const compData = bytes.subarray(dataStart, dataStart + compSize);

    if (name.endsWith(".xml")) {
      if (method === 0) {
        out[name] = decoder.decode(compData);
      } else if (method === 8) {
        const ds = new DecompressionStream("deflate-raw");
        const writer = ds.writable.getWriter();
        writer.write(compData);
        writer.close();
        const buf = await new Response(ds.readable).arrayBuffer();
        out[name] = decoder.decode(buf);
      }
    }
    offset = dataStart + compSize;
  }
  return out;
}
