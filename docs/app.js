/* Ballroom Results Explorer: a static page that reads the compdata Supabase database.
 *
 * Every view is a fixed, read-only query; visitors only choose people, events and filters.
 * Names come from a third-party site, so they're always inserted as text (never as HTML).
 * Routes:  #/dancer/:id[/:year/:style/:level/:age]   #/judges-me/:id   #/h2h/:a/:b   #/event/:comp/:event
 *          #/leaderboard/:year/:status/:style/:age/:board   #/judges
 */
(() => {
  "use strict";

  // ---------------------------------------------------------------------------------------
  // Setup
  // ---------------------------------------------------------------------------------------
  const cfg = window.COMPDATA_CONFIG || {};
  const app = document.getElementById("app");
  const nav = document.getElementById("nav");
  const tooltip = document.getElementById("tooltip");
  const db = (cfg.supabaseUrl && cfg.supabaseKey && window.supabase)
    ? window.supabase.createClient(cfg.supabaseUrl, cfg.supabaseKey, { auth: { persistSession: false } })
    : null;

  const VIEWS = [
    { key: "dancer", label: "Dancer" },
    { key: "judges-me", label: "Judges & me" },
    { key: "h2h", label: "Head to head" },
    { key: "event", label: "Event marks" },
    { key: "leaderboard", label: "Leaderboard" },
    { key: "judges", label: "Judges" },
    { key: "predict", label: "Predict" },
  ];

  // ---------------------------------------------------------------------------------------
  // Small DOM helpers (text only: never innerHTML with data)
  // ---------------------------------------------------------------------------------------
  function h(tag, attrs, ...children) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v == null || v === false) continue;
      if (k === "class") el.className = v;
      else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? "" : v);
    }
    append(el, children);
    return el;
  }
  function append(el, children) {
    for (const c of children.flat(Infinity)) {
      if (c == null || c === false) continue;
      el.append(c instanceof Node ? c : String(c));
    }
  }
  const SVG = "http://www.w3.org/2000/svg";
  function s(tag, attrs, ...children) {
    const el = document.createElementNS(SVG, tag);
    for (const [k, v] of Object.entries(attrs || {})) if (v != null) el.setAttribute(k, v);
    append(el, children);
    return el;
  }
  const link = (href, text) => h("a", { href }, text);
  const loading = (what) => h("p", { class: "loading", role: "status" }, `Loading ${what}…`);
  const errorBox = (err) => h("p", { class: "error", role: "alert" },
    "Something went wrong loading this: ", String(err && err.message || err));
  const empty = (text) => h("p", { class: "empty-state" }, text);

  // ---------------------------------------------------------------------------------------
  // Formatting
  // ---------------------------------------------------------------------------------------
  const num = (v) => (v == null || v === "" ? null : Number(v));
  function fmtDate(d) {
    if (!d) return "";
    const dt = new Date(String(d).slice(0, 10) + "T00:00:00");
    return dt.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  }
  function ordinal(n) {
    n = num(n);
    if (n == null) return "";
    const v = n % 100;
    const suf = (v >= 11 && v <= 13) ? "th" : ({ 1: "st", 2: "nd", 3: "rd" }[n % 10] || "th");
    return n + suf;
  }
  const fixed = (v, d) => (num(v) == null ? "–" : num(v).toFixed(d));
  const pct = (v) => (num(v) == null ? "–" : Math.round(num(v) * 100) + "%");
  const signed = (v, d) => {
    if (num(v) == null) return "–";
    const x = num(v);
    return (x > 0 ? "+" : x < 0 ? "−" : "") + Math.abs(x).toFixed(d);
  };
  function resultText(r) {
    if (r.made_final && r.final_place != null) return ordinal(r.final_place);
    if (r.made_final) return "Final";
    return `${r.furthest_round} (~${ordinal(Math.round(num(r.approx_place)))})`;
  }
  const plural = (n, word) => `${n} ${word}${Number(n) === 1 ? "" : "s"}`;

  // ---------------------------------------------------------------------------------------
  // Data
  // ---------------------------------------------------------------------------------------
  async function q(builder) {
    const { data, error } = await builder;
    if (error) throw new Error(error.message || "query failed");
    return data;
  }
  // The API returns at most 1,000 rows per request; page through anything bigger.
  async function fetchAll(build, pageSize = 1000) {
    let out = [];
    for (let from = 0; ; from += pageSize) {
      const rows = await q(build().range(from, from + pageSize - 1));
      out = out.concat(rows);
      if (rows.length < pageSize) return out;
    }
  }
  const cache = new Map();
  function cached(key, fn) {
    if (!cache.has(key)) cache.set(key, fn().catch((e) => { cache.delete(key); throw e; }));
    return cache.get(key);
  }
  const loadedCompetitions = () => cached("comps", () => q(db.from("competitions")
    .select("comp_year_id,name,start_date,year,city,state,events_kept,last_scraped_at")
    .not("scraped_published_at", "is", null)
    .order("start_date", { ascending: false })));
  const loadPerson = (id) => cached("person:" + id, () => q(db.from("people")
    .select("person_id,full_name,server_id,ndca_number,ndca_name,studio,last_seen_on")
    .eq("person_id", id).maybeSingle()));

  // ---------------------------------------------------------------------------------------
  // Tooltip (shared by charts)
  // ---------------------------------------------------------------------------------------
  function showTip(evt, title, lines) {
    tooltip.replaceChildren(h("strong", {}, title), ...lines.map((l) => h("div", {}, l)));
    tooltip.hidden = false;
    const pad = 14;
    const { innerWidth: W, innerHeight: H } = window;
    const r = tooltip.getBoundingClientRect();
    let x = evt.clientX + pad, y = evt.clientY + pad;
    if (x + r.width > W - 8) x = evt.clientX - r.width - pad;
    if (y + r.height > H - 8) y = evt.clientY - r.height - pad;
    tooltip.style.left = Math.max(8, x) + "px";
    tooltip.style.top = Math.max(8, y) + "px";
  }
  const hideTip = () => { tooltip.hidden = true; };
  function tipTarget(el, title, lines) {
    const show = (e) => showTip(e, title, lines);
    el.addEventListener("mousemove", show);
    el.addEventListener("mouseleave", hideTip);
    el.addEventListener("focus", () => {
      const b = el.getBoundingClientRect();
      showTip({ clientX: b.right, clientY: b.top }, title, lines);
    });
    el.addEventListener("blur", hideTip);
    el.setAttribute("tabindex", "0");
    el.setAttribute("aria-label", [title, ...lines].join(". "));
    return el;
  }

  // ---------------------------------------------------------------------------------------
  // Person picker: type a name, pick from suggestions (matches every name someone has used)
  // ---------------------------------------------------------------------------------------
  function personPicker({ label, placeholder, value, onPick }) {
    const listId = "sugg-" + Math.random().toString(36).slice(2);
    const input = h("input", {
      type: "search", placeholder: placeholder || "Type a name…", autocomplete: "off",
      role: "combobox", "aria-expanded": "false", "aria-controls": listId, "aria-autocomplete": "list",
    });
    input.value = value || "";
    const list = h("ul", { class: "suggest", role: "listbox", id: listId, hidden: true });
    let timer = null, seq = 0, items = [], active = -1;

    function close() { list.hidden = true; input.setAttribute("aria-expanded", "false"); active = -1; }
    function setActive(i) {
      active = i;
      [...list.children].forEach((li, j) => li.setAttribute("aria-selected", String(j === i)));
      if (list.children[i]) list.children[i].scrollIntoView({ block: "nearest" });
    }
    function choose(r) { close(); input.value = r.full_name; onPick(r); }

    input.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(async () => {
        const v = input.value.trim();
        if (v.length < 2) { close(); return; }
        const my = ++seq;
        try {
          const rows = await q(db.rpc("search_people", { q: v, max_results: 12 }));
          if (my !== seq) return;
          items = rows;
          list.replaceChildren(...(rows.length ? rows.map((r, i) => h("li", {
            role: "option", id: `${listId}-${i}`, "aria-selected": "false",
            onmousedown: (e) => { e.preventDefault(); choose(r); },
          },
          h("span", { class: "name" }, r.full_name),
          h("span", { class: "meta" }, [
            r.studio,
            r.other_names && `also ${r.other_names}`,
            plural(r.competitions, "competition"),
          ].filter(Boolean).join(" · ")))) : [h("li", { class: "empty" }, "No matches")]));
          list.hidden = false;
          input.setAttribute("aria-expanded", "true");
          active = -1;
        } catch (e) {
          list.replaceChildren(h("li", { class: "empty" }, "Search failed: " + e.message));
          list.hidden = false;
        }
      }, 200);
    });
    input.addEventListener("keydown", (e) => {
      if (list.hidden || !items.length) return;
      if (e.key === "ArrowDown") { e.preventDefault(); setActive(Math.min(active + 1, items.length - 1)); }
      else if (e.key === "ArrowUp") { e.preventDefault(); setActive(Math.max(active - 1, 0)); }
      else if (e.key === "Enter" && active >= 0) { e.preventDefault(); choose(items[active]); }
      else if (e.key === "Escape") close();
    });
    input.addEventListener("blur", () => setTimeout(close, 120));

    return h("div", { class: "picker" }, h("label", { class: "field" }, label, input), list);
  }

  // ---------------------------------------------------------------------------------------
  // Charts (plain SVG)
  // ---------------------------------------------------------------------------------------

  // Every event a dancer entered: x = competition date, y = score (1 = won, 0 = last).
  function scoreChart(rows) {
    const pts = rows.filter((r) => num(r.score) != null && r.start_date);
    if (!pts.length) return null;
    const W = 720, H = 260, m = { l: 52, r: 16, t: 14, b: 34 };
    const iw = W - m.l - m.r, ih = H - m.t - m.b;
    const t = (d) => new Date(String(d).slice(0, 10) + "T00:00:00").getTime();
    let t0 = Math.min(...pts.map((p) => t(p.start_date))), t1 = Math.max(...pts.map((p) => t(p.start_date)));
    const DAY = 86400000;
    if (t1 - t0 < 30 * DAY) { t0 -= 20 * DAY; t1 += 20 * DAY; }
    const x = (d) => m.l + ((t(d) - t0) / (t1 - t0)) * iw;
    const y = (v) => m.t + (1 - v) * ih;

    const svg = s("svg", { class: "chart", viewBox: `0 0 ${W} ${H}`, role: "img",
      "aria-label": `Score in each of ${pts.length} events over time (1 = won, 0 = last). The table below lists every value.` });
    for (const [v, lab] of [[1, "Won"], [0.5, "Middle"], [0, "Last"]]) {
      svg.append(s("line", { class: "gridline", x1: m.l, x2: W - m.r, y1: y(v), y2: y(v) }));
      svg.append(s("text", { x: m.l - 8, y: y(v) + 4, "text-anchor": "end" }, lab));
    }
    // Year/month ticks: one per competition date, thinned to fit.
    const dates = [...new Set(pts.map((p) => String(p.start_date).slice(0, 10)))].sort();
    const step = Math.max(1, Math.ceil(dates.length / 6));
    dates.filter((_, i) => i % step === 0).forEach((d) => {
      svg.append(s("text", { x: x(d), y: H - 10, "text-anchor": "middle" },
        new Date(d + "T00:00:00").toLocaleDateString(undefined, { month: "short", year: "2-digit" })));
    });
    svg.append(s("line", { class: "axis", x1: m.l, x2: W - m.r, y1: m.t + ih, y2: m.t + ih }));

    // Events at the same competition share a date: spread them a little so they don't overlap.
    const byDate = new Map();
    for (const p of pts) {
      const k = String(p.start_date).slice(0, 10);
      if (!byDate.has(k)) byDate.set(k, []);
      byDate.get(k).push(p);
    }
    for (const [, group] of byDate) {
      group.sort((a, b) => num(b.score) - num(a.score));
      group.forEach((p, i) => {
        const cx = x(p.start_date) + (i - (group.length - 1) / 2) * 7;
        const cy = y(num(p.score));
        svg.append(s("circle", { class: p.made_final ? "dot final" : "dot cut", cx, cy, r: 5 }));
        const hit = s("circle", { class: "hit", cx, cy, r: 11 });
        tipTarget(hit, p.event_name, [
          `${p.competition} · ${fmtDate(p.start_date)}`,
          `${resultText(p)} of ${p.field_size}${p.partner_name ? " with " + p.partner_name : ""}`,
          `Score ${fixed(p.score, 2)}`,
        ]);
        svg.append(hit);
      });
    }
    return h("div", {},
      h("div", { class: "legend" },
        h("span", {}, h("span", { class: "key dot-final" }), "Made the final"),
        h("span", {}, h("span", { class: "key dot-cut" }), "Cut in an earlier round")),
      svg);
  }

  // Diverging bars: one row per judge, positive = favourable (blue), negative = unfavourable (red).
  function divergingBars(rows, { value, label, count, countLabel, format, favourableIsPositive }) {
    const data = rows.filter((r) => num(r[value]) != null);
    if (!data.length) return null;
    const rowH = 28, W = 720, labelW = 190, valueW = 64, m = { t: 22, b: 8 };
    const H = m.t + data.length * rowH + m.b;
    const plotL = labelW, plotR = W - valueW, mid = (plotL + plotR) / 2;
    const maxAbs = Math.max(...data.map((r) => Math.abs(num(r[value])))) || 1;
    const half = (plotR - plotL) / 2;
    const svg = s("svg", { class: "chart", viewBox: `0 0 ${W} ${H}`, role: "img",
      "aria-label": `${label} for ${data.length} judges. The table below lists every value.` });
    svg.append(s("text", { x: mid - 6, y: 12, "text-anchor": "end" }, favourableIsPositive ? "← less favourable" : "← more favourable"));
    svg.append(s("text", { x: mid + 6, y: 12 }, favourableIsPositive ? "more favourable →" : "less favourable →"));
    data.forEach((r, i) => {
      const v = num(r[value]);
      const yTop = m.t + i * rowH;
      const len = (Math.abs(v) / maxAbs) * half;
      const favourable = favourableIsPositive ? v > 0 : v < 0;
      const g = s("g", {});
      g.append(s("rect", { class: "row-hit", x: 0, y: yTop, width: W, height: rowH, rx: 4 }));
      g.append(s("text", { class: "label", x: labelW - 10, y: yTop + rowH / 2 + 4, "text-anchor": "end" },
        r.judge.length > 26 ? r.judge.slice(0, 25) + "…" : r.judge));
      if (len > 0) {
        g.append(s("rect", {
          class: favourable ? "bar-pos" : "bar-neg",
          x: v >= 0 ? mid : mid - len, y: yTop + 6, width: Math.max(len, 2), height: rowH - 12, rx: 3,
        }));
      }
      g.append(s("text", { x: W - 4, y: yTop + rowH / 2 + 4, "text-anchor": "end" }, format(v)));
      tipTarget(g, r.judge, [`${label}: ${format(v)}`, `${r[count]} ${countLabel}`]);
      svg.append(g);
    });
    svg.append(s("line", { class: "zero", x1: mid, x2: mid, y1: m.t - 2, y2: H - m.b }));
    return h("div", {},
      h("div", { class: "legend" },
        h("span", {}, h("span", { class: "key pos" }), "Kinder than the rest of the panel"),
        h("span", {}, h("span", { class: "key neg" }), "Harsher than the rest of the panel")),
      svg);
  }

  // ---------------------------------------------------------------------------------------
  // Generic table
  // ---------------------------------------------------------------------------------------
  function table(columns, rows, { rowClass } = {}) {
    return h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, columns.map((c) => h("th", { class: c.num ? "num" : null, scope: "col", title: c.title }, c.label)))),
      h("tbody", {}, rows.map((r) => h("tr", { class: rowClass ? rowClass(r) : null },
        columns.map((c) => h("td", { class: [c.num && "num", c.nowrap && "nowrap"].filter(Boolean).join(" ") || null },
          c.render ? c.render(r) : r[c.key])))))));
  }

  // ---------------------------------------------------------------------------------------
  // Views
  // ---------------------------------------------------------------------------------------
  async function personHeader(id) {
    const p = await loadPerson(id);
    if (!p) return { person: null, el: errorBox("No dancer with that id.") };
    const aka = p.ndca_name && p.ndca_name !== p.full_name ? `also listed as ${p.ndca_name}` : null;
    return {
      person: p,
      el: h("div", { class: "person-head" },
        h("h1", {}, p.full_name),
        h("p", { class: "aka" }, [p.studio, aka, p.ndca_number && `NDCA #${p.ndca_number}`].filter(Boolean).join(" · ")),
        h("div", { class: "links" },
          link(`#/dancer/${id}`, "Results"),
          link(`#/judges-me/${id}`, "Judges & me"),
          link(`#/h2h/${id}`, "Head to head"))),
    };
  }

  // Dancer --------------------------------------------------------------------------------
  // Filters on a dancer's events. Style, level and age group come from the event name
  // (ndca/divisions.py), the same rules the leaderboard uses.
  const LEVELS = ["Championship", "Pre-Championship", "Rising Star", "Novice", "Syllabus"];
  const RESTRICTED_LEVELS = ["Pre-Championship", "Novice", "Rising Star"];
  const ANY = "all";
  function levelMatches(filter, level) {
    if (filter === ANY) return true;
    if (filter === "Pre-Champ & Novice") return RESTRICTED_LEVELS.includes(level);
    return level === filter;
  }
  function dancerLink(id, filters) {
    // filters: [year, style, level, age]; "All ages" from the leaderboard means no age filter.
    const parts = ["dancer", id, ...filters.map((f) => (f == null || f === "All ages" ? ANY : f))];
    return "#/" + parts.map((p) => encodeURIComponent(p)).join("/");
  }

  async function viewDancer([id, fYear = ANY, fStyle = ANY, fLevel = ANY, fAge = ANY], root) {
    // Native append() would print a skipped null as the text "null"; the helper drops it.
    append(root, [
      id ? null : h("h1", {}, "Dancer results"),
      id ? null : h("p", { class: "intro" }, "Search for a dancer by any name they've competed under. You'll see their season, every event and how they placed."),
      h("div", { class: "controls" }, personPicker({ label: "Dancer", onPick: (r) => go("dancer", r.person_id) })),
    ]);
    if (!id) return;
    const body = h("div", {}, loading("results"));
    root.append(body);
    const [{ person, el }, seasons, events] = await Promise.all([
      personHeader(id),
      q(db.from("person_season_summary").select("*").eq("person_id", id).order("year", { ascending: false })),
      fetchAll(() => db.from("person_event_results")
        .select("comp_year_id,competition,start_date,year,event_id,event_name,category,style,level,age_group,partner_id,partner_name,field_size,furthest_round,made_final,final_place,approx_place,score,prelim_rounds,recalls")
        .eq("person_id", id).order("start_date", { ascending: false }).order("event_name")),
    ]);
    body.replaceChildren(el);
    if (!person) return;
    if (!events.length) { body.append(empty("No amateur or professional results stored for this dancer yet.")); return; }

    const latest = seasons[0];
    if (latest) {
      body.append(h("h2", {}, `${latest.year} season`), h("div", { class: "tiles" },
        tile("Competitions", latest.competitions), tile("Events", latest.events),
        tile("Finals", latest.finals), tile("Wins", latest.wins),
        tile("Avg final place", latest.avg_final_place == null ? "–" : fixed(latest.avg_final_place, 1)),
        tile("Recall rate", pct(latest.recall_rate))));
    }
    if (seasons.length > 1) {
      body.append(h("h2", {}, "By season"), table([
        { label: "Year", key: "year" },
        { label: "Comps", key: "competitions", num: true },
        { label: "Events", key: "events", num: true },
        { label: "Finals", key: "finals", num: true },
        { label: "Wins", key: "wins", num: true },
        { label: "Avg final place", num: true, render: (r) => fixed(r.avg_final_place, 1) },
        { label: "Avg score", num: true, render: (r) => fixed(r.avg_score, 2) },
        { label: "Recall rate", num: true, render: (r) => pct(r.recall_rate) },
        { label: "Partners", key: "partners", num: true },
      ], seasons));
    }
    // Event filters: only offer values this dancer has, in a fixed order.
    const present = (key, order) => order.filter((v) => events.some((e) => e[key] === v));
    const years = [...new Set(events.map((e) => String(e.year)))].sort().reverse();
    const levels = present("level", LEVELS);
    const levelOpts = [[ANY, "All levels"], ...levels.slice(0, 1).map((v) => [v, v]),
      ...(levels.some((v) => RESTRICTED_LEVELS.includes(v)) ? [["Pre-Champ & Novice", "Pre-Champ, Novice & Rising Star"]] : []),
      ...levels.slice(1).map((v) => [v, v])];
    const pick = (options, value) => {
      const el = h("select", {}, options.map(([v, label]) => h("option", { value: v }, label)));
      el.value = options.some(([v]) => v === value) ? value : ANY;
      return el;
    };
    const yearSel = pick([[ANY, "All seasons"], ...years.map((y) => [y, y])], fYear);
    const styleSel = pick([[ANY, "All styles"], ...present("style", [...STYLES, "Other"]).map((v) => [v, v])], fStyle);
    const levelSel = pick(levelOpts, fLevel);
    const ageSel = pick([[ANY, "All ages"], ...present("age_group", AGE_GROUPS).map((v) => [v, v])], fAge);
    const out = h("div", {});
    const draw = () => {
      const rows = events.filter((e) => (yearSel.value === ANY || String(e.year) === yearSel.value)
        && (styleSel.value === ANY || e.style === styleSel.value)
        && levelMatches(levelSel.value, e.level)
        && (ageSel.value === ANY || e.age_group === ageSel.value));
      // Keep the address in step so a filtered view can be shared, without re-rendering the page.
      history.replaceState(null, "", dancerLink(id, [yearSel.value, styleSel.value, levelSel.value, ageSel.value]));
      const filtered = rows.length !== events.length;
      const chart = scoreChart(rows);
      out.replaceChildren(
        h("p", { class: "muted small" }, filtered ? `Showing ${rows.length} of ${events.length} events.` : `${events.length} events.`),
        ...(chart ? [h("div", { class: "card" }, chart)] : []),
        rows.length ? table([
          { label: "Date", nowrap: true, render: (r) => fmtDate(r.start_date) },
          { label: "Competition", key: "competition" },
          { label: "Event", render: (r) => link(`#/event/${r.comp_year_id}/${r.event_id}`, r.event_name) },
          { label: "Partner", render: (r) => r.partner_id ? link(`#/dancer/${r.partner_id}`, r.partner_name) : "" },
          { label: "Result", nowrap: true, render: resultText },
          { label: "Of", key: "field_size", num: true },
          { label: "Score", num: true, render: (r) => fixed(r.score, 2) },
        ], rows) : empty("No events match these filters."));
    };
    for (const el of [yearSel, styleSel, levelSel, ageSel]) el.addEventListener("change", draw);
    body.append(h("h2", {}, "Events"),
      h("p", { class: "muted small" }, "Each dot is one event. Higher is better: 1 = won, 0 = last. Couples cut before the final share the places below everyone who advanced."),
      h("div", { class: "controls" },
        h("label", { class: "field" }, "Season", yearSel),
        h("label", { class: "field" }, "Style", styleSel),
        h("label", { class: "field" }, "Level", levelSel),
        h("label", { class: "field" }, "Age group", ageSel)),
      out);
    draw();
  }
  function tile(label, value) {
    return h("div", { class: "tile" }, h("div", { class: "label" }, label), h("div", { class: "value" }, value ?? "–"));
  }

  // Judges & me ---------------------------------------------------------------------------
  async function viewJudgesMe([id], root) {
    // Native append() would print a skipped null as the text "null"; the helper drops it.
    append(root, [
      id ? null : h("h1", {}, "Judges & me"),
      id ? null : h("p", { class: "intro" }, "How each judge marks a dancer compared with the other judges on the same panels, in recalls and in finals."),
      h("div", { class: "controls" }, personPicker({ label: "Dancer", onPick: (r) => go("judges-me", r.person_id) })),
    ]);
    if (!id) return;
    const body = h("div", {}, loading("judges"));
    root.append(body);
    const [{ person, el }, rows] = await Promise.all([
      personHeader(id),
      q(db.rpc("judge_person_marks", { p_person_id: Number(id) })),
    ]);
    body.replaceChildren(el);
    if (!person) return;
    if (!rows.length) { body.append(empty("No judges' marks stored for this dancer yet.")); return; }

    const minSel = h("select", {}, [3, 10, 20, 40].map((n) => h("option", { value: n }, `${n}+ marks`)));
    minSel.value = "10";
    const out = h("div", {});
    const draw = () => {
      const min = Number(minSel.value);
      const recall = rows.filter((r) => r.prelim_marks >= min && r.recall_deviation != null)
        .sort((a, b) => b.recall_deviation - a.recall_deviation);
      const finals = rows.filter((r) => r.final_marks >= min && r.final_deviation != null)
        .sort((a, b) => a.final_deviation - b.final_deviation);
      out.replaceChildren(
        h("h2", {}, "Recalls"),
        h("p", { class: "muted small" }, "How much more (or less) often each judge recalled this dancer than the other judges did, on the same couples and dances. +0.20 = recalled 20 percentage points more often."),
        recall.length ? h("div", { class: "card" }, divergingBars(recall, {
          value: "recall_deviation", label: "Recall difference", count: "prelim_marks", countLabel: "recall marks",
          format: (v) => signed(v * 100, 0) + " pts", favourableIsPositive: true,
        })) : empty(`No judge has ${min}+ recall marks for this dancer.`),
        h("h2", {}, "Finals"),
        h("p", { class: "muted small" }, "How many places better (or worse) each judge placed this dancer than the other judges did. −1.0 = one place better on average."),
        finals.length ? h("div", { class: "card" }, divergingBars(finals, {
          value: "final_deviation", label: "Placement difference", count: "final_marks", countLabel: "final marks",
          format: (v) => signed(v, 1), favourableIsPositive: false,
        })) : empty(`No judge has ${min}+ final marks for this dancer.`),
        h("h2", {}, "All judges"),
        table([
          { label: "Judge", key: "judge" },
          { label: "Comps", key: "competitions", num: true },
          { label: "Recall marks", key: "prelim_marks", num: true },
          { label: "Recall diff.", num: true, render: (r) => r.recall_deviation == null ? "–" : signed(r.recall_deviation * 100, 0) + " pts" },
          { label: "Final marks", key: "final_marks", num: true },
          { label: "Place diff.", num: true, render: (r) => signed(r.final_deviation, 1) },
        ], [...rows].sort((a, b) => (b.prelim_marks + b.final_marks) - (a.prelim_marks + a.final_marks))),
        h("p", { class: "muted small" }, "Numbers based on only a few marks are mostly noise. The same judge can appear under two spellings of their name."),
      );
    };
    minSel.addEventListener("change", draw);
    body.append(h("div", { class: "controls" }, h("label", { class: "field" }, "Only judges with", minSel)), out);
    draw();
  }

  // Head to head --------------------------------------------------------------------------
  async function viewH2H([a, b], root) {
    const [pa, pb] = await Promise.all([a ? loadPerson(a) : null, b ? loadPerson(b) : null]);
    root.append(
      h("h1", {}, "Head to head"),
      h("p", { class: "intro" }, "Every event two dancers both danced in, and who finished higher."),
      h("div", { class: "controls" },
        personPicker({ label: "Dancer A", value: pa && pa.full_name, onPick: (r) => go("h2h", r.person_id, b || "") }),
        personPicker({ label: "Dancer B", value: pb && pb.full_name, onPick: (r) => go("h2h", a || "", r.person_id) })),
    );
    if (!pa || !pb) return;
    const body = h("div", {}, loading("head to head"));
    root.append(body);
    const rows = await q(db.rpc("head_to_head", { p_a: Number(a), p_b: Number(b) }));
    body.replaceChildren();
    if (!rows.length) { body.append(empty(`${pa.full_name} and ${pb.full_name} haven't danced in the same event.`)); return; }
    const count = (k) => rows.filter((r) => r.higher === k).length;
    body.append(h("div", { class: "tiles" },
      tile(`${pa.full_name} higher`, count("a")), tile(`${pb.full_name} higher`, count("b")),
      tile("Ties", count("tie")), tile("As partners", count("partners"))));
    body.append(table([
      { label: "Date", nowrap: true, render: (r) => fmtDate(r.start_date) },
      { label: "Competition", key: "competition" },
      { label: "Event", render: (r) => link(`#/event/${r.comp_year_id}/${r.event_id}`, r.event_name) },
      { label: pa.full_name, nowrap: true, render: (r) => placeCell(r.a_place, r.a_round) },
      { label: pb.full_name, nowrap: true, render: (r) => placeCell(r.b_place, r.b_round) },
      { label: "Higher", render: (r) => ({ a: pa.full_name, b: pb.full_name, tie: "Tie", partners: "Partners" }[r.higher]) },
    ], rows));
  }
  function placeCell(place, round) {
    const p = num(place);
    if (p == null) return "–";
    return round === "Final" ? ordinal(p) : `${round} (~${ordinal(Math.round(p))})`;
  }

  // Event marks ---------------------------------------------------------------------------
  async function viewEvent([comp, event], root) {
    root.append(h("h1", {}, "Event marks"),
      h("p", { class: "intro" }, "Every judge's mark for every couple in one event, round by round."));
    const comps = await loadedCompetitions();
    const compSel = h("select", { "aria-label": "Competition" },
      h("option", { value: "" }, "Choose a competition…"),
      comps.map((c) => h("option", { value: c.comp_year_id }, `${c.name} · ${fmtDate(c.start_date)}`)));
    compSel.value = comp || "";
    compSel.addEventListener("change", () => go("event", compSel.value));
    const controls = h("div", { class: "controls" }, h("label", { class: "field" }, "Competition", compSel));
    root.append(controls);
    if (!comp) return;

    const events = await cached("events:" + comp, () => q(db.from("events")
      .select("event_id,name,category,entries").eq("comp_year_id", comp).order("name")));
    const evSel = h("select", { "aria-label": "Event" },
      h("option", { value: "" }, "Choose an event…"),
      events.map((e) => h("option", { value: e.event_id }, e.name)));
    evSel.value = event || "";
    evSel.addEventListener("change", () => go("event", comp, evSel.value));
    controls.append(h("label", { class: "field" }, "Event", evSel));
    if (!event) return;

    const body = h("div", {}, loading("marks"));
    root.append(body);
    const [rounds, placements, marks, panel] = await Promise.all([
      q(db.from("rounds").select("round_id,round_order,name,scoring_method").eq("comp_year_id", comp).eq("event_id", event).order("round_order")),
      q(db.from("placements").select("round_id,couple_id,place,recalled,total_marks,tie_break").eq("comp_year_id", comp).eq("event_id", event)),
      fetchAll(() => db.from("marks_detail").select("round_name,dance,judge,couple_id,bib,leader,follower,mark")
        .eq("comp_year_id", comp).eq("event_id", event).order("couple_id").order("dance").order("judge")),
      cached("panel:" + comp, () => q(db.from("competition_judges").select("judge_letter,judges(full_name)").eq("comp_year_id", comp))),
    ]);
    const letter = new Map(panel.map((p) => [p.judges && p.judges.full_name, p.judge_letter]));
    const couples = new Map();
    for (const m of marks) if (!couples.has(m.couple_id)) couples.set(m.couple_id, m);

    body.replaceChildren();
    for (const rnd of rounds) {
      const rMarks = marks.filter((m) => m.round_name === rnd.name);
      const rPlace = placements.filter((p) => p.round_id === rnd.round_id);
      const dances = [...new Set(rMarks.map((m) => m.dance))];
      const judges = [...new Set(rMarks.map((m) => m.judge))]
        .sort((x, y) => String(letter.get(x) || x).localeCompare(String(letter.get(y) || y), undefined, { numeric: true }));
      const markOf = new Map(rMarks.map((m) => [`${m.couple_id}|${m.dance}|${m.judge}`, m.mark]));
      const isFinal = rnd.scoring_method === "Skated";
      rPlace.sort((p1, p2) => isFinal
        ? (num(p1.place) ?? 99) - (num(p2.place) ?? 99)
        : (p2.recalled === true) - (p1.recalled === true) || (num(p2.total_marks) ?? 0) - (num(p1.total_marks) ?? 0));

      const head1 = h("tr", {}, h("th", { class: "couple", rowspan: 2, scope: "col" }, "Couple"),
        dances.map((d) => h("th", { class: "dance", colspan: judges.length, scope: "colgroup" }, d)),
        h("th", { class: "first", rowspan: 2, scope: "col" }, isFinal ? "Place" : "Recalled"));
      const head2 = h("tr", {}, dances.map(() => judges.map((j, i) =>
        h("th", { class: i === 0 ? "first" : null, title: j, scope: "col" }, letter.get(j) || initials(j)))));
      const bodyRows = rPlace.map((p) => {
        const c = couples.get(p.couple_id) || {};
        return h("tr", {},
          h("td", { class: "couple" }, h("span", { class: "badge" }, c.bib || p.couple_id), " ",
            [c.leader, c.follower].filter(Boolean).join(" & ")),
          dances.map((d) => judges.map((j, i) => {
            const v = markOf.get(`${p.couple_id}|${d}|${j}`);
            const text = v == null ? "" : isFinal ? v : (Number(v) === 1 ? "X" : "");
            return h("td", { class: [i === 0 && "first", !isFinal && text && "recall-yes"].filter(Boolean).join(" ") || null }, text);
          })),
          h("td", { class: "first result" }, isFinal
            ? [ordinal(p.place), p.tie_break ? ` (${p.tie_break.toLowerCase()})` : ""]
            : (p.recalled ? `✓ ${p.total_marks ?? ""}` : (p.total_marks ?? ""))));
      });
      body.append(
        h("h2", {}, rnd.name, " ", h("span", { class: "badge" }, isFinal ? "placements" : "recall marks (X = recalled)")),
        h("div", { class: "table-wrap" }, h("table", { class: "grid-table" }, h("thead", {}, head1, head2), h("tbody", {}, bodyRows))));
    }
    if (panel.length) {
      body.append(h("h3", {}, "Judges"), h("p", { class: "small muted" },
        [...panel].sort((x, y) => String(x.judge_letter).localeCompare(String(y.judge_letter), undefined, { numeric: true }))
          .map((p) => `${p.judge_letter} ${p.judges ? p.judges.full_name : ""}`).join(" · ")));
    }
  }
  const initials = (name) => String(name || "").split(/\s+/).map((w) => w[0] || "").join("").toUpperCase();

  // Leaderboard ---------------------------------------------------------------------------
  const STYLES = ["Latin", "Standard", "Smooth", "Rhythm", "Multi-style"];
  const AGE_GROUPS = ["All ages", "Adult", "Collegiate", "Youth", "Junior", "Pre-teen",
    "Senior I", "Senior II", "Senior III", "Senior IV"];
  const BOARDS = ["Championship", "Pre-Champ & Novice"];
  async function viewLeaderboard([year, status, style, age, board], root) {
    const comps = await loadedCompetitions();
    const years = [...new Set(comps.map((c) => c.year).filter(Boolean))].sort((a, b) => b - a);
    year = year || years[0];
    status = status === "professional" ? "professional" : "amateur";
    style = STYLES.includes(style) ? style : "Latin";
    age = AGE_GROUPS.includes(age) ? age : "Adult";
    board = BOARDS.includes(board) ? board : BOARDS[0];
    const select = (options, value) => {
      const el = h("select", {}, options.map(([v, label]) => h("option", { value: v }, label)));
      el.value = String(value ?? "");
      return el;
    };
    const yearSel = select(years.map((y) => [y, y]), year);
    const statusSel = select([["amateur", "Amateur"], ["professional", "Professional"]], status);
    const styleSel = select(STYLES.map((x) => [x, x]), style);
    const ageSel = select(AGE_GROUPS.map((x) => [x, x]), age);
    const boardSel = select(BOARDS.map((x) => [x, x]), board);
    const minSel = select([1, 2, 3, 5].map((n) => [n, `${n}+ competition${n > 1 ? "s" : ""}`]), 2);
    for (const el of [yearSel, statusSel, styleSel, ageSel, boardSel]) {
      el.addEventListener("change", () => go("leaderboard", yearSel.value, statusSel.value, styleSel.value, ageSel.value, boardSel.value));
    }
    root.append(h("h1", {}, "Leaderboard"),
      h("p", { class: "intro" }, "Couples ranked by a rating built from who they finished ahead of. Beating strong couples counts for more than winning a small field. 1500 is average; a couple rated 200 points higher is expected to finish ahead about 3 times out of 4."),
      h("div", { class: "controls" },
        h("label", { class: "field" }, "Season", yearSel),
        h("label", { class: "field" }, "Division", statusSel),
        h("label", { class: "field" }, "Style", styleSel),
        h("label", { class: "field" }, "Age group", ageSel),
        h("label", { class: "field" }, "Level", boardSel),
        h("label", { class: "field" }, "Minimum", minSel)));
    const out = h("div", {});
    root.append(out, h("details", { class: "small muted" },
      h("summary", {}, "How the rating works"),
      h("p", {}, "Each multi-dance event becomes a set of head-to-heads: a couple beat everyone who finished below them (final placement, or got further before being cut) and lost to everyone above. Couples cut in the same round are ordered by their recall marks, which counts for half as much. Single-dance events aren't included."),
      h("p", {}, "Two couples get one result per competition. If they met in more than one event (say pre-champ and championship), a placement or round reached decides it over a recall-mark difference, and a split counts as a split. Results between finalists of championship events at the U.S. National Amateur Championships count three times as much."),
      h("p", {}, "The rating is the one that best explains every head-to-head in the season (a Bradley-Terry model), so results connect across competitions: if A beats B in one city and B beats C in another, A is rated above C. Bigger events count for more, though not in proportion to their size."),
      h("p", {}, "Every result in a style counts toward a couple's rating, including pre-champ, and for Adult also Youth and Under 21 events. But a couple is listed on the Championship board only if they danced a championship event in that age group; couples who danced only pre-champ, novice or rising star are listed on the Pre-Champ & Novice board. Each couple is on one board. By default a couple needs results at 2 or more competitions to be listed, since one competition can't show how a couple compares across the season."),
      h("p", {}, "Age group and style come from event names, which vary between organizers, so a few events may be grouped imperfectly. A couple is matched across competitions by the same two people or the same two names.")));
    if (!year) { out.append(empty("No seasons loaded yet.")); return; }
    const draw = async () => {
      out.replaceChildren(loading("leaderboard"));
      try {
        const rows = await q(db.from("couple_ratings")
          .select("leader_id,follower_id,leader_name,follower_name,rating,competitions,events,finals,wins,beat,lost_to,last_competed")
          .eq("year", year).eq("status", status).eq("style", style).eq("age_group", age).eq("board", board)
          .gte("competitions", Number(minSel.value)).order("rating", { ascending: false }).limit(100));
        out.replaceChildren(rows.length ? table([
          { label: "#", num: true, render: (r) => rows.indexOf(r) + 1 },
          { label: "Couple", render: (r) => [link(dancerLink(r.leader_id, [year, style, board, age]), r.leader_name), " & ",
            link(dancerLink(r.follower_id, [year, style, board, age]), r.follower_name)] },
          { label: "Rating", num: true, render: (r) => fixed(r.rating, 0) },
          { label: "Comps", key: "competitions", num: true, title: "Competitions in this division" },
          { label: "Events", key: "events", num: true },
          { label: "Finals", key: "finals", num: true },
          { label: "Wins", key: "wins", num: true },
          { label: "Head-to-head", num: true, title: "Couples they finished ahead of – couples who finished ahead of them (one result per competition)", render: (r) => `${r.beat}–${r.lost_to}` },
          { label: "Last competed", nowrap: true, render: (r) => fmtDate(r.last_competed) },
        ], rows) : empty("No couples in this division yet. Try another age group, or a lower minimum."));
      } catch (e) { out.replaceChildren(errorBox(e)); }
    };
    minSel.addEventListener("change", draw);
    await draw();
  }

  // Judges ----------------------------------------------------------------------------------
  async function viewJudges(_args, root) {
    root.append(h("h1", {}, "Judges"),
      h("p", { class: "intro" }, "How closely each judge agrees with the rest of the panel. These describe consistency with other judges, not right or wrong: a judge can disagree with the panel and still be marking what they see."));
    const minSel = h("select", {}, [50, 100, 300, 1000].map((n) => h("option", { value: n }, `${n}+ marks`)));
    minSel.value = "100";
    root.append(h("div", { class: "controls" }, h("label", { class: "field" }, "Only judges with", minSel)));
    const out = h("div", {}, loading("judges"));
    root.append(out);
    const [finals, recalls] = await Promise.all([
      q(db.from("judge_final_agreement").select("*").order("avg_abs_deviation_scaled")),
      q(db.from("judge_recall_agreement").select("*").order("pct_agrees_with_result", { ascending: false })),
    ]);
    const draw = () => {
      const min = Number(minSel.value);
      const f = finals.filter((r) => r.marks >= min), r = recalls.filter((x) => x.marks >= min);
      out.replaceChildren(
        h("h2", {}, "Finals"),
        h("p", { class: "muted small" }, "Average distance between the judge's placement and the other judges' average for the same couple, in places. Sorted by the size-adjusted version, so small finals don't look better than they are."),
        f.length ? table([
          { label: "Judge", key: "judge" },
          { label: "Comps", key: "competitions", num: true },
          { label: "Finals", key: "finals", num: true },
          { label: "Marks", key: "marks", num: true },
          { label: "Avg distance (places)", num: true, render: (x) => fixed(x.avg_abs_deviation, 2) },
          { label: "Size-adjusted", num: true, render: (x) => fixed(x.avg_abs_deviation_scaled, 3) },
          { label: "Matches result", num: true, render: (x) => pct(x.pct_matches_result) },
          { label: "Within 1 place", num: true, render: (x) => pct(x.pct_within_one_of_result) },
        ], f) : empty(`No judge has ${min}+ final marks yet.`),
        h("h2", {}, "Recalls"),
        h("p", { class: "muted small" }, "How often the judge's recall marks matched who actually advanced."),
        r.length ? table([
          { label: "Judge", key: "judge" },
          { label: "Comps", key: "competitions", num: true },
          { label: "Marks", key: "marks", num: true },
          { label: "Recalls given", num: true, render: (x) => pct(x.recall_rate) },
          { label: "Agrees with result", num: true, render: (x) => pct(x.pct_agrees_with_result) },
          { label: "Recalled, but cut", num: true, render: (x) => pct(x.pct_recalled_but_cut) },
          { label: "Not recalled, but advanced", num: true, render: (x) => pct(x.pct_not_recalled_but_advanced) },
        ], r) : empty(`No judge has ${min}+ recall marks yet.`),
      );
    };
    minSel.addEventListener("change", draw);
    draw();
  }

  // Home ------------------------------------------------------------------------------------
  async function viewHome(_args, root) {
    root.append(
      h("h1", {}, "Ballroom Results Explorer"),
      h("p", { class: "intro" }, "Results and judges' marks from amateur and professional ballroom competitions. Search for a dancer to start, or pick a view above."),
      h("div", { class: "controls" }, personPicker({ label: "Find a dancer", onPick: (r) => go("dancer", r.person_id) })),
      h("h2", {}, "Views"),
      h("div", { class: "tiles" }, VIEWS.map((v) => h("a", { class: "tile", href: `#/${v.key}`, style: "text-decoration:none" },
        h("div", { class: "value", style: "font-size:1.05rem" }, v.label),
        h("div", { class: "label" }, ({
          dancer: "A dancer's season and every result",
          "judges-me": "Which judges mark a dancer up or down",
          h2h: "Two dancers, every event they shared",
          event: "The full marks grid for any event",
          leaderboard: "Top couples by style and age group",
          judges: "How each judge agrees with the panel",
        })[v.key])))),
    );
    const comps = await loadedCompetitions();
    root.append(h("h2", {}, "Competitions loaded"),
      comps.length ? table([
        { label: "Date", nowrap: true, render: (c) => fmtDate(c.start_date) },
        { label: "Competition", render: (c) => link(`#/event/${c.comp_year_id}`, c.name) },
        { label: "Where", render: (c) => [c.city, c.state].filter(Boolean).join(", ") },
        { label: "Events", key: "events_kept", num: true },
      ], comps) : empty("Nothing loaded yet."));
  }

  // Predict -------------------------------------------------------------------------------
  // Simulates an event in the browser (docs/sim.js) from couple ratings: build a field by
  // hand, or start from an event's entry list and round structure.
  async function viewPredict([year, status, style, age], root) {
    const comps = await loadedCompetitions();
    const years = [...new Set(comps.map((c) => c.year).filter(Boolean))].sort((a, b) => b - a);
    year = years.includes(Number(year)) ? Number(year) : years[0];
    status = ["amateur", "professional"].includes(status) ? status : "amateur";
    style = STYLES.includes(style) ? style : "Latin";
    age = AGE_GROUPS.includes(age) ? age : "Adult";
    const pick = (options, value) => {
      const el = h("select", {}, options.map(([v, label]) => h("option", { value: v }, label)));
      el.value = String(value ?? "");
      return el;
    };
    const yearSel = pick(years.map((y) => [y, y]), year);
    const statusSel = pick([["amateur", "Amateur"], ["professional", "Professional"]], status);
    const styleSel = pick(STYLES.map((x) => [x, x]), style);
    const ageSel = pick(AGE_GROUPS.map((x) => [x, x]), age);
    for (const el of [yearSel, statusSel, styleSel, ageSel]) {
      el.addEventListener("change", () => go("predict", yearSel.value, statusSel.value, styleSel.value, ageSel.value));
    }
    root.append(h("h1", {}, "Predict"),
      h("p", { class: "intro" }, "Build a field of couples and simulate the event thousands of times to see each couple's chances. Every simulated judge sees each couple through their rating plus realistic randomness (form on the day, each judge's own view, each dance), recalls couples round by round, and the final is scored with the skating system."),
      h("div", { class: "controls" },
        h("label", { class: "field" }, "Season", yearSel),
        h("label", { class: "field" }, "Division", statusSel),
        h("label", { class: "field" }, "Style", styleSel),
        h("label", { class: "field" }, "Age group", ageSel)));
    const body = h("div", {}, loading("couples"));
    root.append(body);

    const pool = await fetchAll(() => db.from("couple_strengths")
      .select("leader_id,follower_id,leader_name,follower_name,rating,competitions")
      .eq("year", year).eq("status", status).eq("style", style).eq("age_group", age)
      .order("rating", { ascending: false }));
    body.replaceChildren();
    const coupleName = (c) => `${c.leader_name} & ${c.follower_name}`;
    const keyOf = (c) => `${c.leader_id}-${c.follower_id}`;
    let field = [];            // {key, name, rating (null = unknown), leader_id, follower_id}
    let structure = null;      // rounds from a loaded event, or null = automatic
    let structureNote = "";

    // --- start from an event
    const compSel = pick([["", "Choose a competition…"], ...comps.filter((c) => c.year === year).map((c) => [c.comp_year_id, `${c.name} (${fmtDate(c.start_date)})`])], "");
    const eventSel = h("select", { disabled: true }, h("option", { value: "" }, "Choose an event…"));
    const eventNames = new Map();
    compSel.addEventListener("change", async () => {
      eventSel.replaceChildren(h("option", { value: "" }, "Loading…"));
      eventSel.disabled = true;
      if (!compSel.value) { eventSel.replaceChildren(h("option", { value: "" }, "Choose an event…")); return; }
      let evs = await q(db.from("events").select("event_id,name,category,style,age_group")
        .eq("comp_year_id", compSel.value).order("name"));
      evs = evs.filter((e) => e.style === style && (age === "All ages" || e.age_group === age)
        && (e.category === status || e.category === "open"));
      eventNames.clear();
      for (const e of evs) eventNames.set(String(e.event_id), e.name);
      eventSel.replaceChildren(h("option", { value: "" }, evs.length ? "Choose an event…" : "No events in this division"),
        ...evs.map((e) => h("option", { value: e.event_id }, e.name)));
      eventSel.disabled = !evs.length;
    });
    eventSel.addEventListener("change", async () => {
      if (!eventSel.value) return;
      const [entries, rounds] = await Promise.all([
        q(db.from("person_event_results").select("person_id,partner_id,full_name,partner_name")
          .eq("comp_year_id", compSel.value).eq("event_id", eventSel.value).eq("role", "leader")),
        q(db.from("event_rounds").select("round_order,round_name,couples,judges,dances")
          .eq("comp_year_id", compSel.value).eq("event_id", eventSel.value).order("round_order")),
      ]);
      const byIds = new Map(pool.map((c) => [keyOf(c), c]));
      const byNames = new Map(pool.map((c) => [coupleName(c).toLowerCase(), c]));
      field = entries.map((e) => {
        const c = byIds.get(`${e.person_id}-${e.partner_id}`) || byNames.get(`${e.full_name} & ${e.partner_name}`.toLowerCase());
        return { key: c ? keyOf(c) : `x${e.person_id}-${e.partner_id}`, name: `${e.full_name} & ${e.partner_name}`,
                 rating: c ? Number(c.rating) : null, leader_id: e.person_id, follower_id: e.partner_id };
      });
      const usable = rounds.filter((r) => r.couples > 0 && r.judges > 0 && r.dances > 0);
      structure = usable.length ? usable.map((r, i) => ({ recall: i + 1 < usable.length ? usable[i + 1].couples : null,
                                                        judges: r.judges, dances: r.dances })) : null;
      structureNote = structure ? `${eventNames.get(String(eventSel.value))}: ${usable.map((r) => r.couples).join(" → ")} couples, ${usable[usable.length - 1].judges} judges, ${usable[usable.length - 1].dances} dances` : "";
      if (structure) { judgesIn.value = usable[usable.length - 1].judges; dancesIn.value = usable[usable.length - 1].dances; }
      drawField();
    });

    // --- add couples by hand
    const search = h("input", { type: "search", placeholder: "Search couples in this division", "aria-label": "Search couples" });
    const matches = h("div", { class: "button-row" });
    search.addEventListener("input", () => {
      const t = search.value.trim().toLowerCase();
      const have = new Set(field.map((f) => f.key));
      const hits = t.length < 2 ? [] : pool.filter((c) => !have.has(keyOf(c)) && coupleName(c).toLowerCase().includes(t)).slice(0, 8);
      matches.replaceChildren(...hits.map((c) => {
        const b = h("button", { type: "button" }, `+ ${coupleName(c)} (${fixed(c.rating, 0)})`);
        b.addEventListener("click", () => { addCouple(c); search.value = ""; matches.replaceChildren(); });
        return b;
      }));
    });
    const addCouple = (c) => {
      if (field.some((f) => f.key === keyOf(c))) return;
      field.push({ key: keyOf(c), name: coupleName(c), rating: Number(c.rating), leader_id: c.leader_id, follower_id: c.follower_id });
      structure = null; structureNote = "";
      drawField();
    };
    const topButtons = [6, 12, 24].map((n) => {
      const b = h("button", { type: "button" }, `Top ${n} rated (2+ comps)`);
      b.addEventListener("click", () => {
        field = []; structure = null; structureNote = "";
        pool.filter((c) => c.competitions >= 2).slice(0, n).forEach(addCouple);
        drawField();
      });
      return b;
    });
    const unknown = h("button", { type: "button" }, "+ Unrated couple");
    let unknownCount = 0;
    unknown.addEventListener("click", () => {
      unknownCount++;
      field.push({ key: `u${unknownCount}`, name: `Unrated couple ${unknownCount}`, rating: null });
      structure = null; structureNote = "";
      drawField();
    });
    const clear = h("button", { type: "button" }, "Clear");
    clear.addEventListener("click", () => { field = []; structure = null; structureNote = ""; drawField(); });

    const judgesIn = h("input", { type: "number", min: 3, max: 21, value: 7, "aria-label": "Judges" });
    const dancesIn = h("input", { type: "number", min: 1, max: 10, value: 5, "aria-label": "Dances" });
    for (const el of [judgesIn, dancesIn]) el.addEventListener("change", () => { structure = null; structureNote = ""; drawField(); });
    const runBtn = h("button", { type: "button", class: "primary" }, "Run simulation");
    const fieldOut = h("div", {});
    const resultOut = h("div", {});

    const roundsFor = () => {
      const J = Math.max(3, Math.min(21, Number(judgesIn.value) || 7));
      const D = Math.max(1, Math.min(10, Number(dancesIn.value) || 5));
      return structure || CompSim.defaultRounds(field.length, J, D);
    };
    const describe = (rounds) => {
      const sizes = [field.length]; for (const r of rounds) if (r.recall != null) sizes.push(Math.min(r.recall, sizes[sizes.length - 1]));
      return `${sizes.join(" → ")} couples · ${rounds[rounds.length - 1].judges} judges · ${rounds[rounds.length - 1].dances} dances`;
    };
    function drawField() {
      resultOut.replaceChildren();
      runBtn.disabled = field.length < 2;
      if (!field.length) { fieldOut.replaceChildren(empty("No couples yet. Load an event, add the top-rated couples, or search.")); return; }
      fieldOut.replaceChildren(
        h("p", { class: "muted small" }, structureNote ? `Structure from ${structureNote}.` : `Rounds: ${describe(roundsFor())} (typical structure for this field size).`),
        table([
          { label: "Couple", render: (r) => r.name },
          { label: "Rating", num: true, render: (r) => (r.rating == null ? "unrated" : fixed(r.rating, 0)) },
          { label: "", render: (r) => {
            const b = h("button", { type: "button", class: "link", "aria-label": `Remove ${r.name}` }, "remove");
            b.addEventListener("click", () => { field = field.filter((f) => f !== r); structure = null; structureNote = ""; drawField(); });
            return b;
          } },
        ], field));
    }

    const bar = (p) => h("span", { class: "prob" },
      h("span", { class: "track", "aria-hidden": "true" }, h("span", { class: "fill", style: `width:${Math.round(p * 100)}%` })),
      h("span", { class: "value" }, p >= 0.995 ? ">99%" : p > 0 && p < 0.005 ? "<1%" : Math.round(p * 100) + "%"));

    runBtn.addEventListener("click", () => {
      if (field.length < 2) return;
      const rounds = roundsFor();
      runBtn.disabled = true;
      resultOut.replaceChildren(h("p", { class: "loading", role: "status" }, "Simulating…"));
      // let the "Simulating…" message paint before the (synchronous) simulation runs
      setTimeout(() => {
        try {
          const sims = field.length > 30 ? 1000 : 2000;
          const res = CompSim.simulate(field.map((f) => f.rating), rounds, { sims });
          const rows = field.map((f, i) => ({ ...f, win: res.win[i], final: res.final[i],
            podium: res.places[i].slice(0, 3).reduce((s, x) => s + x, 0), expected: res.expected[i] }))
            .sort((a, b) => b.win - a.win || b.podium - a.podium || b.final - a.final);
          resultOut.replaceChildren(
            h("h2", {}, "Chances"),
            h("p", { class: "muted small" }, `${sims.toLocaleString()} simulated events · ${describe(rounds)}. Ratings include every result this season, so for an event that already happened the prediction has seen its result.`),
            table([
              { label: "#", num: true, render: (r) => rows.indexOf(r) + 1 },
              { label: "Couple", render: (r) => r.name },
              { label: "Rating", num: true, render: (r) => (r.rating == null ? "unrated" : fixed(r.rating, 0)) },
              { label: "Win", num: true, render: (r) => bar(r.win) },
              { label: "Top 3", num: true, render: (r) => bar(r.podium) },
              { label: "Make final", num: true, render: (r) => bar(r.final) },
              { label: "Avg place in final", num: true, title: "Average finishing place when they make the final", render: (r) => (r.expected == null ? "–" : fixed(r.expected, 1)) },
            ], rows));
        } catch (e) { resultOut.replaceChildren(errorBox(e)); }
        runBtn.disabled = field.length < 2;
      }, 30);
    });

    append(body, [
      h("h2", {}, "Field"),
      pool.length ? null : empty("No rated couples in this division yet."),
      h("div", { class: "controls" },
        h("label", { class: "field" }, "Start from an event", compSel),
        h("label", { class: "field" }, "Event", eventSel)),
      h("div", { class: "button-row" }, ...topButtons, unknown, clear),
      h("div", { class: "controls" }, search),
      matches,
      fieldOut,
      h("div", { class: "controls" },
        h("label", { class: "field" }, "Judges", judgesIn),
        h("label", { class: "field" }, "Dances", dancesIn),
        runBtn),
      resultOut]);
    drawField();
  }

  // ---------------------------------------------------------------------------------------
  // Router
  // ---------------------------------------------------------------------------------------
  const ROUTES = {
    "": viewHome, dancer: viewDancer, "judges-me": viewJudgesMe, h2h: viewH2H,
    event: viewEvent, leaderboard: viewLeaderboard, judges: viewJudges, predict: viewPredict,
  };
  function go(...parts) {
    while (parts.length && (parts[parts.length - 1] === "" || parts[parts.length - 1] == null)) parts.pop();
    location.hash = "#/" + parts.map((p) => encodeURIComponent(p)).join("/");
  }
  let renderSeq = 0;
  async function render() {
    hideTip();
    const [key = "", ...args] = location.hash.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
    const view = ROUTES[key] || viewHome;
    nav.replaceChildren(...VIEWS.map((v) => h("a", { href: `#/${v.key}`, "aria-current": v.key === key ? "page" : null }, v.label)));
    // Each render draws into its own container, so a slow view from a previous page
    // finishes into a detached element instead of the current page.
    const root = h("div", {});
    app.replaceChildren(root);
    const mine = ++renderSeq;
    if (!db) {
      root.append(h("h1", {}, "Almost ready"), h("p", { class: "error" },
        "This site isn't connected to its database yet: add the Supabase publishable key to docs/config.js."));
      return;
    }
    try {
      // Keep argument positions: "#/h2h//512" means dancer A empty, dancer B = 512.
      await view(args, root);
    } catch (e) {
      if (mine === renderSeq) root.append(errorBox(e));
    }
    if (mine === renderSeq) document.title = (key && VIEWS.find((v) => v.key === key) ? VIEWS.find((v) => v.key === key).label + " · " : "") + "Ballroom Results Explorer";
  }
  window.addEventListener("hashchange", () => { render(); app.focus({ preventScroll: true }); window.scrollTo(0, 0); });
  render();

  // Footer: when the data was last updated.
  if (db) {
    loadedCompetitions().then((comps) => {
      const last = comps.map((c) => c.last_scraped_at).filter(Boolean).sort().pop();
      if (last) document.getElementById("updated").textContent =
        `Data last updated ${new Date(last).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" })}.`;
    }).catch(() => {});
  }
})();
