/* County map drawn on a plain 2D canvas, so it needs no WebGL and no map library.
   Lower 48 in an Albers equal-area projection; Alaska, Hawaii and Puerto Rico as insets along the bottom. */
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
  let view = { k: 1, x: 0, y: 0 }, scores = new Map(), rings = [], alerts = new Set(), news = new Set(), selected = null, pulse = true, ready = false, anim = null;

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
  function point(lon, lat, st) { const reg = regionOf(st), [x, y] = REG[reg].proj(lon, lat), f = REG[reg].fit; return [f.ox + x * f.s, f.oy + y * f.s]; }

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
    if (alerts.size) {
      ctx.fillStyle = "rgba(255,90,82,0.30)"; ctx.strokeStyle = `rgba(255,90,82,${pulse ? 1 : 0.4})`; ctx.lineWidth = 2 / k;
      for (const f of alerts) { const c = byFips.get(f); if (c) { ctx.fill(c.path); ctx.stroke(c.path); } }
    }
    if (news.size) {   // news signals: violet, with a ring so a small county still shows at national scale
      ctx.fillStyle = "rgba(180,140,255,0.38)"; ctx.strokeStyle = `rgba(196,160,255,${pulse ? 1 : 0.45})`; ctx.lineWidth = 2 / k;
      for (const f of news) { const c = byFips.get(f); if (c) { ctx.fill(c.path); ctx.stroke(c.path); ctx.beginPath(); ctx.arc((c.box[0] + c.box[2]) / 2, (c.box[1] + c.box[3]) / 2, 11 / Math.sqrt(k), 0, 2 * Math.PI); ctx.stroke(); } }
    }
    ctx.fillStyle = "rgba(255,255,255,0.05)"; ctx.strokeStyle = "rgba(255,255,255,0.8)"; ctx.lineWidth = 1.2 / k;
    for (const r of rings) { ctx.beginPath(); ctx.arc(r.x, r.y, r.r / Math.sqrt(k), 0, 2 * Math.PI); ctx.fill(); ctx.stroke(); }
    const sel = selected && byFips.get(selected);
    if (sel) { ctx.strokeStyle = "#ffffff"; ctx.lineWidth = 2.5 / k; ctx.stroke(sel.path); }
  }
  function hit(mx, my) {
    const bx = (mx - view.x) / view.k, by = (my - view.y) / view.k;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    for (const c of counties) { const b = c.box; if (bx >= b[0] && bx <= b[2] && by >= b[1] && by <= b[3] && ctx.isPointInPath(c.path, bx, by)) return c; }
    return null;
  }
  function zoomAt(mx, my, factor) {
    const k = Math.max(1, Math.min(14, view.k * factor)), f = k / view.k;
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
    layout(); ready = true; draw();
    new ResizeObserver(() => { const old = rings.map((r) => r.src); layout(); setRings(old); draw(); }).observe(el);
    let drag = null, moved = false;
    cv.addEventListener("wheel", (e) => { e.preventDefault(); const r = cv.getBoundingClientRect(); zoomAt(e.clientX - r.left, e.clientY - r.top, e.deltaY < 0 ? 1.25 : 0.8); }, { passive: false });
    cv.addEventListener("pointerdown", (e) => { drag = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y }; moved = false; cv.setPointerCapture(e.pointerId); });
    cv.addEventListener("pointermove", (e) => {
      const r = cv.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top;
      if (drag) { if (Math.abs(e.clientX - drag.x) + Math.abs(e.clientY - drag.y) > 4) moved = true; if (moved) { view.x = drag.vx + e.clientX - drag.x; view.y = drag.vy + e.clientY - drag.y; clamp(); draw(); cb.hover && cb.hover(null); } return; }
      const c = hit(mx, my); cv.style.cursor = c ? "pointer" : "default"; cb.hover && cb.hover(c && c.p, mx, my);
    });
    cv.addEventListener("pointerup", (e) => { const r = cv.getBoundingClientRect(); if (drag && !moved) { const c = hit(e.clientX - r.left, e.clientY - r.top); if (c && cb.click) cb.click(c.p); } drag = null; });
    cv.addEventListener("pointerleave", () => { cb.hover && cb.hover(null); });
    cv.addEventListener("dblclick", (e) => { const r = cv.getBoundingClientRect(); zoomAt(e.clientX - r.left, e.clientY - r.top, 1.8); });
    setInterval(() => { if (alerts.size || news.size) { pulse = !pulse; draw(); } }, 700);
  }
  function setRings(list) { rings = list.map((s) => { const [x, y] = point(s.lon, s.lat, s.state); return { x, y, r: s.r, src: s }; }); }
  return {
    init,
    setData(scoreMap, ringList) { scores = scoreMap; if (ready) { setRings(ringList); draw(); } else this._pending = [scoreMap, ringList]; },
    setAlerts(set, newsSet) { alerts = set; news = newsSet || new Set(); draw(); },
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
