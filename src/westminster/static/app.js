// Westminster — Apple-Inspired Immersive Chamber & Chat Bubbles UI (v3)
// Pure static frontend — zero disruption to running backend or agents.

const THEME_KEY = "westminster.theme.v1";
const AVATAR_KEY = "westminster.avatars.v1";
const NICKNAME_KEY = "westminster.nicknames.v1";

const PRESET_EMOJIS = [
  "👑", "🎯", "💻", "🎨", "🔍", "🏗️", "✍️", "📖",
  "🧭", "🔬", "📊", "🛡️", "⚖️", "🦉", "🦊", "🦁",
  "🤖", "🌟", "⚡", "🧠", "🚀", "🎭", "♟️", "🏛️",
];

const RING_COLORS = [
  { name: "Apple 蓝", hex: "#0071e3" },
  { name: "星云靛", hex: "#5856d6" },
  { name: "翡翠绿", hex: "#34c759" },
  { name: "议会金", hex: "#ff9f0a" },
  { name: "绯红玫", hex: "#ff2d55" },
  { name: "天穹青", hex: "#32ade6" },
  { name: "紫罗兰", hex: "#af52de" },
  { name: "青松绿", hex: "#00c7be" },
];

const state = {
  overview: { jobs: [], meetings: [], data_dir: "" },
  selectedMeetingId: new URLSearchParams(location.search).get("meeting") || null,
  meetingView: null,
  statusFilter: "all",
  searchText: "",
  eventFilter: "all",
  seatFilter: null,
  hoveredSeatName: null,
  composerMode: "human",
  selectedTargets: new Set(),
  expandedEvents: new Set(),
  showAllSecondary: false,
  agendaOpen: false,
  arcVisible: true,
  inspectorOpen: false,
  activeInspectorTab: "seats",
  selectedDrawerSeatId: null,
  eventSource: null,
  avatars: loadAvatarStore(),
  nicknames: loadNicknameStore(),
};

const $ = (sel) => document.querySelector(sel);

// ---------- Theme & Persistent Avatars ----------

function loadAvatarStore() {
  try {
    const raw = localStorage.getItem(AVATAR_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      return {
        bySeatId: parsed.bySeatId || {},
        byName: parsed.byName || {},
      };
    }
  } catch (_) {}
  return { bySeatId: {}, byName: {} };
}

function saveAvatarStore() {
  try {
    localStorage.setItem(AVATAR_KEY, JSON.stringify(state.avatars));
  } catch (_) {
    toast("本地存储空间不足，无法保存头像", true);
  }
}

function loadNicknameStore() {
  try {
    const raw = localStorage.getItem(NICKNAME_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : {};
    }
  } catch (_) {}
  return {};
}

function saveNicknameStore() {
  try {
    localStorage.setItem(NICKNAME_KEY, JSON.stringify(state.nicknames));
  } catch (_) {
    toast("无法保存自定义名称", true);
  }
}

function getSeatCustomName(seat) {
  if (!seat || !seat.seat_id) return "";
  return String(state.nicknames[seat.seat_id] || "").trim();
}

function getSeatDisplayName(seat, fallbackName = "") {
  const custom = getSeatCustomName(seat);
  if (custom) return custom;
  return seat ? seat.name : String(fallbackName || "");
}

function setSeatCustomName(seat, newName) {
  if (!seat || !seat.seat_id) return;
  const cleaned = String(newName || "").trim();
  if (!cleaned || cleaned === seat.name) {
    delete state.nicknames[seat.seat_id];
    saveNicknameStore();
    toast(`已恢复默认职务名「${seat.name}」`);
  } else {
    state.nicknames[seat.seat_id] = cleaned;
    saveNicknameStore();
    toast(`已将「${seat.name}」显示名改为「${cleaned}」`);
  }
}

function startInlineSeatRename(nameEl, seat) {
  if (!seat || !seat.seat_id || nameEl.dataset.editing === "1") return;
  nameEl.dataset.editing = "1";
  const currentDisplay = getSeatDisplayName(seat);
  const input = document.createElement("input");
  input.type = "text";
  input.className = "inline-rename-input";
  input.value = currentDisplay;
  input.placeholder = `原职务：${seat.name}（留空恢复）`;
  input.title = "Enter 保存，Esc 取消，留空恢复原职务名";
  nameEl.replaceWith(input);
  input.focus();
  input.select();

  let done = false;
  const finish = (commit) => {
    if (done) return;
    done = true;
    if (commit) {
      const val = input.value.trim();
      if (val !== currentDisplay) {
        setSeatCustomName(seat, val);
      }
    }
    renderChamber(false);
    renderInspector();
  };

  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      finish(true);
    } else if (e.key === "Escape") {
      e.preventDefault();
      finish(false);
    }
  });
  input.addEventListener("blur", () => finish(true));
}

function defaultRingColor(name, provider) {
  if (provider === "human") return "#0071e3";
  if (provider === "codex") return "#34c759";
  if (provider === "antigravity") return "#5856d6";
  let h = 0;
  const s = String(name || "");
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
  return RING_COLORS[h % RING_COLORS.length].hex;
}

function getSeatAvatar(seatOrName, providerFallback = "") {
  const seat = typeof seatOrName === "object" && seatOrName ? seatOrName : null;
  const seatId = seat?.seat_id || null;
  const name = seat ? seat.name : String(seatOrName || "");
  const provider = seat?.provider || providerFallback;

  if (seatId && state.avatars.bySeatId[seatId]) return state.avatars.bySeatId[seatId];
  if (name && state.avatars.byName[name]) return state.avatars.byName[name];

  const ringColor = defaultRingColor(name, provider);
  if (provider === "human") return { type: "emoji", value: "👑", ringColor };
  if (name === "议长" || name === "Westminster") return { type: "emoji", value: "⚖️", ringColor: "#32ade6" };
  const initial = Array.from(name.trim()).slice(0, 2).join("").toUpperCase() || "?";
  return { type: "initials", value: initial, ringColor };
}

function renderAvatarHtml(avatar, { size = "", clickable = false, title = "", seatAttr = "" } = {}) {
  const cls = ["avatar-ring", size, clickable ? "clickable" : ""].filter(Boolean).join(" ");
  const style = `border-color:${esc(avatar.ringColor || "#5856d6")}`;
  const attr = seatAttr ? ` data-avatar-seat="${esc(seatAttr)}"` : "";
  const titleAttr = title ? ` title="${esc(title)}"` : "";
  const inner =
    avatar.type === "image" && avatar.value
      ? `<img src="${esc(avatar.value)}" alt="" />`
      : `<span>${esc(avatar.value || "?")}</span>`;
  return `<div class="${cls}" style="${style}"${attr}${titleAttr}>${inner}</div>`;
}

function applyTheme(theme) {
  const next = theme === "dark" ? "dark" : "light";
  document.documentElement.setAttribute("data-theme", next);
  try {
    localStorage.setItem(THEME_KEY, next);
  } catch (_) {}
  const btn = $("#btn-theme-toggle");
  if (btn) {
    btn.textContent = next === "dark" ? "☀️" : "🌙";
    btn.title = next === "dark" ? "切换到浅色背景" : "切换到深色背景";
  }
}

// ---------- Helpers ----------

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
}

function fmtDateTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function toast(msg, isError = false) {
  const el = document.createElement("div");
  el.className = "toast" + (isError ? " error" : "");
  el.textContent = msg;
  $("#toast-root").appendChild(el);
  setTimeout(() => el.remove(), isError ? 5000 : 3000);
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

// Full GFM + KaTeX LaTeX + Local File Citation Markdown Renderer (Frontend-only)
let _markedInstance = null;

function getMarkedInstance() {
  if (_markedInstance) return _markedInstance;
  if (!window.marked) return null;
  const { Marked } = window.marked;
  const renderer = {
    html(token) {
      return esc(typeof token === "string" ? token : token.text || token.raw || "");
    },
    table(token) {
      let headerHtml = "<tr>";
      for (let i = 0; i < token.header.length; i++) {
        const cell = token.header[i];
        const align = token.align[i] ? ` style="text-align:${token.align[i]}"` : "";
        headerHtml += `<th${align}>${this.parser.parseInline(cell.tokens)}</th>`;
      }
      headerHtml += "</tr>";

      let bodyHtml = "";
      for (const row of token.rows) {
        bodyHtml += "<tr>";
        for (let i = 0; i < row.length; i++) {
          const cell = row[i];
          const align = token.align[i] ? ` style="text-align:${token.align[i]}"` : "";
          bodyHtml += `<td${align}>${this.parser.parseInline(cell.tokens)}</td>`;
        }
        bodyHtml += "</tr>";
      }
      return `<div class="md-table-wrap"><table class="md-table"><thead>${headerHtml}</thead><tbody>${bodyHtml}</tbody></table></div>`;
    },
    link(token) {
      const href = String(token.href || "").trim();
      const label = this.parser.parseInline(token.tokens) || esc(href);
      if (/^https?:\/\//i.test(href)) {
        return `<a class="md-link" href="${esc(href)}" target="_blank" rel="noopener noreferrer">${label}</a>`;
      }
      // Local file / code line citation (e.g. /path/to/src/main.py:42)
      return `<button type="button" class="md-cite-chip" data-cite-path="${esc(href)}" title="${esc(href)}（点击复制路径）">📄 ${label}</button>`;
    },
  };
  _markedInstance = new Marked({ gfm: true, breaks: true, renderer });
  return _markedInstance;
}

function renderKatexSafe(expr, displayMode) {
  const cleaned = String(expr || "").trim();
  if (!cleaned) return "";
  if (window.katex && typeof window.katex.renderToString === "function") {
    try {
      const rendered = window.katex.renderToString(cleaned, {
        displayMode,
        throwOnError: false,
        strict: false,
        trust: false,
      });
      return displayMode ? `<div class="math-block">${rendered}</div>` : rendered;
    } catch (_) {
      // Fallback below
    }
  }
  return displayMode
    ? `<div class="math-block"><code>${esc(cleaned)}</code></div>`
    : `<code>${esc(cleaned)}</code>`;
}

function renderMarkdown(raw) {
  const source = String(raw || "");
  const codeTokens = [];
  const mathTokens = [];

  // 1. Temporarily mask fenced code blocks and inline code spans so `$` inside code is untouched
  let text = source.replace(/```[\s\S]*?```/g, (m) => {
    const idx = codeTokens.length;
    codeTokens.push(m);
    return `WMCODEBLOCK${idx}END`;
  });
  text = text.replace(/`[^`\n]+`/g, (m) => {
    const idx = codeTokens.length;
    codeTokens.push(m);
    return `WMCODEINLINE${idx}END`;
  });

  // 2. Mask escaped literal dollar signs `\$`
  text = text.replace(/\\\$/g, "WMLITERALDOLLAREND");

  // 3. Extract display math: $$...$$ and \[...\]
  text = text.replace(/\$\$([\s\S]+?)\$\$/g, (_, expr) => {
    const idx = mathTokens.length;
    mathTokens.push(renderKatexSafe(expr, true));
    return `\n\nWMMATHTOKEN${idx}END\n\n`;
  });
  text = text.replace(/\\\[([\s\S]+?)\\\]/g, (_, expr) => {
    const idx = mathTokens.length;
    mathTokens.push(renderKatexSafe(expr, true));
    return `\n\nWMMATHTOKEN${idx}END\n\n`;
  });

  // 4. Extract inline math: \(...\) and $...$ (supports wrapped single-paragraph LaTeX, ignores $100 currency)
  text = text.replace(/\\\((.+?)\\\)/gs, (_, expr) => {
    const idx = mathTokens.length;
    mathTokens.push(renderKatexSafe(expr, false));
    return `WMMATHTOKEN${idx}END`;
  });
  text = text.replace(
    /(?<![\\$\w])\$(?!\s)((?:[^$\n]|(?:\n(?!\s*\n)))+?)(?<!\s)\$(?!\d)/g,
    (full, expr) => {
      // Guard against accidental plain-prose currency ranges like "$10 to $20"
      if (/^\d[\d,.]*$/.test(expr.trim())) return full;
      const idx = mathTokens.length;
      mathTokens.push(renderKatexSafe(expr, false));
      return `WMMATHTOKEN${idx}END`;
    }
  );

  // 5. Restore masked code spans before Marked parses Markdown structure
  text = text.replace(/WMCODEINLINE(\d+)END/g, (_, i) => codeTokens[Number(i)]);
  text = text.replace(/WMCODEBLOCK(\d+)END/g, (_, i) => codeTokens[Number(i)]);

  // 6. Parse full GFM Markdown (tables, links, blockquotes, lists, headings, bold/italic, code blocks)
  const md = getMarkedInstance();
  let html = md ? md.parse(text) : `<p>${esc(text).replace(/\n/g, "<br/>")}</p>`;

  // 7. Restore rendered KaTeX HTML and literal dollar signs
  html = html.replace(/<p>\s*WMMATHTOKEN(\d+)END\s*<\/p>/g, (_, i) => mathTokens[Number(i)]);
  html = html.replace(/WMMATHTOKEN(\d+)END/g, (_, i) => mathTokens[Number(i)]);
  html = html.replace(/WMLITERALDOLLAREND/g, "$");
  return html;
}

function providerLabel(p) {
  if (p === "antigravity") return "Antigravity";
  if (p === "codex") return "Codex";
  if (p === "human") return "人类";
  return p || "系统";
}

function sandboxLabel(sb) {
  if (!sb) return "";
  const v = sb.toLowerCase();
  if (v === "turbo" || v === "always-proceed") return "Turbo";
  if (v === "danger-full-access" || v === "full-access") return "完全访问";
  if (v === "workspace-write") return "工作区可写";
  if (v === "read-only") return "只读";
  return sb;
}

function thinkLabel(seat) {
  if (!seat || seat.provider === "human") return "";
  const explicit =
    seat.provider === "antigravity"
      ? seat.extra_config?.thought_level
      : seat.provider === "codex"
      ? seat.extra_config?.effort
      : "";
  if (explicit) return String(explicit).toUpperCase();
  const m = String(seat.model || "").match(/-(xhigh|high|medium|low)$/i);
  if (m) return m[1].toUpperCase();
  return "XHIGH";
}

function formatModelName(seat) {
  if (!seat) return "";
  if (seat.provider === "human") return "人类";
  const raw = String(seat.model || "").trim();
  if (!raw) {
    return seat.provider === "antigravity" ? "Gemini 4 Neon" : seat.provider === "codex" ? "Codex Default" : seat.provider;
  }
  const stripped = raw.replace(/-(xhigh|high|medium|low)$/i, "");
  if (/^gemini-4-neon$/i.test(stripped)) return "Gemini 4 Neon";
  if (/^gemini-4-carbon$/i.test(stripped)) return "Gemini 4 Carbon";
  if (/^gemini-4-hydrogen$/i.test(stripped)) return "Gemini 4 Hydrogen";
  if (/^claude-opus-5-5$/i.test(stripped)) return "Claude Opus 5.5";
  if (/^claude-sonnet-5-5$/i.test(stripped)) return "Claude Sonnet 5.5";
  return stripped;
}

// ---------- Inspector Slide-Over Control ----------

function openInspector(tab = null) {
  state.inspectorOpen = true;
  if (tab) switchInspectorTab(tab);
  $("#right-inspector").classList.add("open");
  $("#inspector-backdrop").classList.remove("hidden");
  syncFloatingVoteArcVisibility();
}

function closeInspector() {
  state.inspectorOpen = false;
  $("#right-inspector").classList.remove("open");
  $("#inspector-backdrop").classList.add("hidden");
  syncFloatingVoteArcVisibility();
}

function syncFloatingVoteArcVisibility() {
  const el = $("#floating-vote-arc");
  if (!el) return;
  el.classList.toggle("is-suppressed", state.inspectorOpen);
}

function fmtWeight(w) {
  const n = Number(w || 0);
  if (!Number.isFinite(n)) return "0";
  return Number.isInteger(n) ? String(n) : String(Math.round(n * 10) / 10);
}

function polarPoint(cx, cy, r, deg) {
  const rad = (deg * Math.PI) / 180;
  return { x: cx + r * Math.cos(rad), y: cy - r * Math.sin(rad) };
}

function buildSemiringArcPath(cx, cy, r, startDeg, endDeg) {
  const p1 = polarPoint(cx, cy, r, startDeg);
  const p2 = polarPoint(cx, cy, r, endDeg);
  return `M ${p1.x.toFixed(2)} ${p1.y.toFixed(2)} A ${r} ${r} 0 0 1 ${p2.x.toFixed(2)} ${p2.y.toFixed(2)}`;
}

function renderFloatingVoteArc(view) {
  const el = $("#floating-vote-arc");
  if (!el) return;
  const motions = view?.motions || [];
  if (motions.length === 0) {
    el.classList.add("hidden");
    el.innerHTML = "";
    return;
  }

  // Pick the most recent open motion if any, otherwise the latest motion
  let motion = null;
  for (let i = motions.length - 1; i >= 0; i--) {
    if (motions[i]?.tally?.status === "open") {
      motion = motions[i];
      break;
    }
  }
  if (!motion) motion = motions[motions.length - 1];

  const t = motion.tally || {};
  const passOpt = motion.pass_option || "赞成";
  const totals = t.weighted_totals || {};

  let greenW = Number(totals[passOpt] || 0);
  let redW = 0;
  let abstainW = 0;
  for (const [opt, val] of Object.entries(totals)) {
    if (opt === passOpt) continue;
    const w = Number(val || 0);
    if (opt === "弃权" || opt.toLowerCase() === "abstain") abstainW += w;
    else redW += w;
  }

  const seats = view?.seats || [];
  const totalSeatW = seats.reduce((sum, s) => sum + (Number(s.vote_weight) || 1), 0);
  const castEffectiveW = greenW + redW;
  const castAllW = castEffectiveW + abstainW;

  // Open motions scale against total chamber weight so uncast weight shows cleanly on track;
  // Finalized motions scale against cast weight so red/green proportion fills the arc cleanly.
  const denom =
    t.status === "open"
      ? Math.max(totalSeatW, castAllW, 1)
      : Math.max(castAllW, 1);

  let greenDeg = greenW > 0 ? Math.min(180, (greenW / denom) * 180) : 0;
  let redDeg = redW > 0 ? Math.min(180, (redW / denom) * 180) : 0;

  // Ensure tiny non-zero votes remain cleanly visible on the arc
  if (greenW > 0 && greenDeg < 4) greenDeg = 4;
  if (redW > 0 && redDeg < 4) redDeg = 4;

  // Keep a crisp hairline visual gap between round caps when green and red meet
  if (greenW > 0 && redW > 0 && greenDeg + redDeg > 166) {
    const sum = greenDeg + redDeg;
    greenDeg = (greenDeg / sum) * 166;
    redDeg = 166 - greenDeg;
  }

  const cx = 70;
  const cy = 66;
  const r = 50;
  const trackPath = buildSemiringArcPath(cx, cy, r, 180, 0);
  const greenPath = greenDeg > 0 ? buildSemiringArcPath(cx, cy, r, 180, Math.max(0, 180 - greenDeg)) : "";
  const redPath = redDeg > 0 ? buildSemiringArcPath(cx, cy, r, Math.min(180, redDeg), 0) : "";

  const threshold = Number(t.pass_threshold ?? motion.pass_threshold ?? 0.5);
  const threshDeg = 180 - Math.max(0.05, Math.min(0.95, threshold)) * 180;
  const threshDot = polarPoint(cx, cy, r + 9, threshDeg);

  const pct = Math.round((t.support_ratio || 0) * 100);
  const hasVotes = castEffectiveW > 0;
  const pctCls = !hasVotes
    ? "is-wait"
    : t.status === "passed" || (t.status === "open" && (t.support_ratio || 0) > threshold)
    ? "is-pass"
    : t.status === "rejected" || (t.status === "open" && redW > greenW)
    ? "is-fail"
    : "";
  const centerLabel = hasVotes ? `${pct}%` : "待表决";

  const stCls = t.status === "passed" ? "passed" : t.status === "rejected" ? "rejected" : "open";
  const stTxt = t.status === "passed" ? "已通过" : t.status === "rejected" ? "未通过" : "表决中";
  const uncastW = Math.max(0, totalSeatW - castAllW);
  const countTip = [
    `${motion.title}（${stTxt}）`,
    `${passOpt} ${fmtWeight(greenW)} · 反对 ${fmtWeight(redW)}${abstainW > 0 ? ` · 弃权 ${fmtWeight(abstainW)}` : ""}`,
    t.status === "open" && uncastW > 0 ? `未投权重 ${fmtWeight(uncastW)}` : "",
    motions.length > 1 ? `共 ${motions.length} 项动议` : "",
    "点击查看详细表决结果",
  ]
    .filter(Boolean)
    .join(" · ");

  el.title = countTip;
  el.innerHTML = `
    <svg class="fva-svg" viewBox="0 0 140 76" aria-hidden="true">
      <path d="${trackPath}" fill="none" stroke="var(--vote-arc-track)" stroke-width="9" stroke-linecap="round" />
      ${
        greenPath
          ? `<path class="fva-arc-seg" d="${greenPath}" fill="none" stroke="var(--green)" stroke-width="9" stroke-linecap="round" />`
          : ""
      }
      ${
        redPath
          ? `<path class="fva-arc-seg" d="${redPath}" fill="none" stroke="var(--red)" stroke-width="9" stroke-linecap="round" />`
          : ""
      }
      <circle cx="${threshDot.x.toFixed(1)}" cy="${threshDot.y.toFixed(1)}" r="1.8" fill="var(--muted)" opacity="0.55" />
      <text x="${cx}" y="${cy - 8}" text-anchor="middle" class="fva-center-pct ${pctCls}">${esc(centerLabel)}</text>
    </svg>
    <div class="fva-counts">
      <span class="fva-for">赞 ${esc(fmtWeight(greenW))}</span>
      <span class="fva-sep">·</span>
      <span class="fva-against">反 ${esc(fmtWeight(redW))}</span>
    </div>
    <div class="fva-meta">
      <span class="fva-status-dot ${stCls}"></span>
      <span class="fva-title">${esc(motion.title)}</span>
    </div>
  `;

  el.classList.remove("hidden");
  syncFloatingVoteArcVisibility();
}

function switchInspectorTab(tab) {
  state.activeInspectorTab = tab;
  $("#inspector-tabs").querySelectorAll("button").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tab);
  });
  document.querySelectorAll(".drawer-panel").forEach((p) => p.classList.remove("active"));
  const target = $(`#tab-${tab}`);
  if (target) target.classList.add("active");
}

// ---------- Data Loading & SSE ----------

async function refreshAll(forceScroll = false) {
  try {
    state.overview = await api("/api/overview");
    if (!state.selectedMeetingId && state.overview.meetings.length > 0) {
      state.selectedMeetingId = state.overview.meetings[0].meeting_id;
    }
    renderMeetingList();
    if (state.selectedMeetingId) {
      const prevSeq = state.meetingView?.latest_seq || 0;
      const prevRunning = state.meetingView?.active_runs?.length || 0;
      state.meetingView = await api(`/api/meetings/${state.selectedMeetingId}/full`);
      const hasNew =
        state.meetingView.latest_seq > prevSeq ||
        (state.meetingView.active_runs?.length || 0) > prevRunning;
      renderChamber(forceScroll || hasNew);
      renderInspector();
    } else {
      renderEmptyState();
    }
  } catch (err) {
    toast(`刷新失败：${err.message}`, true);
  }
}

function connectSSE() {
  if (state.eventSource) {
    state.eventSource.close();
    state.eventSource = null;
  }
  const dot = $("#sse-dot");
  const label = $("#sse-label");
  dot.classList.remove("live");
  label.textContent = "连接中";

  const q = state.selectedMeetingId ? `?meeting_id=${encodeURIComponent(state.selectedMeetingId)}` : "";
  const es = new EventSource(`/api/stream${q}`);
  state.eventSource = es;

  es.addEventListener("ready", () => {
    dot.classList.add("live");
    label.textContent = "实时同步";
  });
  es.addEventListener("update", () => refreshAll(false));
  es.onerror = () => {
    dot.classList.remove("live");
    label.textContent = "重连中";
  };
}

function selectMeeting(meetingId) {
  state.selectedMeetingId = meetingId;
  state.seatFilter = null;
  state.hoveredSeatName = null;
  state.selectedDrawerSeatId = null;
  state.selectedTargets.clear();
  state.agendaOpen = false;
  const url = new URL(location.href);
  url.searchParams.set("meeting", meetingId);
  history.replaceState(null, "", url.toString());
  refreshAll(true);
  connectSSE();
}

// ---------- Left Sidebar ----------

function renderMeetingList() {
  const container = $("#meeting-list");
  const q = state.searchText.trim().toLowerCase();
  const filtered = state.overview.meetings.filter((m) => {
    if (state.statusFilter === "active" && m.status === "archived") return false;
    if (state.statusFilter === "archived" && m.status !== "archived") return false;
    if (q) {
      const hay = `${m.title} ${m.job_name} ${m.meeting_id} ${m.agenda}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  if (filtered.length === 0) {
    container.innerHTML = `<div class="empty-hint">暂无匹配会议</div>`;
    return;
  }

  container.innerHTML = filtered
    .map((m) => {
      const isSelected = m.meeting_id === state.selectedMeetingId;
      const liveDot = m.running_turns > 0 ? `<span class="live-mini-dot" title="AI 正在讨论中"></span>` : "";
      const archTag = m.status === "archived" ? `<span>已归档</span>` : `<span>R${m.current_round}</span>`;
      const voteTag = m.open_motions > 0 ? `<span>· 待表决</span>` : "";
      return `
        <button class="meeting-item ${isSelected ? "active" : ""}" data-id="${esc(m.meeting_id)}">
          <div class="meeting-item-title">${esc(m.title)}</div>
          <div class="meeting-item-sub">
            ${liveDot}
            <span class="meeting-item-job">${esc(m.job_name)}</span>
            <span>·</span>
            <span style="flex-shrink:0">${m.status === "archived" ? "已归档" : `R${m.current_round}`}</span>
            ${m.open_motions > 0 ? `<span style="flex-shrink:0;color:var(--accent)">· 表决</span>` : ""}
            <span style="flex-shrink:0;margin-left:auto">${fmtDateTime(m.last_activity)}</span>
          </div>
        </button>
      `;
    })
    .join("");

  container.querySelectorAll(".meeting-item").forEach((btn) => {
    btn.addEventListener("click", () => selectMeeting(btn.dataset.id));
  });
}

// ---------- Sculptural Parliamentary Hemicycle ----------

function computeArcPositions(count) {
  const cx = 360;
  const cy = 152;
  const coords = [];
  if (count <= 0) return coords;
  if (count === 1) return [{ x: cx, y: 52 }];

  if (count <= 7) {
    const rx = 258;
    const ry = 104;
    const startDeg = count === 2 ? 136 : count === 3 ? 150 : 160;
    const endDeg = 180 - startDeg;
    for (let i = 0; i < count; i++) {
      const t = i / (count - 1);
      const rad = ((startDeg + (endDeg - startDeg) * t) * Math.PI) / 180;
      coords.push({ x: cx + rx * Math.cos(rad), y: cy - ry * Math.sin(rad) });
    }
    return coords;
  }

  const innerCount = Math.floor(count / 2);
  const outerCount = count - innerCount;
  const addRow = (n, rx, ry, startDeg) => {
    const endDeg = 180 - startDeg;
    for (let i = 0; i < n; i++) {
      const t = n === 1 ? 0.5 : i / (n - 1);
      const rad = ((startDeg + (endDeg - startDeg) * t) * Math.PI) / 180;
      coords.push({ x: cx + rx * Math.cos(rad), y: cy - ry * Math.sin(rad) });
    }
  };
  addRow(innerCount, 184, 72, 154);
  addRow(outerCount, 286, 114, 162);
  return coords;
}

function renderHemicycle(view) {
  const sec = $("#hemicycle-section");
  const stage = $("#hemicycle-stage");
  const { meeting, seats, active_runs, motions } = view;

  if (!state.arcVisible || !seats || seats.length === 0) {
    sec.classList.add("hidden");
    return;
  }
  sec.classList.remove("hidden");
  $("#btn-clear-seat-filter").classList.toggle("hidden", !state.seatFilter);

  const activeMap = new Map((active_runs || []).map((r) => [r.seat_name, r]));
  const latestMotion = motions && motions.length > 0 ? motions[motions.length - 1] : null;
  const voteBySeat = new Map();
  if (latestMotion?.tally?.votes) {
    for (const v of latestMotion.tally.votes) {
      voteBySeat.set(v.seat_name, {
        choice: v.choice,
        isPass: v.choice === latestMotion.pass_option,
        isAbstain: v.choice === "弃权" || v.choice.toLowerCase() === "abstain",
      });
    }
  }

  const orderIndex = new Map((meeting.speaker_order || []).map((n, i) => [n, i]));
  const orderedSeats = seats.slice().sort((a, b) => {
    const ia = orderIndex.has(a.name) ? orderIndex.get(a.name) : 999;
    const ib = orderIndex.has(b.name) ? orderIndex.get(b.name) : 999;
    return ia - ib;
  });

  const positions = computeArcPositions(orderedSeats.length);
  const beams = [];
  orderedSeats.forEach((s, i) => {
    if (activeMap.has(s.name)) {
      const p = positions[i];
      beams.push(
        `<line x1="${p.x.toFixed(1)}" y1="${p.y.toFixed(1)}" x2="360" y2="144" stroke="var(--accent)" stroke-width="1.8" stroke-dasharray="4 5" opacity="0.65" />`
      );
    }
  });

  const svgHtml = `
    <svg class="hemicycle-svg" viewBox="0 0 720 176" preserveAspectRatio="none" aria-hidden="true">
      <path d="M 92 154 A 268 112 0 0 1 628 154" fill="none" stroke="var(--arc-line)" stroke-width="1.2" />
      <path d="M 186 154 A 174 72 0 0 1 534 154" fill="none" stroke="var(--arc-line-accent)" stroke-width="1" />
      ${beams.join("")}
    </svg>
  `;

  const seatsByName = new Map(seats.map((s) => [s.name, s]));
  const runningNames = (active_runs || [])
    .filter((r) => r.status === "running")
    .map((r) => getSeatDisplayName(seatsByName.get(r.seat_name), r.seat_name));
  const filterDisplay = state.seatFilter
    ? getSeatDisplayName(seatsByName.get(state.seatFilter), state.seatFilter)
    : "";
  const centerText =
    runningNames.length > 0
      ? `${runningNames[0]}${runningNames.length > 1 ? ` 等 ${runningNames.length} 席` : ""} 正在发言`
      : state.seatFilter
      ? `仅看 ${filterDisplay}`
      : `Round ${meeting.current_round} · ${seats.length} 位成员`;

  const nodesHtml = orderedSeats
    .map((s, i) => {
      const p = positions[i];
      const leftPct = ((p.x / 720) * 100).toFixed(2);
      const topPct = ((p.y / 176) * 100).toFixed(2);
      const avatar = getSeatAvatar(s);
      const displayName = getSeatDisplayName(s);
      const customName = getSeatCustomName(s);
      const isSpeaking = activeMap.has(s.name);
      const isFiltered = state.seatFilter === s.name;
      const isDimmed = state.seatFilter && !isFiltered;
      const vInfo = voteBySeat.get(s.name);

      let cornerBadge = "";
      if (vInfo) {
        const cls = vInfo.isPass ? "yes" : vInfo.isAbstain ? "" : "no";
        const sym = vInfo.isPass ? "✓" : vInfo.isAbstain ? "–" : "✕";
        cornerBadge = `<span class="arc-seat-badge ${cls}" title="表决：${esc(vInfo.choice)}">${sym}</span>`;
      } else if (s.provider === "human") {
        cornerBadge = `<span class="arc-seat-badge human" title="人类投票权重 ×${s.vote_weight}">×${s.vote_weight}</span>`;
      }

      return `
        <div
          class="arc-seat ${isSpeaking ? "speaking" : ""} ${isFiltered ? "filtered" : ""} ${isDimmed ? "dimmed" : ""}"
          style="left:${leftPct}%;top:${topPct}%"
          data-seat="${esc(s.name)}"
        >
          <div class="arc-seat-avatar-wrap">
            ${renderAvatarHtml(avatar, { title: `${displayName}${customName ? `（职务：${s.name}）` : ""} · 点击筛选发言` })}
            ${cornerBadge}
            <button type="button" class="arc-seat-edit" data-edit-avatar="${esc(s.name)}" title="自定义头像与昵称">✎</button>
          </div>
          <span class="arc-seat-name">${esc(displayName)}</span>
        </div>
      `;
    })
    .join("");

  stage.innerHTML = `
    ${svgHtml}
    ${nodesHtml}
    <div class="arc-center-caption">
      <div class="arc-center-kicker">Westminster</div>
      <div class="arc-center-text">${esc(centerText)}</div>
    </div>
  `;

  stage.querySelectorAll(".arc-seat").forEach((node) => {
    const name = node.dataset.seat;
    node.addEventListener("mouseenter", () => {
      state.hoveredSeatName = name;
      renderSeatDetailStrip(view);
    });
    node.addEventListener("click", (e) => {
      if (e.target.closest(".arc-seat-edit")) return;
      state.seatFilter = state.seatFilter === name ? null : name;
      renderChamber(false);
    });
  });

  stage.querySelectorAll(".arc-seat-edit").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const seat = seats.find((s) => s.name === btn.dataset.editAvatar);
      if (seat) showAvatarStudioModal(seat);
    });
  });

  renderSeatDetailStrip(view);
}

function renderSeatDetailStrip(view) {
  const bar = $("#hemicycle-seat-detail");
  const focusName = state.seatFilter || state.hoveredSeatName;
  const seat = view?.seats?.find((s) => s.name === focusName);
  if (!seat || !state.arcVisible) {
    bar.classList.add("hidden");
    return;
  }
  bar.classList.remove("hidden");
  const avatar = getSeatAvatar(seat);
  const displayName = getSeatDisplayName(seat);
  const customName = getSeatCustomName(seat);
  const th = thinkLabel(seat);
  bar.innerHTML = `
    <div class="seat-popover-left">
      ${renderAvatarHtml(avatar, { size: "xs" })}
      <strong>${esc(displayName)}</strong>
      ${customName ? `<span class="tag">${esc(seat.name)}</span>` : ""}
      <span class="tag">${esc(providerLabel(seat.provider))}${th ? ` · ${esc(th)}` : ""} · ×${seat.vote_weight}</span>
      <span class="seat-popover-resp" title="${esc(seat.responsibility)}">${esc(seat.responsibility)}</span>
    </div>
    <div style="display:flex;gap:6px;flex-shrink:0">
      <button class="ghost-link" id="arc-detail-avatar">换头像</button>
      ${seat.provider !== "human" ? `<button class="pill-btn pill-soft btn-xs" id="arc-detail-call">点名发言</button>` : ""}
    </div>
  `;
  $("#arc-detail-avatar").onclick = () => showAvatarStudioModal(seat);
  const callBtn = $("#arc-detail-call");
  if (callBtn) {
    callBtn.onclick = async () => {
      try {
        await api(`/api/meetings/${view.meeting.meeting_id}/call-seat`, {
          method: "POST",
          body: JSON.stringify({ seat_name: seat.name, wait: false }),
        });
        toast(`已邀请「${seat.name}」发言`);
        refreshAll(false);
      } catch (err) {
        toast(`点名失败：${err.message}`, true);
      }
    };
  }
}

// ---------- Center Chat Stream ----------

function renderEmptyState() {
  $("#hdr-title").textContent = "威斯敏斯特";
  $("#hdr-subtitle").textContent = "选择或发起一场议会对话";
  $("#hdr-status-dot").classList.add("hidden");
  $("#agenda-sheet").classList.add("hidden");
  $("#hemicycle-section").classList.add("hidden");
  $("#vote-nudge").classList.add("hidden");
  $("#floating-vote-arc").classList.add("hidden");
}

function renderChamber(shouldAutoScroll) {
  const view = state.meetingView;
  if (!view) return;
  const { job, meeting, seats, events, active_runs, motions, snapshots } = view;

  // Floating Header
  $("#hdr-title").textContent = meeting.title;
  const statusDot = $("#hdr-status-dot");
  statusDot.className = `status-dot ${meeting.status === "archived" ? "archived" : meeting.status === "waiting_human" ? "waiting" : ""}`;
  const modeTxt = meeting.delivery_mode === "packaged_push" ? "打包转发" : "增量检索";
  $("#hdr-subtitle").textContent = `${job.name} · Round ${meeting.current_round} · ${seats.length} 位成员（点击查看议题）`;
  $("#hdr-delivery-mode").textContent = modeTxt;
  $("#hdr-secondary-state").textContent = state.showAllSecondary ? "开" : "关";
  $("#btn-archive-meeting").textContent = meeting.status === "archived" ? "重新打开会议" : "归档会议";

  // Inspector badge (show open motions count needing human vote or total seats)
  const pendingHumanMotions = (motions || []).filter((m) => m.tally.status === "open" && !m.tally.human_voted);
  const badge = $("#inspector-badge");
  if (pendingHumanMotions.length > 0) {
    badge.textContent = String(pendingHumanMotions.length);
    badge.classList.remove("hidden");
  } else {
    badge.classList.add("hidden");
  }

  // Floating Vote Nudge above composer
  const nudge = $("#vote-nudge");
  if (pendingHumanMotions.length > 0) {
    nudge.classList.remove("hidden");
    const m = pendingHumanMotions[0];
    $("#vote-nudge-text").textContent = `🗳️ 「${m.title}」正在等待你的高权重表决`;
  } else {
    nudge.classList.add("hidden");
  }

  // Collapsible Agenda & Secondary Context Sheet
  const agendaSheet = $("#agenda-sheet");
  agendaSheet.classList.toggle("hidden", !state.agendaOpen);
  if (state.agendaOpen) {
    $("#hdr-job-name").textContent = `${job.name} · ${meeting.meeting_id}`;
    $("#agenda-text").textContent = meeting.agenda;
    $("#chamber-telemetry").innerHTML = `
      <span>目录：<span class="mono">${esc(job.cwd)}</span></span>
      <span>转发：${esc(modeTxt)}</span>
      <span>记录：${events.length} 条 (#${view.latest_seq})</span>
      <span>快照：${snapshots.length} 份</span>
    `;
  }

  // Hemicycle Arc & Frameless Right-Side Vote Arc
  renderHemicycle(view);
  renderFloatingVoteArc(view);

  // Composer seat controls
  renderComposerSeats(seats);

  // Filter events
  const visibleEvents = events.filter((ev) => {
    if (state.seatFilter && ev.seat_name !== state.seatFilter) return false;
    if (state.eventFilter === "speech") {
      return ev.event_type === "speech" || ev.event_type === "human_speech";
    }
    if (state.eventFilter === "human") return ev.event_type === "human_speech";
    if (state.eventFilter === "governance") {
      return ev.event_type === "motion" || ev.event_type === "vote";
    }
    return true;
  });

  const timeline = $("#timeline");
  const seatsByName = new Map(seats.map((s) => [s.name, s]));
  const parts = [];
  let lastRound = null;

  for (const ev of visibleEvents) {
    if (ev.round_num !== lastRound) {
      lastRound = ev.round_num;
      parts.push(`<div class="round-divider"><span>${ev.round_num === 0 ? "会议开场" : `Round ${ev.round_num}`}</span></div>`);
    }

    const seatObj = seatsByName.get(ev.seat_name);
    const prov = ev.provider || (ev.event_type === "human_speech" ? "human" : "");
    const isHuman = prov === "human" || ev.event_type === "human_speech";
    const isSpeech = ev.event_type === "speech" || ev.event_type === "human_speech" || ev.event_type === "motion";

    // Quiet centered pill for system / agenda / vote notices
    if (!isSpeech) {
      const icon = ev.event_type === "vote" ? "🗳️" : ev.event_type === "agenda" ? "🏛️" : "•";
      parts.push(`
        <div class="system-pill-wrap">
          <div class="system-pill">
            <div class="system-pill-head">
              <span>${icon} ${esc(ev.seat_name)}</span>
              <span>· ${fmtTime(ev.created_at)}</span>
            </div>
            <div class="system-pill-body">${renderMarkdown(ev.content)}</div>
          </div>
        </div>
      `);
      continue;
    }

    const avatar = getSeatAvatar(seatObj || ev.seat_name, prov);
    const isMotion = ev.event_type === "motion";
    const isExpanded = state.showAllSecondary || state.expandedEvents.has(ev.event_id);
    const charCount = (ev.content || "").trim().length;
    const usage = ev.metadata?.usage;
    const tokenHint =
      usage && (usage.totalTokens || usage.outputTokens)
        ? `${usage.totalTokens || usage.outputTokens} tokens`
        : "";

    const targetSuffix =
      ev.target_seats && ev.target_seats.length > 0 ? ` → ${ev.target_seats.join(", ")}` : "";
    const modelDisplay = seatObj ? formatModelName(seatObj) : providerLabel(prov);
    const thinkVal = seatObj ? thinkLabel(seatObj) : "";
    const displayName = getSeatDisplayName(seatObj, ev.seat_name);
    const customName = getSeatCustomName(seatObj);
    const rolePrefix = customName && seatObj ? `${seatObj.name} · ` : "";
    const senderSub = isHuman
      ? `${rolePrefix}权重 ×${seatObj?.vote_weight ?? ev.metadata?.vote_weight ?? 3}${targetSuffix}`
      : isMotion
      ? "动议提案"
      : `${rolePrefix}${providerLabel(prov)}${targetSuffix}`;

    // Image 5: Detailed role + model + thinking-level attribution bar directly under every bubble
    let attrHtml = "";
    if (isHuman) {
      const w = seatObj?.vote_weight ?? ev.metadata?.vote_weight ?? 3;
      attrHtml = `
        <span class="attr-pill role" title="原职务">${esc(seatObj ? seatObj.name : ev.seat_name)}</span>
        <span class="attr-pill human-tag">人类 · 权重 ×${w}</span>
      `;
    } else if (seatObj) {
      const thinkCls = seatObj.provider === "codex" ? "think-codex" : "think";
      attrHtml = `
        <span class="attr-pill role" title="原职务">${esc(seatObj.name)}</span>
        <span class="attr-pill model" title="底层模型：${esc(seatObj.model || modelDisplay)} (${esc(providerLabel(seatObj.provider))})">${esc(modelDisplay)}</span>
        ${thinkVal ? `<span class="attr-pill ${thinkCls}" title="思考强度">思考 ${esc(thinkVal)}</span>` : ""}
      `;
    } else {
      attrHtml = `<span class="attr-pill role">${esc(ev.seat_name)}</span>`;
    }

    const secondaryDrawer = isExpanded
      ? `
        <div class="secondary-drawer">
          <div class="secondary-kv"><span>序号</span>#${ev.seq} · R${ev.round_num}</div>
          <div class="secondary-kv"><span>字数</span>${charCount}</div>
          ${seatObj ? `<div class="secondary-kv"><span>原职务</span>${esc(seatObj.name)}</div>` : ""}
          ${seatObj ? `<div class="secondary-kv"><span>原始模型</span><span class="mono">${esc(seatObj.model || "default")}</span></div>` : ""}
          ${seatObj ? `<div class="secondary-kv"><span>权限/思考</span>${esc(sandboxLabel(seatObj.sandbox))} · ${esc(thinkVal || "—")}</div>` : ""}
          ${tokenHint ? `<div class="secondary-kv"><span>用量</span>${esc(tokenHint)}</div>` : ""}
          ${ev.metadata?.task_id ? `<div class="secondary-kv"><span>Task</span><span class="mono">${esc(ev.metadata.task_id)}</span></div>` : ""}
          ${ev.metadata?.external_session_id ? `<div class="secondary-kv"><span>Session</span><span class="mono">${esc(String(ev.metadata.external_session_id).slice(0, 12))}…</span></div>` : ""}
        </div>
      `
      : "";

    const senderNameHtml = seatObj
      ? `<span class="msg-sender-name editable" data-rename-seat="${esc(seatObj.seat_id)}" title="点击修改显示名称（原职务「${esc(seatObj.name)}」照常保留）">${esc(displayName)}<span class="edit-pen">✎</span></span>`
      : `<span class="msg-sender-name">${esc(displayName)}</span>`;

    parts.push(`
      <div class="msg-row ${isHuman ? "is-human" : ""} ${isMotion ? "is-motion" : ""}">
        ${renderAvatarHtml(avatar, {
          size: "sm",
          clickable: Boolean(seatObj),
          title: seatObj ? `点击更换「${displayName}」的头像` : ev.seat_name,
          seatAttr: seatObj ? seatObj.name : "",
        })}
        <div class="msg-col">
          <div class="msg-sender-line">
            ${senderNameHtml}
            <span class="msg-sender-sub">${esc(senderSub)}</span>
          </div>
          <div class="bubble">${renderMarkdown(ev.content)}</div>
          <div class="msg-meta-bar ${isExpanded ? "pinned" : ""}">
            <div class="msg-attr-group">${attrHtml}</div>
            <div class="msg-actions-group">
              <span>${fmtTime(ev.created_at)}</span>
              <button class="meta-action btn-copy-ev" data-ev="${esc(ev.event_id)}">复制</button>
              <button class="meta-action btn-toggle-meta" data-ev="${esc(ev.event_id)}">${isExpanded ? "收起" : "详情"}</button>
            </div>
          </div>
          ${secondaryDrawer}
        </div>
      </div>
    `);
  }

  // Live iMessage-style Typing / Live-Thought Bubbles for currently running AI seats!
  for (const run of active_runs || []) {
    if (run.status !== "running") continue;
    if (state.seatFilter && run.seat_name !== state.seatFilter) continue;
    const seatObj = seatsByName.get(run.seat_name);
    const av = getSeatAvatar(seatObj || run.seat_name, run.provider);
    const dName = getSeatDisplayName(seatObj, run.seat_name);
    const cName = getSeatCustomName(seatObj);
    const statusText = (run.live_status || "正在思考…").trim();
    const createdMs = Date.parse(run.created_at || "");
    const elapsedSec = Number.isFinite(createdMs) ? Math.max(0, Math.floor((Date.now() - createdMs) / 1000)) : 0;
    const elapsedLabel = elapsedSec >= 60
      ? `${Math.floor(elapsedSec / 60)}m ${elapsedSec % 60}s`
      : `${elapsedSec}s`;
    const thoughtRaw = (run.thinking_text || "").trim();
    const streamRaw = (run.response_text || "").trim();
    parts.push(`
      <div class="msg-row">
        ${renderAvatarHtml(av, { size: "sm" })}
        <div class="msg-col">
          <div class="msg-sender-line">
            <span class="msg-sender-name">${esc(dName)}</span>
            <span class="msg-sender-sub">${cName && seatObj ? `${esc(seatObj.name)} · ` : ""}${esc(statusText)}</span>
            <span class="msg-live-elapsed">${elapsedLabel}</span>
          </div>
          <div class="typing-bubble${thoughtRaw || streamRaw ? " typing-bubble-rich" : ""}" aria-label="正在思考">
            <div class="typing-header">
              <span class="typing-dots-inline">
                <span class="typing-dot"></span>
                <span class="typing-dot"></span>
                <span class="typing-dot"></span>
              </span>
              <span class="typing-status-pill">${esc(statusText)}</span>
            </div>
            ${thoughtRaw ? `<pre class="live-thought-box" data-live-scroll="1">${esc(thoughtRaw.slice(-2400))}</pre>` : ""}
            ${streamRaw ? `<div class="live-stream-preview">${renderMarkdown(streamRaw)}</div>` : ""}
          </div>
        </div>
      </div>
    `);
  }

  if (parts.length === 0) {
    timeline.innerHTML = `<div class="empty-stage"><p>当前筛选下暂无对话内容。</p></div>`;
    return;
  }

  timeline.innerHTML = parts.join("");

  // Keep live thought boxes auto-scrolled to latest reasoning / tool step
  timeline.querySelectorAll("[data-live-scroll]").forEach((el) => {
    el.scrollTop = el.scrollHeight;
  });

  // Click sender name above bubble -> inline rename (preserving canonical role)
  const seatsById = new Map(seats.map((s) => [s.seat_id, s]));
  timeline.querySelectorAll("[data-rename-seat]").forEach((el) => {
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      const s = seatsById.get(el.dataset.renameSeat);
      if (s) startInlineSeatRename(el, s);
    });
  });

  // Avatar click -> Avatar Studio
  timeline.querySelectorAll("[data-avatar-seat]").forEach((el) => {
    const name = el.dataset.avatarSeat;
    if (!name) return;
    el.addEventListener("click", () => {
      const s = seatsByName.get(name);
      if (s) showAvatarStudioModal(s);
    });
  });

  // Secondary details & copy
  const evById = new Map(visibleEvents.map((e) => [e.event_id, e]));
  timeline.querySelectorAll(".btn-toggle-meta").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = btn.dataset.ev;
      if (state.expandedEvents.has(id)) state.expandedEvents.delete(id);
      else state.expandedEvents.add(id);
      renderChamber(false);
    });
  });
  timeline.querySelectorAll(".btn-copy-ev").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const ev = evById.get(btn.dataset.ev);
      if (!ev) return;
      try {
        await navigator.clipboard.writeText(ev.content);
        toast("已复制内容");
      } catch (_) {
        toast("复制失败", true);
      }
    });
  });

  // File citation pills -> click to copy path
  timeline.querySelectorAll(".md-cite-chip").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const path = btn.dataset.citePath || "";
      if (!path) return;
      try {
        await navigator.clipboard.writeText(path);
        toast(`已复制引用路径：${path}`);
      } catch (_) {
        toast(path);
      }
    });
  });

  if (shouldAutoScroll) {
    requestAnimationFrame(() => {
      const vp = $("#chat-viewport");
      if (vp) vp.scrollTop = vp.scrollHeight;
    });
  }
}

function renderComposerSeats(seats) {
  const callSelect = $("#composer-call-seat");
  const prevVal = callSelect.value;
  const aiSeats = seats.filter((s) => s.provider !== "human");
  callSelect.innerHTML = aiSeats
    .map((s) => {
      const dn = getSeatDisplayName(s);
      const cn = getSeatCustomName(s);
      return `<option value="${esc(s.name)}">${esc(dn)}${cn ? ` (${esc(s.name)})` : ""}</option>`;
    })
    .join("");
  if (prevVal && aiSeats.some((s) => s.name === prevVal)) callSelect.value = prevVal;

  const targetsWrap = $("#composer-target-chips");
  targetsWrap.innerHTML = aiSeats
    .map(
      (s) =>
        `<button type="button" class="t-chip ${state.selectedTargets.has(s.name) ? "selected" : ""}" data-target="${esc(s.name)}" title="原职务：${esc(s.name)}">@${esc(getSeatDisplayName(s))}</button>`
    )
    .join("");
  targetsWrap.querySelectorAll(".t-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      const name = btn.dataset.target;
      if (state.selectedTargets.has(name)) state.selectedTargets.delete(name);
      else state.selectedTargets.add(name);
      btn.classList.toggle("selected");
    });
  });
}

// ---------- Slide-Over Inspector Rendering ----------

function computeCongressPositions(count) {
  // Coordinate space matches SVG viewBox="0 0 340 196"
  const cx = 170;
  const cy = 174;
  const coords = [];
  if (count <= 0) return coords;
  if (count === 1) return [{ x: cx, y: 54 }];

  if (count <= 6) {
    const rx = 126;
    const ry = 114;
    const startDeg = count === 2 ? 132 : count === 3 ? 148 : 158;
    const endDeg = 180 - startDeg;
    for (let i = 0; i < count; i++) {
      const t = i / (count - 1);
      const rad = ((startDeg + (endDeg - startDeg) * t) * Math.PI) / 180;
      coords.push({ x: cx + rx * Math.cos(rad), y: cy - ry * Math.sin(rad) });
    }
    return coords;
  }

  const innerCount = Math.floor(count / 2);
  const outerCount = count - innerCount;
  const addRow = (n, rx, ry, startDeg) => {
    const endDeg = 180 - startDeg;
    for (let i = 0; i < n; i++) {
      const t = n === 1 ? 0.5 : i / (n - 1);
      const rad = ((startDeg + (endDeg - startDeg) * t) * Math.PI) / 180;
      coords.push({ x: cx + rx * Math.cos(rad), y: cy - ry * Math.sin(rad) });
    }
  };
  addRow(innerCount, 90, 82, 152);
  addRow(outerCount, 134, 124, 162);
  return coords;
}

function renderSeatsDrawerTab(view) {
  const { job, meeting, seats, seat_cursors, active_runs } = view;
  const container = $("#seats-list");
  const addBtn = $("#btn-add-seat");

  const selectedSeat = state.selectedDrawerSeatId
    ? seats.find((s) => s.seat_id === state.selectedDrawerSeatId)
    : null;
  if (state.selectedDrawerSeatId && !selectedSeat) {
    state.selectedDrawerSeatId = null;
  }

  // Secondary View (二级菜单): Full Role Details
  if (selectedSeat) {
    addBtn.classList.add("hidden");
    const s = selectedSeat;
    const avatar = getSeatAvatar(s);
    const displayName = getSeatDisplayName(s);
    const customName = getSeatCustomName(s);
    const cursor = seat_cursors[s.name] ?? 0;
    const modelName = formatModelName(s);
    const th = thinkLabel(s);
    const provTagCls =
      s.provider === "human" ? "tag-amber" : s.provider === "codex" ? "tag-green" : "tag-indigo";

    container.innerHTML = `
      <div class="subview-nav">
        <button type="button" class="subview-back" id="btn-back-congress">‹ 返回议会席位图</button>
        <button type="button" class="ghost-link" id="btn-profile-avatar">更换头像</button>
      </div>

      <div class="glass-card profile-hero">
        ${renderAvatarHtml(avatar, { size: "lg", clickable: true, title: "点击更换头像", seatAttr: s.name })}
        <div class="profile-name">${esc(displayName)}</div>
        ${customName ? `<div class="small muted">原职务：${esc(s.name)}</div>` : ""}
        <div class="profile-tags">
          <span class="tag ${provTagCls}">${esc(providerLabel(s.provider))}</span>
          <span class="tag">${esc(sandboxLabel(s.sandbox))}</span>
          ${th ? `<span class="tag tag-accent">思考 ${esc(th)}</span>` : ""}
        </div>
        <div style="width:100%;margin-top:6px;display:flex;gap:6px">
          <input id="profile-nickname-input" class="input" style="font-size:12.5px;padding:6px 10px" value="${esc(customName)}" placeholder="自定义显示昵称（留空用原职务名）" />
          <button type="button" class="pill-btn pill-soft btn-xs" id="btn-profile-save-nick" style="height:33px">改名</button>
        </div>
      </div>

      <div class="glass-card">
        <div class="section-label">模型与运行参数</div>
        <div class="profile-kv-grid mt-8">
          <div class="profile-kv">
            <div class="profile-kv-label">底层模型</div>
            <div class="profile-kv-val" title="${esc(s.model || modelName)}">${esc(modelName)}</div>
          </div>
          <div class="profile-kv">
            <div class="profile-kv-label">思考强度</div>
            <div class="profile-kv-val">${esc(th || "—")}</div>
          </div>
          <div class="profile-kv">
            <div class="profile-kv-label">执行权限</div>
            <div class="profile-kv-val">${esc(sandboxLabel(s.sandbox))}</div>
          </div>
          <div class="profile-kv">
            <div class="profile-kv-label">增量游标</div>
            <div class="profile-kv-val">已读 #${cursor}</div>
          </div>
        </div>
        ${s.model ? `<div class="small muted mono mt-8">Model ID: ${esc(s.model)}</div>` : ""}
        ${s.provider !== "human" ? `
        <div class="seat-meta-row mt-8" style="padding-top:8px;border-top:1px solid var(--border)">
          <span class="small muted mono" title="${esc(s.external_session_id || "尚未建立会话")}">
            Session: ${s.external_session_id ? `${esc(s.external_session_id.slice(0, 12))}…` : "全新"}
          </span>
          <button type="button" class="pill-btn pill-soft btn-xs" id="btn-profile-reset-session" title="清空过长历史上下文与卡住的思考态，下次以全新会话启动">重置会话</button>
        </div>` : ""}
      </div>

      <div class="glass-card">
        <div class="section-label">职业与职责描述</div>
        <div class="seat-resp">${esc(s.responsibility)}</div>
      </div>

      <div class="glass-card">
        <div class="seat-meta-row">
          <div class="weight-inline">
            <span class="muted">投票权重</span>
            <input type="number" step="0.5" min="0" class="input weight-input" id="profile-weight-input" value="${s.vote_weight}" />
          </div>
          <div style="display:flex;gap:6px">
            <button type="button" class="pill-btn btn-xs" id="btn-profile-filter">只看 Ta</button>
            ${s.provider !== "human" ? `<button type="button" class="pill-btn pill-primary btn-xs" id="btn-profile-call">点名发言</button>` : ""}
          </div>
        </div>
      </div>
    `;

    $("#btn-back-congress").onclick = () => {
      state.selectedDrawerSeatId = null;
      renderSeatsDrawerTab(view);
    };
    $("#btn-profile-avatar").onclick = () => showAvatarStudioModal(s);
    const avEl = container.querySelector("[data-avatar-seat]");
    if (avEl) avEl.onclick = () => showAvatarStudioModal(s);

    const saveProfileNick = () => {
      const inp = $("#profile-nickname-input");
      if (!inp) return;
      setSeatCustomName(s, inp.value);
      renderChamber(false);
      renderInspector();
    };
    $("#btn-profile-save-nick").onclick = saveProfileNick;
    $("#profile-nickname-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        saveProfileNick();
      }
    });

    $("#profile-weight-input").addEventListener("change", async (e) => {
      const val = Number(e.target.value);
      if (Number.isNaN(val) || val < 0) return;
      try {
        await api(`/api/jobs/${job.job_id}/seats/${encodeURIComponent(s.name)}/weight`, {
          method: "PATCH",
          body: JSON.stringify({ vote_weight: val }),
        });
        toast(`已调整「${s.name}」权重为 ${val}`);
        refreshAll(false);
      } catch (err) {
        toast(`修改权重失败：${err.message}`, true);
      }
    });

    $("#btn-profile-filter").onclick = () => {
      state.seatFilter = state.seatFilter === s.name ? null : s.name;
      closeInspector();
      renderChamber(false);
    };

    const resetSessBtn = $("#btn-profile-reset-session");
    if (resetSessBtn) {
      resetSessBtn.onclick = async () => {
        try {
          const res = await api(`/api/jobs/${job.job_id}/seats/${encodeURIComponent(s.name)}/reset-session`, {
            method: "POST",
            body: JSON.stringify({ meeting_id: meeting?.meeting_id || null }),
          });
          const cleared = res.cleared_running_turns ? `（已清理 ${res.cleared_running_turns} 条卡住任务）` : "";
          toast(`已重置「${s.name}」底层会话${cleared}，下次发言将用清爽上下文`);
          refreshAll(false);
        } catch (err) {
          toast(`重置会话失败：${err.message}`, true);
        }
      };
    }

    const callBtn = $("#btn-profile-call");
    if (callBtn) {
      callBtn.onclick = async () => {
        try {
          await api(`/api/meetings/${meeting.meeting_id}/call-seat`, {
            method: "POST",
            body: JSON.stringify({ seat_name: s.name, wait: false }),
          });
          toast(`已邀请「${s.name}」发言`);
          closeInspector();
          refreshAll(true);
        } catch (err) {
          toast(`点名失败：${err.message}`, true);
        }
      };
    }
    return;
  }

  // Primary View: US Congress Semicircle Visualization + Compact Roster
  addBtn.classList.remove("hidden");
  const totalWeight = seats.reduce((acc, s) => acc + Number(s.vote_weight || 0), 0);
  const activeSet = new Set((active_runs || []).filter((r) => r.status === "running").map((r) => r.seat_name));

  // Group visually like a parliament: Antigravity left, Codex center, Human right (or speaker_order)
  const orderIndex = new Map((meeting.speaker_order || []).map((n, i) => [n, i]));
  const ordered = seats.slice().sort((a, b) => {
    const ia = orderIndex.has(a.name) ? orderIndex.get(a.name) : 999;
    const ib = orderIndex.has(b.name) ? orderIndex.get(b.name) : 999;
    return ia - ib;
  });

  const positions = computeCongressPositions(ordered.length);
  const spokes = [36, 72, 108, 144]
    .map((deg) => {
      const r = (deg * Math.PI) / 180;
      const x1 = 170 + 62 * Math.cos(r);
      const y1 = 174 - 56 * Math.sin(r);
      const x2 = 170 + 154 * Math.cos(r);
      const y2 = 174 - 142 * Math.sin(r);
      return `<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="var(--arc-line)" stroke-width="1" />`;
    })
    .join("");

  const congressSvg = `
    <svg class="congress-svg" viewBox="0 0 340 196" preserveAspectRatio="none" aria-hidden="true">
      <path d="M 16 174 A 154 142 0 0 1 324 174" fill="none" stroke="var(--arc-line)" stroke-width="1.3" />
      <path d="M 46 174 A 124 114 0 0 1 294 174" fill="none" stroke="var(--arc-line)" stroke-width="1.2" stroke-dasharray="3 4" />
      <path d="M 80 174 A 90 82 0 0 1 260 174" fill="none" stroke="var(--arc-line-accent)" stroke-width="1.2" />
      <path d="M 108 174 A 62 56 0 0 1 232 174" fill="none" stroke="var(--arc-line)" stroke-width="1" />
      ${spokes}
    </svg>
  `;

  const seatNodes = ordered
    .map((s, i) => {
      const p = positions[i];
      const leftPct = ((p.x / 340) * 100).toFixed(2);
      const topPct = ((p.y / 196) * 100).toFixed(2);
      const av = getSeatAvatar(s);
      const displayName = getSeatDisplayName(s);
      const customName = getSeatCustomName(s);
      const speakingCls = activeSet.has(s.name) ? "speaking" : "";
      const weightBadge =
        s.provider === "human"
          ? `<span class="arc-seat-badge human">×${s.vote_weight}</span>`
          : `<span class="arc-seat-badge">×${s.vote_weight}</span>`;
      return `
        <div
          class="congress-seat ${speakingCls}"
          style="left:${leftPct}%;top:${topPct}%"
          data-open-seat="${esc(s.seat_id)}"
          title="点击查看「${esc(displayName)}${customName ? `（${esc(s.name)}）` : ""}」详细职业与模型信息"
        >
          <div class="arc-seat-avatar-wrap">
            ${renderAvatarHtml(av, { size: "sm" })}
            ${weightBadge}
          </div>
          <span class="congress-seat-label">${esc(displayName)}</span>
        </div>
      `;
    })
    .join("");

  const counts = { antigravity: 0, codex: 0, human: 0 };
  for (const s of seats) {
    if (counts[s.provider] !== undefined) counts[s.provider] += 1;
  }
  const legendItems = [];
  if (counts.antigravity) {
    legendItems.push(`<span class="legend-item"><span class="legend-dot" style="background:var(--indigo)"></span>Antigravity (${counts.antigravity})</span>`);
  }
  if (counts.codex) {
    legendItems.push(`<span class="legend-item"><span class="legend-dot" style="background:var(--green)"></span>Codex (${counts.codex})</span>`);
  }
  if (counts.human) {
    legendItems.push(`<span class="legend-item"><span class="legend-dot" style="background:var(--amber)"></span>人类 (${counts.human})</span>`);
  }

  const rosterRows = ordered
    .map((s) => {
      const av = getSeatAvatar(s);
      const displayName = getSeatDisplayName(s);
      const customName = getSeatCustomName(s);
      const modelName = formatModelName(s);
      const th = thinkLabel(s);
      const roleBit = customName ? `${s.name} · ` : "";
      const metaLine =
        s.provider === "human"
          ? `${roleBit}人类席位 · 投票权重 ×${s.vote_weight}`
          : `${roleBit}${modelName}${th ? ` · 思考 ${th}` : ""} · ×${s.vote_weight}`;
      return `
        <button type="button" class="roster-row" data-open-seat="${esc(s.seat_id)}">
          ${renderAvatarHtml(av, { size: "xs" })}
          <div class="roster-row-body">
            <div class="roster-row-name">${esc(displayName)}</div>
            <div class="roster-row-meta">${esc(metaLine)}</div>
          </div>
          <span class="roster-chevron">›</span>
        </button>
      `;
    })
    .join("");

  container.innerHTML = `
    <div class="congress-card">
      <div class="congress-head">
        <span class="congress-title">议会席位分布</span>
        <span class="congress-sub">点击头像查看职业详情</span>
      </div>
      <div class="congress-stage">
        ${congressSvg}
        ${seatNodes}
        <div class="congress-rostrum">
          <div class="congress-rostrum-big">${seats.length} 席</div>
          <div class="congress-rostrum-sub">总权重 ${totalWeight}</div>
        </div>
      </div>
      <div class="congress-legend">${legendItems.join("")}</div>
    </div>

    <div class="section-label mt-12">成员索引</div>
    <div class="roster-list">${rosterRows}</div>
  `;

  container.querySelectorAll("[data-open-seat]").forEach((el) => {
    el.addEventListener("click", () => {
      state.selectedDrawerSeatId = el.dataset.openSeat;
      renderSeatsDrawerTab(view);
    });
  });
}

function renderInspector() {
  const view = state.meetingView;
  if (!view) return;
  const { job, meeting, seats, seat_cursors, motions, snapshots, recent_callbacks } = view;

  $("#cnt-seats").textContent = seats.length;
  $("#cnt-motions").textContent = motions.length;
  $("#cnt-snaps").textContent = snapshots.length;
  $("#btn-add-seat").classList.remove("hidden");
  $("#btn-new-motion").classList.remove("hidden");
  $("#save-box").classList.remove("hidden");

  // 1. Seats Tab — Image 4: US Congress Semicircle Visualization + Secondary Role Detail View
  renderSeatsDrawerTab(view);

  // 2. Motions & Weighted Voting Tab
  const humanSeat = seats.find((s) => s.provider === "human");
  const seatsByName = new Map(seats.map((s) => [s.name, s]));
  const motionsList = $("#motions-list");
  if (motions.length === 0) {
    motionsList.innerHTML = `<div class="empty-hint">暂无动议，可随时发起表决。</div>`;
  } else {
    motionsList.innerHTML = motions
      .slice()
      .reverse()
      .map((m) => {
        const t = m.tally;
        const stCls = t.status === "passed" ? "tag-green" : t.status === "rejected" ? "tag-red" : "tag-amber";
        const stTxt = t.status === "passed" ? "已通过" : t.status === "rejected" ? "未通过" : "表决中";
        const pct = Math.round((t.support_ratio || 0) * 100);
        const threshPct = Math.round((t.pass_threshold || 0.5) * 100);

        const tallyChips = Object.entries(t.weighted_totals)
          .map(
            ([opt, w]) =>
              `<span class="tag">${esc(opt)} <strong>${w}</strong> (${t.raw_counts[opt] || 0}票)</span>`
          )
          .join("");

        const humanVoteBox =
          t.status === "open"
            ? `
            <div class="human-vote-box">
              <div class="small muted">
                👑 人类高权重投票（${humanSeat ? `${esc(humanSeat.name)} · ×${humanSeat.vote_weight}` : "未设人类席位"}）
              </div>
              <input class="input mt-8 human-vote-reason" data-motion="${esc(m.motion_id)}" placeholder="投票理由（可选）" />
              <div class="vote-btn-row">
                ${m.options
                  .map(
                    (opt) =>
                      `<button class="pill-btn pill-primary btn-xs btn-human-vote" data-motion="${esc(m.motion_id)}" data-choice="${esc(opt)}">${esc(opt)}</button>`
                  )
                  .join("")}
              </div>
              <div class="vote-btn-row">
                <button class="pill-btn pill-soft btn-xs btn-call-ai-votes" data-motion="${esc(m.motion_id)}">召集 AI 投票</button>
                <button class="pill-btn btn-xs btn-finalize-motion" data-motion="${esc(m.motion_id)}">计票结案</button>
              </div>
            </div>
          `
            : "";

        const votesRows = t.votes
          .map((v) => {
            const seatMatch = seatsByName.get(v.seat_name);
            const av = getSeatAvatar(seatMatch || v.seat_name, v.provider);
            const vDisplay = getSeatDisplayName(seatMatch, v.seat_name);
            const vCustom = getSeatCustomName(seatMatch);
            return `
              <div class="vote-row">
                <div class="vote-row-top">
                  <span class="vote-voter">
                    ${renderAvatarHtml(av, { size: "xs" })}
                    <strong>${esc(vDisplay)}</strong>
                    ${vCustom ? `<span class="muted small">(${esc(v.seat_name)})</span>` : ""}
                  </span>
                  <span class="tag">${esc(v.choice)} · ×${v.weight}</span>
                </div>
                ${v.reason ? `<div class="muted small mt-4">${esc(v.reason)}</div>` : ""}
              </div>
            `;
          })
          .join("");

        return `
          <div class="glass-card">
            <div class="motion-head">
              <div class="card-title">${esc(m.title)}</div>
              <span class="tag ${stCls}">${stTxt}</span>
            </div>
            ${m.description ? `<div class="small muted">${esc(m.description)}</div>` : ""}
            <div class="tally-bar-wrap">
              <div class="tally-bar-fill" style="width:${pct}%"></div>
              <div class="tally-threshold" style="left:${threshPct}%"></div>
            </div>
            <div class="small muted">
              加权支持率 <strong>${pct}%</strong>（阈值 &gt; ${threshPct}%） · 人类：${t.human_voted ? "已投" : "待投"}
            </div>
            <div class="tally-grid">${tallyChips}</div>
            ${humanVoteBox}
            ${votesRows ? `<div class="vote-list">${votesRows}</div>` : ""}
          </div>
        `;
      })
      .join("");

    motionsList.querySelectorAll(".btn-human-vote").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!humanSeat) return toast("请先添加人类席位", true);
        const mid = btn.dataset.motion;
        const reasonInput = motionsList.querySelector(`.human-vote-reason[data-motion="${mid}"]`);
        try {
          await api(`/api/motions/${mid}/vote`, {
            method: "POST",
            body: JSON.stringify({
              seat_name: humanSeat.name,
              choice: btn.dataset.choice,
              reason: reasonInput ? reasonInput.value.trim() : "",
              finalize: false,
            }),
          });
          toast(`已投出人类高权重票：${btn.dataset.choice}（×${humanSeat.vote_weight}）`);
          refreshAll(false);
        } catch (err) {
          toast(`投票失败：${err.message}`, true);
        }
      });
    });

    motionsList.querySelectorAll(".btn-call-ai-votes").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api(`/api/motions/${btn.dataset.motion}/call-ai-votes`, {
            method: "POST",
            body: JSON.stringify({ wait: false, parallel: true }),
          });
          toast("已召集各 AI 席位投票");
          refreshAll(false);
        } catch (err) {
          toast(`召集失败：${err.message}`, true);
        }
      });
    });

    motionsList.querySelectorAll(".btn-finalize-motion").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await api(`/api/motions/${btn.dataset.motion}/tally`, {
            method: "POST",
            body: JSON.stringify({ finalize: true }),
          });
          toast(`动议已结案：${res.tally.passed ? "通过" : "未通过"}`);
          refreshAll(false);
        } catch (err) {
          toast(`结案失败：${err.message}`, true);
        }
      });
    });
  }

  // 3. Snapshots & Callbacks Tab
  const snapsList = $("#snapshots-list");
  if (snapshots.length === 0) {
    snapsList.innerHTML = `<div class="empty-hint">尚未手动保存过快照。</div>`;
  } else {
    snapsList.innerHTML = snapshots
      .map(
        (s) => `
        <div class="glass-card">
          <div class="vote-row-top">
            <strong>${esc(s.label || "会议快照")}</strong>
            <span class="muted small">${fmtDateTime(s.created_at)}</span>
          </div>
          <div class="small muted mt-4">共 ${s.event_count} 条记录</div>
          <div class="snap-path">${esc(s.markdown_path)}</div>
        </div>
      `
      )
      .join("");
  }

  const cbList = $("#callbacks-list");
  if (!recent_callbacks || recent_callbacks.length === 0) {
    cbList.innerHTML = `<div class="empty-hint">暂无回调记录。</div>`;
  } else {
    cbList.innerHTML = recent_callbacks
      .slice(0, 12)
      .map(
        (c) => `
        <div class="vote-row">
          <div class="vote-row-top">
            <span class="mono">${esc(c.event_name)}</span>
            <span class="muted small">${fmtTime(c.created_at)}</span>
          </div>
          <div class="small muted">status=${esc(c.status)}${c.task_id ? ` · ${esc(c.task_id)}` : ""}</div>
        </div>
      `
      )
      .join("");
  }
}

// ---------- Avatar Studio Modal ----------

function cropImageToDataUrl(file, size = 160) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("读取图片失败"));
    reader.onload = () => {
      const img = new Image();
      img.onerror = () => reject(new Error("无法解析图片"));
      img.onload = () => {
        const canvas = document.createElement("canvas");
        canvas.width = size;
        canvas.height = size;
        const ctx = canvas.getContext("2d");
        const minSide = Math.min(img.width, img.height);
        const sx = (img.width - minSide) / 2;
        const sy = (img.height - minSide) / 2;
        ctx.drawImage(img, sx, sy, minSide, minSide, 0, 0, size, size);
        let dataUrl = canvas.toDataURL("image/webp", 0.86);
        if (!dataUrl.startsWith("data:image/webp")) dataUrl = canvas.toDataURL("image/jpeg", 0.86);
        resolve(dataUrl);
      };
      img.src = String(reader.result);
    };
    reader.readAsDataURL(file);
  });
}

function showAvatarStudioModal(seat) {
  let draft = { ...getSeatAvatar(seat) };

  const renderPreview = () => {
    const holder = $("#av-preview-holder");
    if (holder) holder.innerHTML = renderAvatarHtml(draft, { size: "lg" });
  };

  const presetsHtml = PRESET_EMOJIS.map(
    (em) =>
      `<button type="button" class="preset-btn ${draft.type === "emoji" && draft.value === em ? "selected" : ""}" data-emoji="${esc(em)}">${em}</button>`
  ).join("");

  const swatchesHtml = RING_COLORS.map(
    (c) =>
      `<button type="button" class="swatch ${draft.ringColor === c.hex ? "selected" : ""}" style="background:${c.hex}" title="${c.name}" data-color="${c.hex}"></button>`
  ).join("");

  openModal(
    `自定义「${getSeatDisplayName(seat)}」头像与昵称`,
    `
      <div class="avatar-studio-top">
        <div id="av-preview-holder">${renderAvatarHtml(draft, { size: "lg" })}</div>
        <div class="avatar-studio-actions">
          <div class="small muted">上传任意图片自动裁切压缩并永久保存，帮你一眼区分每位成员。</div>
          <div class="avatar-upload-row">
            <label class="pill-btn pill-primary btn-xs" style="cursor:pointer">
              📷 上传图片
              <input id="av-file-input" type="file" accept="image/*" style="display:none" />
            </label>
            <button type="button" id="av-reset-btn" class="pill-btn btn-xs">恢复默认</button>
          </div>
        </div>
      </div>

      <div class="field">
        <label>自定义显示名称（原职务「${esc(seat.name)}」照常保留）</label>
        <input id="av-nickname-input" class="input" value="${esc(getSeatCustomName(seat))}" placeholder="例如：小美 / QA-性能组 / 老王（留空使用原职务名）" />
      </div>

      <div class="field">
        <label>角色徽章预设</label>
        <div class="preset-grid" id="av-preset-grid">${presetsHtml}</div>
      </div>

      <div class="form-row-2">
        <div class="field">
          <label>自定义文字（1–2 字）</label>
          <input id="av-initials-input" class="input" maxlength="3" placeholder="例如：策 / 程 / QA" value="${draft.type === "initials" ? esc(draft.value) : ""}" />
        </div>
        <div class="field">
          <label>色环颜色</label>
          <div class="color-swatches" id="av-swatches">${swatchesHtml}</div>
        </div>
      </div>

      <label class="checkbox-row">
        <input id="av-apply-by-name" type="checkbox" checked />
        <span>同名岗位「${esc(seat.name)}」后续会议自动沿用此头像</span>
      </label>

      <div style="display:flex;gap:12px;padding-top:6px;border-top:1px solid var(--border)">
        <button type="button" id="av-export-json" class="ghost-link">导出头像备份</button>
        <label class="ghost-link" style="cursor:pointer">
          导入头像备份
          <input id="av-import-json" type="file" accept="application/json" style="display:none" />
        </label>
      </div>
    `,
    `<button class="pill-btn" id="m-cancel">取消</button>
     <button class="pill-btn pill-primary" id="m-submit">保存头像</button>`
  );

  $("#av-file-input").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      draft.type = "image";
      draft.value = await cropImageToDataUrl(file, 160);
      $("#av-preset-grid").querySelectorAll(".preset-btn").forEach((b) => b.classList.remove("selected"));
      renderPreview();
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("#av-preset-grid").querySelectorAll(".preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("#av-preset-grid").querySelectorAll(".preset-btn").forEach((b) => b.classList.remove("selected"));
      btn.classList.add("selected");
      draft.type = "emoji";
      draft.value = btn.dataset.emoji;
      $("#av-initials-input").value = "";
      renderPreview();
    });
  });

  $("#av-initials-input").addEventListener("input", (e) => {
    const val = e.target.value.trim();
    if (val) {
      draft.type = "initials";
      draft.value = val;
      $("#av-preset-grid").querySelectorAll(".preset-btn").forEach((b) => b.classList.remove("selected"));
      renderPreview();
    }
  });

  $("#av-swatches").querySelectorAll(".swatch").forEach((sw) => {
    sw.addEventListener("click", () => {
      $("#av-swatches").querySelectorAll(".swatch").forEach((b) => b.classList.remove("selected"));
      sw.classList.add("selected");
      draft.ringColor = sw.dataset.color;
      renderPreview();
    });
  });

  $("#av-reset-btn").addEventListener("click", () => {
    delete state.avatars.bySeatId[seat.seat_id];
    delete state.avatars.byName[seat.name];
    saveAvatarStore();
    closeModal();
    toast(`已恢复「${seat.name}」默认头像`);
    renderChamber(false);
    renderInspector();
  });

  $("#av-export-json").addEventListener("click", () => {
    const payload = { ...state.avatars, nicknames: state.nicknames };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "westminster-profiles.json";
    a.click();
    URL.revokeObjectURL(url);
    toast("已导出头像与昵称备份");
  });

  $("#av-import-json").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const parsed = JSON.parse(await file.text());
      state.avatars = {
        bySeatId: { ...state.avatars.bySeatId, ...(parsed.bySeatId || {}) },
        byName: { ...state.avatars.byName, ...(parsed.byName || {}) },
      };
      if (parsed.nicknames && typeof parsed.nicknames === "object") {
        state.nicknames = { ...state.nicknames, ...parsed.nicknames };
        saveNicknameStore();
      }
      saveAvatarStore();
      closeModal();
      toast("已导入头像与昵称配置");
      renderChamber(false);
      renderInspector();
    } catch (_) {
      toast("无效的配置文件", true);
    }
  });

  $("#m-cancel").onclick = closeModal;
  $("#m-submit").onclick = () => {
    state.avatars.bySeatId[seat.seat_id] = { ...draft };
    if ($("#av-apply-by-name").checked) state.avatars.byName[seat.name] = { ...draft };
    saveAvatarStore();
    const nickEl = $("#av-nickname-input");
    if (nickEl) {
      const cleaned = nickEl.value.trim();
      if (!cleaned || cleaned === seat.name) delete state.nicknames[seat.seat_id];
      else state.nicknames[seat.seat_id] = cleaned;
      saveNicknameStore();
    }
    closeModal();
    toast(`已保存「${getSeatDisplayName(seat)}」配置`);
    renderChamber(false);
    renderInspector();
  };
}

// ---------- Actions & Modals ----------

async function handleSend() {
  const view = state.meetingView;
  if (!view) return toast("请先选择一场会议", true);
  const input = $("#composer-input");
  const text = input.value.trim();
  const mid = view.meeting.meeting_id;
  const targets = Array.from(state.selectedTargets);

  try {
    if (state.composerMode === "human") {
      if (!text) return;
      await api(`/api/meetings/${mid}/human/speak`, {
        method: "POST",
        body: JSON.stringify({ content: text, target_seats: targets }),
      });
      input.value = "";
      autoResizeTextarea(input);
      toast("发言已送出");
    } else if (state.composerMode === "note") {
      if (!text) return;
      await api(`/api/meetings/${mid}/speaker/note`, {
        method: "POST",
        body: JSON.stringify({ content: text, target_seats: targets }),
      });
      input.value = "";
      autoResizeTextarea(input);
      toast("议长备注已发布");
    } else if (state.composerMode === "call") {
      const seatName = $("#composer-call-seat").value;
      if (!seatName) return toast("没有可点名的 AI 席位", true);
      await api(`/api/meetings/${mid}/call-seat`, {
        method: "POST",
        body: JSON.stringify({
          seat_name: seatName,
          instruction: text || null,
          target_seats: targets,
          wait: false,
        }),
      });
      input.value = "";
      autoResizeTextarea(input);
      toast(`已邀请「${seatName}」发言`);
    }
    refreshAll(true);
  } catch (err) {
    toast(`发送失败：${err.message}`, true);
  }
}

function autoResizeTextarea(el) {
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, 140) + "px";
}

async function saveCurrentMeeting(label = "", archive = false) {
  const view = state.meetingView;
  if (!view) return;
  try {
    const res = await api(`/api/meetings/${view.meeting.meeting_id}/save`, {
      method: "POST",
      body: JSON.stringify({ label, archive }),
    });
    toast(`已保存：${res.markdown_path}`);
    refreshAll(false);
  } catch (err) {
    toast(`保存失败：${err.message}`, true);
  }
}

function openModal(title, bodyHtml, footerHtml) {
  $("#modal-title").textContent = title;
  $("#modal-body").innerHTML = bodyHtml;
  $("#modal-footer").innerHTML = footerHtml;
  $("#modal-backdrop").classList.remove("hidden");
}

function closeModal() {
  $("#modal-backdrop").classList.add("hidden");
}

function showNewJobModal() {
  openModal(
    "新建工作空间",
    `
      <div class="field"><label>工作名称</label><input id="m-job-name" class="input" placeholder="例如：我的多智能体研发项目" /></div>
      <div class="field"><label>工作目录</label><input id="m-job-cwd" class="input" placeholder="例如：/path/to/project 或 D:\Projects\MyApp" /></div>
      <div class="field"><label>项目说明</label><textarea id="m-job-desc" class="textarea" rows="2"></textarea></div>
      <label class="checkbox-row"><input id="m-job-auto-human" type="checkbox" checked /><span>自动附带「人类主席」席位（权重 3.0）</span></label>
    `,
    `<button class="pill-btn" id="m-cancel">取消</button><button class="pill-btn pill-primary" id="m-submit">创建</button>`
  );
  $("#m-cancel").onclick = closeModal;
  $("#m-submit").onclick = async () => {
    const name = $("#m-job-name").value.trim();
    const cwd = $("#m-job-cwd").value.trim();
    if (!name || !cwd) return toast("请填写名称和目录", true);
    const seats = $("#m-job-auto-human").checked
      ? [{ name: "人类主席", provider: "human", responsibility: "保留人类发言权与高权重拍板权", vote_weight: 3.0 }]
      : [];
    try {
      await api("/api/jobs", {
        method: "POST",
        body: JSON.stringify({ name, cwd, description: $("#m-job-desc").value.trim(), seats }),
      });
      closeModal();
      toast(`已创建工作「${name}」`);
      refreshAll(false);
    } catch (err) {
      toast(`创建失败：${err.message}`, true);
    }
  };
}

function showNewMeetingModal() {
  const jobs = state.overview.jobs;
  if (jobs.length === 0) return showNewJobModal();
  const jobOpts = jobs.map((j) => `<option value="${esc(j.job_id)}">${esc(j.name)} (${j.seats.length}席)</option>`).join("");
  openModal(
    "拉起新会议",
    `
      <div class="field"><label>所属工作</label><select id="m-mtg-job" class="select">${jobOpts}</select></div>
      <div class="field"><label>会议主题</label><input id="m-mtg-title" class="input" placeholder="例如：方案评审" /></div>
      <div class="field"><label>议题内容</label><textarea id="m-mtg-agenda" class="textarea" rows="3"></textarea></div>
      <div class="field">
        <label>转发模式</label>
        <select id="m-mtg-mode" class="select">
          <option value="packaged_push">打包转发（packaged_push）</option>
          <option value="incremental_pull">增量检索（incremental_pull）</option>
        </select>
      </div>
    `,
    `<button class="pill-btn" id="m-cancel">取消</button><button class="pill-btn pill-primary" id="m-submit">开始会议</button>`
  );
  $("#m-cancel").onclick = closeModal;
  $("#m-submit").onclick = async () => {
    const title = $("#m-mtg-title").value.trim();
    const agenda = $("#m-mtg-agenda").value.trim();
    if (!title || !agenda) return toast("请填写主题与议题", true);
    try {
      const res = await api("/api/meetings", {
        method: "POST",
        body: JSON.stringify({
          job_id: $("#m-mtg-job").value,
          title,
          agenda,
          delivery_mode: $("#m-mtg-mode").value,
        }),
      });
      closeModal();
      selectMeeting(res.meeting.meeting_id);
    } catch (err) {
      toast(`创建失败：${err.message}`, true);
    }
  };
}

function showAddSeatModal() {
  const view = state.meetingView;
  if (!view) return;
  openModal(
    `添加新席位`,
    `
      <div class="form-row-2">
        <div class="field"><label>岗位名称</label><input id="m-seat-name" class="input" placeholder="策划 / 程序 / QA" /></div>
        <div class="field">
          <label>引擎</label>
          <select id="m-seat-provider" class="select">
            <option value="antigravity">Antigravity (Turbo · XHigh)</option>
            <option value="codex">Codex (完全访问 · XHigh)</option>
            <option value="human">人类席位 (权重 3.0)</option>
          </select>
        </div>
      </div>
      <div class="field"><label>职责</label><textarea id="m-seat-resp" class="textarea" rows="2"></textarea></div>
      <div class="form-row-2">
        <div class="field"><label>投票权重</label><input id="m-seat-weight" class="input" type="number" step="0.5" placeholder="AI=1 / 人类=3" /></div>
        <div class="field">
          <label>权限级别</label>
          <select id="m-seat-sandbox" class="select">
            <option value="">默认</option>
            <option value="turbo">Turbo</option>
            <option value="danger-full-access">完全访问</option>
            <option value="workspace-write">工作区可写</option>
            <option value="read-only">只读</option>
          </select>
        </div>
      </div>
      <div class="field">
        <label>思考等级</label>
        <select id="m-seat-think" class="select">
          <option value="">默认 Extra High (xhigh)</option>
          <option value="xhigh">Extra High (xhigh)</option>
          <option value="high">High (high)</option>
          <option value="medium">Medium (medium)</option>
          <option value="low">Low (low)</option>
        </select>
      </div>
    `,
    `<button class="pill-btn" id="m-cancel">取消</button><button class="pill-btn pill-primary" id="m-submit">添加</button>`
  );
  $("#m-cancel").onclick = closeModal;
  $("#m-submit").onclick = async () => {
    const name = $("#m-seat-name").value.trim();
    const provider = $("#m-seat-provider").value;
    if (!name) return toast("请输入名称", true);
    const weightRaw = $("#m-seat-weight").value.trim();
    const thinkRaw = $("#m-seat-think").value;
    try {
      await api(`/api/jobs/${view.job.job_id}/seats`, {
        method: "POST",
        body: JSON.stringify({
          name,
          provider,
          responsibility: $("#m-seat-resp").value.trim() || name,
          vote_weight: weightRaw ? Number(weightRaw) : null,
          sandbox: $("#m-seat-sandbox").value || null,
          thought_level: provider === "antigravity" ? thinkRaw || null : null,
          effort: provider === "codex" ? thinkRaw || null : null,
        }),
      });
      closeModal();
      toast(`已添加「${name}」`);
      refreshAll(false);
    } catch (err) {
      toast(`添加失败：${err.message}`, true);
    }
  };
}

function showNewMotionModal() {
  const view = state.meetingView;
  if (!view) return;
  openModal(
    "发起加权表决",
    `
      <div class="field"><label>动议标题</label><input id="m-mot-title" class="input" placeholder="例如：通过第一阶段方案" /></div>
      <div class="field"><label>说明</label><textarea id="m-mot-desc" class="textarea" rows="2"></textarea></div>
      <div class="field"><label>选项（逗号分隔）</label><input id="m-mot-opts" class="input" value="赞成, 反对, 弃权" /></div>
    `,
    `<button class="pill-btn" id="m-cancel">取消</button><button class="pill-btn pill-primary" id="m-submit">发起</button>`
  );
  $("#m-cancel").onclick = closeModal;
  $("#m-submit").onclick = async () => {
    const title = $("#m-mot-title").value.trim();
    if (!title) return toast("请输入动议标题", true);
    const options = $("#m-mot-opts").value.split(/[,，]/).map((s) => s.trim()).filter(Boolean);
    try {
      await api(`/api/meetings/${view.meeting.meeting_id}/motions`, {
        method: "POST",
        body: JSON.stringify({
          title,
          description: $("#m-mot-desc").value.trim(),
          options: options.length >= 2 ? options : ["赞成", "反对", "弃权"],
          pass_option: options[0] || "赞成",
        }),
      });
      closeModal();
      toast(`已发起动议「${title}」`);
      refreshAll(false);
    } catch (err) {
      toast(`发起失败：${err.message}`, true);
    }
  };
}

// ---------- Wire Events ----------

function initBindings() {
  applyTheme(document.documentElement.getAttribute("data-theme") || "light");

  $("#btn-theme-toggle").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme") || "light";
    applyTheme(cur === "dark" ? "light" : "dark");
  });

  const toggleRail = () => $("#app").classList.toggle("rail-collapsed");
  $("#btn-toggle-rail").addEventListener("click", toggleRail);
  $("#btn-close-rail").addEventListener("click", toggleRail);

  $("#btn-toggle-inspector").addEventListener("click", () => {
    if (state.inspectorOpen) closeInspector();
    else openInspector();
  });
  $("#btn-close-inspector").addEventListener("click", closeInspector);
  $("#inspector-backdrop").addEventListener("click", closeInspector);
  $("#btn-open-votes").addEventListener("click", () => openInspector("votes"));
  $("#floating-vote-arc").addEventListener("click", () => openInspector("votes"));

  $("#btn-toggle-agenda").addEventListener("click", () => {
    state.agendaOpen = !state.agendaOpen;
    renderChamber(false);
  });
  $("#btn-agenda-close").addEventListener("click", () => {
    state.agendaOpen = false;
    renderChamber(false);
  });

  const moreMenu = $("#more-menu");
  $("#btn-more-menu").addEventListener("click", (e) => {
    e.stopPropagation();
    moreMenu.classList.toggle("hidden");
  });
  document.addEventListener("click", () => moreMenu.classList.add("hidden"));

  $("#btn-toggle-arc").addEventListener("click", () => {
    state.arcVisible = !state.arcVisible;
    renderChamber(false);
  });

  $("#btn-toggle-secondary-all").addEventListener("click", () => {
    state.showAllSecondary = !state.showAllSecondary;
    renderChamber(false);
  });

  $("#btn-clear-seat-filter").addEventListener("click", () => {
    state.seatFilter = null;
    renderChamber(false);
  });

  $("#search-input").addEventListener("input", (e) => {
    state.searchText = e.target.value;
    renderMeetingList();
  });

  $("#status-filter").querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("#status-filter").querySelectorAll("button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.statusFilter = btn.dataset.status;
      renderMeetingList();
    });
  });

  $("#event-filter-chips").querySelectorAll(".f-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("#event-filter-chips").querySelectorAll(".f-pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.eventFilter = btn.dataset.filter;
      renderChamber(false);
    });
  });

  $("#inspector-tabs").querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", () => switchInspectorTab(btn.dataset.tab));
  });

  $("#composer-mode").querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("#composer-mode").querySelectorAll("button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.composerMode = btn.dataset.mode;
      const callWrap = $("#composer-call-seat-wrap");
      const inp = $("#composer-input");
      if (state.composerMode === "call") {
        callWrap.classList.remove("hidden");
        inp.placeholder = "可选：给该 AI 的具体提示（留空直接邀请发言）…";
      } else if (state.composerMode === "note") {
        callWrap.classList.add("hidden");
        inp.placeholder = "发布议长阶段总结或备注…";
      } else {
        callWrap.classList.add("hidden");
        inp.placeholder = "说点什么加入讨论…（Enter 换行，Ctrl+Enter 发送）";
      }
    });
  });

  const composerInput = $("#composer-input");
  composerInput.addEventListener("input", () => autoResizeTextarea(composerInput));
  composerInput.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      handleSend();
    }
  });
  $("#btn-send").addEventListener("click", handleSend);

  $("#btn-run-round").addEventListener("click", async () => {
    if (!state.meetingView) return;
    try {
      await api(`/api/meetings/${state.meetingView.meeting.meeting_id}/run-round`, {
        method: "POST",
        body: JSON.stringify({ include_human: false, wait: false }),
      });
      toast("已开启新一轮讨论");
      refreshAll(true);
    } catch (err) {
      toast(`启动失败：${err.message}`, true);
    }
  });

  $("#btn-toggle-mode").addEventListener("click", async () => {
    if (!state.meetingView) return;
    const next =
      state.meetingView.meeting.delivery_mode === "packaged_push"
        ? "incremental_pull"
        : "packaged_push";
    try {
      await api(`/api/meetings/${state.meetingView.meeting.meeting_id}/routing`, {
        method: "POST",
        body: JSON.stringify({ delivery_mode: next }),
      });
      toast(`已切换为「${next === "packaged_push" ? "打包转发" : "增量检索"}」`);
      refreshAll(false);
    } catch (err) {
      toast(`切换失败：${err.message}`, true);
    }
  });

  $("#btn-save-meeting").addEventListener("click", () => saveCurrentMeeting("", false));
  $("#btn-save-snapshot-submit").addEventListener("click", () => {
    saveCurrentMeeting($("#save-label-input").value.trim(), $("#save-archive-chk").checked);
    $("#save-label-input").value = "";
  });

  $("#btn-export-md").addEventListener("click", () => {
    if (state.meetingView) location.href = `/api/meetings/${state.meetingView.meeting.meeting_id}/export?format=md`;
  });
  $("#btn-export-json").addEventListener("click", () => {
    if (state.meetingView) location.href = `/api/meetings/${state.meetingView.meeting.meeting_id}/export?format=json`;
  });

  $("#btn-archive-meeting").addEventListener("click", async () => {
    if (!state.meetingView) return;
    const willArchive = state.meetingView.meeting.status !== "archived";
    try {
      await api(`/api/meetings/${state.meetingView.meeting.meeting_id}/archive`, {
        method: "POST",
        body: JSON.stringify({ archived: willArchive }),
      });
      toast(willArchive ? "会议已归档" : "会议已重新打开");
      refreshAll(false);
    } catch (err) {
      toast(`更新失败：${err.message}`, true);
    }
  });

  $("#btn-new-job").addEventListener("click", showNewJobModal);
  $("#btn-new-meeting").addEventListener("click", showNewMeetingModal);
  $("#btn-add-seat").addEventListener("click", showAddSeatModal);
  $("#btn-new-motion").addEventListener("click", showNewMotionModal);
  $("#modal-close").addEventListener("click", closeModal);
  $("#modal-backdrop").addEventListener("click", (e) => {
    if (e.target.id === "modal-backdrop") closeModal();
  });
}

initBindings();
refreshAll(true).then(connectSSE);
