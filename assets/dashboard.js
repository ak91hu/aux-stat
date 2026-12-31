// Draws every dashboard chart as live SVG from the JSON embedded in the page; no library and no external request.
(() => {
  "use strict";
  const data = JSON.parse(document.getElementById("data").textContent);
  const MONTHS = ["jan.", "febr.", "márc.", "ápr.", "máj.", "jún.", "júl.", "aug.", "szept.", "okt.", "nov.", "dec."];
  const WEEKDAYS = ["H", "K", "Sze", "Cs", "P", "Szo", "V"];
  const WEEKDAY_NAMES = ["Hétfő", "Kedd", "Szerda", "Csütörtök", "Péntek", "Szombat", "Vasárnap"];
  const STATUS = { no_data: "nincs adat", query_error: "lekérdezési hiba", not_queried: "nem lekérdezett", partial: "részleges" };
  const state = { unit: "kwh", days: 30 };
  const tip = document.getElementById("tip");
  const dialog = document.getElementById("zoom");

  // ---- text ----
  const number = (value, places) => (Math.abs(value) < 0.5 / 10 ** places ? 0 : value).toLocaleString("hu-HU", { minimumFractionDigits: places, maximumFractionDigits: places, useGrouping: "always" }).replace("-", "−");
  const kwh = (value, places = 2) => value == null ? "—" : `${number(value, places)} kWh`;
  const forint = value => value == null ? "—" : `${number(value * data.price, 0)} Ft`;
  const amount = (value, places) => state.unit === "ft" ? forint(value) : kwh(value, places);
  const short = (value, places = 1) => state.unit === "ft" ? number(value * data.price, 0) : number(value, places);
  const celsius = value => value == null ? "—" : `${number(value, 1)} °C`;
  const signed = value => (value >= 0.05 ? "+" : "") + number(value, 1);
  const unitName = per => (state.unit === "ft" ? "Ft" : "kWh") + per;
  const parse = day => new Date(`${day}T00:00:00Z`);
  const weekday = day => (parse(day).getUTCDay() + 6) % 7;
  const addDays = (day, count) => new Date(parse(day).getTime() + count * 864e5).toISOString().slice(0, 10);
  const shortDate = day => `${MONTHS[+day.slice(5, 7) - 1]} ${+day.slice(8)}.`;
  const longDate = day => `${day.slice(0, 4)}. ${shortDate(day)}, ${WEEKDAYS[weekday(day)]}`;
  const sum = values => values.reduce((total, value) => total + value, 0);
  const mean = values => values.length ? sum(values) / values.length : null;
  const reported = days => days.filter(day => day.s === "reported" && day.v != null);
  const period = () => state.days ? data.days.slice(-state.days) : data.days;
  // Below the standby threshold the unit was not in use that day, although the energy still counts in every total.
  const used = value => value >= data.standby;
  const onHours = hours => used(sum(hours)) ? hours.filter(value => value > 0).length : 0;
  const daysOnAt = hour => data.hours.filter(day => day.h && onHours(day.h) && day.h[hour] > 0).length;
  const hoursOf = new Map(data.hours.filter(row => row.h).map(row => [row.d, row.h]));

  // ---- SVG helpers ----
  function svg(tag, attributes, parent, text) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
    if (text != null) node.textContent = text;
    if (parent) parent.append(node);
    return node;
  }
  function html(tag, className, text, parent) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    if (parent) parent.append(node);
    return node;
  }
  function canvas(plot, height, label) {
    const width = Math.max(260, plot.clientWidth);
    return { root: svg("svg", { viewBox: `0 0 ${width} ${height}`, height, tabindex: 0, role: "group", "aria-label": label }, plot), width, height };
  }
  function ticks(low, high, count) {
    const raw = (high - low) / count || 1, power = 10 ** Math.floor(Math.log10(raw));
    const step = [1, 2, 5, 10].find(factor => factor * power >= raw) * power;
    const values = [];
    for (let value = Math.ceil(low / step) * step; value <= high + step / 1e6; value += step) values.push(value);
    return { values, step };
  }
  // Horizontal gridlines with labels; returns the value → y function. Ticks are round in the unit on screen.
  function valueAxis(chart, { top, bottom, left = 46, right = 8, low = 0, high, name, factor = state.unit === "ft" ? data.price : 1, count = 4 }) {
    const y = value => bottom - (value - low) / (high - low || 1) * (bottom - top);
    const { values, step } = ticks(low * factor, high * factor, count);
    const places = Math.max(0, -Math.floor(Math.log10(step) + 1e-9));
    for (const value of values) {
      const position = y(value / factor);
      svg("line", { x1: left, x2: chart.width - right, y1: position, y2: position, class: "gridline" }, chart.root);
      svg("text", { x: left - 7, y: position + 4, "text-anchor": "end" }, chart.root, number(value, places));
    }
    svg("text", { x: 0, y: top - 9 }, chart.root, name);
    return y;
  }
  // A column with a rounded data end and a square baseline.
  function column(root, x, y, width, bottom, className) {
    const radius = Math.min(4, width / 2, bottom - y);
    return svg("path", { class: className, d: `M${x} ${bottom}V${y + radius}q0 ${-radius} ${radius} ${-radius}h${width - 2 * radius}q${radius} 0 ${radius} ${radius}V${bottom}z` }, root);
  }
  function path(points) {
    let pen = "M";
    return points.map(point => {
      if (!point) { pen = "M"; return ""; }
      const command = `${pen}${point[0].toFixed(1)} ${point[1].toFixed(1)}`;
      pen = "L";
      return command;
    }).join("");
  }
  const cross = (chart, x, y) => {
    for (const offset of [[-3, -3, 3, 3], [-3, 3, 3, -3]])
      svg("line", { x1: x + offset[0], y1: y + offset[1], x2: x + offset[2], y2: y + offset[3], class: "miss" }, chart.root);
  };

  // ---- tooltip: pointer, touch and arrow keys reach the same targets ----
  function showTip(root, target) {
    tip.replaceChildren(html("div", "title", target.title));
    for (const [value, label, color] of target.rows) {
      const row = html("div", "", null, tip);
      const key = html("i", "", null, row);
      if (color) key.style.setProperty("--c", `var(--${color})`);
      html("b", "", value, row);
      html("span", "", label, row);
    }
    (root.closest("dialog") || document.body).append(tip);
    tip.hidden = false;
    const box = root.getBoundingClientRect(), scale = box.width / root.viewBox.baseVal.width;
    const x = box.left + target.x * scale, y = box.top + target.y * scale;
    const left = x + 14 + tip.offsetWidth > innerWidth - 8 ? x - 14 - tip.offsetWidth : x + 14;
    tip.style.left = `${Math.max(8, left)}px`;
    tip.style.top = `${Math.max(8, Math.min(y - tip.offsetHeight - 8 < 8 ? y + 14 : y - tip.offsetHeight - 8, innerHeight - tip.offsetHeight - 8))}px`;
  }
  // targets: {x, y, title, rows, mark}; byColumn snaps to the nearest x, otherwise to the nearest mark.
  function interactive(chart, targets, { byColumn = true, line = null } = {}) {
    const { root } = chart;
    const hair = line && svg("line", { y1: line[0], y2: line[1], class: "cross" }, root);
    let active = -1;
    const clear = () => {
      targets[active]?.mark?.classList.remove("on");
      active = -1;
      tip.hidden = true;
      if (hair) hair.style.visibility = "hidden";
    };
    const activate = index => {
      if (index === active) return;
      clear();
      active = index;
      const target = targets[index];
      target.mark?.classList.add("on");
      if (hair) { hair.setAttribute("x1", target.x); hair.setAttribute("x2", target.x); hair.style.visibility = "visible"; }
      showTip(root, target);
    };
    const nearest = distance => {
      let best = -1, least = Infinity;
      targets.forEach((target, index) => { const value = distance(target); if (value < least) { least = value; best = index; } });
      return [best, least];
    };
    const point = event => {
      const box = root.getBoundingClientRect(), scale = root.viewBox.baseVal.width / box.width;
      const x = (event.clientX - box.left) * scale, y = (event.clientY - box.top) * scale;
      const [index, distance] = nearest(target => byColumn ? Math.abs(target.x - x) : Math.hypot(target.x - x, target.y - y));
      if (index < 0 || (!byColumn && distance > 28)) clear(); else activate(index);
    };
    root.addEventListener("pointermove", point);
    root.addEventListener("pointerdown", point);
    root.addEventListener("pointerleave", clear);
    root.addEventListener("blur", clear);
    root.addEventListener("keydown", event => {
      const step = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[event.key];
      if (!step || !targets.length) return;
      event.preventDefault();
      if (active < 0) return activate(targets.length - 1);
      const from = targets[active];
      const [index] = nearest(target => {
        const along = (target.x - from.x) * step[0] + (target.y - from.y) * step[1];
        const across = Math.abs((target.x - from.x) * step[1]) + Math.abs((target.y - from.y) * step[0]);
        return target === from || along <= 0.5 ? Infinity : along + across * (byColumn ? 0 : 4);
      });
      if (index >= 0) activate(index);
    });
  }

  function level(value, limits) {
    return value === 0 ? 0 : 1 + limits.filter(limit => value > limit).length;
  }
  const levelLegend = (limits, zero, unit) => {
    const edges = limits.map(limit => String(limit).replace(".", ","));
    return [zero, `≤ ${edges[0]}`, `${edges[0]}–${edges[1]}`, `${edges[1]}–${edges[2]}`, `> ${edges[2]} ${unit}`]
      .map((label, index) => [`l${index}`, label]);
  };

  // Columns with one label per column; plain values are counts or hours, not energy, so the kWh/Ft switch leaves them alone.
  function columnChart(plot, height, label, items, { name, places = 1, every = 1, labelAll = true, footer = 1, plain = false }) {
    const chart = canvas(plot, height, label), left = 46, bottom = height - 8 - 16 * footer;
    const y = valueAxis(chart, { top: 28, bottom, left, high: Math.max(...items.map(item => item.v ?? 0), plain ? 4 : 0.1) * 1.08, name, factor: plain ? 1 : undefined });
    const slot = (chart.width - left - 8) / items.length, width = Math.min(44, slot * 0.72, slot - 2);
    const top = Math.max(...items.map(item => item.v ?? 0));
    const targets = items.map((item, index) => {
      const x = left + slot * (index + 0.5), value = item.v ?? 0;
      const mark = value > 0 ? column(chart.root, x - width / 2, y(value), width, bottom, item.c) : null;
      if (item.v == null) cross(chart, x, bottom);
      if ((value > 0 || (plain && item.v === 0)) && (labelAll ? slot > 34 : value === top))
        svg("text", { x, y: y(value) - 6, "text-anchor": "middle", class: "strong" }, chart.root, plain ? number(value, places) : short(value, places));
      if (index % every === 0) item.names.slice(0, footer).forEach((text, line) =>
        svg("text", { x, y: bottom + 16 + 15 * line, "text-anchor": "middle", class: line ? "" : "name" }, chart.root, text));
      return { x, y: y(value), title: item.title, rows: item.rows, mark };
    });
    svg("line", { x1: left, x2: chart.width - 8, y1: bottom, y2: bottom, class: "axis" }, chart.root);
    interactive(chart, targets);
  }

  // ---- the charts: draw(plot, height), table() → [head, rows], legend() ----
  const charts = {
    steps: {
      height: () => data.steps.length * 50 + 6,
      draw(plot, height) {
        const chart = canvas(plot, height, "Heti összehasonlítás sávdiagram"), narrow = chart.width < 460;
        const left = narrow ? 128 : 205, right = narrow ? 92 : 118, row = height / data.steps.length;
        const high = Math.max(...data.steps.map(step => step.end), 0.1), x = value => left + value / high * (chart.width - left - right);
        const targets = data.steps.map((step, index) => {
          const middle = row * (index + 0.5);
          if (index) svg("line", { x1: 0, x2: chart.width, y1: row * index, y2: row * index, class: "gridline" }, chart.root);
          svg("text", { x: 0, y: middle - 2, class: "name strong" }, chart.root, step.label);
          svg("text", { x: 0, y: middle + 14 }, chart.root, narrow ? step.brief : step.hint);
          const mark = svg("rect", { x: x(step.start), y: middle - 9, width: Math.max(2, x(step.end) - x(step.start)), height: 18, rx: 4, class: step.color }, chart.root);
          const text = step.kind === "range" ? `${short(step.start)}–${amount(step.end, 1)}`
            : step.kind === "effect" ? `${step.value < 0 ? "−" : "+"}${amount(Math.abs(step.value), 1)}` : amount(step.value);
          svg("text", { x: chart.width, y: middle + 5, "text-anchor": "end", class: "name strong" }, chart.root, text);
          const rows = step.kind === "range" ? [[`${kwh(step.start, 1)} – ${kwh(step.end, 1)}`, "szokásos sáv"], [`${forint(step.start)} – ${forint(step.end)}`, ""]]
            : [[(step.kind === "effect" && step.value > 0 ? "+" : "") + kwh(step.value), step.kind === "effect" ? "becsült hatás" : ""], [forint(step.value), "becsült költség"]];
          return { x: (x(step.start) + x(step.end)) / 2, y: middle, title: step.label, rows, mark };
        });
        interactive(chart, targets, { byColumn: false });
      },
      table: () => [["Tétel", "kWh", "Ft"], data.steps.map(step => step.kind === "range"
        ? [step.label, `${number(step.start, 1)}–${number(step.end, 1)}`, `${forint(step.start)} – ${forint(step.end)}`]
        : [step.label, number(step.value, 2), forint(step.value)])]
    },
    forecast: {
      height: () => 256,
      draw: (plot, height) => columnChart(plot, height, "Előrejelzés oszlopdiagram", data.forecast.map(day => ({
        v: day.v, c: "mid", names: [WEEKDAYS[weekday(day.d)], plot.clientWidth < 460 ? `${number(day.t, 0)}°` : celsius(day.t)], title: longDate(day.d),
        rows: [[`kb. ${kwh(day.v, 1)}`, "várható", "mid"], [`kb. ${forint(day.v)}`, "becsült költség"], [celsius(day.t), "átlaghőmérséklet"]]
      })), { name: unitName("/nap"), footer: 2 }),
      table: () => [["Nap", "Átlag °C", "Várható kWh", "Ft"], data.forecast.map(day => [longDate(day.d), celsius(day.t), number(day.v, 1), forint(day.v)])]
    },
    daily: {
      height: () => 390,
      legend: () => [["soft", "Napi fogyasztás"], ["accent", "Utolsó 7 nap"], ["ink", "7 napos átlag", "line"], ["muted", "Időszak átlaga", "line dash"],
        ...(period().some(day => day.t != null) ? [["temp", "Átlaghőmérséklet", "line"]] : [])],
      draw(plot, height) {
        const days = period(), offset = data.days.length - days.length, chart = canvas(plot, height, "Napi fogyasztás oszlopdiagram");
        const warm = days.some(day => day.t != null), left = 46, bottom = warm ? height - 128 : height - 26;
        const rolling = days.map((_, index) => {
          const last = reported(data.days.slice(Math.max(0, offset + index - 6), offset + index + 1));
          return last.length >= 5 ? mean(last.map(day => day.v)) : null;
        });
        const average = mean(reported(days).map(day => day.v));
        const y = valueAxis(chart, { top: 28, bottom, left, high: Math.max(...days.map(day => day.v ?? 0), 0.5) * 1.06, name: unitName("/nap"), count: 5 });
        const slot = (chart.width - left - 8) / days.length, width = Math.min(24, Math.max(1, slot - (slot > 5 ? 2 : 0.6), slot * 0.7));
        const x = index => left + slot * (index + 0.5);
        const marks = days.map((day, index) => {
          if (day.v == null) { cross(chart, x(index), bottom - 4); return null; }
          if (!used(day.v)) return svg("circle", { cx: x(index), cy: bottom, r: 3, class: "mid" }, chart.root);
          return column(chart.root, x(index) - width / 2, y(day.v), width, bottom, offset + index >= data.days.length - 7 ? "accent" : "soft");
        });
        svg("line", { x1: left, x2: chart.width - 8, y1: bottom, y2: bottom, class: "axis" }, chart.root);
        if (average != null) svg("line", { x1: left, x2: chart.width - 8, y1: y(average), y2: y(average), class: "ref" }, chart.root);
        svg("path", { d: path(rolling.map((value, index) => value == null ? null : [x(index), y(value)])), class: "line" }, chart.root);
        let end = bottom;
        if (warm) {
          const known = days.filter(day => day.t != null).map(day => day.t), top = bottom + 34;
          end = height - 26;
          const t = valueAxis(chart, { top, bottom: end, left, low: Math.min(...known) - 1, high: Math.max(...known) + 1, name: "°C", factor: 1, count: 3 });
          svg("path", { d: path(days.map((day, index) => day.t == null ? null : [x(index), t(day.t)])), class: "line t" }, chart.root);
        }
        const every = Math.ceil(62 / (slot * 7));
        days.map((day, index) => index).filter(index => weekday(days[index].d) === 0).filter((_, index) => index % every === 0)
          .forEach(index => svg("text", { x: Math.min(chart.width - 24, x(index)), y: height - 6, "text-anchor": "middle" }, chart.root, shortDate(days[index].d)));
        interactive(chart, days.map((day, index) => ({
          x: x(index), y: y(day.v ?? 0), title: longDate(day.d), mark: marks[index],
          rows: [[day.v == null ? "—" : kwh(day.v), day.v == null ? STATUS[day.s] || "ismeretlen" : used(day.v) ? "" : "nem ment a klíma", "accent"],
            ...(day.v ? [[forint(day.v), "becsült költség"]] : []),
            ...(hoursOf.has(day.d) ? [[`${onHours(hoursOf.get(day.d))} óra`, "bekapcsolva"]] : []),
            ...(rolling[index] != null ? [[kwh(rolling[index]), "7 napos átlag", "ink"]] : []),
            ...(average != null ? [[kwh(average), "időszak átlaga", "muted"]] : []),
            ...(day.t != null ? [[celsius(day.t), "átlaghőmérséklet", "temp"]] : [])]
        })), { line: [28, end] });
      },
      table: () => [["Nap", "kWh", "Ft", "Átlag °C"], period().slice().reverse().map(day =>
        [longDate(day.d), day.v == null ? STATUS[day.s] || "—" : number(day.v, 2), forint(day.v), celsius(day.t)])]
    },
    weekdays: {
      height: () => innerWidth > 980 ? 440 : 240,
      items: () => WEEKDAYS.map((name, index) => {
        const values = reported(period()).filter(day => weekday(day.d) === index).map(day => day.v);
        return { name: WEEKDAY_NAMES[index], label: name, v: mean(values), count: values.length };
      }),
      draw(plot, height) {
        columnChart(plot, height, "A hét napjainak átlaga", this.items().map(item => ({
          v: item.v, c: "mid", names: [item.label], title: item.name,
          rows: [[kwh(item.v), "napi átlag", "mid"], [forint(item.v), "becsült költség"], [String(item.count), "mért nap"]]
        })), { name: unitName("/nap") });
      },
      table() { return [["Nap", "Átlag kWh", "Ft", "Mért napok"], this.items().map(item => [item.name, item.v == null ? "—" : number(item.v, 2), forint(item.v), item.count])]; }
    },
    bands: {
      height: () => 290,
      items() {
        const days = reported(period()), labels = levelLegend(data.dayLimits, "0", "").map(([shade, label]) => [shade, label.trim()]);
        return labels.map(([shade, label], index) => {
          const inside = days.filter(day => level(used(day.v) ? day.v : 0, data.dayLimits) === index);
          return { shade, label, name: index ? `${label} kWh/nap` : "Nem ment a klíma", v: inside.length, share: days.length ? inside.length / days.length * 100 : 0, total: sum(inside.map(day => day.v)) };
        });
      },
      draw(plot, height) {
        columnChart(plot, height, "Napok megoszlása fogyasztás szerint", this.items().map(item => ({
          v: item.v, c: "mid", names: [item.label], title: item.name,
          rows: [[`${item.v} nap`, `a napok ${number(item.share, 0)}%-a`, "mid"], [kwh(item.total), "összesen"], [forint(item.total), "becsült költség"]]
        })), { name: "nap", places: 0, plain: true });
      },
      table() { return [["Napi fogyasztás", "Napok", "Arány", "Összes kWh"], this.items().map(item => [item.name, item.v, `${number(item.share, 0)}%`, number(item.total, 2)])]; }
    },
    trend: {
      height: () => 290,
      draw(plot, height) {
        const points = data.trend, chart = canvas(plot, height, "30 napos átlag vonaldiagram"), left = 46, bottom = height - 28;
        const y = valueAxis(chart, { top: 28, bottom, left, high: Math.max(...points.map(point => point.v ?? 0), 0.5) * 1.08, name: unitName("/nap") });
        const x = index => left + 8 + index / (points.length - 1) * (chart.width - left - 40);
        svg("line", { x1: left, x2: chart.width - 8, y1: bottom, y2: bottom, class: "axis" }, chart.root);
        let labelled = -99;
        points.forEach((point, index) => {
          if (!["01", "15"].includes(point.d.slice(8)) || x(index) - labelled < 62 || x(index) > chart.width - 24) return;
          labelled = x(index);
          svg("text", { x: labelled, y: height - 8, "text-anchor": "middle" }, chart.root, shortDate(point.d));
        });
        svg("path", { d: path(points.map((point, index) => point.v == null ? null : [x(index), y(point.v)])), class: "line a" }, chart.root);
        const last = points.at(-1);
        if (last.v != null) {
          svg("circle", { cx: x(points.length - 1), cy: y(last.v), r: 5, class: "dot accent" }, chart.root);
          svg("text", { x: chart.width - 8, y: y(last.v) - 12, "text-anchor": "end", class: "strong" }, chart.root, short(last.v));
        }
        interactive(chart, points.map((point, index) => ({ x: x(index), y: y(point.v ?? 0), title: `${longDate(addDays(point.d, -29))} – ${longDate(point.d)}`,
          rows: point.v == null ? [["—", "túl sok hiányzó nap"]] : [[kwh(point.v), "napi átlag", "accent"], [forint(point.v), "naponta"]] })), { line: [28, bottom] });
      },
      table: () => [["30 nap vége", "kWh/nap", "Ft/nap"], data.trend.slice().reverse().map(point => [longDate(point.d), point.v == null ? "—" : number(point.v, 2), forint(point.v)])]
    },
    list: {
      height: () => 0,
      sort: { key: 0, down: true },
      draw(plot) {
        const usual = data.days.some(day => day.e != null), hours = hoursOf.size > 0;
        const head = [["Nap", day => day.d], ["kWh", day => day.v], ["Ft", day => day.v],
          ...(data.days.some(day => day.t != null) ? [["Átlag °C", day => day.t]] : []),
          ...(usual ? [["Ilyen időben szokásos", day => day.e], ["Eltérés", day => day.e == null || day.v == null ? null : day.v - day.e]] : []),
          ...(hours ? [["Bekapcsolva", day => hoursOf.has(day.d) ? onHours(hoursOf.get(day.d)) : null]] : [])];
        const { sort } = this, value = head[sort.key][1];
        const days = period().slice().sort((a, b) => {
          const first = value(a), second = value(b);
          if (first == null || second == null) return (first == null) - (second == null);
          return (first < second ? -1 : first > second ? 1 : 0) * (sort.down ? -1 : 1);
        });
        const table = html("table", "", null, html("div", "scroll", null, plot)), row = html("tr", "", null, html("thead", "", null, table));
        head.forEach(([name], index) => {
          const cell = html("th", "", null, row);
          cell.scope = "col";
          if (sort.key === index) cell.setAttribute("aria-sort", sort.down ? "descending" : "ascending");
          html("button", "", name + (sort.key === index ? (sort.down ? " ↓" : " ↑") : ""), cell).addEventListener("click", () => {
            sort.down = sort.key === index ? !sort.down : true;
            sort.key = index;
            render(plot.closest(".card"));
          });
        });
        const body = html("tbody", "", null, table);
        for (const day of days) {
          const line = html("tr", "", null, body), ranges = hoursOf.get(day.d);
          const cells = [longDate(day.d), day.v == null ? STATUS[day.s] || "—" : number(day.v, 2), day.v == null ? "—" : forint(day.v),
            ...(data.days.some(other => other.t != null) ? [celsius(day.t)] : []),
            ...(usual ? [day.e == null ? "—" : number(day.e, 1), day.e == null || day.v == null ? "—" : signed(day.v - day.e)] : []),
            ...(hours ? [ranges ? `${onHours(ranges)} óra` : "—"] : [])];
          cells.forEach(text => html("td", "", text, line));
        }
      }
    },
    hours: {
      height: plot => data.hours.length * Math.min(30, Math.max(17, (plot.clientWidth - 190) / 24)) + 24,
      legend: () => [...levelLegend(data.hourLimits, "kikapcsolva", "kWh/óra"), ...(data.hours.some(row => !row.h) ? [["axis", "nincs adat", "open"]] : [])],
      draw(plot, height) {
        const chart = canvas(plot, height, "Óránkénti használat rácsa"), narrow = chart.width < 560;
        const left = narrow ? 62 : 84, right = narrow ? 34 : 122, cell = (chart.width - left - right) / 24, row = (height - 24) / data.hours.length, targets = [];
        for (let hour = 0; hour < 24; hour += narrow ? 6 : 3) svg("text", { x: left + cell * hour + 1, y: 13 }, chart.root, `${hour}:00`);
        data.hours.forEach((day, index) => {
          const top = 22 + row * index, middle = top + row / 2;
          svg("text", { x: left - 8, y: middle + 4, "text-anchor": "end" }, chart.root, narrow ? shortDate(day.d) : `${shortDate(day.d)}, ${WEEKDAYS[weekday(day.d)]}`);
          for (let hour = 0; hour < 24; hour++) {
            const value = day.h ? day.h[hour] : null, shade = value == null ? "void" : `l${level(onHours(day.h) ? value : 0, data.hourLimits)}`;
            const mark = svg("rect", { x: left + cell * hour + 1, y: top + 1, width: cell - 2, height: row - 2, rx: Math.min(4, cell / 4),
              class: shade }, chart.root);
            targets.push({ x: left + cell * (hour + 0.5), y: middle, title: `${longDate(day.d)} · ${hour}:00–${hour + 1}:00`, mark,
              rows: value == null ? [["—", "nincs adat"]] : value === 0 ? [["Kikapcsolva", ""]] : [[kwh(value), onHours(day.h) ? "" : "készenlét", shade], [forint(value), "becsült költség"]] });
          }
          if (!day.h) return;
          svg("text", { x: chart.width - right + 8, y: middle + 4, class: "strong" }, chart.root, `${onHours(day.h)}${narrow ? " ó" : " óra"}`);
          if (!narrow) svg("text", { x: chart.width, y: middle + 4, "text-anchor": "end" }, chart.root, amount(sum(day.h)));
        });
        interactive(chart, targets, { byColumn: false });
      },
      table: () => [["Nap", "Bekapcsolt órák", "Bekapcsolt időszakok", "kWh"], data.hours.map(day => [longDate(day.d), day.h ? onHours(day.h) : "—", day.ranges || "—", day.h ? number(sum(day.h), 2) : "—"])]
    },
    profile: {
      height: () => innerWidth > 980 ? 350 : 260,
      draw: (plot, height) => columnChart(plot, height, "Átlagos nap óránként", data.profile.map((value, hour) => ({
        v: value, c: "mid", names: [`${hour}`], title: `${hour}:00–${hour + 1}:00`,
        rows: [[kwh(value), "átlagosan", "mid"], [`${daysOnAt(hour)} napon`, `ment a ${data.hours.filter(day => day.h).length} napból`]]
      })), { name: unitName("/óra"), places: 2, every: 3, labelAll: false }),
      table: () => [["Óra", "Átlag kWh", "Hány napon ment"], data.profile.map((value, hour) => [`${hour}:00–${hour + 1}:00`, number(value, 2), daysOnAt(hour)])]
    },
    runtime: {
      height: () => 270,
      days: () => data.hours.slice().reverse().map(day => ({ d: day.d, v: day.h ? onHours(day.h) : null, total: day.h ? sum(day.h) : null })),
      draw(plot, height) {
        const narrow = plot.clientWidth < 560;
        columnChart(plot, height, "Napi működési idő oszlopdiagram", this.days().map(day => ({
          v: day.v, c: "mid", names: [WEEKDAYS[weekday(day.d)], shortDate(day.d)].slice(0, narrow ? 1 : 2), title: longDate(day.d),
          rows: day.v == null ? [["—", "nincs adat"]] : [[`${day.v} óra`, "bekapcsolva", "mid"], [kwh(day.total), "napi fogyasztás"],
            ...(day.v ? [[kwh(day.total / day.v), "egy bekapcsolt órára"]] : [])]
        })), { name: "óra/nap", places: 0, footer: narrow ? 1 : 2, every: narrow ? 2 : 1, plain: true });
      },
      table() { return [["Nap", "Bekapcsolt órák", "kWh", "kWh/óra"], this.days().reverse().map(day =>
        [longDate(day.d), day.v ?? "—", day.total == null ? "—" : number(day.total, 2), day.v ? number(day.total / day.v, 2) : "—"])]; }
    },
    dayparts: {
      height: () => 270,
      items: () => ["éjjel", "délelőtt", "délután", "este"].map((name, index) => {
        const v = sum(data.profile.slice(index * 6, index * 6 + 6));
        return { name, hours: `${index * 6}–${index * 6 + 6}`, v, share: v / sum(data.profile) * 100 };
      }),
      draw(plot, height) {
        columnChart(plot, height, "Fogyasztás napszakonként", this.items().map(item => ({
          v: item.v, c: "mid", names: [`${number(item.share, 0)}%`, item.name], title: `${item.name}, ${item.hours} óra`,
          rows: [[kwh(item.v), "átlagos napon", "mid"], [forint(item.v), "becsült költség"], [`${number(item.share, 0)}%`, "a napi fogyasztásból"]]
        })), { name: unitName("/nap"), places: 2, footer: 2 });
      },
      table() { return [["Napszak", "kWh/nap", "Ft/nap", "Arány"], this.items().map(item => [`${item.name} (${item.hours} óra)`, number(item.v, 2), forint(item.v), `${number(item.share, 0)}%`])]; }
    },
    weeks: {
      height: () => 320,
      legend: () => [["soft", "Heti fogyasztás"], ["accent", "Utolsó 7 nap"], ["ink", "Ilyen időben szokásos", "line"], ["band", "Szokásos ingadozás"],
        ...(data.weeks.some(week => week.next) ? [["accent", "Előrejelzés", "open"]] : [])],
      draw(plot, height) {
        const chart = canvas(plot, height, "Heti fogyasztás és az időjárás szerint szokásos érték"), left = 46, bottom = height - 42;
        const low = week => Math.max(0, week.e - data.margin);
        const y = valueAxis(chart, { top: 28, bottom, left, high: Math.max(...data.weeks.map(week => Math.max(week.v ?? 0, week.e + data.margin))) * 1.05, name: unitName("/hét") });
        const slot = (chart.width - left - 8) / data.weeks.length, width = Math.min(34, slot * 0.56), narrow = slot < 44;
        const targets = data.weeks.map((week, index) => {
          const x = left + slot * (index + 0.5), wide = Math.min(slot - 4, width * 1.5), last = data.weeks[index + 1]?.next || (index === data.weeks.length - 1 && !week.next);
          svg("rect", { x: x - wide / 2, y: y(week.e + data.margin), width: wide, height: y(low(week)) - y(week.e + data.margin), rx: 3, class: "band" }, chart.root);
          const value = week.next ? week.e : week.v;
          const mark = value ? column(chart.root, x - width / 2, y(value), width, bottom, week.next ? "open" : last ? "accent" : "soft") : null;
          if (value == null) cross(chart, x, bottom - 4);
          svg("line", { x1: x - wide / 2, x2: x + wide / 2, y1: y(week.e), y2: y(week.e), class: "usual" }, chart.root);
          if (!narrow || (data.weeks.length - 1 - index) % 3 === 0) {
            svg("text", { x: Math.min(chart.width - 24, x), y: bottom + 16, "text-anchor": "middle" }, chart.root, shortDate(week.d));
            svg("text", { x: Math.min(chart.width - 24, x), y: bottom + 32, "text-anchor": "middle" }, chart.root, celsius(week.t));
          }
          return { x, y: y(value ?? 0), title: `${shortDate(week.d)} – ${shortDate(addDays(week.d, 6))}${week.next ? " · előrejelzés" : ""}`, mark,
            rows: [...(week.next ? [] : [[week.v == null ? "—" : kwh(week.v), week.v == null ? "hiányos hét" : "tényleges", last ? "accent" : "soft"]]),
              [`kb. ${kwh(week.e, 1)}`, week.next ? "várható" : "ilyen időben szokásos", "ink"], [`${number(low(week), 1)}–${kwh(week.e + data.margin, 1)}`, "szokásos sáv", "band"],
              [`${week.next || week.v == null ? "kb. " : ""}${forint(value ?? week.e)}`, "becsült költség"], [celsius(week.t), "átlaghőmérséklet"]] };
        });
        svg("line", { x1: left, x2: chart.width - 8, y1: bottom, y2: bottom, class: "axis" }, chart.root);
        interactive(chart, targets);
      },
      table: () => [["Hét kezdete", "Átlag °C", "Tényleges kWh", "Szokásos kWh"], data.weeks.slice().reverse().map(week =>
        [longDate(week.d) + (week.next ? " (előrejelzés)" : ""), celsius(week.t), week.v == null ? "—" : number(week.v, 2), number(week.e, 1)])]
    },
    scatter: {
      height: () => 320,
      days: () => reported(data.days).filter(day => day.t != null),
      legend: () => [["mid", "Egy nap"], ...(data.model ? [["ink", "Ilyen időben szokásos", "line"]] : [])],
      draw(plot, height) {
        const days = this.days(), chart = canvas(plot, height, "Hőmérséklet és napi fogyasztás pontdiagram"), left = 46, bottom = height - 40;
        const cold = Math.min(...days.map(day => day.t)) - 0.5, warm = Math.max(...days.map(day => day.t)) + 0.5;
        const x = value => left + 6 + (value - cold) / (warm - cold) * (chart.width - left - 20);
        const y = valueAxis(chart, { top: 28, bottom, left, high: Math.max(...days.map(day => day.v), 0.5) * 1.06, name: unitName("/nap") });
        for (const value of ticks(cold, warm, 6).values) svg("text", { x: x(value), y: bottom + 17, "text-anchor": "middle" }, chart.root, number(value, 0));
        svg("text", { x: chart.width - 8, y: height - 6, "text-anchor": "end" }, chart.root, "napi átlaghőmérséklet, °C");
        svg("line", { x1: left, x2: chart.width - 8, y1: bottom, y2: bottom, class: "axis" }, chart.root);
        const targets = days.map(day => ({ x: x(day.t), y: y(day.v), title: longDate(day.d),
          mark: svg("circle", { cx: x(day.t), cy: y(day.v), r: 5, class: "dot mid" }, chart.root),
          rows: [[kwh(day.v), "fogyasztás", "mid"], [celsius(day.t), "átlaghőmérséklet"], ...(day.e != null ? [[`kb. ${kwh(day.e, 1)}`, "ilyen időben szokásos", "ink"]] : [])] }));
        if (data.model) {
          const { base, heating, heat, cooling, cool } = data.model;
          const usual = value => base + (heat == null ? 0 : heating * Math.max(0, heat - value)) + (cool == null ? 0 : cooling * Math.max(0, value - cool));
          const stops = [cold, heat, cool, warm].filter(value => value != null && value >= cold && value <= warm).sort((a, b) => a - b);
          svg("path", { d: path(stops.map(value => [x(value), y(usual(value))])), class: "line" }, chart.root);
        }
        interactive(chart, targets, { byColumn: false });
      },
      table() { return [["Nap", "Átlag °C", "kWh"], this.days().sort((a, b) => a.t - b.t).map(day => [longDate(day.d), celsius(day.t), number(day.v, 2)])]; }
    },
    months: {
      height: () => 290,
      legend: () => [["accent", "Teljes hónap"], ["soft", "Nem teljes hónap"]],
      draw: (plot, height) => columnChart(plot, height, "Havi fogyasztás oszlopdiagram", data.months.map(month => ({
        v: month.total, c: month.complete ? "accent" : "soft", names: [MONTHS[+month.m.slice(5, 7) - 1], month.m.slice(0, 4)], title: month.name,
        rows: [[kwh(month.total), "összesen", month.complete ? "accent" : "soft"], [forint(month.total), "becsült költség"], [kwh(month.average), "naponta átlagosan"], [`${month.days}/${month.span}`, "nap adata"]]
      })), { name: unitName("/hó"), footer: 2 }),
      table: () => [["Hónap", "kWh", "Ft", "kWh/nap", "Napok"], data.months.slice().reverse().map(month =>
        [month.name, month.total == null ? "—" : number(month.total, 2), forint(month.total), month.average == null ? "—" : number(month.average, 2), `${month.days}/${month.span}`])]
    },
    pace: {
      height: () => 290,
      legend: () => [["accent", data.pace.name, "line"], ...(data.pace.previous.length ? [["soft", data.pace.previousName, "line"]] : []),
        ...(data.pace.projection != null ? [["accent", "Várható folytatás", "line dash"]] : [])],
      draw(plot, height) {
        const { current, previous, projection, length } = data.pace, chart = canvas(plot, height, "Halmozott havi fogyasztás vonaldiagram"), left = 52, bottom = height - 28;
        const last = Math.max(length, previous.length), high = Math.max(...current, ...previous, projection ?? 0, 0.5) * 1.08;
        const y = valueAxis(chart, { top: 28, bottom, left, high, name: unitName("") }), x = day => left + 8 + (day - 1) / (last - 1) * (chart.width - left - 24);
        svg("line", { x1: left, x2: chart.width - 8, y1: bottom, y2: bottom, class: "axis" }, chart.root);
        for (const day of [1, 5, 10, 15, 20, 25, last]) svg("text", { x: x(day), y: height - 8, "text-anchor": "middle" }, chart.root, `${day}.`);
        const draw = (values, name) => svg("path", { d: path(values.map((value, index) => [x(index + 1), y(value)])), class: `line ${name}` }, chart.root);
        draw(previous, "s");
        draw(current, "a");
        const now = current.length;
        if (projection != null) {
          svg("path", { d: path([[x(now), y(current[now - 1])], [x(length), y(projection)]]), class: "line a dash" }, chart.root);
          svg("text", { x: x(length), y: y(projection) - 8, "text-anchor": "end", class: "strong" }, chart.root, `kb. ${amount(projection, 0)}`);
        }
        svg("circle", { cx: x(now), cy: y(current[now - 1]), r: 5, class: "dot accent" }, chart.root);
        interactive(chart, Array.from({ length: last }, (_, index) => ({
          x: x(index + 1), y: y(current[index] ?? previous[index] ?? 0), title: `A hónap ${index + 1}. napjáig`,
          rows: [...(index < now ? [[amount(current[index]), data.pace.name, "accent"]] : index === length - 1 && projection != null ? [[`kb. ${amount(projection, 0)}`, "várható", "accent"]] : []),
            ...(index < previous.length ? [[amount(previous[index]), data.pace.previousName, "soft"]] : [])]
        })).filter(target => target.rows.length), { line: [28, bottom] });
      },
      table: () => [["Nap", data.pace.name, data.pace.previousName], Array.from({ length: Math.max(data.pace.current.length, data.pace.previous.length) }, (_, index) =>
        [`${index + 1}.`, ...[data.pace.current, data.pace.previous].map(values => index < values.length ? number(values[index], 2) : "—")])]
    },
    calendar: {
      weeks: () => {
        const last = data.days.at(-1).d, first = addDays(data.days[0].d, -weekday(data.days[0].d)), earliest = addDays(last, -weekday(last) - 7 * 52);
        const start = first > earliest ? first : earliest;
        return { start, count: Math.floor((parse(last) - parse(start)) / 6048e5) + 1 };
      },
      cell(plot) { return Math.min(26, Math.max(11, (Math.max(260, plot.clientWidth) - 34) / this.weeks().count)); },
      height(plot) { return this.cell(plot) * 7 + 24; },
      legend: () => [...levelLegend(data.dayLimits, "nem ment", "kWh/nap"), ...(data.days.some(day => day.v == null) ? [["axis", "nincs adat", "open"]] : [])],
      draw(plot) {
        const { start } = this.weeks(), size = this.cell(plot), chart = canvas(plot, size * 7 + 24, "Aktivitási naptár"), targets = [];
        [0, 2, 4, 6].forEach(row => svg("text", { x: 26, y: 22 + size * (row + 0.5) + 4, "text-anchor": "end" }, chart.root, WEEKDAYS[row]));
        let labelled = -99;
        for (const day of data.days) {
          if (day.d < start) continue;
          const index = Math.round((parse(day.d) - parse(start)) / 864e5), x = 34 + size * Math.floor(index / 7), y = 22 + size * (index % 7);
          if ((day.d.slice(8) === "01" || day === data.days[0]) && x - labelled > 44) {
            svg("text", { x, y: 13 }, chart.root, MONTHS[+day.d.slice(5, 7) - 1]);
            labelled = x;
          }
          const shade = day.v == null ? "void" : `l${level(used(day.v) ? day.v : 0, data.dayLimits)}`;
          const mark = svg("rect", { x: x + 1, y: y + 1, width: size - 2, height: size - 2, rx: Math.min(4, size / 4), class: shade }, chart.root);
          targets.push({ x: x + size / 2, y: y + size / 2, title: longDate(day.d), mark,
            rows: day.v == null ? [["—", STATUS[day.s] || "ismeretlen"]] : [[kwh(day.v), used(day.v) ? "" : "nem ment a klíma", shade], ...(day.v ? [[forint(day.v), "becsült költség"]] : [])] });
        }
        interactive(chart, targets, { byColumn: false });
      },
      table: () => [["Nap", "kWh"], data.days.slice().reverse().map(day => [longDate(day.d), day.v == null ? STATUS[day.s] || "—" : number(day.v, 2)])]
    }
  };

  function facts() {
    const box = document.getElementById("facts");
    if (!box) return;
    const days = period(), known = reported(days), values = known.map(day => day.v).sort((a, b) => a - b), middle = values.length >> 1;
    const top = known.reduce((best, day) => !best || day.v > best.v ? day : best, null), active = values.filter(used).length;
    const median = values.length ? (values.length % 2 ? values[middle] : (values[middle - 1] + values[middle]) / 2) : null;
    const total = values.length ? sum(values) : null;
    box.replaceChildren(...[
      ["Összesen", kwh(total), forint(total)], ["Napi átlag", kwh(mean(values)), `${forint(mean(values))} naponta`],
      ["Napi medián", kwh(median), "a napok fele ennél kevesebb"], ["Legnagyobb nap", kwh(top && top.v), top ? longDate(top.d) : ""],
      ["Használat", `${active} nap`, `${values.length - active} napon nem ment`], ["Mért napok", `${known.length}/${days.length}`, `${shortDate(days[0].d)} – ${shortDate(days.at(-1).d)}`]
    ].map(([label, value, hint]) => {
      const tile = html("div", "tile");
      html("span", "", label, tile); const [main, unit] = value.split(" "), strong = html("strong", "", unit ? `${main} ` : main, tile);
      if (unit) html("small", "", unit, strong);
      html("span", "", hint, tile);
      return tile;
    }));
  }

  function render(card) {
    const chart = charts[card.dataset.chart], plot = card.querySelector(".plot"), legend = card.querySelector(".legend");
    const showTable = card.querySelector("[data-act=table]")?.getAttribute("aria-pressed") === "true";
    tip.hidden = true;
    plot.replaceChildren();
    legend.replaceChildren(...(showTable ? [] : chart.legend?.() || []).map(([color, label, shape]) => {
      const item = html("span"), key = html("i", shape || "", null, item);
      key.style.setProperty("--c", `var(--${color})`);
      item.append(label);
      return item;
    }));
    if (showTable) {
      const [head, rows] = chart.table(), table = html("table", "", null, html("div", "scroll", null, plot)), line = html("tr", "", null, html("thead", "", null, table));
      head.forEach(text => { html("th", "", text, line).scope = "col"; });
      const body = html("tbody", "", null, table);
      rows.forEach(cells => { const row = html("tr", "", null, body); cells.forEach(text => html("td", "", text, row)); });
    } else {
      const height = chart.height(plot);
      chart.draw(plot, card.closest("dialog") && chart !== charts.calendar ? Math.max(height, Math.min(innerHeight - 230, plot.clientWidth * 0.6)) : height);
    }
  }
  const cards = [...document.querySelectorAll("[data-chart]")];
  const renderAll = () => { facts(); cards.forEach(render); };

  function press(group, button) {
    group.querySelectorAll("button").forEach(other => other.setAttribute("aria-pressed", String(other === button)));
  }
  document.querySelectorAll("[data-unit]").forEach(button => button.addEventListener("click", () => {
    state.unit = button.dataset.unit;
    press(button.parentNode, button);
    renderAll();
  }));
  document.querySelectorAll("[data-days]").forEach(button => button.addEventListener("click", () => {
    state.days = +button.dataset.days;
    press(button.parentNode, button);
    renderAll();
  }));

  let home = null;
  for (const card of cards) {
    card.querySelector("[data-act=table]")?.addEventListener("click", event => {
      const button = event.currentTarget;
      button.setAttribute("aria-pressed", String(button.getAttribute("aria-pressed") !== "true"));
      render(card);
    });
    card.querySelector("[data-act=zoom]").addEventListener("click", event => {
      if (dialog.open) return dialog.close();
      home = html("div", card.className);
      home.style.height = `${card.offsetHeight}px`;
      card.replaceWith(home);
      dialog.append(card);
      event.currentTarget.textContent = "Bezárás";
      dialog.showModal();
      render(card);
    });
  }
  dialog.addEventListener("close", () => {
    const card = dialog.querySelector(".card"), button = card.querySelector("[data-act=zoom]");
    document.body.append(tip);
    home.replaceWith(card);
    button.textContent = "Nagyítás";
    render(card);
    button.focus({ preventScroll: true });
  });

  let width = 0, timer = 0;
  addEventListener("resize", () => {
    clearTimeout(timer);
    timer = setTimeout(() => { if (innerWidth !== width) { width = innerWidth; renderAll(); } }, 120);
  });
  width = innerWidth;
  renderAll();
  if (document.querySelector("[data-refreshing]")) setTimeout(() => location.reload(), 20000);
})();
