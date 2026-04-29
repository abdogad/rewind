const $ = (sel) => document.querySelector(sel);

function fmtTime(ts) {
  const d = new Date(ts * 1000);
  const now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  return sameDay
    ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
    : d.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

function card(item) {
  const el = document.createElement("div");
  el.className = "card";
  el.dataset.id = item.id;
  const titlebits = [item.app_name, item.window_title].filter(Boolean).join(" — ");
  const snippet = item.snippet ?? item.preview ?? "";
  el.innerHTML = `
    <div class="thumb"><img loading="lazy" src="/api/frame/${item.id}/image" alt="frame"/></div>
    <div class="meta">
      <div class="when">${fmtTime(item.captured_at)}</div>
      <div class="app">${escapeHtml(titlebits)}</div>
      <div class="snip">${snippet}</div>
    </div>`;
  el.addEventListener("click", () => openViewer(item.id));
  return el;
}

function escapeHtml(s) {
  return (s ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c]));
}

async function load(initial) {
  const res = await fetch("/api/timeline?limit=120");
  const data = await res.json();
  render(data);
}

function render(items) {
  const root = $("#results");
  root.innerHTML = "";
  if (!items.length) {
    root.innerHTML = `<div style="grid-column:1/-1;color:#8a8f9a;padding:2rem;text-align:center">no frames yet — start the capture daemon and come back in a minute.</div>`;
    return;
  }
  for (const it of items) root.appendChild(card(it));
}

async function search(q, mode) {
  const url = `/api/search?q=${encodeURIComponent(q)}&mode=${mode}&limit=80`;
  const res = await fetch(url);
  const data = await res.json();
  render(data);
}

async function openViewer(id) {
  const meta = await (await fetch(`/api/frame/${id}`)).json();
  $("#viewerImg").src = `/api/frame/${id}/image`;
  const titlebits = [meta.app_name, meta.window_title].filter(Boolean).join(" — ");
  const ocr = (meta.ocr_text || "").trim();
  $("#viewerMeta").innerHTML = `
    <div><b>${fmtTime(meta.captured_at)}</b> · ${escapeHtml(titlebits)}</div>
    ${ocr ? `<div style="margin-top:.5rem;white-space:pre-wrap;text-align:left;max-height:30vh;overflow:auto;background:#15171c;border:1px solid #1d2027;border-radius:8px;padding:.6rem">${escapeHtml(ocr)}</div>` : ""}
  `;
  $("#viewer").classList.remove("hidden");
}

async function refreshStats() {
  const s = await (await fetch("/api/stats")).json();
  const total = s.total ?? 0;
  const ocr = s.ocr ?? 0;
  const semantic = s.semantic_enabled ? "semantic ✓" : "semantic ✗ (install [semantic] extra)";
  const paused = s.paused ? " · ⏸ paused" : "";
  const span = s.first && s.last
    ? ` · ${fmtTime(s.first)} → ${fmtTime(s.last)}`
    : "";
  $("#stats").textContent = `${total} frames · ${ocr} OCR'd · ${semantic}${paused}${span}`;
  $("#pauseBtn").textContent = s.paused ? "resume" : "pause";
}

document.addEventListener("DOMContentLoaded", () => {
  load();
  refreshStats();
  setInterval(refreshStats, 5000);

  $("#searchForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const q = $("#q").value.trim();
    if (!q) { load(); return; }
    search(q, $("#mode").value);
  });

  $("#closeViewer").addEventListener("click", () => $("#viewer").classList.add("hidden"));
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") $("#viewer").classList.add("hidden");
  });

  $("#pauseBtn").addEventListener("click", async () => {
    const isPaused = $("#pauseBtn").textContent.trim() === "resume";
    await fetch(isPaused ? "/api/resume" : "/api/pause", { method: "POST" });
    refreshStats();
  });

  $("#purgeBtn").addEventListener("click", async () => {
    const v = prompt("purge frames captured in the last … minutes?", "10");
    if (!v) return;
    const n = parseInt(v, 10);
    if (!n || n < 1) return;
    if (!confirm(`delete the last ${n} minute(s) of frames? this cannot be undone.`)) return;
    const res = await fetch(`/api/purge?minutes=${n}`, { method: "POST" });
    const data = await res.json();
    alert(`removed ${data.deleted_frames} frames`);
    load();
    refreshStats();
  });
});
