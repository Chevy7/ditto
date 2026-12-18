window.DITTO_CHARTS = (function () {
  function css(v) {
    return getComputedStyle(document.documentElement).getPropertyValue(v).trim();
  }
  const FONT =
    '"SF Pro Text", -apple-system, BlinkMacSystemFont, "Hiragino Sans GB", "PingFang SC", sans-serif';

  function setup(canvas) {
    if (!canvas) return null;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 10 || rect.height < 10) return null;
    const dpr = Math.min(window.devicePixelRatio || 2, 2);
    canvas.width = Math.round(rect.width * dpr);
    canvas.height = Math.round(rect.height * dpr);
    const ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);
    return { ctx, w: rect.width, h: rect.height };
  }

  function makeCandles(inst, liveCutoff, isDaily, histMode) {
    let seed = 0;
    for (let i = 0; i < inst.id.length; i++) seed += inst.id.charCodeAt(i) * (i + 7);
    const rng = (i) => {
      const x = Math.sin(seed + i * 12.9898) * 43758.5453;
      return x - Math.floor(x);
    };
    const endPx = histMode ? +(inst.close * 0.89).toFixed(inst.live >= 10 ? 2 : 3) : inst.live;
    const baseStep = isDaily ? endPx * 0.017 : endPx * 0.0052;
    let p = endPx;
    const raw = [];
    for (let i = liveCutoff - 1; i >= 0; i--) {
      const drift = (rng(i - liveCutoff + 16) - 0.47) * baseStep * 1.9;
      const open = Math.max(0.1, p - drift);
      const hi = Math.max(open, p) + rng(i - liveCutoff + 56) * baseStep * 0.85;
      const lo = Math.min(open, p) - rng(i - liveCutoff + 96) * baseStep * 0.85;
      const vol = 24 + rng(i - liveCutoff + 136) * 76 + (i === 0 ? 38 : 0) + (i === liveCutoff - 1 ? 26 : 0);
      raw.unshift({
        o: open,
        h: hi,
        l: lo,
        c: p,
        v: vol,
        incomplete: !inst.halted && !isDaily && !histMode && i === liveCutoff - 1,
      });
      p = open;
    }
    return raw;
  }

  /* 1. IMMERSIVE INSTRUMENT CHART WITH SIGNATURE DITTO DECISION TRACE OVERLAY */
  // Price anchors stay on the data. Only their labels move, within the unused time slots.
  function drawPriceLabels(ctx, labels, x, right, top, bottom) {
    const gap = 4;
    let used = 0;
    const visible = labels
      .sort((a, b) => a.priority - b.priority)
      .filter((tag) => {
        if (used + tag.h > bottom - top) return false;
        used += tag.h + gap;
        return true;
      });
    visible.sort((a, b) => a.y - b.y);
    let cursor = top;
    for (const tag of visible) {
      tag.top = Math.max(cursor, tag.y - tag.h / 2);
      cursor = tag.top + tag.h + gap;
    }
    cursor = bottom;
    for (const tag of visible.slice().reverse()) {
      tag.top = Math.min(tag.top, cursor - tag.h);
      cursor = tag.top - gap;
    }
    ctx.save();
    ctx.textAlign = "left";
    ctx.lineWidth = 1;
    for (const { lines, color, top: ty, y, h, solid, offscreen, priority } of visible) {
      const cy = ty + h / 2;
      if (!offscreen) {
        ctx.strokeStyle = css(color);
        ctx.beginPath();
        ctx.moveTo(x - 15, y);
        ctx.lineTo(x - 11, y);
        ctx.lineTo(x - 3, cy);
        ctx.lineTo(x, cy);
        ctx.stroke();
      }
      const font = (i) => `${priority > 2 ? 500 : 600} ${i ? 14 : 12}px ${FONT}`;
      const width = Math.max(
        ...lines.map((line, i) => {
          ctx.font = font(i);
          return ctx.measureText(line).width;
        }),
      );
      ctx.fillStyle = css(solid ? "--cta-bg" : "--chart-bg");
      ctx.fillRect(x, ty, Math.min(width + 10, right - x), h);
      ctx.fillStyle = css(solid ? "--cta-fg" : color);
      lines.forEach((line, i) => {
        ctx.font = font(i);
        ctx.fillText(line, x + 5, ty + 15 + 17 * i, right - x - 10);
      });
    }
    ctx.restore();
    return visible;
  }

  const intraday = (tf) => ["5m", "15m", "60m"].includes(tf);
  function visibleBars(tf, compact, focus, offset) {
    const regular = intraday(tf) ? (compact ? 16 : 24) : 44;
    return Math.max(focus ? (intraday(tf) ? 36 : 60) : regular, (offset ?? 0) + 1);
  }
  function drawInstrumentChart(canvas, opts) {
    const s = setup(canvas);
    if (!s) return;
    const { ctx, w, h } = s;
    const inst = opts.inst;
    const tf = opts.actualTf || opts.tf || "15m";
    const isIntraday = intraday(tf);
    const live = !inst.halted && opts.sessionMode === "live" && isIntraday;
    const hist = opts.sessionMode === "hist";
    const layers = opts.layers || { vwap: true, vpoc: true, decision: true, riskBand: true };

    // All windows end at the same sample. Additional width reveals earlier bars.
    const slots = visibleBars(tf, opts.compact, opts.focus, opts.offset);
    const futureSlots = live ? Math.round(slots * (opts.focus ? 0.22 : 0.25)) : Math.ceil(slots * 0.17);
    const activeBars = slots;
    const sample = inst.halted
      ? { ...inst, live: inst.prevClose }
      : opts.sessionMode === "eod"
        ? { ...inst, live: inst.close }
        : inst;
    const series = makeCandles(sample, isIntraday ? 64 : 80, !isIntraday, hist);
    const bars = series.slice(-slots);
    const stepMin = parseInt(tf, 10);
    const perDay = isIntraday ? 240 / stepMin : 1;
    const elapsed = live ? Math.ceil(65 / stepMin) : perDay;
    function stamp(offset) {
      const within = elapsed - 1 - offset;
      let days = -Math.floor(within / perDay) * (tf === "周线" ? 5 : 1);
      const date = new Date(
        hist ? "2026-05-20T00:00:00Z" : inst.halted ? "2026-12-14T00:00:00Z" : "2026-12-15T00:00:00Z",
      );
      while (days > 0) {
        date.setUTCDate(date.getUTCDate() - 1);
        if (date.getUTCDay() !== 0 && date.getUTCDay() !== 6) days--;
      }
      const day = date.toISOString().slice(5, 10);
      if (!isIntraday) return day;
      const minutes = ((((within % perDay) + perDay) % perDay) + 1) * stepMin;
      const t = live && !offset ? 635 : 570 + minutes + (minutes > 120 ? 90 : 0);
      return day + " " + [Math.floor(t / 60), t % 60].map((v) => String(v).padStart(2, "0")).join(":");
    }
    const timestamps = bars.map((_, i) => stamp(bars.length - 1 - i));
    const lockIdx = bars.length - 1 - (opts.offset ?? 0);
    const noteIdx = bars.length - 1 - (inst.event?.offset ?? 2);
    if (inst.event) {
      // Keep the illustrative daily series continuous at the two review fills.
      const delta = inst.event.price - bars[noteIdx].c;
      for (let i = 0; i < bars.length; i++) {
        const bar = bars[i],
          weight = Math.max(0, 1 - Math.abs(i - noteIdx) / inst.event.offset);
        for (const key of ["o", "c", "h", "l"]) bar[key] += delta * weight;
        if (i) bar.o = bars[i - 1].c;
        bar.h = Math.max(bar.o, bar.c, bar.h);
        bar.l = Math.min(bar.o, bar.c, bar.l);
      }
    }
    const note = document.querySelector("[data-action=locateNote]");
    if (note) note.textContent = (inst.event ? "成交 · " : "手记 · ") + timestamps[noteIdx] + " ↗";

    const pad = { t: 34, r: 76, b: 28, l: 16 };
    const vpW = layers.vpoc && !opts.compact ? 74 : 0;
    const cw = w - pad.l - pad.r - vpW - (vpW ? 8 : 0);
    const reserve = Math.max(opts.compact ? 112 : 154, (cw * futureSlots) / (slots + futureSlots));
    const totalSlots = (slots * cw) / (cw - reserve);
    const ch = h - pad.t - pad.b;
    const priceH = ch * 0.78;
    const labels = [];
    const label = (text, y, color, priority, solid = false, offscreen = false) => {
      const lines = Array.isArray(text) ? text : [text];
      labels.push({ lines, y, color, priority, solid, offscreen, h: lines.length === 1 ? 22 : 40 });
    };
    const volTop = pad.t + priceH + 8;
    const volH = ch - priceH - 10;

    ctx.fillStyle = css("--chart-bg");
    ctx.fillRect(0, 0, w, h);

    let minP = Infinity,
      maxP = -Infinity;
    bars.forEach((b) => {
      minP = Math.min(minP, b.l);
      maxP = Math.max(maxP, b.h);
    });
    if (!hist) {
      minP = Math.min(minP, inst.live);
      maxP = Math.max(maxP, inst.live);
      if (inst.planEntry && (inst.event || Math.abs(inst.planEntry - inst.live) / inst.live < 0.045)) {
        minP = Math.min(minP, inst.planEntry);
        maxP = Math.max(maxP, inst.planEntry);
      }
      if (!inst.event && layers.riskBand && inst.stop && Math.abs(inst.live - inst.stop) / inst.live < 0.04) {
        minP = Math.min(minP, inst.stop);
      }
    }
    const span = Math.max(maxP - minP, inst.live * 0.012);
    minP -= span * 0.14;
    maxP += span * 0.14;
    const yOf = (v) => pad.t + ((maxP - v) / (maxP - minP)) * priceH;
    const xOf = (i) => pad.l + ((i + 0.5) / totalSlots) * cw;
    const bw = Math.max(4, Math.min(18, (cw / totalSlots) * 0.58));
    Object.assign(canvas.dataset, {
      bars: slots,
      step: cw / totalSlots,
      at: timestamps[lockIdx],
      last: timestamps.at(-1),
      future: (totalSlots - slots) / totalSlots,
    });
    canvas.style.cursor = "crosshair";
    canvas.setAttribute(
      "aria-label",
      inst.name +
        (inst.halted ? " 停牌无报价 · 历史行情 " : " ") +
        tf +
        " · " +
        timestamps[lockIdx] +
        " 收 " +
        bars[lockIdx].c.toFixed(inst.live < 10 ? 3 : 2),
    );
    if (isIntraday && elapsed < slots) {
      const start = xOf(slots - elapsed) - cw / totalSlots / 2;
      ctx.fillStyle = css("--chart-grid");
      ctx.fillRect(start, pad.t, 1, ch);
    }
    if (opts.offset != null) {
      ctx.fillStyle = css("--steel-soft");
      ctx.fillRect(xOf(lockIdx) - cw / totalSlots / 2, pad.t, cw / totalSlots, ch);
    }
    const fmt = (v) => (v >= 10 ? v.toFixed(2) : v.toFixed(3));

    if (live && activeBars < totalSlots) {
      const fx = Math.round(pad.l + (activeBars / totalSlots) * cw) + 0.5;
      ctx.fillStyle = css("--chart-future");
      ctx.fillRect(fx, pad.t, pad.l + cw - fx, ch);
      ctx.strokeStyle = css("--bd-strong");
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(fx, pad.t);
      ctx.lineTo(fx, pad.t + ch);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = css("--ink-3");
      ctx.font = `500 12px ${FONT}`;
      ctx.textAlign = "left";
      if (pad.l + cw - fx > 125) ctx.fillText("10:35 之后", fx + 10, volTop + volH - 6);
    }

    // Keep distant stops at the edge without compressing the visible price range.
    if (!hist && !inst.event && layers.decision && layers.riskBand && inst.stop) {
      if (inst.stop >= minP && inst.stop <= maxP && inst.planEntry) {
        const yPlan = yOf(Math.min(maxP, inst.planEntry));
        const yStop = yOf(inst.stop);
        if (yStop > yPlan + 6) {
          ctx.fillStyle = css("--chart-risk-band");
          ctx.fillRect(pad.l, yPlan, cw, yStop - yPlan);
        }
        ctx.strokeStyle = css("--warn");
        ctx.lineWidth = 1;
        ctx.setLineDash([2, 4]);
        ctx.beginPath();
        ctx.moveTo(pad.l, Math.round(yStop) + 0.5);
        ctx.lineTo(pad.l + cw, Math.round(yStop) + 0.5);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = css("--warn");
        ctx.font = `500 12px ${FONT}`;
        ctx.textAlign = "left";
        label("止损 " + fmt(inst.stop), yStop, "--warn", 0);
      } else if (!opts.compact) {
        const above = inst.stop > maxP;
        label((above ? "↑" : "↓") + " 止损 " + fmt(inst.stop), yOf(inst.stop), "--warn", 0, false, true);
      }
    }

    const axisTicks = [];
    // Horizontal grid & right price scale
    ctx.font = `500 12px ${FONT}`;
    ctx.textAlign = "left";
    for (let i = 0; i <= 4; i++) {
      const gy = Math.round(pad.t + (priceH / 4) * i) + 0.5;
      const val = maxP - ((maxP - minP) / 4) * i;
      ctx.strokeStyle = css("--chart-grid");
      ctx.beginPath();
      ctx.moveTo(pad.l, gy);
      ctx.lineTo(pad.l + cw, gy);
      ctx.stroke();
      ctx.fillStyle = css("--chart-axis");
      axisTicks.push({ val, gy });
    }

    // Prev Close reference ONLY when in-frame (never distorts candle aspect ratio!)
    if (!hist && !inst.event && inst.prevClose >= minP && inst.prevClose <= maxP) {
      const py = Math.round(yOf(inst.prevClose)) + 0.5;
      ctx.strokeStyle = css("--bd-strong");
      ctx.setLineDash([2, 4]);
      ctx.beginPath();
      ctx.moveTo(pad.l, py);
      ctx.lineTo(pad.l + cw, py);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = css("--ink-3");
      ctx.font = `500 12px ${FONT}`;
      label("昨收 " + fmt(inst.prevClose), py, "--ink-3", 3);
    }

    // Volume bars
    const maxV = Math.max(...bars.map((b) => b.v));
    bars.forEach((b, i) => {
      const x = Math.round(xOf(i) - bw / 2);
      const vh = (b.v / maxV) * volH;
      ctx.fillStyle = b.c >= b.o ? css("--chart-vol-up") : css("--chart-vol-down");
      ctx.fillRect(x, volTop + volH - vh, bw, vh);
    });

    // Crisp Candles
    const upC = css("--up"),
      dnC = css("--down");
    bars.forEach((b, i) => {
      const cx = Math.round(xOf(i)) + 0.5;
      const col = b.c >= b.o ? upC : dnC;
      ctx.strokeStyle = col;
      ctx.lineWidth = 1.25;
      ctx.beginPath();
      ctx.moveTo(cx, yOf(b.h));
      ctx.lineTo(cx, yOf(b.l));
      ctx.stroke();
      const top = Math.min(yOf(b.o), yOf(b.c));
      const bh = Math.max(2, Math.abs(yOf(b.o) - yOf(b.c)));
      if (b.incomplete) {
        ctx.fillStyle = css("--chart-bg");
        ctx.fillRect(Math.round(xOf(i) - bw / 2), top, bw, bh);
        ctx.strokeStyle = col;
        ctx.lineWidth = 1.7;
        ctx.strokeRect(Math.round(xOf(i) - bw / 2) + 0.5, top + 0.5, bw - 1, bh - 1);
      } else {
        ctx.fillStyle = col;
        ctx.fillRect(Math.round(xOf(i) - bw / 2), top, bw, bh);
      }
    });

    // VWAP Line
    if (layers.vwap && bars.length > 1) {
      ctx.save();
      ctx.beginPath();
      ctx.rect(pad.l, pad.t, cw, priceH);
      ctx.clip();
      ctx.strokeStyle = css("--steel");
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      let cumPV = 0,
        cumV = 0;
      // Compute against the same history when the user changes the viewport.
      series.forEach((b, k) => {
        const i = k - series.length + slots;
        const first = isIntraday && (slots - elapsed - i) % perDay === 0;
        if (first) {
          cumPV = 0;
          cumV = 0;
        }
        cumPV += ((b.h + b.l + b.c) / 3) * b.v;
        cumV += b.v;
        if (i < 0) return;
        const y = yOf(cumPV / cumV),
          x = xOf(i);
        if (!i || first) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
      ctx.restore();
    }

    const lastBar = bars[bars.length - 1];
    const observed = bars[lockIdx];
    const lastY = Math.round(yOf(observed.c)) + 0.5;
    const bracketX = Math.round(pad.l + cw - reserve) + (opts.compact ? 2 : 10);
    const labelX = bracketX + (opts.compact ? 14 : 16);
    const measurePrice = inst.event?.price ?? lastBar.c;
    const measureY = Math.round(yOf(measurePrice)) + 0.5;
    if (!hist && layers.decision && inst.planEntry && inst.planEntry >= minP && inst.planEntry <= maxP) {
      const ey = Math.round(yOf(inst.planEntry)) + 0.5;
      // 1. Hollow Plan Dashed Line
      ctx.strokeStyle = css("--steel");
      ctx.lineWidth = 1.3;
      ctx.setLineDash([5, 4]);
      ctx.beginPath();
      ctx.moveTo(pad.l, ey);
      ctx.lineTo(pad.l + cw, ey);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.beginPath();
      ctx.arc(bracketX - 6, ey, 3, 0, Math.PI * 2);
      ctx.fillStyle = css("--chart-bg");
      ctx.fill();
      ctx.strokeStyle = css("--steel");
      ctx.stroke();
      label((inst.planLabel || "计划") + " " + fmt(inst.planEntry), ey, "--steel", 1);

      // 2. Drift Connector Bracket right next to current bar (Plan -> Live/Actual!)
      if (!inst.halted && !opts.compact && Math.abs(measureY - ey) > 40) {
        const bx = bracketX;
        const diff = measurePrice - inst.planEntry;
        ctx.strokeStyle = css("--warn");
        ctx.lineWidth = 1.4;
        ctx.beginPath();
        ctx.moveTo(bx - 4, ey);
        ctx.lineTo(bx, ey);
        ctx.lineTo(bx, measureY);
        ctx.lineTo(bx - 4, measureY);
        ctx.stroke();
        // The last market quote is a tick. Diamonds belong to what-if values only.
        ctx.fillStyle = css("--warn");
        ctx.fillRect(bx - 1.5, measureY - 5, 3, 10);
        if (inst.event) {
          ctx.setLineDash([2, 3]);
          ctx.beginPath();
          ctx.moveTo(xOf(noteIdx), measureY);
          ctx.lineTo(bx, measureY);
          ctx.stroke();
          ctx.setLineDash([]);
        }
        const midY = (ey + measureY) / 2;
        const amt = Math.abs(diff).toFixed(inst.live < 10 ? 3 : 2);
        label(
          inst.event
            ? ["成交" + (diff < 0 ? "低于" : "高于") + "原目标", amt + " 元/股"]
            : (opts.offset > 0 ? (opts.sessionMode === "live" ? "现价偏离 " : "收盘偏离 ") : "偏离 ") +
                (diff >= 0 ? "+" : "−") +
                amt,
          midY,
          "--warn",
          2,
        );
      }
    }
    if (!hist && layers.decision && inst.cost && inst.cost >= minP && inst.cost <= maxP && !opts.compact) {
      const cy = yOf(inst.cost);
      ctx.fillStyle = css("--ink-1");
      ctx.beginPath();
      ctx.arc(bracketX - 6, cy, 3, 0, Math.PI * 2);
      ctx.fill();
      label("实盘成本 " + fmt(inst.cost), cy, "--ink-1", 1);
    }

    // VPOC Volume Profile on right edge with collision-safe badge
    let vpocTag = -Infinity;
    if (vpW > 0) {
      const bins = 12,
        counts = new Array(bins).fill(0);
      bars.forEach((b) => {
        const idx = Math.max(0, Math.min(bins - 1, Math.floor(((b.c - minP) / (maxP - minP)) * bins)));
        counts[idx] += b.v;
      });
      const maxBin = Math.max(...counts, 1);
      let vpocIdx = 0;
      counts.forEach((c, i) => {
        if (c > counts[vpocIdx]) vpocIdx = i;
      });
      const vpRight = w - pad.r - 4;
      const bh = priceH / bins;
      counts.forEach((c, i) => {
        const len = (c / maxBin) * vpW;
        const by = pad.t + priceH - (i + 1) * bh;
        ctx.fillStyle = i === vpocIdx ? css("--chart-vpoc") : css("--chart-vpoc-bar");
        ctx.fillRect(vpRight - len, by + 1, len, Math.max(2, bh - 2));
      });
      const vpocPx = minP + ((vpocIdx + 0.5) / bins) * (maxP - minP);
      const vy = Math.round(yOf(vpocPx)) + 0.5;
      const vBadgeY = Math.abs(vy - lastY) < 22 ? (vy <= lastY ? lastY - 24 : lastY + 24) : vy;
      ctx.fillStyle = css("--steel");
      vpocTag = vBadgeY;
      ctx.fillRect(w - pad.r + 4, vBadgeY - 9, 62, 18);
      ctx.fillStyle = css("--cta-fg");
      ctx.font = `600 12px ${FONT}`;
      ctx.fillText("VPOC", w - pad.r + 14, vBadgeY + 4);
    }

    ctx.fillStyle = css("--chart-axis");
    ctx.font = `500 12px ${FONT}`;
    for (const { val, gy } of axisTicks) {
      if (Math.abs(gy - lastY) > 26 && Math.abs(gy - vpocTag) > 26)
        ctx.fillText(fmt(val), w - pad.r + 8, gy + 4);
    }
    // The axis follows the observation, while the brass bracket retains its own endpoints.
    const past = opts.offset > 0 && !inst.event;
    ctx.fillStyle = css("--cta-bg");
    ctx.fillRect(w - pad.r + 4, lastY - 10, 62, 20);
    ctx.fillStyle = css("--cta-fg");
    ctx.font = `600 12px ${FONT}`;
    ctx.fillText(fmt(observed.c), w - pad.r + 9, lastY + 4);

    // Pin the note to the same observation, independently of the current cursor.
    if (!opts.compact && inst.event && layers.decision) {
      const ex = xOf(noteIdx),
        ey = yOf(inst.event.price);
      ctx.fillStyle = css("--ink-1");
      ctx.beginPath();
      ctx.arc(ex, ey, 5, 0, Math.PI * 2);
      ctx.fill();
      label(inst.event.action + " " + fmt(inst.event.price), ey, "--ink-1", 0, true);
    } else if (!inst.halted && !opts.compact && !hist && layers.decision) {
      const nx = xOf(noteIdx),
        ny = yOf(bars[noteIdx].h);
      const pinY = Math.max(pad.t + 5, ny - 28);
      ctx.fillStyle = css("--steel");
      ctx.fillRect(Math.round(nx), pinY + 3, 1, Math.max(0, ny - pinY - 8));
      ctx.fillRect(Math.round(nx) - 2, pinY - 2, 5, 5);
      ctx.strokeStyle = css("--steel");
      ctx.setLineDash([2, 4]);
      ctx.beginPath();
      ctx.moveTo(nx, pinY);
      ctx.lineTo(bracketX, pinY);
      ctx.stroke();
      ctx.setLineDash([]);
      label("手记 " + timestamps[noteIdx].slice(-5), pinY, "--steel", 4);
    }
    if (!hist && layers.decision && !opts.compact && (inst.planEntry > maxP || inst.planEntry < minP)) {
      const above = inst.planEntry > maxP;
      label(
        (above ? "↑ " : "↓ ") + (inst.planLabel || "计划") + " " + fmt(inst.planEntry),
        yOf(inst.planEntry),
        "--steel",
        1,
        false,
        true,
      );
    }
    const tags = drawPriceLabels(ctx, labels, labelX, pad.l + cw, pad.t, pad.t + priceH);
    canvas.setAttribute("aria-description", tags.flatMap((tag) => tag.lines).join("，"));
    const lb = bars[lockIdx];
    ctx.fillStyle = css("--ink-2");
    ctx.font = `500 12px ${FONT}`;
    ctx.textAlign = "left";
    const reading = inst.halted ? "历史行情　" : past ? `观察 ${fmt(lb.c)}　` : "";
    const readout =
      `${reading}${timestamps[lockIdx]}    开 ${fmt(lb.o)}   高 ${fmt(lb.h)}   低 ${fmt(lb.l)}` +
      (past ? "" : "   收 " + fmt(lb.c));
    const detail = readout + (opts.compact ? "" : `   量 ${Math.round(lb.v * 142)} 手`);
    ctx.fillText(detail, pad.l, 20);
    if (opts.offset > 0 && !inst.event && !hist) {
      const latest = `${inst.halted ? "昨收" : opts.sessionMode === "live" ? "现价" : "最新收盘"} ${fmt(lastBar.c)}`;
      ctx.fillStyle = css("--ink-1");
      if (ctx.measureText(detail + latest).width < w - 64) {
        ctx.textAlign = "right";
        ctx.fillText(latest, w - 16, 20);
      }
    }
    ctx.fillStyle = css("--chart-axis");
    ctx.textAlign = "center";
    let prev = -Infinity;
    const stride = Math.ceil((opts.compact ? 72 : 98) / (cw / totalSlots));
    const first = (activeBars - 1) % stride;
    for (let i = first; i < bars.length; i += stride) {
      const showDay =
        !isIntraday || i === first || timestamps[i].slice(0, 5) !== timestamps[i - stride]?.slice(0, 5);
      const str = showDay ? timestamps[i] : timestamps[i].slice(-5);
      const x = Math.max(xOf(i), ctx.measureText(str).width / 2 + 5);
      if (
        opts.offset != null &&
        Math.abs(x - Math.max(48, xOf(lockIdx))) < 50 + ctx.measureText(str).width / 2
      )
        continue;
      if (x - prev > 70 || i === bars.length - 1) {
        ctx.fillText(str, x, h - 8);
        prev = x;
      }
    }
    if (opts.offset != null) {
      const x = Math.max(48, xOf(lockIdx));
      ctx.fillStyle = css("--cta-bg");
      ctx.fillRect(x - 44, h - 23, 88, 21);
      ctx.fillStyle = css("--cta-fg");
      ctx.fillText(timestamps[lockIdx], x, h - 8);
    }
  }

  /* 2. EXPLORATORY FACTOR LAB: Q1–Q5 + Regime Highlight + "Drop Best 2 Months" Stress Curve */
  // Observation and exclusion are independent, including when they name the same month.
  function monthAxis(ctx, canvas, opts, xOf, bottom, ticks) {
    const months = window.DITTO_DATA.factorMonths;
    const excluded = opts.dropBest2 ? [9, 12] : [];
    const obs = opts.highlightMonth;
    ctx.save();
    ctx.lineWidth = 1;
    ctx.textAlign = "center";
    ctx.font = `500 12px ${FONT}`;
    ctx.strokeStyle = css("--bd-strong");
    ctx.beginPath();
    ctx.moveTo(xOf(0), bottom);
    ctx.lineTo(xOf(months.length - 1), bottom);
    ctx.stroke();
    for (const i of ticks) {
      if (excluded.some((j) => Math.abs(xOf(i) - xOf(j)) < 46)) continue;
      ctx.fillStyle = css("--chart-axis");
      ctx.fillText(months[i].m, xOf(i), bottom + 20);
    }
    ctx.font = `600 12px ${FONT}`;
    for (const i of excluded) {
      const x = Math.round(xOf(i)) + 0.5;
      ctx.fillStyle = css("--chart-bg");
      ctx.fillRect(x - 6, bottom - 1, 12, 3);
      ctx.strokeStyle = ctx.fillStyle = css("--warn");
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.moveTo(x - 6, bottom - 3);
      ctx.lineTo(x - 6, bottom + 5);
      ctx.lineTo(x + 6, bottom + 5);
      ctx.lineTo(x + 6, bottom - 3);
      ctx.stroke();
      ctx.fillText(Number(months[i].m.slice(-2)) + "月剔除", x, bottom + 20);
    }
    if (obs != null) {
      ctx.fillStyle = css("--steel");
      const name = "观察 " + Number(months[obs].m.slice(-2)) + "月";
      const half = ctx.measureText(name).width / 2 + 1;
      ctx.fillText(name, Math.min(canvas.clientWidth - half, Math.max(half, xOf(obs))), 13);
    }
    ctx.restore();
    canvas.setAttribute(
      "aria-label",
      [
        canvas.id === "fac-ic" ? "月度 Rank IC" : "分组净值",
        obs != null ? "观察 " + months[obs].m : "",
        ...excluded.map((i) => "剔除 " + months[i].m),
      ]
        .filter(Boolean)
        .join("　"),
    );
  }

  // Keep the month-by-month overview in the IC strip. Here show both crossings
  // on a shared, expanded vertical scale with the values that make up each gap.
  const quintileMarks = { q5: "--steel", q4: "--ink-1" };
  function quintileMarker(ctx, key, x, y, radius) {
    ctx.save();
    ctx.beginPath();
    if (key === "q5") ctx.arc(x, y, radius, 0, Math.PI * 2);
    else ctx.rect(x - radius, y - radius, radius * 2, radius * 2);
    ctx.fillStyle = css("--chart-bg");
    ctx.fill();
    ctx.stroke();
    ctx.restore();
  }
  function drawInversion(canvas, s, month) {
    const { ctx, w, h } = s;
    const ms = DITTO_DATA.factorMonths;
    const indices = [5, 6, 7, 8];
    const x = (i) => 62 + ((i - 5) * (w - 150)) / 3;
    const y = (v) => 28 + ((1.12 - v) / 0.075) * (h - 70);
    const active = [6, 7].includes(month) ? month : null;
    ctx.fillStyle = css("--chart-bg");
    ctx.fillRect(0, 0, w, h);
    ctx.textAlign = "center";
    ctx.font = `600 12px ${FONT}`;
    for (const i of [6, 7]) {
      if (i === active) {
        ctx.fillStyle = css("--steel-soft");
        ctx.fillRect(x(i) - 32, 24, 64, h - 60);
      }
      ctx.fillStyle = css(i === active ? "--steel" : "--ink-3");
      ctx.fillText((i === active ? "观察 " : "") + (i - 5) + " 月", x(i), 15);
    }
    ctx.font = `500 12px ${FONT}`;
    for (const v of [1.05, 1.07, 1.09, 1.11]) {
      ctx.fillStyle = css("--chart-grid");
      ctx.fillRect(48, Math.round(y(v)), w - 104, 1);
      ctx.fillStyle = css("--chart-axis");
      ctx.fillText(v.toFixed(2), 22, y(v) + 4);
    }
    for (const [key, tone] of Object.entries(quintileMarks)) {
      const col = css(tone);
      ctx.strokeStyle = col;
      ctx.lineWidth = 2.3;
      ctx.lineJoin = "round";
      ctx.setLineDash(key === "q4" ? [6, 4] : []);
      ctx.beginPath();
      for (const i of indices) ctx.lineTo(x(i), y(ms[i][key]));
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.font = `600 14px ${FONT}`;
      ctx.fillStyle = col;
      ctx.fillText(key.toUpperCase(), x(8) + 26, y(ms[8][key]) + 4);
      for (const i of indices) {
        const cy = y(ms[i][key]);
        const upper = key === (ms[i].q4 > ms[i].q5 ? "q4" : "q5");
        quintileMarker(ctx, key, x(i), cy, 4);
        ctx.fillText(ms[i][key].toFixed(3), x(i), cy + (upper ? -12 : 23));
      }
    }
    for (const i of [6, 7]) {
      const top = y(ms[i].q4),
        bottom = y(ms[i].q5);
      const direction = i === 6 ? 1 : -1;
      const bx = x(i) + direction * 14;
      ctx.strokeStyle = ctx.fillStyle = css("--warn");
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.moveTo(bx - direction * 5, top + 2);
      ctx.lineTo(bx, top + 2);
      ctx.lineTo(bx, bottom - 1);
      ctx.lineTo(bx - direction * 5, bottom - 1);
      ctx.stroke();
      ctx.font = `600 12px ${FONT}`;
      ctx.fillStyle = css("--chart-bg");
      ctx.fillRect(bx + direction * 25 - 21, (top + bottom) / 2 - 9, 43, 18);
      ctx.fillStyle = css("--warn");
      ctx.fillText(DECISION.inversionGap(i), bx + direction * 25, (top + bottom) / 2 + 4);
    }
    ctx.font = `500 12px ${FONT}`;
    for (const i of indices) {
      ctx.fillStyle = css(i === active ? "--steel" : "--chart-axis");
      ctx.fillText(ms[i].m, x(i), h - 9);
    }
    canvas.setAttribute(
      "aria-label",
      "分组净值局部放大。" +
        indices.map((i) => `${ms[i].m} Q4 ${ms[i].q4.toFixed(3)}，Q5 ${ms[i].q5.toFixed(3)}`).join("。"),
    );
  }

  function drawFactorQuintiles(canvas, opts) {
    const s = setup(canvas);
    if (!s) return;
    const { ctx, w, h } = s;
    const ms = window.DITTO_DATA.factorMonths;
    const regime = opts.regime || "all";
    const hlMonth = opts.highlightMonth;
    const dropBest2 = !!opts.dropBest2;
    const zoom = opts.period && (hlMonth == null || [6, 7].includes(hlMonth));
    canvas.dataset.range = zoom ? "inversion" : "all";
    if (zoom) return drawInversion(canvas, s, hlMonth);

    const pad = { t: 22, r: 88, b: 26, l: 44 };
    const cw = w - pad.l - pad.r,
      ch = h - pad.t - pad.b;
    ctx.fillStyle = css("--chart-bg");
    ctx.fillRect(0, 0, w, h);

    // Compute "Drop Best 2 Months" stressed Q5 series (removing 26-04 & 26-07 alpha spikes!)
    const q5Stress = ms.map((m, i) => {
      let adj = m.q5;
      if (i >= 9) adj -= 0.032;
      if (i >= 12) adj -= 0.034;
      return +adj.toFixed(3);
    });

    const minY = 0.84,
      maxY = 1.32;
    const xOf = (i) => pad.l + (i / (ms.length - 1)) * cw;
    const yOf = (v) => pad.t + ((maxY - v) / (maxY - minY)) * ch;
    const bandW = cw / (ms.length - 1);

    // The environment scopes the sample. A month only moves the reading cursor.
    ms.forEach((m, i) => {
      const isMatch = regime !== "all" && m.regime === regime;
      if (opts.crashPair && [2, 8].includes(i)) {
        ctx.fillStyle = css("--warn-soft");
        ctx.fillRect(xOf(i) - bandW * 0.28, pad.t, bandW * 0.56, ch);
        ctx.fillStyle = css("--warn");
        ctx.fillRect(xOf(i) - bandW * 0.28, pad.t, bandW * 0.56, 2);
      }
      if (isMatch) {
        const bx = Math.max(pad.l, xOf(i) - bandW * 0.28);
        const bw = Math.min(pad.l + cw - bx, bandW * 0.56);
        ctx.fillStyle = css("--steel-soft");
        ctx.fillRect(bx, pad.t, bw, ch);
      }
    });

    // Grid
    ctx.font = `500 12px ${FONT}`;
    [0.85, 1.0, 1.15, 1.3].forEach((v) => {
      const y = Math.round(yOf(v)) + 0.5;
      ctx.strokeStyle = v === 1.0 ? css("--bd-strong") : css("--chart-grid");
      ctx.beginPath();
      ctx.moveTo(pad.l, y);
      ctx.lineTo(pad.l + cw, y);
      ctx.stroke();
      ctx.fillStyle = css("--chart-axis");
      ctx.textAlign = "right";
      ctx.fillText(v.toFixed(2), pad.l - 6, y + 4);
    });

    function plot(arr, col, label, dashed, lw, marker) {
      ctx.strokeStyle = col;
      ctx.lineWidth = lw;
      if (label === "Q2") ctx.setLineDash([9, 3, 2, 3]);
      else if (dashed) ctx.setLineDash(marker ? [6, 4] : [3, 3]);
      ctx.beginPath();
      arr.forEach((v, i) => {
        const x = xOf(i),
          y = yOf(v);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = col;
      ctx.textAlign = "left";
      ctx.font = `${lw >= 2 ? 600 : 500} 12px ${FONT}`;
      const ex = xOf(arr.length - 1),
        ey = yOf(arr.at(-1));
      ctx.fillText(label, ex + 9, ey + 4);
      if (marker) {
        for (const i of [5, 8, 12, arr.length - 1]) quintileMarker(ctx, marker, xOf(i), yOf(arr[i]), 3);
      } else if (lw >= 2) ctx.fillRect(ex - 3, ey - 3, 6, 6);
    }
    const muted = css("--bd-strong");
    for (const [key, c] of [
      ["q1", "--paper"],
      ["q2", "--ink-3"],
      ["q3", "--ink-3"],
    ]) {
      plot(
        ms.map((m) => m[key]),
        dropBest2 ? muted : css(c),
        dropBest2 ? "" : key.toUpperCase(),
        false,
        dropBest2 ? 1 : 1.4,
      );
    }
    plot(
      ms.map((m) => m.bm),
      css("--ink-3"),
      "等权基准",
      true,
      1.3,
    );
    plot(
      ms.map((m) => m.q4),
      css(quintileMarks.q4),
      "Q4",
      true,
      1.8,
      "q4",
    );
    plot(
      ms.map((m) => m.q5),
      css(quintileMarks.q5),
      dropBest2 ? "Q5 全样本" : "Q5 费后",
      false,
      2.4,
      "q5",
    );
    if (dropBest2) {
      plot(q5Stress, css("--warn"), "剔除后", true, 2.4);
      const x = xOf(ms.length - 1) + 3,
        y = yOf(ms.at(-1).q5),
        end = yOf(q5Stress.at(-1));
      ctx.strokeStyle = css("--warn");
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.moveTo(x, y + 7);
      ctx.lineTo(x + 3, y + 7);
      ctx.lineTo(x + 3, end - 7);
      ctx.lineTo(x, end - 7);
      ctx.stroke();
    }

    // Highlighted month vertical pin
    if (hlMonth != null) {
      const hx = Math.round(xOf(hlMonth)) + 0.5;
      ctx.strokeStyle = css("--steel");
      ctx.lineWidth = 1.3;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(hx, pad.t);
      ctx.lineTo(hx, pad.t + ch);
      ctx.stroke();
      ctx.setLineDash([]);
    }

    monthAxis(ctx, canvas, opts, xOf, h - pad.b, [0, 3, 6, 9, 12, 15, 17]);
  }

  const icHitboxes = [];
  function drawMonthlyIC(canvas, opts) {
    const s = setup(canvas);
    if (!s) return;
    const { ctx, w, h } = s;
    const ms = window.DITTO_DATA.factorMonths;
    const regime = opts.regime || "all";
    const hlMonth = opts.highlightMonth;

    const pad = { t: opts.crashPair ? 34 : 22, r: 18, b: 26, l: 38 };
    const cw = w - pad.l - pad.r,
      ch = h - pad.t - pad.b;
    ctx.fillStyle = css("--chart-bg");
    ctx.fillRect(0, 0, w, h);

    const minY = -0.05,
      maxY = 0.13;
    const yOf = (v) => pad.t + ((maxY - v) / (maxY - minY)) * ch;
    const y0 = yOf(0);

    ctx.strokeStyle = css("--bd-strong");
    ctx.beginPath();
    ctx.moveTo(pad.l, y0);
    ctx.lineTo(pad.l + cw, y0);
    ctx.stroke();
    ctx.font = `500 12px ${FONT}`;
    ctx.fillStyle = css("--chart-axis");
    ctx.textAlign = "right";
    ctx.fillText("+0.12", pad.l - 5, yOf(0.12) + 4);
    ctx.fillText("0.00", pad.l - 5, y0 + 4);

    const gap = cw / ms.length;
    const bw = Math.max(6, gap * 0.62);
    const zoom = opts.period && (hlMonth == null || [6, 7].includes(hlMonth));
    if (zoom) {
      ctx.fillStyle = css("--steel-soft");
      ctx.fillRect(pad.l + 5 * gap, pad.t, 4 * gap, ch);
      ctx.strokeStyle = css("--steel");
      ctx.beginPath();
      ctx.moveTo(pad.l + 5 * gap, pad.t + 5);
      ctx.lineTo(pad.l + 5 * gap, pad.t);
      ctx.lineTo(pad.l + 9 * gap, pad.t);
      ctx.lineTo(pad.l + 9 * gap, pad.t + 5);
      ctx.stroke();
    }
    canvas.dataset.window = zoom ? "2025-12/2026-03" : "all";
    icHitboxes.length = 0;
    ctx.strokeStyle = css("--ink-3");
    ctx.beginPath();
    ctx.moveTo(pad.l, y0);
    ctx.lineTo(pad.l + cw, y0);
    ctx.stroke();
    ms.forEach((m, i) => {
      const x = Math.round(pad.l + i * gap + (gap - bw) / 2);
      const y = yOf(m.ic);
      const dimmed =
        (hlMonth != null && hlMonth !== i) || (hlMonth == null && regime !== "all" && m.regime !== regime);
      if (opts.crashPair && [2, 8].includes(i)) {
        ctx.fillStyle = css("--warn");
        ctx.font = `600 12px ${FONT}`;
        ctx.textAlign = "center";
        ctx.fillText(m.m, x + bw / 2, pad.t - 3);
        ctx.fillRect(x, pad.t + 1, bw, 2);
      }
      if (regime !== "all" && m.regime === regime) {
        ctx.fillStyle = css("--steel");
        ctx.fillRect(x, pad.t + ch - 5, bw, 3);
      }
      ctx.save();
      if (dimmed) ctx.globalAlpha = m.ic < 0 ? 0.83 : 0.57;
      ctx.fillStyle = m.ic >= 0 ? css("--manual") : css("--steel");
      ctx.fillRect(x, Math.min(y, y0), bw, Math.abs(y - y0));
      if (hlMonth === i) {
        ctx.strokeStyle = css("--ink-1");
        ctx.lineWidth = 1.6;
        ctx.strokeRect(x - 1.5, Math.min(y, y0) - 1.5, bw + 3, Math.abs(y - y0) + 3);
      }
      ctx.restore();
      icHitboxes.push({ idx: i, x: pad.l + i * gap, y: 0, w: gap, h });
    });

    monthAxis(ctx, canvas, opts, (i) => pad.l + (i + 0.5) * gap, h - pad.b, [0, 6, 12, 17]);
  }
  function hitTestIC(x, y) {
    for (const b of icHitboxes) if (x >= b.x && x <= b.x + b.w && y >= b.y && y <= b.y + b.h) return b.idx;
    return -1;
  }

  /* 3. MARKETS NORMALIZED TREND */
  function drawMarketsNorm(canvas, histMode) {
    const s = setup(canvas);
    if (!s) return;
    const { ctx, w, h } = s;
    const pad = { t: 22, r: 80, b: 24, l: 42 };
    const cw = w - pad.l - pad.r,
      ch = h - pad.t - pad.b;
    ctx.fillStyle = css("--chart-bg");
    ctx.fillRect(0, 0, w, h);

    const gold = [
      100, 101.2, 103.5, 102.4, 105.1, 106.8, 104.9, 108.4, 111.2, 109.8, 112.5, 114.8, 113.9, 116.4, 118.1,
      119.7,
    ];
    const ndx = [
      100, 102.1, 101.4, 98.8, 100.6, 104.2, 103.1, 101.2, 103.8, 106.4, 105.2, 108.9, 111.6, 110.2, 113.4,
      112.7,
    ];
    const minY = 96,
      maxY = 122;
    const xOf = (i) => pad.l + (i / (gold.length - 1)) * cw;
    const yOf = (v) => pad.t + ((maxY - v) / (maxY - minY)) * ch;

    ctx.font = `500 12px ${FONT}`;
    [96, 100, 108, 116, 122].forEach((v) => {
      const y = Math.round(yOf(v)) + 0.5;
      ctx.strokeStyle = v === 100 ? css("--bd-strong") : css("--chart-grid");
      ctx.beginPath();
      ctx.moveTo(pad.l, y);
      ctx.lineTo(pad.l + cw, y);
      ctx.stroke();
      ctx.fillStyle = css("--chart-axis");
      ctx.textAlign = "right";
      ctx.fillText(String(v), pad.l - 6, y + 4);
    });

    function plot(arr, col, label) {
      ctx.strokeStyle = col;
      ctx.lineWidth = 2.1;
      ctx.beginPath();
      arr.forEach((v, i) => {
        const x = xOf(i),
          y = yOf(v);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
      const ex = xOf(arr.length - 1),
        ey = yOf(arr[arr.length - 1]);
      ctx.beginPath();
      ctx.arc(ex, ey, 3.2, 0, Math.PI * 2);
      ctx.fillStyle = col;
      ctx.fill();
      ctx.fillStyle = col;
      ctx.textAlign = "left";
      ctx.font = `600 12px ${FONT}`;
      ctx.fillText(`${label} ${arr[arr.length - 1]}`, ex + 6, ey + 4);
    }
    plot(gold, css("--manual"), "黄金");
    plot(ndx, css("--steel"), "纳指");

    const sx = xOf(gold.length - 1) - 18,
      sy = yOf(100.6);
    ctx.beginPath();
    ctx.arc(sx, sy, 4, 0, Math.PI * 2);
    ctx.fillStyle = css("--up");
    ctx.fill();
    const sLabel = `铜金比 0.148（${histMode ? "05-20" : "12-15"} 单点观测）`;
    ctx.font = `500 12px ${FONT}`;
    const tw = ctx.measureText(sLabel).width;
    ctx.fillStyle = css("--chart-bg");
    ctx.fillRect(sx - 12 - tw, sy - 9, tw + 6, 17);
    ctx.fillStyle = css("--ink-2");
    ctx.textAlign = "right";
    ctx.fillText(sLabel, sx - 8, sy + 4);

    const dates = histMode
      ? ["03-20", "04-10", "05-01", "05-20"]
      : ["10-15 基期=100", "11-05", "11-24", "12-15"];
    ctx.fillStyle = css("--chart-axis");
    ctx.textAlign = "left";
    dates.forEach((d, idx) => ctx.fillText(d, pad.l + (idx / (dates.length - 1)) * (cw - 36), h - 6));
  }

  /* 4. BACKTEST COMPARE */
  function drawBacktestCompare(canvas, frame, zoom = false) {
    const s = setup(canvas);
    if (!s) return;
    const { ctx, w, h } = s;
    const { divergenceDate } = DITTO_DATA;
    const { nav, selected, start, end } = frame;
    canvas.dataset.window = nav[start].date + "/" + nav[end].date;
    const points = zoom ? nav.slice(start, end + 1) : nav;
    const first = points[0].time,
      last = points.at(-1).time;
    const left = 44,
      right = w - 78,
      top = 18,
      bottom = h - 26;
    const x = (t) => left + ((right - left) * (t - first)) / (last - first);
    const values = points.flatMap((d) => [d.variant, d.base]);
    const low = zoom ? Math.floor((Math.min(...values) - 0.01) * 50) / 50 : 0.88;
    const high = zoom ? Math.ceil((Math.max(...values) + 0.01) * 50) / 50 : 2;
    const y = (v) => top + ((bottom - top) * (high - v)) / (high - low);
    const line = (x1, y1, x2, y2, color, width = 1, dash = []) => {
      ctx.strokeStyle = css(color);
      ctx.lineWidth = width;
      ctx.setLineDash(dash);
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
      ctx.setLineDash([]);
    };
    const text = (label, px, py, color = "--chart-axis", align = "center") => {
      ctx.font = `500 12px ${FONT}`;
      ctx.fillStyle = css(color);
      ctx.textAlign = align;
      ctx.fillText(label, px, py);
    };
    ctx.fillStyle = css("--chart-bg");
    ctx.fillRect(0, 0, w, h);
    if (!zoom) {
      const a = x(nav[start].time),
        b = x(nav[end].time);
      ctx.fillStyle = css("--steel-soft");
      ctx.fillRect(a, top, b - a, bottom - top);
      for (const p of [a, b]) line(p, top, p, bottom, "--steel");
      const g0 = nav.findIndex((d) => d.benchmark == null);
      const g1 = nav.findIndex((d, i) => i > g0 && d.benchmark != null);
      const gx = x(nav[g0 - 1].time),
        gx2 = x(nav[g1].time);
      ctx.save();
      ctx.beginPath();
      ctx.rect(gx, top, gx2 - gx, bottom - top);
      ctx.clip();
      for (let i = gx; i <= gx2 + h; i += 7) line(i, top, i - h, top + h, "--chart-gap-hatch");
      ctx.restore();
      text("基准缺数", (gx + gx2) / 2, 12, "--ink-3");
    }
    const ticks = zoom ? [low, (high + low) / 2, high] : [1, 1.3, 1.6, 1.9];
    for (const t of ticks) {
      line(left, y(t), right, y(t), "--chart-grid");
      text(t.toFixed(2), left - 7, y(t) + 4, "--chart-axis", "right");
    }
    const event = nav.find((d) => d.date === divergenceDate);
    if (zoom && event && event.time >= first && event.time <= last) {
      const dx = x(event.time);
      text("09-18 分歧", Math.max(left, Math.min(right, dx)), 12, "--warn");
      if (event !== selected) line(dx, top, dx, bottom, "--warn", 1, [3, 3]);
    }
    const mark = x(selected.time);
    line(mark, top, mark, bottom, selected === event ? "--warn" : "--ink-2", 1.4, [3, 3]);
    const labels = [];
    const plot = (key, label, color, dash, lw) => {
      ctx.strokeStyle = css(color);
      ctx.lineWidth = lw;
      ctx.lineJoin = "round";
      ctx.setLineDash(dash);
      ctx.beginPath();
      let open = false;
      for (const d of points) {
        if (d[key] == null) {
          open = false;
          continue;
        }
        if (open) ctx.lineTo(x(d.time), y(d[key]));
        else ctx.moveTo(x(d.time), y(d[key]));
        open = true;
      }
      ctx.stroke();
      ctx.setLineDash([]);
      labels.push({ label, color, target: y(points.at(-1)[key]) });
      if (selected[key] == null) return;
      ctx.fillStyle = css("--chart-bg");
      ctx.beginPath();
      if (key === "base") ctx.rect(mark - 3, y(selected[key]) - 3, 6, 6);
      else ctx.arc(mark, y(selected[key]), 3.7, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
    };
    if (!zoom) plot("benchmark", "基准", "--paper", [], 1.3);
    plot("variant", "v3.4 变体", "--manual", [], 2.3);
    plot("base", "v3.3 基线", "--steel", [5, 4], 1.9);
    let next = top + 3;
    for (const item of labels.sort((a, b) => a.target - b.target)) {
      const pos = Math.max(next, item.target);
      if (pos - item.target > 2) line(right + 2, item.target, right + 9, pos, item.color);
      text(item.label, right + 12, pos + 4, item.color, "left");
      next = pos + 16;
    }
    const dates = zoom
      ? points.map((d) => d.date)
      : [
          "2024-01-01",
          "2024-10-01",
          "2025-04-01",
          "2025-10-01",
          "2026-03-01",
          "2026-08-01",
          "2026-10-01",
          "2026-12-01",
        ].filter((d) => Date.parse(d) <= last);
    // Thin ticks only. Preserve the exact position of every observation.
    let prev = -Infinity;
    for (const date of dates) {
      const px = x(Date.parse(date));
      if (zoom && date !== dates.at(-1) && (px - prev < 48 || right - px < 48)) continue;
      prev = px;
      line(px, bottom, px, bottom + 4, "--chart-axis");
      const label = zoom ? date.slice(5) : date >= "2026-08-01" ? date.slice(5, 7) + "月" : date.slice(2, 7);
      text(label, px, h - 6);
    }
    canvas.setAttribute("aria-label", (zoom ? "局部" : "全期") + "净值，按自然日，选中 " + selected.date);
    canvas.dataset.date = selected.date;
    canvas.pickDate = (px) =>
      nav.indexOf(points.reduce((a, b) => (Math.abs(x(a.time) - px) <= Math.abs(x(b.time) - px) ? a : b)));
  }

  /* 5. ACCOUNTS 3-ACCOUNT TWR */
  function drawAccountsTwr(canvas, active) {
    const s = setup(canvas);
    if (!s) return;
    const { ctx, w, h } = s;
    const pad = { t: 14, r: 74, b: 22, l: 42 };
    const cw = w - pad.l - pad.r,
      ch = h - pad.t - pad.b;
    ctx.fillStyle = css("--chart-bg");
    ctx.fillRect(0, 0, w, h);

    const model = [0, 2.4, 5.1, 3.8, 7.6, 10.2, 8.9, 13.4, 16.2, 14.8, 18.6, 21.4];
    const paper = [0, 2.1, 4.5, 3.2, 6.8, 9.1, 7.9, 11.9, 14.4, 13.1, 16.5, 19.1];
    const manual = [0, 1.9, 4.8, 2.6, 6.2, 8.5, 6.8, 10.9, 13.8, 12.6, 15.9, 18.4];
    const minY = -2,
      maxY = 24;
    const xOf = (i) => pad.l + (i / (model.length - 1)) * cw;
    const yOf = (v) => pad.t + ((maxY - v) / (maxY - minY)) * ch;

    ctx.font = `500 12px ${FONT}`;
    [0, 10, 20].forEach((v) => {
      const y = Math.round(yOf(v)) + 0.5;
      ctx.strokeStyle = css("--chart-grid");
      ctx.beginPath();
      ctx.moveTo(pad.l, y);
      ctx.lineTo(pad.l + cw, y);
      ctx.stroke();
      ctx.fillStyle = css("--chart-axis");
      ctx.textAlign = "right";
      ctx.fillText(`${v}%`, pad.l - 6, y + 4);
    });

    let lastLblY = -99;
    function line(arr, col, lbl) {
      const selected = lbl.toLowerCase() === active;
      const lw = selected ? 2.8 : 1.35;
      ctx.globalAlpha = selected ? 1 : 0.65;
      ctx.strokeStyle = col;
      ctx.lineWidth = lw;
      ctx.beginPath();
      arr.forEach((v, i) => {
        const x = xOf(i),
          y = yOf(v);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
      const ly = Math.max(lastLblY + 14, yOf(arr[arr.length - 1]) + 4);
      lastLblY = ly;
      ctx.fillStyle = col;
      ctx.textAlign = "left";
      ctx.globalAlpha = 1;
      ctx.font = `${selected ? "700 13px" : "500 12px"} ${FONT}`;
      if (selected) ctx.fillRect(xOf(arr.length - 1) - 2, yOf(arr.at(-1)) - 2, 5, 5);
      ctx.fillText(lbl, xOf(arr.length - 1) + 6, ly);
    }
    line(model, css("--model"), "Model");
    line(paper, css("--paper"), "Paper");
    line(manual, css("--manual"), "Manual");

    ctx.fillStyle = css("--chart-axis");
    ctx.textAlign = "center";
    [
      [0, "25-12"],
      [3, "26-03"],
      [6, "26-06"],
      [9, "26-09"],
      [11, "26-12"],
    ].forEach(([i, m]) => ctx.fillText(m, xOf(i), h - 5));
  }

  /* 6. THREE-ACCOUNT WATERFALL (Model -> Paper -> Manual) */
  const wfHitboxes = [];
  function drawWaterfall(canvas, selectedIdx) {
    const s = setup(canvas);
    if (!s) return;
    const { ctx, w, h } = s;
    const steps = window.DITTO_DATA.waterfallSteps;
    const pad = { t: 28, r: 16, b: 36, l: 42 };
    const cw = w - pad.l - pad.r,
      ch = h - pad.t - pad.b;
    ctx.fillStyle = css("--chart-bg");
    ctx.fillRect(0, 0, w, h);

    const minY = -0.4,
      maxY = 6.6;
    const yOf = (v) => pad.t + ((maxY - v) / (maxY - minY)) * ch;

    ctx.font = `500 12px ${FONT}`;
    [0, 2, 4, 6].forEach((v) => {
      const y = Math.round(yOf(v)) + 0.5;
      ctx.strokeStyle = v === 0 ? css("--bd-strong") : css("--chart-grid");
      ctx.beginPath();
      ctx.moveTo(pad.l, y);
      ctx.lineTo(pad.l + cw, y);
      ctx.stroke();
      ctx.fillStyle = css("--chart-axis");
      ctx.textAlign = "right";
      ctx.fillText(`${v}%`, pad.l - 6, y + 4);
    });

    const slot = cw / steps.length;
    const bw = Math.min(44, slot * 0.54);
    wfHitboxes.length = 0;

    let running = 0;
    steps.forEach((st, i) => {
      const x = Math.round(pad.l + i * slot + (slot - bw) / 2);
      let topV, botV;
      if (st.isTotal) {
        topV = st.val;
        botV = 0;
        running = st.val;
      } else {
        const next = +(running + st.val).toFixed(2);
        topV = Math.max(running, next);
        botV = Math.min(running, next);
        running = next;
      }
      const y1 = yOf(topV),
        y2 = yOf(botV);
      const bh = y2 - y1;

      if (i < steps.length - 1) {
        const connY = yOf(running);
        ctx.strokeStyle = css("--bd-strong");
        ctx.setLineDash([2, 2]);
        ctx.beginPath();
        ctx.moveTo(x + bw, connY);
        ctx.lineTo(x + slot, connY);
        ctx.stroke();
        ctx.setLineDash([]);
      }

      const colMap = {
        model: css("--model"),
        paper: css("--paper"),
        manual: css("--manual"),
        up: css("--up"),
        down: css("--down"),
        neutral: css("--ink-3"),
      };
      ctx.fillStyle = colMap[st.type] || css("--steel");
      ctx.fillRect(x, y1, bw, bh);

      if (i === selectedIdx) {
        ctx.strokeStyle = css("--ink-1");
        ctx.lineWidth = 2;
        ctx.strokeRect(x - 3, y1 - 3, bw + 6, bh + 6);
        ctx.lineWidth = 1;
      }

      const vTxt = st.isTotal
        ? `${st.val.toFixed(2)}%`
        : `${st.val > 0 ? "+" : "−"}${Math.abs(st.val).toFixed(2)}`;
      ctx.fillStyle = i === selectedIdx ? css("--ink-1") : css("--ink-2");
      ctx.font = `${st.isTotal || i === selectedIdx ? 600 : 500} 12px ${FONT}`;
      ctx.textAlign = "center";
      ctx.fillText(vTxt, x + bw / 2, y1 - 7);
      ctx.fillStyle = st.isTotal ? css("--ink-1") : css("--ink-3");
      ctx.fillText(st.label, x + bw / 2, h - 12);

      wfHitboxes.push({ idx: i, x: x - 6, y: pad.t, w: bw + 12, h: ch + 20 });
    });
  }
  function hitTestWaterfall(x, y) {
    for (const b of wfHitboxes) if (x >= b.x && x <= b.x + b.w && y >= b.y && y <= b.y + b.h) return b.idx;
    return -1;
  }

  /* 7. TRUE ISOLATED BLIND REPLAY */
  function replayBars() {
    const inst = window.DITTO_DATA.getInstrument("688981.SH");
    const bars = makeCandles(inst, 28, false, false);
    const shift = 94.12 - bars[8].c;
    for (const bar of bars) {
      for (const key of ["o", "c", "h", "l"]) bar[key] += shift;
    }
    return bars;
  }

  function drawBlindReplay(canvas, state, bars) {
    const s = setup(canvas);
    if (!s) return;
    const { ctx, w, h } = s;
    const pad = { t: 51, r: 66, b: 52, l: 16 };
    const cw = w - pad.l - pad.r,
      ch = h - pad.t - pad.b;
    ctx.fillStyle = css("--chart-bg");
    ctx.fillRect(0, 0, w, h);

    const revealed = Boolean(state.blindLock);
    const step = state.blindLock?.step ?? state.replayStep;
    const total = bars.length;
    const visCount = revealed ? total : step;
    const seen = state.blindLock?.seen ?? state.replaySeen;
    const firstNew = revealed ? seen : step;
    const fresh = total - seen;
    const time = DECISION.replayTime(step);
    const observed = bars[step - 1].c.toFixed(2);
    canvas.setAttribute(
      "aria-label",
      `原始买入 10:15，94.12 元。「${time}」${revealed ? "本次判断已锁定" : "当前观察"}，${observed} 元。${revealed ? `此前已看至 ${DECISION.replayTime(seen)}，已看 ${seen - step} 根，首次揭示 ${fresh} 根，结束于 13:20` : "后续未显示"}`,
    );

    let minP = Infinity,
      maxP = -Infinity;
    bars.slice(0, visCount).forEach((b) => {
      minP = Math.min(minP, b.l);
      maxP = Math.max(maxP, b.h);
    });
    const sp = Math.max(maxP - minP, 1.5);
    minP -= sp * 0.1;
    maxP += sp * 0.12;
    const yOf = (v) => pad.t + ((maxP - v) / (maxP - minP)) * ch;
    const xOf = (i) => pad.l + ((i + 0.5) / total) * cw;
    const bw = Math.max(4, Math.min(14, (cw / total) * 0.55));
    const edge = Math.round(pad.l + (firstNew / total) * cw) + 0.5;
    const dx = Math.round(xOf(step - 1)) + 0.5;
    const ax = Math.round(xOf(8)) + 0.5;
    const ay = yOf(bars[8].c);
    const dy = yOf(bars[step - 1].c);
    ctx.fillStyle = css("--chart-future");
    if (firstNew < total) ctx.fillRect(edge, pad.t, w - pad.r - edge, ch);
    ctx.fillStyle = css("--steel-soft");
    ctx.fillRect(dx - cw / total / 2, pad.t, cw / total, ch);
    ctx.strokeStyle = css("--steel");
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 4]);
    ctx.beginPath();
    ctx.moveTo(dx, pad.t);
    ctx.lineTo(dx, h - 39);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = css("--ink-3");
    ctx.font = `500 12px ${FONT}`;
    ctx.textAlign = "center";
    const room = w - edge - pad.r;
    if (!revealed) {
      const label =
        seen === total ? "再次练习" : seen > step ? "回看中" : room < 146 ? "待揭示" : "锁定后揭示";
      ctx.fillText(label, edge + room / 2, 30);
    } else {
      if (fresh > 0) ctx.fillText(`首次揭示 ${fresh} 根`, edge + room / 2, 30);
      if (seen > step) {
        // Keep the earlier purchase annotation legible even one candle from the judgment.
        const label = "此前已看至 " + DECISION.replayTime(seen);
        const tick = Math.round(xOf(seen - 1)) + 0.5;
        const end = Math.max(ax + 106 + ctx.measureText(label).width, tick);
        ctx.textAlign = "right";
        ctx.fillStyle = ctx.strokeStyle = css("--steel");
        ctx.fillText(label, end, 30);
        ctx.beginPath();
        ctx.moveTo(end, 37);
        ctx.lineTo(tick, 37);
        ctx.lineTo(tick, pad.t + 7);
        ctx.stroke();
      }
    }
    if (!revealed) {
      ctx.strokeStyle = css("--bd-strong");
      ctx.beginPath();
      ctx.moveTo(edge, pad.t);
      ctx.lineTo(edge, pad.t + ch);
      ctx.stroke();
    }

    ctx.font = `500 12px ${FONT}`;
    for (let i = 0; i <= 3; i++) {
      const y = Math.round(pad.t + (ch / 3) * i) + 0.5;
      const v = maxP - ((maxP - minP) / 3) * i;
      ctx.strokeStyle = css("--chart-grid");
      ctx.beginPath();
      ctx.moveTo(pad.l, y);
      ctx.lineTo(pad.l + cw, y);
      ctx.stroke();
      ctx.fillStyle = css("--chart-axis");
      ctx.textAlign = "left";
      ctx.fillText(v.toFixed(2), w - pad.r + 6, y + 4);
    }

    const upC = css("--up"),
      dnC = css("--down");
    for (let i = 0; i < visCount; i++) {
      const b = bars[i];
      const cx = Math.round(xOf(i)) + 0.5;
      const col = b.c >= b.o ? upC : dnC;
      ctx.strokeStyle = col;
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.moveTo(cx, yOf(b.h));
      ctx.lineTo(cx, yOf(b.l));
      ctx.stroke();
      const top = Math.min(yOf(b.o), yOf(b.c));
      ctx.fillStyle = col;
      ctx.fillRect(Math.round(xOf(i) - bw / 2), top, bw, Math.max(2, Math.abs(yOf(b.o) - yOf(b.c))));
    }

    // Historical fill above the plot, observation or locked judgment below it.
    ctx.strokeStyle = ctx.fillStyle = css("--ink-1");
    ctx.lineWidth = 1;
    ctx.setLineDash([2, 4]);
    ctx.beginPath();
    ctx.moveTo(ax, 38);
    ctx.lineTo(ax, ay);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.textAlign = "center";
    ctx.font = `600 13px ${FONT}`;
    ctx.fillText("原始买入  10:15  ·  94.12", ax, 30);
    ctx.beginPath();
    ctx.arc(ax, ay, 5, 0, Math.PI * 2);
    ctx.lineWidth = 2;
    ctx.strokeStyle = css("--chart-bg");
    ctx.stroke();
    ctx.fill();

    ctx.strokeStyle = css("--steel");
    ctx.lineWidth = 2;
    const size = step === 9 ? 11 : 8;
    ctx.beginPath();
    ctx.moveTo(dx, dy - size);
    ctx.lineTo(dx + size, dy);
    ctx.lineTo(dx, dy + size);
    ctx.lineTo(dx - size, dy);
    ctx.closePath();
    if (step !== 9) {
      ctx.fillStyle = css("--chart-bg");
      ctx.fill();
    }
    ctx.stroke();
    const mark = `${revealed ? "本次判断" : "观察至"}  ${time}  ·  ${observed}`;
    const tw = ctx.measureText(mark).width + 24;
    ctx.fillStyle = css("--steel-soft");
    ctx.fillRect(dx - tw / 2, h - 40, tw, 30);
    ctx.fillStyle = css("--steel");
    ctx.fillText(mark, dx, h - 20);
    ctx.fillStyle = css("--chart-axis");
    ctx.font = `500 12px ${FONT}`;
    for (const at of [1, 5, 9, 13, 17, 21, 24, 28]) {
      const x = Math.max(xOf(at - 1), 30);
      if (at <= visCount && Math.abs(x - dx) > tw / 2 + 26) ctx.fillText(DECISION.replayTime(at), x, h - 20);
    }
  }

  return {
    visibleBars,
    drawInstrumentChart,
    drawFactorQuintiles,
    drawMonthlyIC,
    hitTestIC,
    drawMarketsNorm,
    drawBacktestCompare,
    drawAccountsTwr,
    drawWaterfall,
    hitTestWaterfall,
    replayBars,
    drawBlindReplay,
  };
})();
