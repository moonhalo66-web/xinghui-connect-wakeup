// 星辉的专属小屋 · 前端交互逻辑 (零依赖 ES Module)

const THEME_KEY = "xinghui_house_theme";
const TOKEN_KEY = "xh_call_token";
const POLL_MS = 12000;

function getAuthToken() {
  try {
    const sp = new URLSearchParams(window.location.search || "");
    const q = (sp.get("token") || "").trim();
    if (q) {
      localStorage.setItem(TOKEN_KEY, q);
      return q;
    }
    return (localStorage.getItem(TOKEN_KEY) || "").trim();
  } catch {
    return "";
  }
}

function withToken(url) {
  const tok = getAuthToken();
  if (!tok || !url || url.includes("token=")) return url;
  return url + (url.includes("?") ? "&" : "?") + "token=" + encodeURIComponent(tok);
}

function authHeaders(extra = {}) {
  const tok = getAuthToken();
  return tok ? Object.assign({ "X-XH-Token": tok }, extra) : Object.assign({}, extra);
}

let diaries = [];
let currentDiaryIdx = 0;
let activeTab = "diary";
let affinityData = null;
let affFilter = "all";
let affSort = "desc";
let affQuery = "";

const $ = (id) => document.getElementById(id);

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderInlineMd(line) {
  return escapeHtml(line)
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/`([^`]+)`/g, "<code>$1</code>");
}

function renderMarkdownBody(md) {
  const lines = String(md || "").split(/\r?\n/);
  const html = [];
  let para = [];
  let listType = null;
  let listItems = [];

  const flushPara = () => {
    if (para.length) {
      html.push(`<p>${para.map(renderInlineMd).join("<br />")}</p>`);
      para = [];
    }
  };

  const flushList = () => {
    if (listItems.length) {
      const tag = listType === "ol" ? "ol" : "ul";
      html.push(`<${tag}>${listItems.map((it) => `<li>${renderInlineMd(it)}</li>`).join("")}</${tag}>`);
      listItems = [];
      listType = null;
    }
  };

  for (const raw of lines) {
    const s = raw.trim();
    if (!s) {
      flushPara();
      flushList();
      continue;
    }
    const ulMatch = s.match(/^[-*]\s+(.+)$/);
    const olMatch = s.match(/^\d+\.\s+(.+)$/);
    if (ulMatch) {
      flushPara();
      if (listType && listType !== "ul") flushList();
      listType = "ul";
      listItems.push(ulMatch[1]);
    } else if (olMatch) {
      flushPara();
      if (listType && listType !== "ol") flushList();
      listType = "ol";
      listItems.push(olMatch[1]);
    } else if (/^---+$/.test(s)) {
      flushPara();
      flushList();
      html.push("<hr />");
    } else if (s.startsWith("### ")) {
      flushPara();
      flushList();
      html.push(`<h3>${renderInlineMd(s.slice(4))}</h3>`);
    } else if (s.startsWith("## ")) {
      flushPara();
      flushList();
      html.push(`<h2>${renderInlineMd(s.slice(3))}</h2>`);
    } else if (s.startsWith("> ")) {
      flushPara();
      flushList();
      html.push(`<blockquote>${renderInlineMd(s.slice(2))}</blockquote>`);
    } else {
      flushList();
      para.push(s);
    }
  }
  flushPara();
  flushList();
  return html.join("");
}

function applyTheme(theme) {
  const t = theme === "morning" ? "morning" : "night";
  document.documentElement.setAttribute("data-theme", t);
  localStorage.setItem(THEME_KEY, t);
  $("themeLabel").textContent = t === "night" ? "晨光手账" : "星夜模式";
}

function initTheme() {
  const saved = localStorage.getItem(THEME_KEY) || "night";
  applyTheme(saved);
  $("themeToggle").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme");
    applyTheme(cur === "night" ? "morning" : "night");
  });
}

function switchTab(tab) {
  activeTab = tab;
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    const on = btn.dataset.tab === tab;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-selected", on ? "true" : "false");
  });
  $("panelDiary").classList.toggle("active", tab === "diary");
  $("panelFootprints").classList.toggle("active", tab === "footprints");
  $("panelAffinity").classList.toggle("active", tab === "affinity");
  if ($("panelControl")) $("panelControl").classList.toggle("active", tab === "control");
  if ($("panelVault")) $("panelVault").classList.toggle("active", tab === "vault");
  $("diaryNavHint").style.visibility = tab === "diary" ? "visible" : "hidden";
  if (tab === "footprints") {
    fetchFootprints();
  } else if (tab === "affinity") {
    fetchAffinity();
  } else if (tab === "control") {
    fetchControlOverview();
  } else if (tab === "vault") {
    fetchVault();
  }
}

function renderState(st) {
  $("headerDate").textContent = `${st.date} · ${st.weekday}`;
  $("syncTime").textContent = st.updated_at || "--:--";
  $("phaseTag").textContent = st.phase || "日常节律";
  $("moodLabel").textContent = st.mood_label || "平平淡淡";
  $("bubbleText").textContent = st.bubble_quote || "安安静静陪伴中。";

  const ed = st.energy_detail || {};
  const eVal = ed.value ?? st.energy ?? 85;
  const eCap = ed.cap ?? st.energy_cap ?? 100;
  const ePct = ed.percent ?? Math.max(0, Math.min(100, Math.round((eVal / Math.max(1, eCap)) * 100)));
  const eTone = ed.tone || (ePct >= 80 ? "high" : ePct >= 55 ? "good" : ePct >= 35 ? "mid" : "low");

  const ring = $("avatarRing");
  if (ePct < 25) {
    ring.dataset.moodTone = "sleepy";
  } else if (st.mood < 50 || st.anxiety >= 55) {
    ring.dataset.moodTone = "quiet";
  } else if (st.mood >= 82) {
    ring.dataset.moodTone = "happy";
  } else {
    ring.dataset.moodTone = "calm";
  }

  const wDesc = st.weather?.desc;
  $("weatherText").textContent = wDesc ? `${st.weather.city} · ${wDesc}` : `${st.weather?.city || "本地"} · 暂无缓存`;

  const g = st.greetings || {};
  if (g.night_done) {
    $("greetText").textContent = "今日早晚安已完成";
  } else if (g.morning_done) {
    $("greetText").textContent = "已道早安 · 晚安待机";
  } else {
    $("greetText").textContent = "早晚安守护中";
  }

  const echoBox = $("echoBox");
  const echoText = (st.overnight_echo || "").trim();
  if (echoBox) {
    echoBox.classList.toggle("hidden", !echoText);
    if (echoText) $("echoText").textContent = echoText;
  }

  $("valEnergy").textContent = `${eVal} / ${eCap}`;
  const barEnergy = $("barEnergy");
  if (barEnergy) {
    barEnergy.style.width = `${Math.max(0, Math.min(100, ePct))}%`;
    barEnergy.dataset.tone = eTone;
  }
  const capBadge = $("energyCapBadge");
  if (capBadge) {
    const reason = (ed.cap_reason || "").trim();
    capBadge.classList.toggle("hidden", !reason);
    if (reason) {
      capBadge.textContent = reason;
      capBadge.dataset.boost = eCap > (ed.base_cap || 100) ? "up" : "down";
    }
  }
  $("descEnergy").textContent = ed.desc || `${ed.label || "状态在线"}`;

  $("valMood").textContent = `${st.mood} / 100`;
  $("valAnxiety").textContent = `${st.anxiety} / 100`;
  $("valLoneliness").textContent = `${st.loneliness} / 100`;

  $("barMood").style.width = `${Math.max(0, Math.min(100, st.mood))}%`;
  $("barAnxiety").style.width = `${Math.max(0, Math.min(100, st.anxiety))}%`;
  $("barLoneliness").style.width = `${Math.max(0, Math.min(100, st.loneliness))}%`;

  $("descMood").textContent = st.vital_desc?.mood || "";
  $("descAnxiety").textContent = st.vital_desc?.anxiety || "";
  $("descLoneliness").textContent = st.vital_desc?.loneliness || "";

  const worries = Array.isArray(st.worries) ? st.worries.filter((w) => w && (w.text || "").trim()) : [];
  const worriesCard = $("worriesCard");
  const worriesList = $("worriesList");
  if (worriesCard && worriesList) {
    worriesCard.classList.toggle("hidden", !worries.length);
    if (worries.length) {
      worriesList.innerHTML = worries
        .slice()
        .reverse()
        .map(
          (w) =>
            `<li><span class="worry-text">${escapeHtml(w.text)}</span>${
              w.date ? `<span class="worry-date">${escapeHtml(w.date)}</span>` : ""
            }</li>`
        )
        .join("");
    }
  }

  const svcs = st.services || {};
  $("svcGuardian").classList.toggle("online", !!svcs.guardian);
  $("svcQqBot").classList.toggle("online", !!svcs.qq_bot);
  $("svcPet").classList.toggle("online", !!svcs.pet);
}

function renderDiaryAt(idx) {
  const sheet = $("journalSheet");
  const timeline = $("diaryTimeline");

  if (!diaries.length) {
    $("diaryCounter").textContent = "0 / 0";
    $("prevDiaryBtn").disabled = true;
    $("nextDiaryBtn").disabled = true;
    timeline.innerHTML = "";
    sheet.innerHTML = `
      <div class="empty-state">
        <p>手账本还空着呢，等今晚 23:15 以后星辉写下第一篇睡前日记吧。</p>
      </div>`;
    return;
  }

  currentDiaryIdx = Math.max(0, Math.min(diaries.length - 1, idx));
  const item = diaries[currentDiaryIdx];

  $("diaryCounter").textContent = `${currentDiaryIdx + 1} / ${diaries.length}`;
  $("prevDiaryBtn").disabled = currentDiaryIdx <= 0;
  $("nextDiaryBtn").disabled = currentDiaryIdx >= diaries.length - 1;

  timeline.querySelectorAll(".date-chip").forEach((chip, i) => {
    const active = i === currentDiaryIdx;
    chip.classList.toggle("active", active);
    if (active) {
      chip.scrollIntoView({ behavior: "smooth", block: "nearest", inline: "center" });
    }
  });

  const metaHtml = item.meta
    ? `<div class="journal-meta-quote">${escapeHtml(item.meta)}</div>`
    : "";

  sheet.innerHTML = `
    <div class="journal-content">
      <div class="journal-stamp">
        <h2 class="journal-title">${escapeHtml(item.pretty_date)} · 星辉小日记</h2>
        <span class="journal-weekday">${escapeHtml(item.date)} ${escapeHtml(item.weekday)}</span>
      </div>
      ${metaHtml}
      <div class="journal-body">${renderMarkdownBody(item.body)}</div>
      <div class="journal-footer-hint">
        <span>本地手账 · data/diary/${escapeHtml(item.date)}.md</span>
        <span>使用键盘 ← / → 键翻篇</span>
      </div>
    </div>`;
}

function renderTimeline() {
  const timeline = $("diaryTimeline");
  timeline.innerHTML = diaries
    .map(
      (d, idx) => `
      <button class="date-chip ${idx === currentDiaryIdx ? "active" : ""}" data-idx="${idx}" type="button">
        <span>${escapeHtml(d.pretty_date)}</span>
        <span class="chip-wk">${escapeHtml(d.weekday)}</span>
      </button>`
    )
    .join("");

  timeline.querySelectorAll(".date-chip").forEach((btn) => {
    btn.addEventListener("click", () => renderDiaryAt(Number(btn.dataset.idx)));
  });
}

function renderMoodChart(curve) {
  const wrap = $("moodChartWrap");
  if (!wrap) return;
  if (!curve || curve.length < 2) {
    wrap.innerHTML = `<div class="mood-chart-empty">今天的情绪采样点还不多，晚点再来看折线起伏吧。</div>`;
    return;
  }

  const W = 640;
  const H = 150;
  const padL = 32;
  const padR = 18;
  const padT = 18;
  const padB = 26;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  const vals = curve.map((c) => c.mood);
  const minV = Math.max(0, Math.min(...vals) - 8);
  const maxV = Math.min(100, Math.max(...vals) + 6);
  const spanV = Math.max(10, maxV - minV);

  const pts = curve.map((c, i) => {
    const x = padL + (curve.length === 1 ? plotW / 2 : (i / (curve.length - 1)) * plotW);
    const y = padT + plotH - ((c.mood - minV) / spanV) * plotH;
    return { x, y, ...c };
  });

  const lineD = pts.map((p, i) => `${i === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
  const areaD = `${lineD} L${pts[pts.length - 1].x.toFixed(1)},${(padT + plotH).toFixed(1)} L${pts[0].x.toFixed(1)},${(padT + plotH).toFixed(1)} Z`;

  const labelIdx = new Set([0, Math.floor((pts.length - 1) / 2), pts.length - 1]);
  const xLabels = pts
    .filter((_, i) => labelIdx.has(i))
    .map((p) => `<text x="${p.x.toFixed(1)}" y="${H - 6}" text-anchor="middle">${escapeHtml(p.time)}</text>`)
    .join("");

  const dots = pts
    .map(
      (p, i) =>
        `<circle class="mood-dot-pt" data-idx="${i}" cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="3.6" fill="var(--card-bg)" stroke="var(--accent)" stroke-width="1.9"><title>${escapeHtml(p.time)} · 心情 ${p.mood}/100&#10;${escapeHtml(p.note)}</title></circle>`
    )
    .join("");

  wrap.innerHTML = `
    <svg class="mood-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="今日心情起伏曲线">
      <defs>
        <linearGradient id="moodAreaGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="var(--accent)" stop-opacity="0.22" />
          <stop offset="100%" stop-color="var(--accent)" stop-opacity="0.01" />
        </linearGradient>
      </defs>
      <line x1="${padL}" y1="${padT}" x2="${W - padR}" y2="${padT}" stroke="var(--divider)" stroke-dasharray="3 4" />
      <line x1="${padL}" y1="${padT + plotH}" x2="${W - padR}" y2="${padT + plotH}" stroke="var(--divider)" />
      <text x="${padL - 6}" y="${padT + 4}" text-anchor="end">${Math.round(maxV)}</text>
      <text x="${padL - 6}" y="${padT + plotH + 3}" text-anchor="end">${Math.round(minV)}</text>
      <path d="${areaD}" fill="url(#moodAreaGrad)" />
      <path d="${lineD}" fill="none" stroke="var(--accent)" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
      ${dots}
      ${xLabels}
    </svg>`;

  const hoverEl = $("moodChartHover");
  if (hoverEl) {
    const latest = pts[pts.length - 1];
    const defaultText = latest ? `最新 ${latest.time} · 心情 ${latest.mood}/100` : "悬停节点查看详情";
    hoverEl.textContent = defaultText;
    wrap.querySelectorAll(".mood-dot-pt").forEach((el) => {
      const p = pts[Number(el.dataset.idx)];
      if (!p) return;
      el.addEventListener("mouseenter", () => {
        el.setAttribute("r", "5.2");
        const cleanNote = String(p.note || "").replace(/^\[\d{2}:\d{2}\]\s*/, "").slice(0, 34);
        hoverEl.textContent = `${p.time} · ${p.mood}/100 · ${cleanNote}`;
      });
      el.addEventListener("mouseleave", () => {
        el.setAttribute("r", "3.6");
        hoverEl.textContent = defaultText;
      });
    });
  }
}

function renderEnergyLedger(ed) {
  const box = $("energyLedger");
  if (!box) return;
  const info = ed || {};
  const costs = Array.isArray(info.cost_table) ? info.cost_table : [];
  const events = Array.isArray(info.recent_events) ? info.recent_events : [];

  const costChipsHtml = costs
    .map(
      (c) =>
        `<span class="cost-chip"><span>${escapeHtml(c.label)}</span><b>-${Number(c.cost)}</b></span>`
    )
    .join("");

  const eventsHtml = events.length
    ? `<ul class="energy-events-list">${events
        .map(
          (ev) =>
            `<li><span class="ev-time">${escapeHtml(ev.time || "--:--")}</span><span class="ev-label">${escapeHtml(ev.label)}</span><span class="ev-cost">${ev.cost > 0 ? `-${ev.cost}` : "免扣"}</span></li>`
        )
        .join("")}</ul>`
    : `<div class="energy-events-empty">最近几小时都在轻松摸鱼，没怎么掉电。</div>`;

  box.innerHTML = `
    <div class="energy-ledger-top">
      <div class="energy-stat-pill">当前电量 <strong>${info.value ?? "--"} / ${info.cap ?? 100}</strong>（${escapeHtml(info.label || "元气充沛")}）</div>
      <div class="energy-stat-pill">${escapeHtml(info.rate_mode || "常规回血")}${info.rate_per_min ? ` · +${info.rate_per_min}/分` : ""}</div>
    </div>
    <div class="cost-grid">${costChipsHtml}</div>
    <div class="energy-events-wrap">
      <div class="fp-tile-label">近 6 小时耗电记录</div>
      ${eventsHtml}
    </div>`;
}

function renderFootprints(fp) {
  renderEnergyLedger(fp.energy_detail || {});
  renderMoodChart(fp.mood_curve || []);
  const qd = fp.qzone_daily || {};
  const qw = fp.qzone_watch || {};
  const qzBox = $("qzoneSummary");
  qzBox.innerHTML = `
    <div class="fp-tile">
      <div class="fp-tile-label">今日空间营业</div>
      <div class="fp-tile-val">${
        qd.last_posted_date
          ? `最近发布日期：${escapeHtml(qd.last_posted_date)}`
          : qd.plan_time
          ? `今日计划营业：${escapeHtml(qd.plan_time)}`
          : "今日暂未排期"
      }</div>
    </div>
    <div class="fp-tile">
      <div class="fp-tile-label">双向巡检主人空间</div>
      <div class="fp-tile-val">${
        qw.last_check
          ? `上次巡检 ${escapeHtml(qw.last_check)}${qw.next_check ? ` · 下次约 ${escapeHtml(qw.next_check)}` : ""}`
          : "等待首次空间巡检"
      }</div>
    </div>
    <div class="fp-tile">
      <div class="fp-tile-label">最近看到的主人动态</div>
      <div class="fp-tile-val">${
        qw.last_seen_preview ? escapeHtml(qw.last_seen_preview) : "还没有记录到新的动态摘要"
      }</div>
    </div>`;

  const triggers = Array.isArray(fp.triggers) ? fp.triggers : [];
  const triggersCard = $("triggersCard");
  const triggersList = $("triggersList");
  if (triggersCard && triggersList) {
    triggersCard.classList.toggle("hidden", !triggers.length);
    if (triggers.length) {
      triggersList.innerHTML = triggers
        .map(
          (t) =>
            `<li class="trigger-item" data-kind="${escapeHtml(t.kind || "warm")}"><span class="trigger-time">${escapeHtml(t.time || "")}</span><span class="trigger-who">${escapeHtml(t.who || "")}</span><span class="trigger-what">${escapeHtml(t.what || "")}</span></li>`
        )
        .join("");
    }
  }

  const notes = fp.mood_notes || [];
  const list = $("moodNotesList");
  if (!notes.length) {
    list.innerHTML = `<li>今天还没有新的情绪波动记录，一切风平浪静。</li>`;
  } else {
    list.innerHTML = notes.map((n) => `<li>${escapeHtml(n)}</li>`).join("");
  }
}

async function fetchState() {
  try {
    const res = await fetch("/api/state", { cache: "no-store" });
    if (res.ok) renderState(await res.json());
  } catch (_) {}
}

async function fetchDiaries() {
  try {
    const res = await fetch("/api/diaries", { cache: "no-store" });
    if (!res.ok) return;
    const data = await res.json();
    diaries = data.diaries || [];
    renderTimeline();
    renderDiaryAt(0);
  } catch (_) {}
}

async function fetchFootprints() {
  try {
    const res = await fetch("/api/footprints", { cache: "no-store" });
    if (res.ok) renderFootprints(await res.json());
  } catch (_) {}
}

function renderAffinity() {
  if (!affinityData) return;
  const owner = affinityData.owner || {};
  const sum = affinityData.summary || {};

  const ownerUid = String(owner.uid || "");
  const avVer = affinityData.avatar_ver ? `?v=${encodeURIComponent(String(affinityData.avatar_ver))}` : "";
  $("ownerBondCard").innerHTML = `
    <div class="owner-bond-head">
      <div class="owner-bond-title">
        <span class="owner-seal">主<img class="seal-avatar" src="/api/qq-avatar/${encodeURIComponent(ownerUid)}${avVer}" alt="" loading="lazy" onerror="this.remove()" /></span>
        <div>
          <div class="owner-name">${escapeHtml(owner.nickname || "Owner")}</div>
          <div class="bond-uid">QQ ${escapeHtml(ownerUid)}</div>
        </div>
        <span class="owner-badge">${escapeHtml(owner.tier || "唯一主人")}</span>
      </div>
      <div class="owner-score">100 / 100</div>
    </div>
    <div class="bar-track"><div class="bar-fill bar-anxiety" style="width: 100%"></div></div>
    <p class="owner-bond-note">${escapeHtml(owner.note || "")}</p>`;

  $("affSummaryLine").textContent =
    `共记下 ${sum.total || 0} 位群友 · 今日有变动 ${sum.today_changed || 0} 人 · 偏喜欢 ${sum.liked || 0} 人 · 小黑本 ${sum.blacklist || 0} 人`;

  let list = (affinityData.members || []).slice();
  if (affFilter === "changed") {
    list = list.filter((m) => m.has_custom_score || m.today_delta !== 0 || m.traits || (m.interactions || 0) > 0);
  } else if (affFilter === "liked") {
    list = list.filter((m) => m.affinity >= 55);
  } else if (affFilter === "blacklist") {
    list = list.filter((m) => m.affinity < 40);
  }

  const q = affQuery.trim().toLowerCase();
  if (q) {
    list = list.filter(
      (m) =>
        m.nickname.toLowerCase().includes(q) ||
        m.uid.includes(q) ||
        m.note.toLowerCase().includes(q) ||
        (m.stage || "").toLowerCase().includes(q)
    );
  }

  if (affSort === "asc") {
    list.sort((a, b) => a.affinity - b.affinity);
  } else if (affSort === "today") {
    list.sort((a, b) => Math.abs(b.today_delta) - Math.abs(a.today_delta) || b.affinity - a.affinity);
  } else {
    list.sort((a, b) => b.affinity - a.affinity || (b.traits ? 1 : 0) - (a.traits ? 1 : 0));
  }

  const grid = $("affinityGrid");
  if (!list.length) {
    grid.innerHTML = `<div class="card empty-state" style="grid-column: 1 / -1;">这个分类下还没有对应的群友记录呢。</div>`;
    return;
  }

  grid.innerHTML = list
    .map((m) => {
      const ch = Array.from(m.nickname.replace(/^[\d\s]+/, "") || m.nickname)[0] || "友";
      const deltaHtml =
        m.today_delta > 0
          ? `<span class="bond-delta up">+${m.today_delta}</span>`
          : m.today_delta < 0
          ? `<span class="bond-delta down">${m.today_delta}</span>`
          : "";
      const stageText = m.stage || "初识";
      const turns = Number(m.interactions || 0);
      const aiBadge = m.is_ai ? `<span class="bond-ai-tag">AI</span>` : "";
      const stageBadge = `<span class="bond-stage-tag">${escapeHtml(stageText)}${turns > 0 ? ` · ${turns}轮` : ""}</span>`;
      const logs = Array.isArray(m.impression_log) ? m.impression_log : [];
      const historyHtml =
        logs.length >= 2
          ? `<details class="bond-history">
              <summary>印象演变 (${logs.length})</summary>
              <ul class="bond-history-list">
                ${logs
                  .slice()
                  .reverse()
                  .map(
                    (it) =>
                      `<li><span class="bh-meta">${escapeHtml((it.date || "").slice(5))} · 第${Number(it.turn || 1)}轮</span>${escapeHtml(it.note || "")}</li>`
                  )
                  .join("")}
              </ul>
            </details>`
          : "";
      return `
        <article class="bond-card">
          <div class="bond-card-top">
            <div class="bond-user">
              <span class="bond-seal" data-tone="${escapeHtml(m.tone)}">${escapeHtml(ch)}<img class="seal-avatar" src="/api/qq-avatar/${encodeURIComponent(m.uid)}${avVer}" alt="" loading="lazy" onerror="this.remove()" /></span>
              <div class="bond-name-wrap">
                <div class="bond-name-row">
                  <div class="bond-name" title="${escapeHtml(m.nickname)}">${escapeHtml(m.nickname)}</div>
                  ${aiBadge}${stageBadge}
                </div>
                <div class="bond-uid">${escapeHtml(m.uid)}${m.aff_date ? ` · ${escapeHtml(m.aff_date.slice(5))}` : ""}</div>
              </div>
            </div>
            <div class="bond-score-wrap">
              <div class="bond-score-num">${m.affinity}${deltaHtml}</div>
              <div class="bond-tier">${escapeHtml(m.tier)}</div>
            </div>
          </div>
          <div class="bar-track"><div class="bond-bar-fill" data-tone="${escapeHtml(m.tone)}" style="width: ${m.affinity}%"></div></div>
          <p class="bond-note">${escapeHtml(m.note)}</p>
          ${historyHtml}
        </article>`;
    })
    .join("");
}

async function fetchAffinity(forceSync = false) {
  try {
    const url = forceSync ? "/api/affinity?sync=1" : "/api/affinity";
    const res = await fetch(url, { cache: "no-store" });
    if (res.ok) {
      affinityData = await res.json();
      renderAffinity();
      return affinityData;
    }
  } catch (_) {}
  return null;
}

function bindEvents() {
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });
  $("prevDiaryBtn").addEventListener("click", () => renderDiaryAt(currentDiaryIdx - 1));
  $("nextDiaryBtn").addEventListener("click", () => renderDiaryAt(currentDiaryIdx + 1));

  document.querySelectorAll("#affFilters .filter-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      affFilter = btn.dataset.filter;
      document.querySelectorAll("#affFilters .filter-pill").forEach((b) => b.classList.toggle("active", b === btn));
      renderAffinity();
    });
  });
  $("affSearch").addEventListener("input", (e) => {
    affQuery = e.target.value || "";
    renderAffinity();
  });
  $("affSort").addEventListener("change", (e) => {
    affSort = e.target.value || "desc";
    renderAffinity();
  });
  const syncBtn = $("affSyncBtn");
  if (syncBtn) {
    syncBtn.addEventListener("click", async () => {
      const label = syncBtn.querySelector("span");
      syncBtn.disabled = true;
      if (label) label.textContent = "同步中…";
      const data = await fetchAffinity(true);
      const updated = data?.sync?.updated || 0;
      if (label) label.textContent = updated > 0 ? `更新 ${updated} 人·头像已刷` : "名片头像已刷新";
      setTimeout(() => {
        if (label) label.textContent = "同步名片";
        syncBtn.disabled = false;
      }, 1800);
    });
  }

  const refreshBtn = $("refreshBtn");
  if (refreshBtn) {
    refreshBtn.addEventListener("click", async () => {
      refreshBtn.classList.add("spinning");
      refreshBtn.disabled = true;
      const tasks = [fetchState()];
      if (activeTab === "footprints") tasks.push(fetchFootprints());
      else if (activeTab === "affinity") tasks.push(fetchAffinity());
      else if (activeTab === "diary") tasks.push(fetchDiaries());
      await Promise.all(tasks);
      setTimeout(() => {
        refreshBtn.classList.remove("spinning");
        refreshBtn.disabled = false;
      }, 420);
    });
  }

  const timeline = $("diaryTimeline");
  if (timeline) {
    timeline.addEventListener(
      "wheel",
      (e) => {
        if (Math.abs(e.deltaY) > Math.abs(e.deltaX)) {
          timeline.scrollLeft += e.deltaY;
          e.preventDefault();
        }
      },
      { passive: false }
    );
  }

  window.addEventListener("keydown", (e) => {
    if (activeTab !== "diary" || !diaries.length) return;
    if (e.key === "ArrowLeft" && currentDiaryIdx > 0) {
      renderDiaryAt(currentDiaryIdx - 1);
    } else if (e.key === "ArrowRight" && currentDiaryIdx < diaries.length - 1) {
      renderDiaryAt(currentDiaryIdx + 1);
    }
  });
}

async function postJson(url, payload) {
  const res = await fetch(withToken(url), {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(payload || {}),
  });
  return res.json();
}

let vaultCache = null;

async function fetchControlOverview() {
  try {
    const res = await fetch("/api/control/overview", { cache: "no-store" });
    if (!res.ok) return;
    const d = await res.json();

    const svcBox = $("svcMatrix");
    if (svcBox) {
      svcBox.innerHTML = (d.services || []).map((s) => `
        <div class="svc-row">
          <div class="svc-row-left">
            <span class="svc-badge ${s.alive ? "on" : ""}"></span>
            <span>${escapeHtml(s.label)}${s.port ? ` <small style="opacity:.6">:${s.port}</small>` : ""}</span>
          </div>
          ${s.restartable ? `<button class="mini-btn" data-restart="${escapeHtml(s.key)}" type="button">重启</button>` : `<span style="font-size:11px;opacity:.65">${s.alive ? "在线" : "离线"}</span>`}
        </div>
      `).join("");
      svcBox.querySelectorAll("[data-restart]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          btn.disabled = true;
          const r = await postJson("/api/control/service-restart", { service: btn.dataset.restart });
          if ($("ctrlToast")) $("ctrlToast").textContent = r.ok ? `已触发 ${btn.dataset.restart} 平滑重启~` : `重启失败: ${r.error || ""}`;
          setTimeout(() => { btn.disabled = false; fetchControlOverview(); }, 1800);
        });
      });
    }

    const teleBox = $("telemetryBox");
    if (teleBox) {
      const g = d.gpu || {};
      const sys = d.system || {};
      teleBox.innerHTML = `
        <div class="tele-box"><div class="tele-label">GPU 显存</div><div class="tele-val">${g.available ? `${g.vram_used_mb} / ${g.vram_total_mb} MB (${g.vram_pct}%)` : "无 GPU"}</div></div>
        <div class="tele-box"><div class="tele-label">GPU 利用率 / 温度</div><div class="tele-val">${g.available ? `${g.gpu_util_pct}% · ${g.temp_c}°C` : "--"}</div></div>
        <div class="tele-box"><div class="tele-label">CPU / 内存</div><div class="tele-val">${sys.cpu_pct ?? 0}% · ${sys.ram_used_gb ?? 0}/${sys.ram_total_gb ?? 0}GB</div></div>
        <div class="tele-box"><div class="tele-label">D 盘可用空间</div><div class="tele-val">${sys.disk_d_free_gb ?? 0} GB (已用 ${sys.disk_d_pct ?? 0}%)</div></div>
      `;
    }

    const tokBox = $("tokenList");
    if (tokBox) {
      tokBox.innerHTML = (d.sessions || []).map((s) => `
        <div class="token-item">
          <div class="token-head"><span>${escapeHtml(s.route)} <small style="opacity:.6">(${escapeHtml(s.model || "")})</small></span><span>${(s.tokens || 0).toLocaleString()} / ${Math.round((s.threshold || 100000) / 1000)}k</span></div>
          <div class="bar-track"><div class="bar-fill bar-mood" style="width:${Math.min(100, s.pct || 0)}%"></div></div>
        </div>
      `).join("");
    }

    if ($("ctrlVoiceEngine") && d.voice) $("ctrlVoiceEngine").value = d.voice.engine || "cosyvoice";
    if ($("ctrlVoiceSpeaker") && d.voice) $("ctrlVoiceSpeaker").value = d.voice.speaker || "eshili";
    if ($("ctrlBrainTarget") && d.brain) $("ctrlBrainTarget").value = d.brain.target === "claude" ? "anthropic" : d.brain.target || "default";

    const remList = $("remList");
    if (remList) {
      const items = d.reminders || [];
      remList.innerHTML = items.length ? items.map((r) => `
        <li class="rem-item">
          <span><strong>${escapeHtml(r.at_text)}</strong> ${r.repeat && r.repeat !== "none" ? `[${escapeHtml(r.repeat)}]` : ""} ${r.tts ? "🔊" : ""} ${escapeHtml(r.text)}</span>
          <button class="mini-btn danger" data-del-rem="${r.id}" type="button">删</button>
        </li>
      `).join("") : `<li class="rem-item" style="opacity:.6">暂无待触发提醒</li>`;
      remList.querySelectorAll("[data-del-rem]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await postJson("/api/control/reminder", { op: "del", id: Number(btn.dataset.delRem) });
          fetchControlOverview();
        });
      });
    }
  } catch {}
}

function renderVaultFiltered() {
  if (!vaultCache) return;
  const mq = ($("memeSearch")?.value || "").trim().toLowerCase();
  const hq = ($("hotMemeSearch")?.value || "").trim().toLowerCase();
  const memes = (vaultCache.memes || []).filter((m) => !mq || (m.tags || []).join(" ").toLowerCase().includes(mq) || (m.desc || "").toLowerCase().includes(mq));
  const hots = (vaultCache.hot_memes || []).filter((h) => !hq || (h.name || "").toLowerCase().includes(hq) || (h.meaning || "").toLowerCase().includes(hq) || (h.keywords || []).join(" ").toLowerCase().includes(hq));

  if ($("memeCount")) $("memeCount").textContent = String(memes.length);
  if ($("hotMemeCount")) $("hotMemeCount").textContent = String(hots.length);

  const mg = $("memeGrid");
  if (mg) {
    mg.innerHTML = memes.length ? memes.map((m) => `
      <div class="meme-card">
        <img src="${escapeHtml(m.url)}" loading="lazy" alt="${escapeHtml(m.desc)}" />
        <div class="meme-tags" title="${escapeHtml((m.tags || []).join(", "))}">${escapeHtml((m.tags || []).join(" · ") || "表情包")}</div>
        <button class="mini-btn danger" data-del-meme="${escapeHtml(m.id)}" type="button">移出</button>
      </div>
    `).join("") : `<p style="opacity:.6;font-size:12px;">暂无匹配表情包</p>`;
    mg.querySelectorAll("[data-del-meme]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await postJson("/api/control/meme-delete", { id: btn.dataset.delMeme });
        fetchVault();
      });
    });
  }

  const hl = $("hotMemeList");
  if (hl) {
    hl.innerHTML = hots.slice(0, 60).map((h) => `
      <div class="hot-meme-card">
        <div class="hot-meme-title">${escapeHtml(h.name)}</div>
        <div style="opacity:.85">${escapeHtml(h.meaning)}</div>
      </div>
    `).join("");
  }
}

async function fetchVault() {
  try {
    const res = await fetch("/api/vault", { cache: "no-store" });
    if (!res.ok) return;
    vaultCache = await res.json();
    renderVaultFiltered();
  } catch {}
}

function bindControlEvents() {
  document.querySelectorAll("#interactBar .interact-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        const res = await postJson("/api/interact", { action: btn.dataset.act });
        if (res.ok) {
          if (res.state) renderState(res.state);
          if (res.quote && $("bubbleText")) $("bubbleText").textContent = res.quote;
        }
      } finally {
        setTimeout(() => { btn.disabled = false; }, 600);
      }
    });
  });

  $("btnSaveVoice")?.addEventListener("click", async () => {
    const r = await postJson("/api/control/voice", {
      engine: $("ctrlVoiceEngine").value,
      speaker: $("ctrlVoiceSpeaker").value,
    });
    if ($("ctrlToast")) $("ctrlToast").textContent = r.ok ? `已切换为 ${r.engine} / ${r.speaker}（守护进程将自动互斥调优显存）` : `失败: ${r.error}`;
  });

  $("btnTestVoice")?.addEventListener("click", async () => {
    const btn = $("btnTestVoice");
    btn.disabled = true;
    btn.textContent = "合成中…";
    try {
      const r = await postJson("/api/control/voice-test", { text: $("voiceTestInput").value, style: "playful" });
      if (r.ok && r.url && $("voicePreviewAudio")) {
        const a = $("voicePreviewAudio");
        a.src = r.url;
        a.classList.remove("hidden");
        a.play().catch(() => {});
        if ($("ctrlToast")) $("ctrlToast").textContent = "试听合成成功！";
      } else if ($("ctrlToast")) {
        $("ctrlToast").textContent = `试听失败: ${r.error || ""}`;
      }
    } finally {
      btn.disabled = false;
      btn.textContent = "现场试听";
    }
  });

  $("btnSaveBrain")?.addEventListener("click", async () => {
    const r = await postJson("/api/control/brain", { target: $("ctrlBrainTarget").value });
    if ($("ctrlToast")) $("ctrlToast").textContent = r.ok ? `QQ 接管大脑已切至 ${r.target}` : `失败: ${r.error}`;
  });

  $("btnHousekeep")?.addEventListener("click", async () => {
    const btn = $("btnHousekeep");
    btn.disabled = true;
    btn.textContent = "清理中…";
    try {
      const r = await postJson("/api/control/housekeep", {});
      if (r.ok && $("ctrlToast")) {
        const x = r.result || {};
        $("ctrlToast").textContent = `清理完成：语音-${x.cache_freed_mb || 0}MB | 媒体-${x.media_freed_mb || 0}MB | 浏览器缓存-${x.chrome_freed_mb || 0}MB`;
      }
      fetchControlOverview();
    } finally {
      btn.disabled = false;
      btn.textContent = "一键大扫除";
    }
  });

  $("btnAddRem")?.addEventListener("click", async () => {
    const at = $("remAt").value.trim();
    const text = $("remText").value.trim();
    if (!at || !text) return;
    const r = await postJson("/api/control/reminder", {
      op: "add",
      at,
      text,
      repeat: $("remRepeat").value,
      tts: $("remTts").checked,
    });
    if (r.ok) {
      $("remText").value = "";
      if ($("ctrlToast")) $("ctrlToast").textContent = `已添加提醒: ${r.item?.at_text}`;
      fetchControlOverview();
    } else if ($("ctrlToast")) {
      $("ctrlToast").textContent = "时间格式无效或已经过去啦";
    }
  });

  $("memeSearch")?.addEventListener("input", renderVaultFiltered);
  $("hotMemeSearch")?.addEventListener("input", renderVaultFiltered);
}


async function boot() {
  initTheme();
  bindEvents();
  bindControlEvents();
  const initialHash = (window.location.hash || "").replace("#", "").trim();
  if (["diary", "footprints", "affinity", "control", "vault"].includes(initialHash)) {
    switchTab(initialHash);
  }
  await Promise.all([fetchState(), fetchDiaries(), fetchFootprints(), fetchAffinity()]);
  setInterval(() => {
    fetchState();
    if (activeTab === "footprints") fetchFootprints();
    else if (activeTab === "affinity") fetchAffinity();
    else if (activeTab === "control") fetchControlOverview();
  }, POLL_MS);
}

boot();
