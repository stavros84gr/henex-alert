export async function onRequestGet(context) {
  const url = new URL(context.request.url);
  const dateParam = url.searchParams.get("date"); // YYYY-MM-DD

  // Υπολογισμός ημερομηνίας Ελλάδας (default: αύριο)
  const nowGrStr = new Date().toLocaleString("en-CA", {
    timeZone: "Europe/Athens",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  });
  const [y, m, d] = nowGrStr.split("-").map(Number);
  const tomorrowDate = new Date(Date.UTC(y, m - 1, d + 1));
  const targetDate = dateParam || tomorrowDate.toISOString().split("T")[0];

  // Ζητάμε 2 μέρες γύρω από το targetDate για να καλύψουμε τη διαφορά ζώνης ώρας (UTC vs Europe/Athens)
  const base = new Date(`${targetDate}T00:00:00Z`);
  const prevDay = new Date(base.getTime() - 86400000).toISOString().split("T")[0];
  const nextDay = new Date(base.getTime() + 86400000).toISOString().split("T")[0];

  const apiUrl = `https://api.energy-charts.info/price?bzn=GR&start=${prevDay}T00:00Z&end=${nextDay}T23:59Z`;

  try {
    const response = await fetch(apiUrl, {
      headers: {
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json",
      },
    });

    if (!response.ok) {
      throw new Error(`API HTTP error: ${response.status}`);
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
      const localDate = formatterDate.format(dt);

      if (localDate === targetDate) {
        const timeStr = formatterTime.format(dt); // π.χ. "13:15"
        const hourNum = parseInt(timeStr.split(":")[0], 10);

        slots.push({
          timestamp: unixSeconds[i],
          time: timeStr,
          hour: hourNum,
          mcp_mwh: Number(priceMwh.toFixed(2)),
          mcp_kwh: Number((priceMwh / 1000).toFixed(5)),
          is_park_hours: hourNum >= 6 && hourNum <= 20, // 06:00 - 20:59
        });
      }
    }

    // Υπολογισμός διάρκειας slot (0.25h για 15λεπτα ή 1h για ωριαία)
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
        source: "ENTSO-E / Energy-Charts (GR DAM)",
        slots,
      }),
      {
        headers: {
          "Content-Type": "application/json; charset=utf-8",
          "Cache-Control": "public, max-age=300",
        },
      }
    );
  } catch (err) {
    return new Response(
      JSON.stringify({
        ok: false,
        date: targetDate,
        error: err.message,
        slots: [],
      }),
      {
        status: 500,
        headers: { "Content-Type": "application/json; charset=utf-8" },
      }
    );
  }
}