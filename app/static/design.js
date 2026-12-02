/* Produck Tasarım: Canva benzeri basit ürün gönderisi editörü + Instagram maketi.
   Tuval doğrudan Instagram gönderisinin içinde; ürün sürüklenir, boyutlanır, arka plan seçilir. */
(() => {
  const JOB = window.PRODUCK_JOB;
  const $ = s => document.querySelector(s);
  const cv = $("#dcanvas"), ctx = cv.getContext("2d");
  const S = {
    fmt: "45", bg: {type: "color", color: "#fbf3e7"}, productSrc: null, product: null, scene: null,
    px: 0.5, py: 0.56, scale: 0.62, shadow: true, headline: "", subline: "", badge: "", textColor: "#1f1b16",
    textPos: "top", brand: "", accent: "#e8571c", ready: false,
  };
  const PRESETS = {
    krem:   {bg: {type: "color", color: "#fbf3e7"}, textColor: "#1f1b16", accent: "#e8571c", textPos: "top"},
    turuncu:{bg: {type: "grad", a: "#ff9a5a", b: "#e8571c"}, textColor: "#ffffff", accent: "#1f1b16", textPos: "top"},
    vitrin: {bg: {type: "grad", a: "#2b2622", b: "#12100e"}, textColor: "#ffffff", accent: "#e8571c", textPos: "bottom"},
    pastel: {bg: {type: "grad", a: "#e9f1ff", b: "#fdeef5"}, textColor: "#1f1b16", accent: "#5b5bd6", textPos: "top"},
    sahne:  {bg: {type: "scene"}, textColor: "#ffffff", accent: "#e8571c", textPos: "bottom"},
  };
  const SWATCHES = ["#ffffff", "#fbf3e7", "#f3ead8", "#ffe1cc", "#e8571c", "#1f1b16", "#dfeee4", "#e6ecfb", "#fde2ea", "#fff4b8"];
  const GRADS = [["#ff9a5a", "#e8571c"], ["#2b2622", "#12100e"], ["#e9f1ff", "#fdeef5"], ["#fff8ec", "#ffd9b8"], ["#d7f0e1", "#9fd5b6"]];

  const load = src => new Promise((ok, no) => { const im = new Image(); im.crossOrigin = "anonymous"; im.onload = () => ok(im); im.onerror = no; im.src = src; });
  const W = () => cv.width, H = () => cv.height;

  function setFormat(f) {
    S.fmt = f; cv.width = 1080; cv.height = f === "11" ? 1080 : 1350;
    document.querySelectorAll("[data-fmt]").forEach(b => b.classList.toggle("on", b.dataset.fmt === f)); draw();
  }
  function wrap(text, maxW, font) {
    ctx.font = font; const words = (text || "").split(/\s+/); const lines = []; let cur = "";
    for (const w of words) { const t = cur ? cur + " " + w : w; if (ctx.measureText(t).width > maxW && cur) { lines.push(cur); cur = w; } else cur = t; }
    if (cur) lines.push(cur); return lines;
  }
  function rr(x, y, w, h, r) { ctx.beginPath(); ctx.moveTo(x + r, y); ctx.arcTo(x + w, y, x + w, y + h, r); ctx.arcTo(x + w, y + h, x, y + h, r); ctx.arcTo(x, y + h, x, y, r); ctx.arcTo(x, y, x + w, y, r); ctx.closePath(); }
  function productBox() {
    if (!S.product) return null;
    const im = S.product, w = W() * S.scale, h = w * im.height / im.width;
    return {x: W() * S.px - w / 2, y: H() * S.py - h / 2, w, h};
  }
  function draw() {
    const w = W(), h = H();
    ctx.clearRect(0, 0, w, h);
    // arka plan
    if (S.bg.type === "scene" && S.scene) {
      const im = S.scene, r = Math.max(w / im.width, h / im.height);
      ctx.drawImage(im, (w - im.width * r) / 2, (h - im.height * r) / 2, im.width * r, im.height * r);
      const g = ctx.createLinearGradient(0, h * .45, 0, h); g.addColorStop(0, "rgba(0,0,0,0)"); g.addColorStop(1, "rgba(0,0,0,.55)");
      ctx.fillStyle = g; ctx.fillRect(0, 0, w, h);
    } else if (S.bg.type === "grad") {
      const g = ctx.createLinearGradient(0, 0, w, h); g.addColorStop(0, S.bg.a); g.addColorStop(1, S.bg.b); ctx.fillStyle = g; ctx.fillRect(0, 0, w, h);
    } else { ctx.fillStyle = S.bg.color || "#fff"; ctx.fillRect(0, 0, w, h); }
    // ürün (sahne arka planında ürün zaten görselde: üstüne tekrar çizme)
    const b = productBox();
    if (b && S.bg.type !== "scene") {
      ctx.save();
      if (S.shadow) { ctx.shadowColor = "rgba(0,0,0,.22)"; ctx.shadowBlur = 60; ctx.shadowOffsetY = 34; }
      ctx.drawImage(S.product, b.x, b.y, b.w, b.h); ctx.restore();
    }
    // metinler (konumları tıklayıp yerinde düzenlemek için kaydedilir; düzenlenen yazı çizilmez)
    const pad = 84, maxW = w - pad * 2;
    const FH = "800 86px Inter, system-ui, sans-serif", FS = "500 42px Inter, system-ui, sans-serif";
    const hl = wrap(S.headline, maxW, FH), sl = wrap(S.subline, maxW, FS);
    const blockH = hl.length * 96 + (sl.length ? 18 + sl.length * 52 : 0);
    let y = S.textPos === "top" ? pad + 72 : h - pad - blockH + 70;
    const boxes = {};
    ctx.fillStyle = S.textColor; ctx.textAlign = "left"; ctx.textBaseline = "alphabetic";
    ctx.font = FH;
    boxes.headline = {x: pad - 8, y: y - 78, w: maxW + 16, h: Math.max(1, hl.length) * 96, font: 86, weight: 800, lh: 96};
    if (S.editing !== "headline") hl.forEach((l, i) => ctx.fillText(l, pad, y + i * 96));
    y += Math.max(1, hl.length) * 96;
    ctx.globalAlpha = .82; ctx.font = FS; y += 4;
    boxes.subline = {x: pad - 8, y: y - 38, w: maxW + 16, h: Math.max(1, sl.length) * 52, font: 42, weight: 500, lh: 52};
    if (S.editing !== "subline") sl.forEach((l, i) => ctx.fillText(l, pad, y + i * 52));
    ctx.globalAlpha = 1;
    // etiket (fiyat / rozet)
    {
      ctx.font = "800 40px Inter, system-ui, sans-serif"; const tw = ctx.measureText(S.badge || "Etiket").width;
      const bw = tw + 56, bh = 76, bx = w - pad - bw + 30, by = S.textPos === "top" ? h - pad - bh + 20 : pad - 20;
      boxes.badge = {x: bx, y: by, w: Math.max(bw, 220), h: bh, font: 40, weight: 800, lh: 76, pill: true};
      if (S.badge && S.editing !== "badge") {
        ctx.fillStyle = S.accent; rr(bx, by, bw, bh, 38); ctx.fill();
        ctx.fillStyle = "#fff"; ctx.fillText(S.badge, bx + 28, by + 52);
      }
    }
    // marka
    {
      const by = S.textPos === "top" ? h - pad + 30 : pad + 6;
      boxes.brand = {x: pad - 8, y: by - 30, w: 420, h: 42, font: 30, weight: 700, lh: 42, upper: true};
      if (S.brand && S.editing !== "brand") {
        ctx.font = "700 30px Inter, system-ui, sans-serif"; ctx.globalAlpha = .7; ctx.fillStyle = S.textColor;
        ctx.fillText(S.brand.toUpperCase(), pad, by); ctx.globalAlpha = 1;
      }
    }
    S.boxes = boxes;
  }
  // ---- tuval etkileşimi: yazıya tıkla -> yerinde düzenle; ürünü sürükle / tekerlekle boyutlandır ----
  let drag = null;
  const pt = e => { const r = cv.getBoundingClientRect(); return {x: (e.clientX - r.left) * W() / r.width, y: (e.clientY - r.top) * H() / r.height}; };
  const INPUT = {headline: "#dhead", subline: "#dsub", badge: "#dbadge", brand: "#dbrand"};
  const inBox = (p, b) => b && p.x >= b.x && p.x <= b.x + b.w && p.y >= b.y && p.y <= b.y + b.h;
  function textAt(p) {
    // boş metinler de tıklanabilir (yazı eklemek için): başlık ve alt başlık alanları her zaman var
    for (const k of ["badge", "brand", "headline", "subline"]) {
      if (k === "badge" && !S.badge) continue;
      if (k === "brand" && !S.brand) continue;
      if (inBox(p, (S.boxes || {})[k])) return k;
    }
    return null;
  }
  const ed = $("#cvedit"), hov = $("#cvhover");
  function place(el, b) {
    const sc = cv.getBoundingClientRect().width / W();
    el.style.left = b.x * sc + "px"; el.style.top = b.y * sc + "px";
    el.style.width = b.w * sc + "px"; el.style.height = b.h * sc + "px";
    return sc;
  }
  function openEditor(k) {
    const b = S.boxes[k]; S.editing = k; draw();
    const sc = place(ed, b);
    Object.assign(ed.style, {fontSize: b.font * sc + "px", fontWeight: b.weight, lineHeight: b.lh * sc + "px",
      color: k === "badge" ? "#fff" : S.textColor, background: k === "badge" ? S.accent : "rgba(255,255,255,.14)",
      borderRadius: b.pill ? b.h * sc / 2 + "px" : "4px", textTransform: b.upper ? "uppercase" : "none",
      paddingLeft: (k === "badge" ? 28 : 8) * sc + "px"});
    ed.value = S[k] || ""; ed.hidden = false; hov.hidden = true; ed.focus(); ed.select();
    const grow = () => { ed.style.height = "auto"; ed.style.height = Math.max(b.h * sc, ed.scrollHeight) + "px"; };
    ed.oninput = () => { S[k] = ed.value.replace(/\n/g, " "); $(INPUT[k]).value = S[k]; grow(); };
    grow();
  }
  function closeEditor() { if (!S.editing) return; S.editing = null; ed.hidden = true; draw(); }
  ed.addEventListener("blur", closeEditor);
  ed.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === "Escape") { e.preventDefault(); ed.blur(); } });
  cv.addEventListener("pointerdown", e => {
    const p = pt(e);
    const k = textAt(p);
    if (k) { e.preventDefault(); openEditor(k); return; }
    const b = productBox(); if (!b || S.bg.type === "scene") return;
    if (inBox(p, b)) {
      drag = {dx: p.x - W() * S.px, dy: p.y - H() * S.py}; cv.setPointerCapture(e.pointerId); cv.classList.add("grab");
    }
  });
  cv.addEventListener("pointermove", e => {
    const p = pt(e);
    if (drag) { S.px = Math.min(.95, Math.max(.05, (p.x - drag.dx) / W())); S.py = Math.min(.95, Math.max(.05, (p.y - drag.dy) / H())); draw(); return; }
    const k = S.editing ? null : textAt(p);
    cv.classList.toggle("textcur", !!k);
    if (k) { place(hov, S.boxes[k]); hov.hidden = false; } else hov.hidden = true;
  });
  cv.addEventListener("pointerleave", () => { hov.hidden = true; });
  cv.addEventListener("pointerup", () => { drag = null; cv.classList.remove("grab"); });
  cv.addEventListener("wheel", e => { if (S.bg.type === "scene") return; e.preventDefault();
    S.scale = Math.min(1.1, Math.max(.15, S.scale * (e.deltaY < 0 ? 1.05 : .95))); $("#dscale").value = Math.round(S.scale * 100); draw(); }, {passive: false});
  window.addEventListener("resize", () => { if (S.editing) place(ed, S.boxes[S.editing]); });

  // ---- kontroller ----
  function applyPreset(k) {
    const p = PRESETS[k]; Object.assign(S, JSON.parse(JSON.stringify(p)));
    if (k === "sahne" && !S.scene) { msg("Bu kitte sahne görseli yok."); S.bg = PRESETS.krem.bg; }
    syncInputs(); draw();
    document.querySelectorAll("[data-preset]").forEach(b => b.classList.toggle("on", b.dataset.preset === k));
  }
  function syncInputs() { $("#dtcolor").value = S.textColor; $("#dpos").value = S.textPos; $("#dscale").value = Math.round(S.scale * 100); $("#dshadow").checked = S.shadow; }
  function msg(t) { $("#dmsg").textContent = t || ""; }
  function caption(sc) {
    const user = $("#iguser").value || "magazan";
    $("#igcap").innerHTML = `<b>${esc(user)}</b> ` + esc(sc.caption || "").replace(/\n/g, "<br>") +
      (sc.hashtags && sc.hashtags.length ? `<br><br><span class="tags">${esc(sc.hashtags.join(" "))}</span>` : "") +
      (sc.cta ? `<br>${esc(sc.cta)}` : "");
    $("#igcaptext").value = (sc.caption || "") + (sc.cta ? "\n\n" + sc.cta : "") + (sc.hashtags?.length ? "\n\n" + sc.hashtags.join(" ") : "");
  }
  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
  let social = null;
  async function writeSocial(refresh) {
    const b = $("#dsocial"); b.disabled = true; b.textContent = "Wiro yazıyor…";
    try {
      const r = await fetch(`/api/kits/${JOB}/social${refresh ? "?refresh=1" : ""}`, {method: "POST"});
      const d = await r.json(); if (!r.ok) throw new Error(d.detail || r.status); social = d;
      S.headline = d.headline || S.headline; S.subline = d.subline || ""; if (d.badge) S.badge = d.badge;
      $("#dhead").value = S.headline; $("#dsub").value = S.subline; $("#dbadge").value = S.badge; caption(d); draw();
    } catch (e) { msg("⚠ " + e.message); }
    b.disabled = false; b.textContent = "✦ Wiro ile yeniden yaz";
  }
  async function removeBg() {
    const b = $("#dcut"); b.disabled = true; b.textContent = "fal arka planı kaldırıyor…"; msg("");
    try {
      const r = await fetch(`/api/kits/${JOB}/cutout`, {method: "POST"}); const d = await r.json();
      if (!r.ok) throw new Error(d.detail || r.status);
      S.product = await load(d.url); S.productSrc = "cutout"; b.textContent = "✓ Arka plan kaldırıldı"; draw();
    } catch (e) { msg("⚠ " + e.message); b.disabled = false; b.textContent = "Arka planı kaldır (fal)"; }
  }
  function download() {
    closeEditor();
    try {
      const a = document.createElement("a"); a.download = `produck-instagram-${JOB}.png`; a.href = cv.toDataURL("image/png"); a.click();
    } catch (e) { msg("⚠ Görsel indirilemedi: önce arka planı kaldırın."); }
  }

  async function init() {
    if (S.ready) return; S.ready = true;
    const d = await (await fetch(`/api/jobs/${JOB}`)).json();
    const k = d.result || {}, m = k.media || {}, p = k.product || {}, pos = k.price_position || {};
    if (!k.ok) { msg("Kit hazır olunca tasarım açılır."); S.ready = false; return; }
    S.brand = p.brand || ""; const price = pos.this || p.price;
    S.badge = price ? new Intl.NumberFormat("tr-TR", {maximumFractionDigits: 2}).format(price) + " TL" : "";
    S.headline = ((k.insights || {}).copy || {}).title?.split(" ").slice(0, 5).join(" ") || p.name || "";
    $("#dhead").value = S.headline; $("#dbadge").value = S.badge; $("#dbrand").value = S.brand;
    $("#iguser").value = (S.brand || "magazan").toLowerCase().replace(/[^a-z0-9_.]/g, "") || "magazan";
    $("#igava").textContent = (S.brand || "M").slice(0, 1).toUpperCase();
    try {
      if (m.cutout?.url) { S.product = await load(m.cutout.url); S.productSrc = "cutout"; $("#dcut").textContent = "✓ Arka plan kaldırıldı"; $("#dcut").disabled = true; }
      else if (m.source_image) { S.product = await load(`/api/kits/${JOB}/source-image`); S.productSrc = "source"; }
    } catch (e) { msg("Ürün fotoğrafı yüklenemedi."); }
    if (m.image?.url) { try { S.scene = await load(m.image.url); } catch (e) {} }
    // Hesabım > Profil ayarları (bu tarayıcıda): kullanıcı adı, marka rengi, varsayılan şablon ve format
    const pf = window.PRODUCK_PROFILE || {};
    if (pf.ig) $("#iguser").value = pf.ig;
    if (pf.store) { S.brand = S.brand || pf.store; $("#dbrand").value = S.brand; $("#igava").textContent = pf.store.slice(0, 1).toUpperCase(); }
    if (pf.preset && PRESETS[pf.preset] && !(pf.preset === "sahne" && !S.scene)) {
      Object.assign(S, JSON.parse(JSON.stringify(PRESETS[pf.preset])));
      document.querySelectorAll("[data-preset]").forEach(b => b.classList.toggle("on", b.dataset.preset === pf.preset));
    }
    if (pf.color) { PRESETS.krem.accent = pf.color; PRESETS.vitrin.accent = pf.color; PRESETS.sahne.accent = pf.color; if (S.accent !== "#1f1b16") S.accent = pf.color; }
    setFormat(pf.fmt === "11" ? "11" : "45"); syncInputs(); draw();
    if (k.social) { social = k.social; S.headline = k.social.headline || S.headline; S.subline = k.social.subline || "";
      $("#dhead").value = S.headline; $("#dsub").value = S.subline; caption(k.social); draw(); $("#dsocial").textContent = "✦ Wiro ile yeniden yaz"; }
    else writeSocial(false);
  }

  // olay bağları
  document.querySelectorAll("[data-fmt]").forEach(b => b.onclick = () => setFormat(b.dataset.fmt));
  document.querySelectorAll("[data-preset]").forEach(b => b.onclick = () => applyPreset(b.dataset.preset));
  $("#dsw").innerHTML = SWATCHES.map(c => `<button style="background:${c}" data-c="${c}" aria-label="${c}"></button>`).join("") +
    GRADS.map(([a, b]) => `<button style="background:linear-gradient(135deg,${a},${b})" data-ga="${a}" data-gb="${b}" aria-label="gradyan"></button>`).join("") +
    `<label class="custom" title="Özel renk">＋<input type="color" id="dcustom" value="#fbf3e7"></label>`;
  $("#dsw").onclick = e => { const t = e.target; if (t.dataset.c) S.bg = {type: "color", color: t.dataset.c}; else if (t.dataset.ga) S.bg = {type: "grad", a: t.dataset.ga, b: t.dataset.gb}; else return; draw(); };
  $("#dcustom").oninput = e => { S.bg = {type: "color", color: e.target.value}; draw(); };
  $("#dscene").onclick = () => { if (!S.scene) return msg("Bu kitte sahne görseli yok."); S.bg = {type: "scene"}; S.textColor = "#ffffff"; S.textPos = "bottom"; syncInputs(); draw(); };
  $("#dhead").oninput = e => { S.headline = e.target.value; draw(); };
  $("#dsub").oninput = e => { S.subline = e.target.value; draw(); };
  $("#dbadge").oninput = e => { S.badge = e.target.value; draw(); };
  $("#dbrand").oninput = e => { S.brand = e.target.value; draw(); };
  $("#dtcolor").oninput = e => { S.textColor = e.target.value; draw(); };
  $("#dpos").onchange = e => { S.textPos = e.target.value; draw(); };
  $("#dscale").oninput = e => { S.scale = e.target.value / 100; draw(); };
  $("#dshadow").onchange = e => { S.shadow = e.target.checked; draw(); };
  $("#dcut").onclick = removeBg;
  $("#dsocial").onclick = () => writeSocial(true);
  $("#ddl").onclick = download;
  $("#dcopy").onclick = e => { navigator.clipboard.writeText($("#igcaptext").value); e.target.textContent = "Kopyalandı"; setTimeout(() => e.target.textContent = "Açıklamayı kopyala", 1400); };
  $("#iguser").oninput = () => { if (social) caption(social); };
  window.ProduckDesign = {init};
})();
