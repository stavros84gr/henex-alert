export async function onRequestGet(context) {
  const url = new URL(context.request.url);
  const dateParam = url.searchParams.get("date");
  const monthParam = url.searchParams.get("month");

  // Έλεγχος αν υπάρχει ήδη αποθηκευμένο στο Cloudflare Edge Cache (αποφεύγει το Rate Limit!)
  const cache = caches.default;
  const cacheKey = new Request(url.origin + url.pathname + url.search, { method: "GET" });
  const cachedRes = await cache.match(cacheKey);
  if (cachedRes) {
    return cachedRes;
  }

  const nowGrStr = new Date().toLocaleString("en-CA", {
    timeZone: "Europe/Athens",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  });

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

  // =========================================================================
  // 1. ΜΗΝΙΑΙΑ ΣΤΑΤΙΣΤΙΚΑ (?month=YYYY-MM)
  // =========================================================================
  if (monthParam) {
    try {
      const [yearStr, monStr] = monthParam.split("-");
      const year = parseInt(yearStr, 10);
      const month = parseInt(monStr, 10);

      const prevDay = new Date(Date.UTC(year, month - 1, 0)).toISOString().split("T")[0];
      const nextDay = new Date(Date.UTC(year, month, 2)).toISOString().split("T")[0];

      const apiUrl = `https://api.energy-charts.info/price?bzn=GR&start=${prevDay}T00:00Z&end=${nextDay}T23:59Z`;
      const res = await fetch(apiUrl, {
        headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" },
      });

      if (!res.ok) throw new Error(`API HTTP ${res.status}`);
      const data = await res.json();
      const unixSeconds = data.unix_seconds || [];
      const prices = data.price || [];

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

      const response = new Response(
        JSON.stringify({ ok: true, month: monthParam, source: "ENTSO-E / Energy-Charts (GR)", days }),
        {
          headers: {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": days.length > 0 ? "public, max-age=3600" : "public, max-age=60",
          },
        }
      );

      if (days.length > 0) {
        context.waitUntil(cache.put(cacheKey, response.clone()));
      }
      return response;
    } catch (err) {
      return new Response(
        JSON.stringify({ ok: false, month: monthParam, error: err.message, days: [] }),
        { status: 500, headers: { "Content-Type": "application/json; charset=utf-8" } }
      );
    }
  }

  // =========================================================================
  // 2. ΗΜΕΡΗΣΙΑ ΤΙΜΗ (?date=YYYY-MM-DD)
  // =========================================================================
  const targetDate = dateParam || nowGrStr;
  const base = new Date(`${targetDate}T00:00:00Z`);
  const prevDay = new Date(base.getTime() - 86400000).toISOString().split("T")[0];
  const nextDay = new Date(base.getTime() + 86400000).toISOString().split("T")[0];

  const apiUrl = `https://api.energy-charts.info/price?bzn=GR&start=${prevDay}T00:00Z&end=${nextDay}T23:59Z`;

  try {
    const response = await fetch(apiUrl, {
      headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" },
    });

    if (!response.ok) throw new Error(`API HTTP ${response.status}`);

    const data = await response.json();
    const unixSeconds = data.unix_seconds || [];
    const prices = data.price || [];

    const slots = [];
    for (let i = 0; i < unixSeconds.length; i++) {
      const priceMwh = prices[i];
      if (priceMwh === null || priceMwh === undefined) continue;

      const dt = new Date(unixSeconds[i] * 1000);
      if (fmtDate.format(dt) === targetDate) {
        const timeStr = fmtTime.format(dt);
        const hourNum = parseInt(timeStr.split(":")[0], 10);
        slots.push({
          timestamp: unixSeconds[i],
          time: timeStr,
          hour: hourNum,
          mcp_mwh: Number(priceMwh.toFixed(2)),
          mcp_kwh: Number((priceMwh / 1000).toFixed(5)),
          is_park_hours: hNum >= 6 && hNum <= 20,
        });
      }
    }

    let slotHours = 1.0;
    if (slots.length >= 2) {
      const diffSec = slots[1].timestamp - slots[0].timestamp;
      if (diffSec > 0) slotHours = diffSec / 3600;
    }

    const outRes = new Response(
      JSON.stringify({
        ok: true,
        date: targetDate,
        slot_hours: slotHours,
        source: "ENTSO-E / Energy-Charts (GR DAM Live)",
        slots,
      }),
      {
        headers: {
          "Content-Type": "application/json; charset=utf-8",
          "Cache-Control": slots.length > 0 ? "public, max-age=3600" : "public, max-age=60",
        },
      }
    );

    if (slots.length > 0) {
      context.waitUntil(cache.put(cacheKey, outRes.clone()));
    }
    return outRes;
  } catch (err) {
    return new Response(
      JSON.stringify({ ok: false, date: targetDate, error: err.message, slots: [] }),
      { status: 500, headers: { "Content-Type": "application/json; charset=utf-8" } }
    );
  }
}
