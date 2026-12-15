export async function onRequestGet(context) {
  const url = new URL(context.request.url);
  const dateParam = url.searchParams.get("date");

  const nowGrStr = new Date().toLocaleString("en-CA", {
    timeZone: "Europe/Athens",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  });
  const targetDate = dateParam || nowGrStr;

  const base = new Date(`${targetDate}T00:00:00Z`);
  const prevDay = new Date(base.getTime() - 86400000).toISOString().split("T")[0];
  const nextDay = new Date(base.getTime() + 86400000).toISOString().split("T")[0];

  // Δοκιμή 1: Energy-Charts API (με +02:00 όπως στο Python script)
  const urlsToTry = [
    `https://api.energy-charts.info/price?bzn=GR&start=${targetDate}T00:00%2B02:00&end=${targetDate}T23:59%2B02:00`,
    `https://api.energy-charts.info/price?bzn=GR&start=${prevDay}T00:00Z&end=${nextDay}T23:59Z`,
  ];

  let lastError = "Unknown error";

  for (const apiUrl of urlsToTry) {
    try {
      const response = await fetch(apiUrl, {
        headers: {
          "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
          "Accept": "application/json, text/plain, */*",
          "Referer": "https://www.energy-charts.info/",
        },
      });

      if (!response.ok) {
        lastError = `Energy-Charts HTTP ${response.status}`;
        continue;
      }

      const data = await response.json();
      const unixSeconds = data.unix_seconds || [];
      const prices = data.price || [];

      const formatterDate = new Intl.DateTimeFormat("en-CA", {
        timeZone: "Europe/Athens",
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
      });

      const formatterTime = new Intl.DateTimeFormat("el-GR", {
        timeZone: "Europe/Athens",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      });

      const slots = [];
      for (let i = 0; i < unixSeconds.length; i++) {
        const priceMwh = prices[i];
        if (priceMwh === null || priceMwh === undefined) continue;

        const dt = new Date(unixSeconds[i] * 1000);
        if (formatterDate.format(dt) === targetDate) {
          const timeStr = formatterTime.format(dt);
          const hourNum = parseInt(timeStr.split(":")[0], 10);
          slots.push({
            timestamp: unixSeconds[i],
            time: timeStr,
            hour: hourNum,
            mcp_mwh: Number(priceMwh.toFixed(2)),
            mcp_kwh: Number((priceMwh / 1000).toFixed(5)),
            is_park_hours: hourNum >= 6 && hourNum <= 20,
          });
        }
      }

      if (slots.length > 0) {
        let slotHours = 1.0;
        if (slots.length >= 2) {
          const diffSec = slots[1].timestamp - slots[0].timestamp;
          if (diffSec > 0) slotHours = diffSec / 3600;
        }

        return new Response(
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
              "Cache-Control": "public, max-age=300",
            },
          }
        );
      } else {
        // Επέστρεψε 200 OK αλλά χωρίς δεδομένα ακόμα για αυτή την ημερομηνία
        return new Response(
          JSON.stringify({
            ok: true,
            date: targetDate,
            slot_hours: 0.25,
            source: "ENTSO-E / Energy-Charts (Pending)",
            slots: [],
          }),
          {
            headers: { "Content-Type": "application/json; charset=utf-8" },
          }
        );
      }
    } catch (err) {
      lastError = err.message;
    }
  }

  return new Response(
    JSON.stringify({ ok: false, date: targetDate, error: lastError, slots: [] }),
    { status: 500, headers: { "Content-Type": "application/json; charset=utf-8" } }
  );
}
