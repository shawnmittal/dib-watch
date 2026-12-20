/* County map drawn on a plain 2D canvas, so it needs no WebGL and no map library.
   Lower 48 in an Albers equal-area projection; Alaska, Hawaii and Puerto Rico as insets along the bottom.

   Alerts are drawn by level, so that one red warning is not lost among many orange ones: red counties are filled and
   their outline pulses, orange counties get a faint fill and a steady outline, and counties under an ongoing
   condition (unchanged for a day or more, or acknowledged) a dotted outline with no fill. An area the source drew
   itself (a tornado or flood polygon, an ash cloud) is a dashed outline over the counties, and the sites tied to an
   alert are small squares: filled when inside the area.

   Mouse: wheel zooms at the cursor, drag pans, click selects, double-click zooms in. Touch: one finger pans, two
   fingers pinch to zoom and pan together, a tap selects and shows what a hover would. */
const MapView = (() => {
  const D = Math.PI / 180;
  const albers = (p1, p2, l0, p0) => {
    const n = (Math.sin(p1 * D) + Math.sin(p2 * D)) / 2, C = Math.cos(p1 * D) ** 2 + 2 * n * Math.sin(p1 * D), r0 = Math.sqrt(C - 2 * n * Math.sin(p0 * D)) / n;
    return (lon, lat) => { const r = Math.sqrt(C - 2 * n * Math.sin(lat * D)) / n, t = n * (lon - l0) * D; return [r * Math.sin(t), -(r0 - r * Math.cos(t))]; };
  };
  const REG = { main: { proj: albers(29.5, 45.5, -96, 37.5) }, AK: { proj: albers(55, 65, -154, 60) }, HI: { proj: albers(8, 18, -157, 20.5) }, PR: { proj: albers(8, 18, -66.4, 18.2) } };
  const regionOf = (st) => (st === "AK" || st === "HI" || st === "PR") ? st : "main";
  const STATE_REG = { Alaska: "AK", Hawaii: "HI", "Puerto Rico": "PR" };
  const STOPS = [[0, [22, 46, 66]], [20, [23, 70, 92]], [40, [28, 111, 134]], [55, [39, 163, 179]], [70, [111, 227, 225]], [90, [234, 255, 255]], [100, [255, 255, 255]]];
  const ramp = (v) => {
    v = Math.max(0, Math.min(100, v));
    for (let i = 1; i < STOPS.length; i++) if (v <= STOPS[i][0]) {
      const [a, ca] = STOPS[i - 1], [b, cb] = STOPS[i], t = (v - a) / (b - a);
      return `rgb(${ca.map((c, j) => Math.round(c + (cb[j] - c) * t)).join(",")})`;
    }
    return "rgb(234,255,255)";
  };

  let cv, ctx, W = 0, H = 0, dpr = 1, counties = [], states = [], byFips = new Map(), cb = {};
  let view = { k: 1, x: 0, y: 0 }, scores = new Map(), rings = [], selected = null, pulse = true, ready = false, anim = null;
  let al = { red: new Set(), orange: new Set(), quiet: new Set(), news: new Set() }, areaSrc = [], areas = [], trackSrc = [], tracks = [], siteSrc = [], sites = [], hotSite = null, pointSrc = [], points = [];
  const KMAX = 14;
  const regionAt = (lon, lat) => (lat > 50 && (lon < -129 || lon > 0)) ? "AK" : (lat < 23.5 && lon < -154) ? "HI" : (lat < 19.5 && lon > -68.5) ? "PR" : "main";

  function prep(features, getReg) {
    return features.map((f) => {
      const reg = getReg(f.properties), proj = REG[reg].proj, polys = [];
      for (const poly of f.geometry.coordinates) {
        const ring = poly[0];
        if (reg === "HI" && ring[0][0] < -161) continue;           // leave out the far north-western islets
        polys.push(ring.map(([lon, lat]) => proj(reg === "AK" && lon > 0 ? lon - 360 : lon, lat)));
      }
      return { p: f.properties, reg, polys };
    });
  }
  function layout() {
    const r = cv.getBoundingClientRect(); W = r.width; H = r.height; dpr = window.devicePixelRatio || 1;
    cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr);
    const pad = 14, boxes = { main: [pad, pad, W - pad, H * 0.83], AK: [pad, H * 0.80, W * 0.20, H - pad], HI: [W * 0.21, H * 0.87, W * 0.36, H - pad], PR: [W * 0.90, H * 0.92, W - pad, H - pad] };
    for (const reg of Object.keys(REG)) {
      let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
      for (const c of counties) if (c.reg === reg) for (const poly of c.polys) for (const [x, y] of poly) { if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y; }
      const [bx0, by0, bx1, by1] = boxes[reg], s = Math.min((bx1 - bx0) / (x1 - x0), (by1 - by0) / (y1 - y0));
      REG[reg].fit = { s, ox: bx0 + ((bx1 - bx0) - (x1 - x0) * s) / 2 - x0 * s, oy: by0 + ((by1 - by0) - (y1 - y0) * s) / 2 - y0 * s };
    }
    for (const list of [counties, states]) for (const c of list) {
      const { s, ox, oy } = REG[c.reg].fit, path = new Path2D(); let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
      for (const poly of c.polys) {
        poly.forEach(([x, y], i) => { const px = ox + x * s, py = oy + y * s; i ? path.lineTo(px, py) : path.moveTo(px, py); if (px < x0) x0 = px; if (px > x1) x1 = px; if (py < y0) y0 = py; if (py > y1) y1 = py; });
        path.closePath();
      }
      c.path = path; c.box = [x0, y0, x1, y1];
    }
  }
  function point(lon, lat, st) { const reg = st ? regionOf(st) : regionAt(lon, lat), [x, y] = REG[reg].proj(reg === "AK" && lon > 0 ? lon - 360 : lon, lat), f = REG[reg].fit; return [f.ox + x * f.s, f.oy + y * f.s]; }
  function place() {   // areas and sites in screen units; done again whenever the layout changes
    areas = areaSrc.map((a) => {
      const path = new Path2D();
      for (const ring of a.rings) { if (!ring.length) continue; const reg = regionAt(ring[0][0], ring[0][1]), f = REG[reg].fit, proj = REG[reg].proj;
        ring.forEach(([lon, lat], i) => { const [x, y] = proj(reg === "AK" && lon > 0 ? lon - 360 : lon, lat), px = f.ox + x * f.s, py = f.oy + y * f.s; i ? path.lineTo(px, py) : path.moveTo(px, py); }); path.closePath(); }
      return { path, level: a.level };
    });
    tracks = trackSrc.filter((t) => (t.line || []).length > 1).map((t) => {   // a storm's forecast track: one line through its forecast positions, in the frame of the place it is heading for
      const end = t.line[t.line.length - 1], reg = regionAt(end[0], end[1]), f = REG[reg].fit, proj = REG[reg].proj, path = new Path2D(), dots = [];
      t.line.forEach(([lon, lat], i) => { const [x, y] = proj(reg === "AK" && lon > 0 ? lon - 360 : lon, lat), px = f.ox + x * f.s, py = f.oy + y * f.s; i ? path.lineTo(px, py) : path.moveTo(px, py); dots.push([px, py]); });
      return { path, dots, level: t.level };
    });
    sites = siteSrc.filter((t) => t.lon != null && t.lat != null).map((t) => { const [x, y] = point(t.lon, t.lat, t.state); return { x, y, src: t }; });
    points = pointSrc.filter((t) => t.lon != null && t.lat != null).map((t) => { const [x, y] = point(t.lon, t.lat); return { x, y, src: t }; });
  }

  function draw() {
    if (!ready) return;
    const { k, x, y } = view;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.fillStyle = "#0a0f16"; ctx.fillRect(0, 0, W, H);
    ctx.setTransform(dpr * k, 0, 0, dpr * k, dpr * x, dpr * y);
    for (const c of counties) { const s = scores.get(c.p.fips); ctx.fillStyle = s == null ? "#0f1722" : ramp(s); ctx.fill(c.path); }
    ctx.lineJoin = "round"; ctx.strokeStyle = "#0a0f16"; ctx.lineWidth = 0.5 / k;
    for (const c of counties) ctx.stroke(c.path);
    ctx.strokeStyle = "#3b4a5e"; ctx.lineWidth = 1 / k;
    for (const s of states) ctx.stroke(s.path);
    const over = (set, fill, stroke, lw, dash) => {
      if (!set.size) return;
      ctx.setLineDash(dash ? dash.map((d) => d / k) : []); ctx.strokeStyle = stroke; ctx.lineWidth = lw / k; if (fill) ctx.fillStyle = fill;
      for (const f of set) { const c = byFips.get(f); if (c) { if (fill) ctx.fill(c.path); ctx.stroke(c.path); } }
      ctx.setLineDash([]);
    };
    over(al.quiet, null, "rgba(240,164,75,0.70)", 1.2, [2, 3]);                                   // an ongoing condition: dotted, never filled
    over(al.orange, "rgba(240,164,75,0.16)", "rgba(240,164,75,0.95)", 1.6);                        // orange: a faint fill and a steady line
    over(al.red, "rgba(255,90,82,0.32)", `rgba(255,90,82,${pulse ? 1 : 0.4})`, 2.2);              // red: filled, and the line pulses
    if (al.news.size) {   // news signals: violet, with a ring so a small county still shows at national scale
      ctx.fillStyle = "rgba(180,140,255,0.38)"; ctx.strokeStyle = `rgba(196,160,255,${pulse ? 1 : 0.45})`; ctx.lineWidth = 2 / k;
      for (const f of al.news) { const c = byFips.get(f); if (c) { ctx.fill(c.path); ctx.stroke(c.path); ctx.beginPath(); ctx.arc((c.box[0] + c.box[2]) / 2, (c.box[1] + c.box[3]) / 2, 11 / Math.sqrt(k), 0, 2 * Math.PI); ctx.stroke(); } }
    }
    for (const a of areas) {   // the area the source drew: what the warning really covers
      ctx.setLineDash([5 / k, 3 / k]); ctx.lineWidth = 1.6 / k; ctx.strokeStyle = a.level === "red" ? "#ffd7d4" : "#ffe2b8"; ctx.fillStyle = a.level === "red" ? "rgba(255,90,82,0.18)" : "rgba(240,164,75,0.14)";
      ctx.fill(a.path); ctx.stroke(a.path); ctx.setLineDash([]);
    }
    for (const t of tracks) {   // the forecast track inside its cone: a line, and a dot at each forecast position
      ctx.lineWidth = 1.8 / k; ctx.strokeStyle = "#ffffff"; ctx.stroke(t.path); ctx.fillStyle = t.level === "red" ? "#ff5a52" : "#f0a44b";
      for (const [x, y] of t.dots) { ctx.beginPath(); ctx.arc(x, y, 3 / k, 0, 2 * Math.PI); ctx.fill(); ctx.stroke(); }
    }
    ctx.fillStyle = "rgba(255,255,255,0.05)"; ctx.strokeStyle = "rgba(255,255,255,0.8)"; ctx.lineWidth = 1.2 / k;
    for (const r of rings) { ctx.beginPath(); ctx.arc(r.x, r.y, r.r / Math.sqrt(k), 0, 2 * Math.PI); ctx.fill(); ctx.stroke(); }
    const sel = selected && byFips.get(selected);
    if (sel) { ctx.strokeStyle = "#ffffff"; ctx.lineWidth = 2.5 / k; ctx.stroke(sel.path); }
    for (const t of points) {   // where an event starts from: a volcano. A triangle in the alert's colour
      const r = 8 * Math.min(1.6, k ** 0.2) / k; ctx.lineWidth = 1.5 / k; ctx.strokeStyle = "#06090d"; ctx.fillStyle = t.src.level === "red" ? "#ff5a52" : t.src.level === "orange" ? "#f0a44b" : "#e8d15a";
      ctx.beginPath(); ctx.moveTo(t.x, t.y - r); ctx.lineTo(t.x + r * 0.9, t.y + r * 0.7); ctx.lineTo(t.x - r * 0.9, t.y + r * 0.7); ctx.closePath(); ctx.fill(); ctx.stroke();
    }
    for (const t of sites) {   // sites tied to an alert: a square, filled when inside the source's own area
      const r = (t === hotSite ? 5.5 : 3.5) * Math.min(1.5, k ** 0.15) / k;   // nearly the same size on screen at every zoom, so a town's sites do not swell into one block
      ctx.lineWidth = 1.2 / k; ctx.strokeStyle = "#06090d"; ctx.fillStyle = t.src.inside ? "#ffd36b" : "rgba(255,211,107,0.35)";
      ctx.beginPath(); ctx.rect(t.x - r, t.y - r, 2 * r, 2 * r); ctx.fill(); ctx.stroke();
      if (!t.src.inside) { ctx.strokeStyle = "#ffd36b"; ctx.stroke(); }
    }
  }
  function hitSite(mx, my, wide) {
    const bx = (mx - view.x) / view.k, by = (my - view.y) / view.k, reach = (wide ? 16 : 7) / view.k; let best = null, bd = reach;
    for (const t of sites) { const d = Math.hypot(t.x - bx, t.y - by); if (d <= bd) { bd = d; best = t; } }
    return best;
  }
  function hit(mx, my) {
    const bx = (mx - view.x) / view.k, by = (my - view.y) / view.k;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    for (const c of counties) { const b = c.box; if (bx >= b[0] && bx <= b[2] && by >= b[1] && by <= b[3] && ctx.isPointInPath(c.path, bx, by)) return c; }
    return null;
  }
  function zoomAt(mx, my, factor) {
    const k = Math.max(1, Math.min(KMAX, view.k * factor)), f = k / view.k;
    view = { k, x: mx - (mx - view.x) * f, y: my - (my - view.y) * f }; clamp(); draw();
  }
  function clamp() { view.x = Math.min(W * 0.5, Math.max(W * 0.5 - W * view.k, view.x)); view.y = Math.min(H * 0.5, Math.max(H * 0.5 - H * view.k, view.y)); if (view.k === 1) { view.x = 0; view.y = 0; } }
  function glide(to) {
    cancelAnimationFrame(anim); const from = { ...view }, t0 = performance.now();
    const step = (t) => { const u = Math.min(1, (t - t0) / 450), e = u * (2 - u); view = { k: from.k + (to.k - from.k) * e, x: from.x + (to.x - from.x) * e, y: from.y + (to.y - from.y) * e }; draw(); if (u < 1) anim = requestAnimationFrame(step); };
    anim = requestAnimationFrame(step);
  }

  async function init(el, callbacks) {
    cb = callbacks; cv = document.createElement("canvas"); cv.style.cssText = "position:absolute;inset:0;width:100%;height:100%;touch-action:none"; el.appendChild(cv); ctx = cv.getContext("2d");
    const ctl = document.createElement("div"); ctl.className = "mapctl"; ctl.innerHTML = `<button aria-label="Zoom in">+</button><button aria-label="Zoom out">−</button><button aria-label="Reset view">reset</button>`; el.appendChild(ctl);
    const [b1, b2, b3] = ctl.children; b1.onclick = () => zoomAt(W / 2, H / 2, 1.6); b2.onclick = () => zoomAt(W / 2, H / 2, 1 / 1.6); b3.onclick = () => glide({ k: 1, x: 0, y: 0 });
    const [cj, sj] = await Promise.all(["/static/data/counties.geojson", "/static/data/states.geojson"].map((u) => fetch(u).then((r) => r.json())));
    counties = prep(cj.features, (p) => regionOf(p.state)); states = prep(sj.features, (p) => STATE_REG[p.name] || "main");
    byFips = new Map(counties.map((c) => [c.p.fips, c]));
    layout(); place(); ready = true; draw();
    new ResizeObserver(() => { const r = cv.getBoundingClientRect(); if (!r.width || !r.height) return; const old = rings.map((x) => x.src); layout(); setRings(old); place(); clamp(); draw(); }).observe(el);
    let drag = null, moved = false, pinch = null;
    const live = new Map();   // pointers that are down: id -> {x, y}, in canvas pixels
    const two = () => { const [a, b] = [...live.values()]; return { d: Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)), x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }; };
    const lift = (e) => {   // a pointer went up or was taken away: a pinch that loses a finger carries on as a pan, and never ends as a tap
      if (!live.delete(e.pointerId)) return;
      if (pinch) { pinch = null; const [id, p] = [...live.entries()][0] || []; drag = p ? { id, x: p.x, y: p.y, vx: view.x, vy: view.y } : null; moved = true; }
      else if (!live.size) drag = null;
    };
    const over = (c, t, mx, my) => {
      if (t !== hotSite) { hotSite = t; draw(); }
      cb.hover && cb.hover(c && c.p, mx, my, t && t.src);
    };
    cv.addEventListener("wheel", (e) => { e.preventDefault(); const r = cv.getBoundingClientRect(); zoomAt(e.clientX - r.left, e.clientY - r.top, e.deltaY < 0 ? 1.25 : 0.8); }, { passive: false });
    cv.addEventListener("pointerdown", (e) => {
      if (e.pointerType === "mouse" && e.button !== 0) return;
      const r = cv.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top;
      cancelAnimationFrame(anim); if (e.pointerType === "mouse") live.clear();   // a mouse is one pointer; a lost mouse-up must not leave a ghost finger behind
      live.set(e.pointerId, { x: mx, y: my });
      try { cv.setPointerCapture(e.pointerId); } catch (_) { /* a made-up pointer in a test has no capture */ }
      if (live.size === 2) { pinch = { ...two(), k: view.k, vx: view.x, vy: view.y }; drag = null; moved = true; over(null, null); }
      else if (live.size === 1) { drag = { id: e.pointerId, x: mx, y: my, vx: view.x, vy: view.y }; moved = false; }
    });
    cv.addEventListener("pointermove", (e) => {
      const r = cv.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top, p = live.get(e.pointerId);
      if (p) { p.x = mx; p.y = my; }
      if (pinch) {   // the map point that was between the fingers stays between them
        if (!p || live.size < 2) return;
        const t = two(), k = Math.max(1, Math.min(KMAX, pinch.k * t.d / pinch.d)), f = k / pinch.k;
        view = { k, x: t.x - (pinch.x - pinch.vx) * f, y: t.y - (pinch.y - pinch.vy) * f }; clamp(); draw(); return;
      }
      if (drag) {
        if (e.pointerId !== drag.id) return;
        if (Math.abs(mx - drag.x) + Math.abs(my - drag.y) > (e.pointerType === "mouse" ? 4 : 10)) moved = true;
        if (moved) { view.x = drag.vx + mx - drag.x; view.y = drag.vy + my - drag.y; clamp(); draw(); over(null, null); } return;
      }
      if (e.pointerType === "touch") return;   // no hover for a finger
      const t = hitSite(mx, my), c = t ? null : hit(mx, my); cv.style.cursor = c || t ? "pointer" : "default"; over(c, t, mx, my);
    });
    cv.addEventListener("pointerup", (e) => {
      const r = cv.getBoundingClientRect(), tap = drag && !moved && !pinch && e.pointerId === drag.id, mx = e.clientX - r.left, my = e.clientY - r.top;
      lift(e);
      if (!tap) return;
      const t = hitSite(mx, my, e.pointerType !== "mouse"), c = hit(mx, my);
      if (t && cb.siteClick) cb.siteClick(t.src); else if (c && cb.click) cb.click(c.p);
    });
    cv.addEventListener("pointercancel", lift);
    cv.addEventListener("pointerleave", () => { over(null, null); });
    cv.addEventListener("dblclick", (e) => { const r = cv.getBoundingClientRect(); zoomAt(e.clientX - r.left, e.clientY - r.top, 1.8); });
    setInterval(() => { if (al.red.size || al.news.size) { pulse = !pulse; draw(); } else pulse = true; }, 700);
  }
  function setRings(list) { rings = list.map((s) => { const [x, y] = point(s.lon, s.lat, s.state); return { x, y, r: s.r, src: s }; }); }
  return {
    init,
    setData(scoreMap, ringList) { scores = scoreMap; if (ready) { setRings(ringList); draw(); } else this._pending = [scoreMap, ringList]; },
    setAlerts(sets) { al = { red: new Set(), orange: new Set(), quiet: new Set(), news: new Set(), ...sets }; draw(); },   // county sets by how they are drawn
    setAreas(list) { areaSrc = list || []; if (ready) { place(); draw(); } },   // [{rings: [[[lon, lat], ...], ...], level}]: areas the sources drew
    setTracks(list) { trackSrc = list || []; if (ready) { place(); draw(); } },   // [{line: [[lon, lat], ...], level}]: forecast tracks of storms behind an alert
    setSites(list) { siteSrc = list || []; hotSite = null; if (ready) { place(); draw(); } },   // [{lon, lat, state, inside, ...}]: sites tied to alerts
    setPoints(list) { pointSrc = list || []; if (ready) { place(); draw(); } },   // [{lon, lat, level}]: where an event starts from
    reset() { glide({ k: 1, x: 0, y: 0 }); },
    setSelected(fips) { selected = fips; draw(); },
    focus(fips) { const c = byFips.get(fips); if (!c) return; const k = Math.max(view.k, c.reg === "main" ? 3.2 : 2), cx = (c.box[0] + c.box[2]) / 2, cy = (c.box[1] + c.box[3]) / 2; glide({ k, x: W * 0.4 - cx * k, y: H / 2 - cy * k }); },
    fitTo(list) {   // zoom to the box around a set of counties
      const bs = list.map((f) => byFips.get(f)).filter((c) => c && c.reg === "main").map((c) => c.box); if (!bs.length) return;
      const x0 = Math.min(...bs.map((b) => b[0])), y0 = Math.min(...bs.map((b) => b[1])), x1 = Math.max(...bs.map((b) => b[2])), y1 = Math.max(...bs.map((b) => b[3]));
      const k = Math.max(1, Math.min(8, 0.55 * Math.min(W / (x1 - x0 || 1), H / (y1 - y0 || 1))));
      glide({ k, x: W / 2 - (x0 + x1) / 2 * k, y: H / 2 - (y0 + y1) / 2 * k });
    },
    get ready() { return ready; },
  };
})();
