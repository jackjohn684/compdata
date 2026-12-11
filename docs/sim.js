/* Event simulator for the Predict page: a port of ndca/predict.py and ndca/skating.py
 * (the Python versions are the reference; keep the two in step, including NOISE).
 *
 * Each simulation runs the event round by round. Every judge, in every dance, sees a couple as
 *   strength (from the rating) + form on the day + that judge's view + this dance + noise.
 * Preliminary rounds: each judge marks as many couples as will be recalled; most marks advance.
 * Final: each judge places the couples in each dance; the skating system decides the result.
 */
(function () {
  "use strict";

  const NOISE = {
    day: 0.43, judge: 0.47, dance: 0.08, noise: 0.33,
    perPoint: 0.002,       // z units per rating point (calibrated on 717 past events)
    newRating: 1500,       // rating used for couples with no other results
    newSd: 0.35,           // extra uncertainty for those couples
  };

  // ---- skating system ---------------------------------------------------------------------
  function column(marks, p) {
    let n = 0, sum = 0;
    for (const m of marks) if (m <= p) { n++; sum += m; }
    return [n, sum];
  }
  function orderGroups(cands, marks, col, n) {
    const key = (c) => {
      const k = [];
      for (let x = col; x <= n; x++) { const [cnt, s] = column(marks[c], x); k.push(-cnt, s); }
      return k;
    };
    const cmp = (a, b) => { for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return a[i] - b[i]; return 0; };
    const keyed = cands.map((c) => [key(c), c]).sort((a, b) => cmp(a[0], b[0]) || a[1] - b[1]);
    const groups = [];
    for (const [k, c] of keyed) {
      const last = groups[groups.length - 1];
      if (last && cmp(last.key, k) === 0) last.members.push(c); else groups.push({ key: k, members: [c] });
    }
    return groups.map((g) => g.members);
  }
  /** marks[c][j]: judge j's placement of couple c in one dance. Returns places (shared = average). */
  function skateDance(marks) {
    const n = marks.length;
    if (!n) return [];
    const majority = Math.floor(marks[0].length / 2) + 1;
    const places = new Array(n).fill(null);
    const remaining = new Set(marks.keys());
    let place = 1;
    while (remaining.size) {
      let col = place, cands;
      for (;;) {
        cands = [...remaining].filter((c) => column(marks[c], col)[0] >= majority);
        if (cands.length || col >= n) break;
        col++;
      }
      if (!cands.length) cands = [...remaining].sort((a, b) => a - b);
      for (const group of orderGroups(cands, marks, col, n)) {
        const shared = place + (group.length - 1) / 2;
        for (const c of group) { places[c] = shared; remaining.delete(c); }
        place += group.length;
      }
    }
    return places;
  }
  /** marks[d][c][j]: judge j's placement of couple c in dance d. Returns final places. */
  function skateFinal(marks) {
    const dancePlaces = marks.map(skateDance);
    const n = marks[0].length;
    if (marks.length === 1) return dancePlaces[0];
    const totals = [...Array(n).keys()].map((c) => dancePlaces.reduce((s, dp) => s + dp[c], 0));
    const allMarks = [...Array(n).keys()].map((c) => marks.flatMap((d) => d[c]));
    const majority11 = Math.floor(allMarks[0].length / 2) + 1;
    const places = new Array(n).fill(null);
    let place = 1;
    let remaining = [...Array(n).keys()].sort((a, b) => totals[a] - totals[b] || a - b);
    while (remaining.length) {
      const best = totals[remaining[0]];
      let tied = remaining.filter((c) => totals[c] === best);
      while (tied.length) {
        if (tied.length === 1) {
          places[tied[0]] = place++;
          remaining = remaining.filter((c) => c !== tied[0]);
          break;
        }
        const r10 = (c) => {
          const better = dancePlaces.map((dp) => dp[c]).filter((p) => p <= place);
          return [-better.length, better.reduce((s, p) => s + p, 0)];
        };
        const keys = new Map(tied.map((c) => [c, r10(c)]));
        const first = [...keys.values()].reduce((m, k) => (k[0] < m[0] || (k[0] === m[0] && k[1] < m[1]) ? k : m));
        let top = tied.filter((c) => keys.get(c)[0] === first[0] && keys.get(c)[1] === first[1]);
        if (top.length > 1) {
          let col = place, have;
          for (;;) {
            have = top.filter((c) => column(allMarks[c], col)[0] >= majority11);
            if (have.length || col >= n) break;
            col++;
          }
          if (!have.length) have = top;
          top = orderGroups(have, allMarks, col, n)[0];
        }
        const shared = place + (top.length - 1) / 2;
        for (const c of top) places[c] = shared;
        remaining = remaining.filter((c) => !top.includes(c));
        tied = tied.filter((c) => !top.includes(c));
        place += top.length;
      }
    }
    return places;
  }

  // ---- random numbers (seedable, so results can be reproduced) --------------------------------
  function rng(seed) {
    let a = (seed ?? Math.floor(Math.random() * 2 ** 32)) >>> 0;
    const uniform = () => {
      a = (a + 0x6D2B79F5) >>> 0;
      let t = a;
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
    let spare = null;
    const normal = () => {
      if (spare !== null) { const s = spare; spare = null; return s; }
      let u = 0, v = 0;
      while (u === 0) u = uniform();
      v = uniform();
      const r = Math.sqrt(-2 * Math.log(u));
      spare = r * Math.sin(2 * Math.PI * v);
      return r * Math.cos(2 * Math.PI * v);
    };
    return { uniform, normal };
  }

  /** Typical rounds: a final of 6 (up to 8 if that's everyone); before it, recalls of 6, 12, 24... */
  function defaultRounds(n, judges = 7, dances = 5) {
    if (n <= 8) return [{ recall: null, judges, dances }];
    const sizes = [6];
    while (sizes[sizes.length - 1] * 2 < n) sizes.push(sizes[sizes.length - 1] * 2);
    return [...sizes.reverse().map((k) => ({ recall: k, judges, dances })), { recall: null, judges, dances }];
  }

  /**
   * ratings: couple ratings (null = unknown couple). rounds: [{recall, judges, dances}], recall
   * null for the final. Returns {win, final, places[c][p], expected, reached[c][r]}.
   */
  function simulate(ratings, rounds, { sims = 2000, noise = NOISE, seed } = {}) {
    const R = rng(seed);
    const C = ratings.length;
    const raw = ratings.map((r) => (r == null ? noise.newRating : r) * noise.perPoint);
    const meanRaw = raw.reduce((s, x) => s + x, 0) / C;
    const mu = raw.map((x) => x - meanRaw);
    const levelSd = ratings.map((r) => Math.sqrt(noise.day ** 2 + (r == null ? noise.newSd ** 2 : 0)));
    const maxJ = Math.max(...rounds.map((r) => r.judges));
    const places = [...Array(C)].map(() => new Array(C).fill(0));
    const reached = [...Array(C)].map(() => new Array(rounds.length).fill(0));
    const level = new Float64Array(C);
    const view = [...Array(maxJ)].map(() => new Float64Array(C));
    for (let s = 0; s < sims; s++) {
      for (let c = 0; c < C; c++) level[c] = mu[c] + R.normal() * levelSd[c];
      for (let j = 0; j < maxJ; j++) for (let c = 0; c < C; c++) view[j][c] = R.normal() * noise.judge;
      let active = [...Array(C).keys()];
      for (let r = 0; r < rounds.length; r++) {
        const { recall, judges: J, dances: D } = rounds[r];
        for (const c of active) reached[c][r]++;
        // seen[d][j][i] for active couple i
        const seen = [];
        for (let d = 0; d < D; d++) {
          const dn = active.map(() => R.normal() * noise.dance);
          const row = [];
          for (let j = 0; j < J; j++) row.push(active.map((c, i) => level[c] + view[j][c] + dn[i] + R.normal() * noise.noise));
          seen.push(row);
        }
        if (recall != null) {
          if (recall >= active.length) continue;     // everyone is recalled
          const marks = new Float64Array(active.length);
          for (let d = 0; d < D; d++) for (let j = 0; j < J; j++) {
            const order = [...active.keys()].sort((a, b) => seen[d][j][b] - seen[d][j][a]);
            for (let k = 0; k < recall; k++) marks[order[k]]++;
          }
          const tie = active.map(() => R.uniform() * 0.01);
          const keep = [...active.keys()].sort((a, b) => marks[b] + tie[b] - marks[a] - tie[a]).slice(0, recall);
          active = keep.map((i) => active[i]);
          continue;
        }
        // final: each judge's placements in each dance -> skating system
        const marks = seen.map((row) => {
          const ranks = row.map((vals) => {
            const order = [...vals.keys()].sort((a, b) => vals[b] - vals[a]);
            const rk = new Array(vals.length);
            order.forEach((i, pos) => { rk[i] = pos + 1; });
            return rk;
          });
          return active.map((_, i) => ranks.map((rk) => rk[i]));
        });
        skateFinal(marks).forEach((p, i) => {
          const c = active[i], lo = Math.floor(p), hi = Math.ceil(p);
          if (lo === hi) places[c][lo - 1]++; else { places[c][lo - 1] += 0.5; places[c][hi - 1] += 0.5; }
        });
        break;
      }
    }
    const P = places.map((row) => row.map((x) => x / sims));
    const final = P.map((row) => row.reduce((s, x) => s + x, 0));
    return {
      sims,
      win: P.map((row) => row[0]),
      final,
      places: P,
      expected: P.map((row, c) => (final[c] > 0 ? row.reduce((s, x, p) => s + x * (p + 1), 0) / final[c] : null)),
      reached: reached.map((row) => row.map((x) => x / sims)),
    };
  }

  const api = { NOISE, skateDance, skateFinal, defaultRounds, simulate };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (typeof window !== "undefined") window.CompSim = api;
})();
