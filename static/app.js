import * as THREE from 'three';
import { OrbitControls } from '/static/vendor/OrbitControls.js';
import { HAS_CATEGORIES, HAS_TOTAL, HAS_REPO } from '/static/has2020.js?v=9q-r6';

const EARTH_RADIUS_KM = 6378.137;
const GS_LAT = 34.3416 * Math.PI / 180;
const GS_LON = 108.9398 * Math.PI / 180;

let team = null;
let metrics = {};
let allOrbits = {};
let track = [];
let topology = null;
let discoveredIds = new Set();
let busStatus = null;
let linkAttitude = null;
let probeRoute = [];
let probeLinks = [];
let universe = null;
let challenges = [];
let challengeBySlug = {};
let solvedSlugs = new Set();
let gsSolvedIds = new Set();
let accessInfo = null;
let backboneData = null;
let backboneSwitchSeen = null;
let challengeSwitchBusy = false;
let ws = null;
let activeOrbit = "leo";
let framed = false;
let pendingFrame = null;
let lastHandoverSeq = null;
let lastRouteKey = null;
let lastTopologyOrbit = null;
let defaultChallengeSynced = false;
let selectedSlug = null;
// setView 会把 hash 改成当前视图，深链带的 #attack 必须在这里先记下来，
// 否则启动时那次"降级到指挥中心"的 setView 会把意图覆盖掉。
const BOOT_HASH = location.hash;
const BOOT_DEEP_SAT = new URLSearchParams(location.search).get("sat");
// 深链要进攻击台但目标还没选出来：这中间不要弹"未锁定目标"的警告，
// 否则用户按链接进来先吃一条自己没法处理的提示。
let pendingDeepAttack = BOOT_HASH === "#attack" && !!BOOT_DEEP_SAT;
let pendingFlySlug = null;
let pendingSlug = null;
let ncCmd = "";
let satScreen = [];
let bridgeHits = [];
let flight = null;
let pointerDown = null;
// 已在本次会话里自动探测过的星，避免定时刷新反复发探测包
const autoProbed = new Set();
let toastTimer = 0;
let editionInfo = null;      // 服务端真实形态与能力（唯一可信，闸门以它为准）
let serverEdition = null;    // 服务端下发的形态值
let viewEdition = null;      // 前端演示预览形态，只影响界面，不改服务端能力
let lastServerEdition = null; // 上一帧服务端形态，运维切了环境变量时预览自动归位

const $ = (id) => document.getElementById(id);

const EDITION_VIEW_KEY = "orbit-edition-view";
const EDITION_LABEL = { ctf: "CTF 版", range: "演练版" };

/* 形态徽标只切界面预览，服务端能力不变。 */
function renderEditionBadge() {
  const badge = $("edition-badge");
  if (!badge) return;
  const isPreview = viewEdition !== serverEdition;
  badge.textContent = EDITION_LABEL[viewEdition] || viewEdition || "···";
  badge.title = isPreview
    ? `界面预览：${EDITION_LABEL[viewEdition]} · 点击切回`
    : "切换界面预览：CTF 版 / 演练版";
  badge.classList.toggle("previewing", !!isPreview);
}

function setViewEdition(next, announce = true) {
  if (next !== "ctf" && next !== "range") return;
  if (!serverEdition) return;
  viewEdition = next;
  document.body.dataset.edition = next;
  try { localStorage.setItem(EDITION_VIEW_KEY, next); } catch (e) { /* 无痕模式忽略 */ }
  renderEditionBadge();
  if (announce) {
    toast(next === serverEdition ? `已切回${EDITION_LABEL[next]}` : `界面预览：${EDITION_LABEL[next]}`, "info");
    log(`[形态] 预览 ${next}${next === serverEdition ? "" : ` · 服务端仍为 ${serverEdition}`}`);
  }
  if (typeof refreshCapture === "function") refreshCapture();
}

function toggleEditionView() {
  if (!serverEdition) return toast("形态尚未就绪", "warn");
  setViewEdition(viewEdition === "range" ? "ctf" : "range");
}

function applyEdition(data) {
  if (!data || !data.edition) return;
  editionInfo = data;
  serverEdition = data.edition;
  // 首次：沿用上次预览选择；服务端形态变化时（重启切了环境变量）以服务端为准。
  const serverChanged = lastServerEdition !== null && lastServerEdition !== serverEdition;
  if (!viewEdition || serverChanged) {
    let saved = null;
    try { saved = localStorage.getItem(EDITION_VIEW_KEY); } catch (e) { /* ignore */ }
    viewEdition = (!serverChanged && (saved === "ctf" || saved === "range")) ? saved : serverEdition;
    if (serverChanged) {
      try { localStorage.setItem(EDITION_VIEW_KEY, serverEdition); } catch (e) { /* ignore */ }
    }
  }
  lastServerEdition = serverEdition;
  document.body.dataset.edition = viewEdition;
  // 虚拟端已收敛为 CTF 靶场：蓝军/占领留给飞腾派硬件端，UI 不再显示。
  const blueWrap = $("bridge-blue-wrap");
  if (blueWrap) blueWrap.hidden = true;
  renderEditionBadge();
}

/* 队伍信息落 localStorage：换标签页、重开浏览器都不该丢掉身份。
   旧版本存在 sessionStorage 里，这里顺手迁移一次。 */
const TEAM_KEY = "orbit-team";

function saveTeam(data, cmd) {
  try {
    localStorage.setItem(TEAM_KEY, JSON.stringify({
      id: data.id, name: data.name, token: data.token,
      proxy_port: data.proxy_port, active_challenge: data.active_challenge,
      score: data.score || 0, cmd: cmd || "",
    }));
  } catch (e) { /* 隐私模式下忽略 */ }
}

function loadSavedTeam() {
  try {
    const raw = localStorage.getItem(TEAM_KEY) || sessionStorage.getItem(TEAM_KEY);
    const saved = JSON.parse(raw || "null");
    if (saved && raw && !localStorage.getItem(TEAM_KEY)) {
      localStorage.setItem(TEAM_KEY, raw);
      sessionStorage.removeItem(TEAM_KEY);
    }
    return saved;
  } catch (e) { return null; }
}

function clearSavedTeam() {
  try {
    localStorage.removeItem(TEAM_KEY);
    sessionStorage.removeItem(TEAM_KEY);
  } catch (e) { /* ignore */ }
}
const canvas = $("globe");

function log(msg) {
  const box = $("log");
  if (!box) return;
  const line = document.createElement("div");
  line.textContent = `[${new Date().toLocaleTimeString("zh-CN", { hour12: false })}] ${msg}`;
  box.appendChild(line);
  box.scrollTop = box.scrollHeight;
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    // 服务端重置过库 / 换过库时，浏览器里的旧 token 会一直 401。
    // 这类"僵尸登录态"必须当场清掉，否则界面上什么都不对，却没有任何提示。
    if (res.status === 401
        && !String(path).startsWith("/api/team")
        && !String(path).startsWith("/api/login")) handleAuthLost();
    throw new Error(data.error || `HTTP ${res.status}`);
  }
  return data;
}

/* 屏幕提示：所有"点不动"的操作都要有一条看得见的回执，不能只写进终端日志 */
function toast(msg, kind = "info") {
  log(msg);
  const el = $("toast");
  if (!el) return;
  el.textContent = msg;
  el.className = `toast ${kind}`;
  el.hidden = false;
  // 先移除再添加，连续调用时动画能重放
  requestAnimationFrame(() => el.classList.add("on"));
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    el.classList.remove("on");
    toastTimer = setTimeout(() => { el.hidden = true; }, 220);
  }, 4200);
}

/* 队伍凭据失效：清空本地会话、回到登录面板，并明确告诉用户发生了什么 */
function handleAuthLost() {
  if (!team) return;
  team = null;
  clearSavedTeam();
  const tokenInput = $("team-token");
  if (tokenInput) tokenInput.value = "";
  discoveredIds = new Set();
  solvedSlugs = new Set();
  probeRoute = [];
  probeLinks = [];
  autoProbed.clear();
  renderChallengeOptions();
  renderSelectedCard();
  renderSession();
  updateIntel();
  updateBridgeStats();
  updateLinkUI();
  if (document.body.dataset.view !== "welcome") setView("welcome");
  toast("登录已失效，请重新登录", "bad");
  const name = $("team-name");
  if (name) name.focus();
}

/* 登录面板：未登录显示表单，已登录换成身份条 */
function renderSession() {
  const box = $("airlock");
  if (!box) return;
  const form = $("airlock-form");
  const live = $("airlock-live");
  const on = !!team;
  box.classList.toggle("on", on);
  if (form) form.hidden = on;
  if (live) live.hidden = !on;
  setMetric("airlock-state", on ? "已登录" : "未登录");
  if (!on) return;
  setMetric("al-name", team.name || "--");
  setMetric("al-score", String(team.score || 0));
  setMetric("al-port", team.proxy_port ? String(team.proxy_port) : "--");
  setMetric("sess-name", team.name || "--");
  const score = Number(team.score || 0);
  setMetric("sess-meta", `端口 ${team.proxy_port || "--"} · ${score} 分`);
}

function fmtTime(iso) {
  if (!iso) return "--";
  const d = new Date(iso);
  return d.toLocaleTimeString("zh-CN", { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function fmtDelta(iso, baseIso) {
  if (!iso) return "--";
  const base = baseIso ? new Date(baseIso).getTime() : Date.now();
  const s = Math.max(0, Math.round((new Date(iso).getTime() - base) / 1000));
  if (s < 60) return `${s}s`;
  return `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s`;
}

function setMetric(id, value) {
  const el = $(id);
  if (el) el.textContent = value;
}

/* ---------------- HAS 2020 真题靶场（纯展示） ---------------- */
let hasRendered = false;
let HAS_NODES = null; // /api/has/nodes 唯一真值：靶场页 / 攻击页 / 首页共用
const MODE_LABEL = { "nc": "命令行服务", "附件": "附件分析", "nc+附件": "命令行 + 附件" };
const STATE_LABEL = { "DIRECT": "可直连", "RELAY": "多跳中继", "OUT": "不可达", "SOLVED": "已通过" };

function renderHasBoard() {
  if (hasRendered) return;
  const countEl = $("has-count");
  if (countEl) countEl.textContent = String(HAS_TOTAL);
  const link = $("has-repo-link");
  if (link) link.href = HAS_REPO;
  const host = $("has-cats");
  if (!host) return;
  const parts = [];
  HAS_CATEGORIES.forEach((cat, ci) => {
    parts.push(`<section class="has-cat" style="--cat:${cat.color}">
      <div class="has-cat-head cut-frame">
        <div class="has-cat-name">
          <b>${escapeHtml(cat.cn)}</b>
          <span>${escapeHtml(cat.en)}</span>
        </div>
        <div class="has-cat-tag">${escapeHtml(cat.tag)}</div>
        <div class="has-cat-count">${cat.challenges.length} 题</div>
      </div>
      <div class="has-cards">
        ${cat.challenges.map((c, idx) => `
          <button class="has-card cut-frame" data-cat="${ci}" data-idx="${idx}" data-slug="${escapeHtml(c.slug)}" data-state="" type="button">
            <span class="hc-relay-mark" title="需要星间多跳转发">中继</span>
            <div class="hc-top">
              <span class="hc-id">${escapeHtml(c.slug)}</span>
              <span class="hc-diff" title="${c.diffOfficial === false ? "难度评估" : "官方难度"} ${c.diff}/5">难度 ${c.diff}/5</span>
            </div>
            <span class="hc-tower" title="地面站 · 直接访问" aria-hidden="true">
              <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
                <path d="M12 2v2.4M9.4 2.1a5.2 5.2 0 0 1 0 3.6M14.6 2.1a5.2 5.2 0 0 0 0 3.6"/>
                <path d="M9.8 4.4h4.4"/>
                <path d="M10.4 4.4 6.8 21.4M13.6 4.4l3.6 17"/>
                <path d="M8.3 12h7.4M7.5 17h9"/>
                <path d="M9.1 8.2 14.7 12M14.9 8.2 9.3 12"/>
                <path d="M8.2 13.8 16 17M15.8 13.8 8 17"/>
                <path d="M5.9 21.4h12.2"/>
              </svg>
            </span>
            <span class="hc-tower-bg" aria-hidden="true">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.1" stroke-linecap="round" stroke-linejoin="round">
                <path d="M12 2v2.4M9.4 2.1a5.2 5.2 0 0 1 0 3.6M14.6 2.1a5.2 5.2 0 0 0 0 3.6"/>
                <path d="M9.8 4.4h4.4"/>
                <path d="M10.4 4.4 6.8 21.4M13.6 4.4l3.6 17"/>
                <path d="M8.3 12h7.4M7.5 17h9"/>
                <path d="M9.1 8.2 14.7 12M14.9 8.2 9.3 12"/>
                <path d="M5.9 21.4h12.2"/>
              </svg>
            </span>
            <div class="hc-name">${escapeHtml(c.name)}</div>
            <p class="hc-desc">${escapeHtml(c.desc)}</p>
            <div class="hc-node" id="hc-node-${escapeHtml(c.slug)}">
              <span class="hc-node-id">--</span><span class="hc-node-label">--</span>
              <span class="hc-state out">--</span>
            </div>
            <span class="hc-deploy ${c.deployed ? "ready" : "pending"}">${c.deployed ? "可做题" : "待部署"}</span>
            <div class="hc-foot">
              <span class="hc-mode" title="${escapeHtml(MODE_LABEL[c.mode] || c.mode)}">${escapeHtml(MODE_LABEL[c.mode] || c.mode)}</span>
              <span class="hc-open">${c.deployed ? "做题 →" : "详情 →"}</span>
            </div>
            <span class="hc-stamp">无法访问<br>不在通信范围</span>
          </button>`).join("")}
      </div>
    </section>`);
  });
  host.innerHTML = parts.join("");
  host.querySelectorAll(".has-card").forEach((btn) => {
    btn.addEventListener("click", () => {
      const item = hasNodeOf(btn.dataset.slug);
      // 不可达且从未开过题：只给回执，不打开详情/做题区。
      // 已开过题的队伍即使卫星转出视野，仍可打开同一道题继续做题/提交。
      if (item && item.state === "OUT" && !item.opened) {
        toast(`目标 ${item.node} 不在通信范围`, "warn");
        return;
      }
      const cat = HAS_CATEGORIES[Number(btn.dataset.cat)];
      const ch = cat.challenges[Number(btn.dataset.idx)];
      openHasDetail(cat, ch);
    });
  });
  hasRendered = true;
  refreshHasNodes();
}

/* 三视图同源：拉取全部题目绑定节点的实时状态，刷新靶场卡片与攻击页 */
async function refreshHasNodes() {
  try {
    const data = await api("/api/has/nodes" + (team ? `?token=${encodeURIComponent(team.token)}` : ""));
    HAS_NODES = data;
    for (const [slug, item] of Object.entries(data.items || {})) {
      const card = document.querySelector(`.has-card[data-slug="${slug}"]`);
      if (card) {
        card.dataset.state = item.state;
        card.dataset.kind = item.node_kind || "";
        const badge = $(`hc-node-${slug}`);
        if (badge) {
          const isGs = item.node_kind === "ground_station";
          const stateText = isGs
            ? (item.state === "SOLVED" ? "已攻破" : "可访问")
            : (STATE_LABEL[item.state] || item.state);
          badge.innerHTML = `<span class="hc-node-id">${escapeHtml(item.node)}</span>`
            + `<span class="hc-node-label">${escapeHtml(item.node_label || "")}</span>`
            + `<span class="hc-state ${isGs && item.state === "DIRECT" ? "direct" : item.state.toLowerCase()}">${escapeHtml(stateText)}</span>`;
        }
        const stamp = card.querySelector(".hc-stamp");
        if (stamp) {
          stamp.innerHTML = item.node_kind === "ground_station"
            ? "地面站<br>直接访问"
            : "无法访问<br>不在通信范围";
        }
      }
    }
    // 所有已部署真题都在 HAS_NODE_MAP 里绑定物理节点（同星可挂多题），
    // 不再有"无需绑定节点"的独立题；这里只刷新靶场卡片与攻击页。
    if (document.body.dataset.view === "attack") renderAttackView();
    else renderSelectedCard();
    return data;
  } catch (e) {
    return null;
  }
}

function hasNodeOf(slug) {
  return (HAS_NODES && HAS_NODES.items && HAS_NODES.items[slug]) || null;
}

/* 一颗卫星可挂多道真题：node -> [slug...]（顺序沿用 HAS_NODE_MAP）。 */
function nodeSlugs(node) {
  if (!node || !HAS_NODES || !HAS_NODES.map) return [];
  const out = [];
  for (const [slug, n] of Object.entries(HAS_NODES.map)) if (n === node) out.push(slug);
  return out;
}

/* 当前在攻击终端里选中的题目（同星多题时可在题间切换）。 */
const chosenSlugByNode = {};
function nodeToHasSlug(node) {
  const list = nodeSlugs(node);
  if (!list.length) return null;
  const chosen = chosenSlugByNode[node];
  return (chosen && list.includes(chosen)) ? chosen : list[0];
}

function hasChallengeOf(slug) {
  for (const cat of HAS_CATEGORIES) {
    const ch = cat.challenges.find((x) => x.slug === slug);
    if (ch) return { cat, ch };
  }
  return null;
}

/* 卡片题目行：节点 → HaaS 题目名 / 攻破状态（唯一真值 HAS_NODES） */
function renderCardChallengeRow(nodeId, isGround) {
  const wrap = $("sc-chal");
  const slugs = nodeSlugs(nodeId);
  const found = slugs[0] || null;
  const ch = found ? hasChallengeOf(found) : null;
  if (ch) {
    const anySolved = slugs.some((s) => (hasNodeOf(s) || {}).state === "SOLVED");
    const extra = slugs.length > 1 ? ` 等 ${slugs.length} 题` : "";
    setMetric("sc-chal-name", ch.ch.name + extra);
    const em = $("sc-chal-slug");
    if (em) em.textContent = `${slugs.join(" / ")}${anySolved ? " · 已攻破" : ""}`;
    if (wrap) wrap.classList.toggle("solved", anySolved);
  } else {
    setMetric("sc-chal-name", isGround ? "未绑定题目" : "中继节点 · 无载荷题");
    const em = $("sc-chal-slug"); if (em) em.textContent = "";
    if (wrap) wrap.classList.remove("solved");
  }
}

/* 该卫星节点是否已被本队攻破（同星多题：任意一题解出即视为节点被攻破） */
function capturedSlugOfNode(nodeId) {
  for (const slug of nodeSlugs(nodeId)) {
    const item = hasNodeOf(slug);
    if (item && item.state === "SOLVED") return slug;
  }
  if (typeof solvedSlugs !== "undefined" && solvedSlugs && solvedSlugs.has(nodeId)) return nodeId;
  return null;
}

function frameAttackTarget() {
  const pos = selectedSlug ? satScenePosition(selectedSlug) : null;
  if (!pos) { frameOrbit(); return; }
  const radial = pos.clone().normalize();
  const side = new THREE.Vector3(0, 1, 0).cross(radial);
  if (side.lengthSq() < 1e-6) side.set(1, 0, 0);
  side.normalize();
  // 机位沿径向偏外侧，回望卫星时地球正好在背景里；避免只看得到空黑背景。
  const dir = radial.multiplyScalar(0.9).addScaledVector(side, 0.44).normalize();
  controls.minDistance = 0.02;
  controls.maxDistance = 12;
  controls.target.copy(pos);
  camera.position.copy(pos).addScaledVector(dir, 1.15);
  controls.update();
}

let attackOpenedSlug = "";

function renderAttackView() {
  const slug = nodeToHasSlug(selectedSlug) || selectedSlug;
  const found = hasChallengeOf(slug);
  const node = hasNodeOf(slug);
  const sub = $("a-target-sub");
  if (sub) sub.textContent = node ? `${node.node} · ${node.node_label || ""}` : (slug || "--");
  const head = $("ak-title");
  if (head) head.textContent = node ? `${node.node} · 节点状态` : "节点状态";
  const st = $("ak-state");
  if (st) st.textContent = node ? (STATE_LABEL[node.state] || node.state) : "--";
  const set = (id, val) => { const el = $(id); if (el) el.textContent = val; };
  set("ak-node", node ? node.node : "--");
  set("ak-orbit", node ? (node.orbit === "ground" ? "地面站 · 高塔" : String(node.orbit).toUpperCase()) : "--");
  set("ak-elev", node && node.elevation_deg != null ? `${node.elevation_deg.toFixed(1)}°` : "--");
  set("ak-range", node && node.range_km ? `${node.range_km.toLocaleString()} km` : "--");
  set("ak-delay", node && node.delay_one_way_ms ? `${node.delay_one_way_ms} ms` : "--");
  set("ak-doppler", node && node.doppler_hz ? `${node.doppler_hz.toLocaleString()} Hz` : "--");
  set("ak-alt", node && node.alt_km ? `${node.alt_km.toLocaleString()} km` : "--");
  // 姿态/链路后果：与 /api/universe、/api/has/nodes 同源，不再写死成 NOMINAL/0.0°
  const att = node && node.node_kind === "satellite" ? (node.effect || nodeAttitude(node.node)) : null;
  if (node && node.node_kind === "ground_station") {
    set("ak-attitude", "固定站");
    set("ak-point", "--");
    set("ak-margin", node.loss_probability != null ? `${(1 - node.loss_probability).toFixed(3)}` : "--");
  } else {
    set("ak-attitude", att ? attitudeLabel(att.attitude_state || "NOMINAL") : "--");
    set("ak-point", att && att.pointing_error_deg != null ? `${Number(att.pointing_error_deg).toFixed(1)}°` : "--");
    set("ak-margin", att && att.link_margin_db != null ? `${Number(att.link_margin_db).toFixed(1)} dB` : "--");
  }
  const attEl = $("ak-attitude");
  if (attEl) attEl.className = att && (att.attitude_state === "LOST") ? "bad"
    : att && (att.attitude_state === "TUMBLE" || att.attitude_state === "DRIFT" || att.degraded) ? "warn" : "";
  const marginEl = $("ak-margin");
  if (marginEl) marginEl.className = att && Number(att.link_margin_db) < 0 ? "bad"
    : att && att.degraded ? "warn" : "";
  set("ak-power", "--");
  set("ak-temp", "--");

  // 顶部 CONTACT 倒计时：直接展示这颗星还剩多少可通信时间
  const timer = $("contact-timer");
  const linkEl = $("attack-link");
  const chipEl = $("attack-status");
  if (chipEl && node) chipEl.classList.toggle("is-down", node.state === "OUT");
  if (timer) {
    if (node && node.state === "DIRECT") {
      timer.hidden = false;
      if (node.node_kind === "ground_station") {
        $("ct-remain").textContent = "地面站直达";
        $("ct-sub").textContent = "无过境窗口";
      } else {
        $("ct-remain").textContent = node.los_in_sec == null
          ? "恒定可见" : `T-${fmtSeconds(node.los_in_sec)}`;
        $("ct-sub").textContent = node.los_in_sec == null ? "GEO 常驻窗口" : "直连剩余";
      }
      timer.classList.remove("is-warn", "is-down");
      if (linkEl) linkEl.textContent = "直连";
    } else if (node && node.state === "RELAY") {
      timer.hidden = false;
      $("ct-remain").textContent = node.aos_in_sec == null ? "待过境" : `T-${fmtSeconds(node.aos_in_sec)}`;
      $("ct-sub").textContent = `直连 AOS · 当前 ${node.hops ?? "?"} 跳中继`;
      timer.classList.add("is-warn"); timer.classList.remove("is-down");
      if (linkEl) linkEl.textContent = `中继 ${node.hops ?? "?"} 跳`;
    } else if (node && node.state === "OUT") {
      timer.hidden = false;
      $("ct-remain").textContent = node.aos_in_sec == null ? "等待窗口" : `T-${fmtSeconds(node.aos_in_sec)}`;
      $("ct-sub").textContent = node.node_kind === "ground_station" ? "地面站未解锁" : "AOS 倒计时";
      timer.classList.add("is-down"); timer.classList.remove("is-warn");
      if (linkEl) linkEl.textContent = node.opened ? "已开题" : "不可达";
    } else if (node && node.state === "SOLVED") {
      timer.hidden = true;
      if (linkEl) linkEl.textContent = node.node_kind === "ground_station" ? "本地专线" : "链路正常";
    } else {
      timer.hidden = true;
      if (linkEl) linkEl.textContent = "未连接";
    }
  }

  // 非直连警告 / 攻破后果
  const warn = $("atk-warn");
  if (warn) {
    const eff = node && node.effect;
    if (eff && (eff.degraded || eff.attitude_state === "TUMBLE" || eff.attitude_state === "LOST")) {
      warn.hidden = false; warn.classList.remove("is-out");
      warn.innerHTML = `<b>${escapeHtml(node.node)} 已被攻破</b> · 姿态${attitudeLabel(eff.attitude_state)}`
        + ` · 指向误差 ${Number(eff.pointing_error_deg || 0).toFixed(1)}°`
        + ` · 链路余量 ${Number(eff.link_margin_db || 0).toFixed(1)} dB`
        + ` · 带宽 ${Math.round(Number(eff.bandwidth_scale ?? 1) * 100)}%`;
    } else if (node && node.state === "RELAY") {
      warn.hidden = false; warn.classList.remove("is-out");
      warn.innerHTML = `<b>${escapeHtml(node.node)} 非直连</b> · ${node.hops ?? "?"} 跳中继`
        + (node.aos_in_sec == null ? "" : ` · 直连 AOS ${fmtSeconds(node.aos_in_sec)}`);
    } else if (node && node.state === "OUT") {
      warn.hidden = false; warn.classList.add("is-out");
      warn.innerHTML = node.opened
        ? `<b>${escapeHtml(node.node)} 当前不在通信范围</b> · 已开题，仍可继续做题并提交 flag`
        : `<b>${escapeHtml(node.node)} 不在通信范围</b>`
          + (node.node_kind === "ground_station" ? " · 先攻破该地面站" : " · 等待过境或先攻破上一跳");
    } else {
      warn.hidden = true;
    }
  }

  if (!found) {
    set("ad-name", "未绑定题目");
    set("ad-node", node ? `${node.node} · ${node.node_label || ""}` : "--");
    return;
  }
  const { cat, ch } = found;
  // 同星多题：在题目头部切换该节点上的真题
  const sw = $("ad-switch");
  if (sw) {
    const list = nodeSlugs(node ? node.node : selectedSlug);
    if (list.length > 1) {
      sw.hidden = false;
      sw.innerHTML = list.map((s) => {
        const it = hasNodeOf(s);
        const f = hasChallengeOf(s);
        const done = it && it.state === "SOLVED";
        return `<button type="button" class="ad-switch-btn${s === ch.slug ? " active" : ""}${done ? " done" : ""}"`
          + ` data-slug="${escapeHtml(s)}">${escapeHtml(f ? f.ch.name : s)}${done ? " ✓" : ""}</button>`;
      }).join("");
      sw.querySelectorAll(".ad-switch-btn").forEach((b) => b.addEventListener("click", () => {
        chosenSlugByNode[node.node] = b.dataset.slug;
        attackOpenedSlug = "";
        renderAttackView();
      }));
    } else {
      sw.hidden = true;
      sw.innerHTML = "";
    }
  }
  set("ad-kicker", cat.cn);
  set("ad-name", ch.name);
  set("ad-cat", cat.en);
  set("ad-diff", `难度 ${ch.diff}/5`);
  set("ad-mode", MODE_LABEL[ch.mode] || ch.mode);
  set("ad-node", node ? `${node.node} · ${node.node_label || ""} · ${STATE_LABEL[node.state] || node.state}` : "--");
  set("ad-desc", ch.desc);
  set("ad-slug", ch.slug);
  const repo = $("ad-repo"); if (repo) repo.href = HAS_REPO;
  const play = $("ad-play"), pending = $("ad-pending");
  if (play) play.hidden = !ch.deployed;
  if (pending) pending.hidden = !!ch.deployed;
  const usable = !!(node && (node.state !== "OUT" || node.opened));
  if (ch.deployed && usable && attackOpenedSlug !== ch.slug) {
    attackOpenChallenge(ch, node);
  }
  if (ch.deployed && !usable) {
    set("ad-verify", "目标不在通信范围，等待过境或先攻破上一跳");
    ["ad-step-attach", "ad-step-connect", "ad-step-first"].forEach((id) => { const e = $(id); if (e) e.hidden = true; });
  }
}

async function attackOpenChallenge(ch, node) {
  attackOpenedSlug = ch.slug;
  const verify = $("ad-verify");
  if (verify) verify.textContent = "正在开题…";
  if (!team) { if (verify) verify.textContent = "请先登录"; return; }
  try {
    const info = await api("/api/has/open", {
      method: "POST", body: JSON.stringify({ token: team.token, slug: ch.slug }),
    });
    const hasAttach = !!info.attachment, isNc = info.kind === "nc";
    ["ad-step-attach", "ad-step-connect", "ad-step-first"].forEach((id) => {
      const e = $(id); if (e) e.hidden = true;
    });
    if (hasAttach) {
      const e = $("ad-step-attach"); if (e) e.hidden = false;
      const a = $("ad-attach");
      if (a) { a.href = info.attachment; a.textContent = `${info.attach_name || info.attach_label || "附件"} ↓`; a.setAttribute("download", info.attach_name || ""); }
    }
    if (isNc) {
      ["ad-step-connect", "ad-step-first"].forEach((id) => { const e = $(id); if (e) e.hidden = false; });
      const c = $("ad-connect"); if (c) c.textContent = info.connect_command || `nc ${location.hostname} ${info.port}`;
      const f = $("ad-firstline"); if (f) f.textContent = info.first_line || `TEAM ${team.token}`;
    }
    const copy = $("ad-copy");
    if (copy) copy.onclick = () => {
      copyText(`${$("ad-connect").textContent}\n${$("ad-firstline").textContent}`);
      toast("已复制", "ok");
    };
    const btn = $("ad-submit-btn");
    if (btn) btn.onclick = () => attackSubmitFlag(ch);
    if (verify) verify.textContent = info.solved ? "已攻破"
      : isNc ? "已开题 · 先发首行 TEAM" : "已开题 · 提交 flag";
  } catch (e) {
    if (verify) verify.textContent = String(e.message).includes("node_out_of_range")
      ? "目标不在通信范围，等待过境后再开题" : `开题失败：${e.message}`;
  }
}

async function attackSubmitFlag(ch) {
  const input = $("ad-flag"), verify = $("ad-verify");
  const flag = (input && input.value || "").trim();
  if (!flag) { toast("请输入 flag", "warn"); return; }
  if (!team) { toast("请先登录", "warn"); return; }
  try {
    const res = await api("/api/has/submit", {
      method: "POST", body: JSON.stringify({ token: team.token, flag, slug: ch.slug }),
    });
    if (verify) verify.textContent = res.ok
      ? `提交正确，${res.node || "节点"} 已攻破` + (res.effect ? ` · 姿态偏置 ${Number(res.effect.bias_deg).toFixed(1)}°` : "")
      : "flag 不正确";
    if (res.ok) {
      toast(res.effect
        ? `已攻破 ${res.node || "节点"} · 姿态偏置 ${Number(res.effect.bias_deg).toFixed(1)}°`
        : "节点已解锁", "ok");
      if (input) input.value = "";
    }
    await refreshHasNodes();
    if (typeof refreshState === "function") refreshState();
  } catch (e) {
    if (verify) verify.textContent = `提交失败：${e.message}`;
  }
}

function openHasDetail(cat, ch) {
  let box = $("has-detail");
  if (!box) {
    box = document.createElement("div");
    box.id = "has-detail";
    box.className = "has-detail";
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-modal", "true");
    box.innerHTML = `
      <div class="has-detail-backdrop" data-close="1"></div>
      <div class="has-detail-box cut-frame">
        <button class="has-detail-close" data-close="1" aria-label="关闭">✕</button>
        <div class="hd-head">
          <span class="hd-kicker" id="hd-kicker">HACK-A-SAT 2020</span>
          <h2 id="hd-name">--</h2>
          <div class="hd-meta"><span id="hd-cat">--</span><span id="hd-diff">--</span><span id="hd-mode">--</span></div>
        </div>
        <div class="hd-body">
          <p class="hd-desc" id="hd-desc">--</p>
          <div class="hd-play" id="hd-play" hidden>
            <div class="hd-steps">
              <div class="hd-step" id="hd-step-attach"><span>附件</span><a id="hd-attach" href="#" download>下载 ↓</a></div>
              <div class="hd-step" id="hd-step-connect"><span>连接</span><code id="hd-connect">nc ...</code><button class="hd-copy" id="hd-copy" type="button">复制</button></div>
              <div class="hd-step hd-step-first" id="hd-step-first"><span>首行</span><code id="hd-firstline">TEAM ...</code></div>
            </div>
            <div class="hd-submit">
              <input id="hd-flag" placeholder="SATCTF{...}" autocomplete="off" spellcheck="false">
              <button id="hd-submit-btn" class="btn-primary" type="button">提交</button>
            </div>
            <button id="hd-enter" class="btn-outline" type="button" style="margin-top:10px;width:100%">进入攻击终端 →</button>
            <div class="hd-verify" id="hd-verify">--</div>
          </div>
          <div class="hd-pending" id="hd-pending" hidden>
            <span class="hd-pending-tag">待部署</span>
            <span>该题尚未部署。已上线：<b id="hd-deployed-list">--</b></span>
          </div>
        </div>
        <div class="hd-foot">
          <code id="hd-slug" class="hd-slug-inline">--</code>
          <a id="hd-repo" href="${HAS_REPO}" target="_blank" rel="noopener">题目来源 ↗</a>
        </div>
      </div>`;
    document.body.appendChild(box);
    box.addEventListener("click", (e) => {
      if (e.target.dataset.close) closeHasDetail();
    });
  }
  $("hd-kicker").textContent = cat.cn;
  $("hd-name").textContent = ch.name;
  $("hd-cat").textContent = cat.en;
  $("hd-diff").textContent = `难度 ${ch.diff}/5`;
  $("hd-mode").textContent = MODE_LABEL[ch.mode] || ch.mode;
  $("hd-desc").textContent = ch.desc;
  $("hd-slug").textContent = ch.slug;
  $("hd-repo").href = cat.repo || HAS_REPO;

  // 做题区：只对已部署题开放
  const play = $("hd-play"), pending = $("hd-pending");
  play.hidden = !ch.deployed;
  pending.hidden = !!ch.deployed;
  if (!ch.deployed) {
    const names = [];
    HAS_CATEGORIES.forEach((c) => c.challenges.forEach((x) => {
      if (x.deployed) names.push(`${x.name} (${x.slug})`);
    }));
    const dl = $("hd-deployed-list");
    if (dl) dl.textContent = names.join("、");
  } else {
    $("hd-verify").textContent = "正在开题…";
    $("hd-flag").value = "";
    $("hd-connect").textContent = "正在分配…";
    $("hd-firstline").textContent = "TEAM ...";
    $("hd-attach").textContent = "附件 ↓";
    $("hd-attach").href = "#";
    $("hd-submit-btn").onclick = () => hasSubmitFlag(ch);
    // 进入攻击终端时记住是从这张卡进来的（同星多题也能落到正确题目）。
    $("hd-enter").hidden = !hasNodeOf(ch.slug);
    $("hd-enter").onclick = () => {
      const item = hasNodeOf(ch.slug);
      if (item && item.state === "OUT" && !item.opened) { toast("目标不在通信范围", "warn"); return; }
      if (item) {
        selectedSlug = item.node;
        chosenSlugByNode[item.node] = ch.slug;
      }
      closeHasDetail();
      setView("attack");
      renderAttackView();
    };
    $("hd-copy").onclick = () => {
      const t = $("hd-connect").textContent;
      const first = $("hd-firstline").textContent;
      copyText(`${t}\n${first}`);
      toast("已复制", "ok");
    };
    hasOpenChallenge(ch);
  }
  box.hidden = false;
  requestAnimationFrame(() => box.classList.add("open"));
}

function copyText(text) {
  try {
    navigator.clipboard.writeText(text);
  } catch (e) {
    const ta = document.createElement("textarea");
    ta.value = text; document.body.appendChild(ta); ta.select();
    try { document.execCommand("copy"); } catch (_) {}
    ta.remove();
  }
}

async function hasOpenChallenge(ch) {
  if (!team) {
    $("hd-verify").textContent = "请先登录";
    ["hd-step-attach", "hd-step-connect", "hd-step-first"].forEach((id) => { $(id).hidden = true; });
    return;
  }
  // 已开过题的（即使此刻转出视野）由服务端放行；未开过题且 OUT 由服务端返回 403。
  try {
    const info = await api("/api/has/open", {
      method: "POST",
      body: JSON.stringify({ token: team.token, slug: ch.slug }),
    });
    const hasAttach = !!info.attachment;
    const isNc = info.kind === "nc";
    $("hd-step-attach").hidden = !hasAttach;
    $("hd-step-connect").hidden = !isNc;
    $("hd-step-first").hidden = !isNc;
    if (hasAttach) {
      $("hd-attach").href = info.attachment;
      $("hd-attach").textContent = `${info.attach_name || info.attach_label || "附件"} ↓`;
      $("hd-attach").setAttribute("download", info.attach_name || "");
    }
    if (isNc) {
      $("hd-connect").textContent = info.connect_command || `nc ${location.hostname} ${info.port}`;
      $("hd-firstline").textContent = info.first_line || `TEAM ${team.token}`;
    }
    $("hd-verify").textContent = info.solved ? "已攻破"
      : isNc ? "已开题 · 先发首行 TEAM" : "已开题 · 提交 flag";
  } catch (e) {
    $("hd-verify").textContent = String(e.message).includes("node_out_of_range")
      ? "目标不在通信范围" : `开题失败：${e.message}`;
  }
}

async function hasSubmitFlag(ch) {
  const flag = ($("hd-flag").value || "").trim();
  if (!flag) { toast("请输入 flag", "warn"); return; }
  if (!team) { toast("请先登录", "warn"); return; }
  try {
    const res = await api("/api/has/submit", {
      method: "POST",
      body: JSON.stringify({ token: team.token, flag, slug: ch.slug }),
    });
    if (res.ok) {
      const eff = res.effect;
      $("hd-verify").textContent = eff
        ? `已攻破 ${res.node || "节点"} · 姿态偏置 ${Number(eff.bias_deg || 0).toFixed(1)}° · 链路降级`
        : `已攻破 ${res.node || "节点"}`;
      toast(eff
        ? `已攻破 ${res.node || "节点"} · 姿态偏置 ${Number(eff.bias_deg).toFixed(1)}°`
        : "已通过", "ok");
      refreshHasNodes();
      if (typeof refreshState === "function") refreshState();
    } else {
      $("hd-verify").textContent = "flag 不正确";
      toast("flag 不正确", "warn");
    }
  } catch (e) {
    $("hd-verify").textContent = `提交失败：${e.message}`;
  }
}

function closeHasDetail() {
  const box = $("has-detail");
  if (!box) return;
  box.classList.remove("open");
  setTimeout(() => { box.hidden = true; }, 180);
}

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && $("has-detail") && !$("has-detail").hidden) closeHasDetail();
});

/* 概览 / 指挥中心 / 攻击终端 三视图切换 */
function setView(name) {
  // 真题靶场是纯展示页，任何人都能看；其余作战视图都要有身份。
  const isPublic = name === "welcome" || name === "has";
  if (!isPublic && !team) {
    name = "welcome";
    if (document.body.dataset.view !== "welcome") {
      toast("先建立身份：填队伍代号与口令", "warn");
    }
  }
  // 攻击终端只对"已经锁定的目标"开放：没在星图或靶场页选过目标就不进空白攻击台。
  if (name === "attack" && !selectedSlug) {
    name = "has";
    if (!pendingDeepAttack && document.body.dataset.view !== "has") {
      toast("先锁定目标", "warn");
    }
  }
  // 虚拟端已收敛为 CTF 靶场：无线对抗 / 网络攻防两个视图退役，
  // 对应能力留给飞腾派硬件端。旧链接指向它们时回落到作战视图。
  if (name === "net" || name === "rf") name = "bridge";
  const prev = document.body.dataset.view;
  if (prev === "welcome" && name !== "welcome") saveWelcomeCam();
  document.body.dataset.view = name;
  if (name === "attack") refreshContact();
  else renderContactTimer();
  document.querySelectorAll(".nav-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.view === name);
  });
  if (name === "has") renderHasBoard();
  if (name === "welcome" || name === "bridge" || name === "attack") {
    mountGlobe(name);
    requestAnimationFrame(() => {
      resizeGlobe();
      if (name === "bridge") {
        setSceneMode("bridge");
        frameBridge();
        updateBridgeStats();
        updateIntel();
      } else if (name === "attack") {
        setSceneMode("welcome");
        frameAttackTarget();
        renderAttackView();
      } else {
        setSceneMode("welcome");
        restoreWelcomeCam();
        renderSelectedCard();
      }
    });
  }
  refreshHasNodes();
  window.scrollTo({ top: 0, behavior: "auto" });
  if (location.hash !== `#${name}`) history.replaceState(null, "", `#${name}`);
}

/* ---------------- 画布挂载：概览与指挥中心共用同一台渲染器 ---------------- */

const globeHost = $("globe-host");
const bridgeHost = $("bridge-screen-host");
const atkGlobeHost = $("atk-globe-host");

function mountGlobe(viewName) {
  const host = viewName === "bridge" ? bridgeHost : viewName === "attack" ? atkGlobeHost : globeHost;
  if (!host) return;
  if (canvas.parentElement !== host) host.insertBefore(canvas, host.firstChild);
  resizeGlobe();
}

function resizeGlobe() {
  const host = canvas.parentElement;
  if (!host) return;
  const rect = host.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setSize(rect.width, rect.height, false);
  camera.aspect = rect.width / rect.height;
  camera.updateProjectionMatrix();
  // 星空点尺寸跟着画布像素高度走，窗口缩放后亮度保持一致
  skyStarUniforms.uScale.value =
    renderer.domElement.height * 0.5 / Math.tan(THREE.MathUtils.degToRad(camera.fov) * 0.5);
}

/* 场景模式：概览看单星航线，指挥中心看整个星座 */
function setSceneMode(mode) {
  const bridge = mode === "bridge";
  celestialGroup.visible = !bridge;
  // 作战视图保持原光照方向；太阳/月球/深空星场只在任务首页出现
  if (bridge) restoreBridgeLighting();
  bridgeGroup.visible = bridge;
  linkLine.visible = !bridge;
  routeLine.visible = !bridge;
  flowDot.visible = false;
  if (trackLine) trackLine.visible = !bridge;
  if (islLines) islLines.visible = !bridge;
  for (const n of satNodes.values()) n.group.visible = !bridge;
}

/* ---------------- 指挥中心星图：真实地球 + 星座 + 高亮星链通路 ---------------- */

const bridgeGroup = new THREE.Group();
bridgeGroup.visible = false;

const bridgePositions = new Map();
const bridgeSatSprites = new Map();
let bridgeIsl = null;
let bridgeIslEdges = [];
let bridgeIslKey = null;
let bridgeDim = 1;
let bridgeRouteCache = { key: "", path: [], at: 0 };
let welcomeCam = null;

const spriteDotTexture = (() => {
  const c = document.createElement("canvas");
  c.width = c.height = 64;
  const g = c.getContext("2d");
  const grad = g.createRadialGradient(32, 32, 0, 32, 32, 32);
  grad.addColorStop(0, "rgba(255,255,255,1)");
  grad.addColorStop(0.32, "rgba(255,255,255,0.98)");
  grad.addColorStop(0.5, "rgba(255,255,255,0.4)");
  grad.addColorStop(1, "rgba(255,255,255,0)");
  g.fillStyle = grad;
  g.fillRect(0, 0, 64, 64);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
})();

const spriteRingTexture = (() => {
  const c = document.createElement("canvas");
  c.width = c.height = 128;
  const g = c.getContext("2d");
  g.strokeStyle = "rgba(255,255,255,0.95)";
  g.lineWidth = 4;
  g.beginPath();
  g.arc(64, 64, 50, 0, Math.PI * 2);
  g.stroke();
  g.globalAlpha = 0.45;
  g.lineWidth = 1.5;
  g.beginPath();
  g.arc(64, 64, 58, 0, Math.PI * 2);
  g.stroke();
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
})();

const bridgeRing = new THREE.Sprite(new THREE.SpriteMaterial({
  map: spriteRingTexture, color: 0xffb454, transparent: true,
  depthWrite: false, depthTest: false, blending: THREE.AdditiveBlending,
}));
bridgeRing.visible = false;
bridgeRing.renderOrder = 12;
bridgeGroup.add(bridgeRing);

/* 可直连卫星的脉冲光环：让"此刻能连的星"在地球上一眼可见 */
const visibleRings = [];
function getVisibleRing(i) {
  while (visibleRings.length <= i) {
    const sp = new THREE.Sprite(new THREE.SpriteMaterial({
      map: spriteRingTexture, color: 0x57e2ff, transparent: true,
      opacity: 0.85, blending: THREE.AdditiveBlending,
      depthWrite: false, depthTest: false,
    }));
    sp.renderOrder = 10;
    bridgeGroup.add(sp);
    visibleRings.push(sp);
  }
  return visibleRings[i];
}

let bridgeLabel = null;
let bridgeLabelText = "";

function updateBridgeLabel(text, camDist, back = false) {
  if (!text) {
    if (bridgeLabel) bridgeLabel.visible = false;
    return;
  }
  if (!bridgeLabel) {
    bridgeLabel = makeLabel(text, "#ffc46b");
    bridgeGroup.add(bridgeLabel);
    bridgeLabelText = text;
  } else if (bridgeLabelText !== text) {
    const fresh = makeLabel(text, "#ffc46b");
    bridgeLabel.material.map.dispose();
    bridgeLabel.material.map = fresh.material.map;
    bridgeLabel.material.needsUpdate = true;
    fresh.material.dispose();
    bridgeLabelText = text;
  }
  const pos = bridgePositions.get(selectedSlug);
  if (!pos) { bridgeLabel.visible = false; return; }
  bridgeLabel.visible = true;
  bridgeLabel.position.copy(pos).addScaledVector(pos.clone().normalize(), Math.max(0.03, camDist * 0.018));
  bridgeLabel.scale.set(camDist * 0.15, camDist * 0.034, 1);
  bridgeLabel.material.opacity = back ? 0.4 : 1;
}

/* 探针回传的星间链路：比普通 ISL 亮得多，用来表示"这一片网络已经被侦察到" */
const probeMeshGeo = new THREE.BufferGeometry();
probeMeshGeo.setAttribute("position", new THREE.Float32BufferAttribute(new Float32Array(512 * 2 * 3), 3));
probeMeshGeo.setDrawRange(0, 0);
const probeMesh = new THREE.LineSegments(probeMeshGeo, new THREE.LineBasicMaterial({
  color: 0x7ff2ff, transparent: true, opacity: 0.95,
  blending: THREE.AdditiveBlending, depthWrite: false,
}));
probeMesh.visible = false;
probeMesh.frustumCulled = false;
probeMesh.renderOrder = 11;
bridgeGroup.add(probeMesh);

const bridgePathGeo = new THREE.BufferGeometry();
bridgePathGeo.setAttribute("position", new THREE.Float32BufferAttribute(new Float32Array(640 * 3), 3));
bridgePathGeo.setDrawRange(0, 0);
const bridgePathLine = new THREE.Line(bridgePathGeo, new THREE.LineBasicMaterial({
  color: 0xffd18f, transparent: true, opacity: 1, blending: THREE.AdditiveBlending,
}));
bridgePathLine.visible = false;
bridgePathLine.frustumCulled = false;
bridgeGroup.add(bridgePathLine);

const bridgeFlow = new THREE.Mesh(
  new THREE.SphereGeometry(0.02, 10, 8),
  new THREE.MeshBasicMaterial({ color: 0xffe0ab, transparent: true, opacity: 0.95 })
);
bridgeFlow.visible = false;
bridgeGroup.add(bridgeFlow);

/* 下行遥测流：绿色、反向跑，和上行指令（琥珀）反向，一眼看出双向链路 */
const bridgeDownFlow = new THREE.Mesh(
  new THREE.SphereGeometry(0.018, 10, 8),
  new THREE.MeshBasicMaterial({ color: 0x63f0a8, transparent: true, opacity: 0.9 })
);
bridgeDownFlow.visible = false;
bridgeGroup.add(bridgeDownFlow);

/* ---------------- 常驻通信链路：卫星自选回传路径，不依赖选中 ----------------
   数据来自 /api/universe 的 backbone：每颗星按当前位置选一条到地面站的
   最小时延路径，路径并集（ISL 树 + 星地出口）就是"此刻在通信的链路"。
   netGroup 同时挂在 welcome 与 bridge 场景里，每帧按最新星位重画；
   弧线上有光点朝地面站方向流动，出口站切换由服务端开关计数驱动。 */
const netGroup = new THREE.Group();
const BACKBONE_SEG = 10;
const BACKBONE_MAX_ISL = 96;
const BACKBONE_MAX_GS = 128;
const BACKBONE_MAX_DOTS = 560;
let backboneIslLine = null;
let backboneGsLine = null;
let backboneDots = null;
let backboneFlows = [];
let capturedGsLinks = [];
let capturedFlows = 0;
const gsScenePosCache = new Map();

function backboneGsPos(gid) {
  if (gid === "GS-01") return gsPosition;
  const cached = gsScenePosCache.get(gid);
  if (cached) return cached;
  const list = (accessInfo && accessInfo.ground_stations)
    || (universe && universe.ground_stations) || [];
  const g = list.find((x) => x.id === gid);
  if (!g) return gsPosition;
  const la = Number(g.lat_deg) * Math.PI / 180;
  const lo = Number(g.lon_deg) * Math.PI / 180;
  const nrm = toScene([Math.cos(la) * Math.cos(lo), Math.cos(la) * Math.sin(lo), Math.sin(la)], 1).normalize();
  const p = nrm.multiplyScalar(1.015);
  gsScenePosCache.set(gid, p);
  return p;
}

function initBackboneObjects() {
  const mk = (max, color, opacity) => {
    const geo = new THREE.BufferGeometry();
    const verts = max * BACKBONE_SEG * 2 * 3;
    geo.setAttribute("position", new THREE.Float32BufferAttribute(new Float32Array(verts), 3));
    geo.setDrawRange(0, 0);
    const line = new THREE.LineSegments(geo, new THREE.LineBasicMaterial({
      color, transparent: true, opacity, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    line.frustumCulled = false;
    line.renderOrder = 4;
    netGroup.add(line);
    return line;
  };
  backboneIslLine = mk(BACKBONE_MAX_ISL, 0x3fd3ff, 0.26);
  backboneGsLine = mk(BACKBONE_MAX_GS, 0xffc46b, 0.4);
  const dotGeo = new THREE.BufferGeometry();
  dotGeo.setAttribute("position", new THREE.Float32BufferAttribute(new Float32Array(BACKBONE_MAX_DOTS * 3), 3));
  dotGeo.setAttribute("color", new THREE.Float32BufferAttribute(new Float32Array(BACKBONE_MAX_DOTS * 3), 3));
  dotGeo.setDrawRange(0, 0);
  backboneDots = new THREE.Points(dotGeo, new THREE.PointsMaterial({
    size: 0.055, map: spriteDotTexture, transparent: true, opacity: 1,
    vertexColors: true, blending: THREE.AdditiveBlending, depthWrite: false,
    sizeAttenuation: true,
  }));
  backboneDots.frustumCulled = false;
  backboneDots.renderOrder = 8;
  netGroup.add(backboneDots);
}

function drawBackboneNetwork(satPos) {
  if (!backboneIslLine) initBackboneObjects();
  const bb = backboneData;
  const links = (bb && bb.enabled !== false && Array.isArray(bb.isl_links)) ? bb.isl_links : [];
  const downs = (bb && Array.isArray(bb.downlinks)) ? bb.downlinks : [];
  const capGsList = (accessInfo && Array.isArray(accessInfo.ground_stations))
    ? accessInfo.ground_stations.filter((g) => g && g.captured && !g.own) : [];
  if (!links.length && !downs.length && !capGsList.length) {
    backboneIslLine.visible = false;
    backboneGsLine.visible = false;
    backboneDots.visible = false;
    capturedGsLinks = [];
    return;
  }
  const get = (id) => (satPos instanceof Map ? satPos.get(id) : satPos[id]);
  const writeSeg = (arr, k, cap, buf) => {
    for (let i = 0; i < buf.length - 1 && k + 6 <= cap; i++) {
      const p = buf[i], q = buf[i + 1];
      arr[k++] = p.x; arr[k++] = p.y; arr[k++] = p.z;
      arr[k++] = q.x; arr[k++] = q.y; arr[k++] = q.z;
    }
    return k;
  };
  backboneFlows = [];

  // 星间回传链路：光点朝地面站方向流（from → to）
  const islArr = backboneIslLine.geometry.attributes.position.array;
  let k = 0;
  for (const l of links) {
    if (k + 6 > islArr.length) break;
    const pa = get(l.a), pb = get(l.b);
    if (!pa || !pb) continue;
    const from = get(l.from) || pa;
    const to = get(l.to) || pb;
    const buf = [];
    pushArc(buf, from, to, BACKBONE_SEG, 0.055);
    k = writeSeg(islArr, k, islArr.length, buf);
    if (backboneFlows.length < BACKBONE_MAX_DOTS) {
      backboneFlows.push({
        pts: buf, c: [0.36, 0.86, 1.0],
        off: (backboneFlows.length * 0.137) % 1, speed: 0.30,
      });
    }
  }
  backboneIslLine.geometry.attributes.position.needsUpdate = true;
  backboneIslLine.geometry.setDrawRange(0, k / 3);
  backboneIslLine.visible = k > 0;

  // 星地出口链路：卫星 → 自选地面站，闭环的最后一段
  const gsArr = backboneGsLine.geometry.attributes.position.array;
  let gk = 0;
  for (const d of downs) {
    if (gk + 6 > gsArr.length) break;
    const pa = get(d.sat);
    const pg = backboneGsPos(d.gs);
    if (!pa || !pg) continue;
    const buf = [];
    pushArc(buf, pa, pg, BACKBONE_SEG, 0.03);
    gk = writeSeg(gsArr, gk, gsArr.length, buf);
    if (backboneFlows.length < BACKBONE_MAX_DOTS) {
      backboneFlows.push({
        pts: buf, c: [1.0, 0.78, 0.42],
        off: (backboneFlows.length * 0.211) % 1, speed: 0.46,
      });
    }
  }

  // 已攻破的敌方地面站：与它当前直视的每颗卫星建双向链路，
  // 青色光点（GS → 卫星，发指令）与橙色光点（卫星 → GS，收数据）相向流动。
  capturedGsLinks = [];
  capturedFlows = 0;
  const satPosOf = (sid) => {
    const direct = get(sid);
    if (direct) return direct;
    const n = (topology && Array.isArray(topology.nodes) ? topology.nodes : [])
      .find((x) => x && x.id === sid && x.ecef_km);
    return n ? toScene(n.ecef_km) : null;
  };
  for (const g of capGsList) {
    const pg = backboneGsPos(g.id);
    const range = Array.isArray(g.direct_range) ? g.direct_range : [];
    for (const sid of range) {
      const pa = satPosOf(sid);
      if (!pa || !pg || gk + 6 > gsArr.length) continue;
      const line = [];
      pushArc(line, pa, pg, BACKBONE_SEG, 0.05);
      gk = writeSeg(gsArr, gk, gsArr.length, line);
      const uplink = [];
      pushArc(uplink, pg, pa, BACKBONE_SEG, 0.05);
      if (backboneFlows.length < BACKBONE_MAX_DOTS) {
        backboneFlows.push({ pts: uplink, c: [0.49, 0.92, 1.0], off: 0.0, speed: 0.58 });
        capturedFlows += 1;
      }
      if (backboneFlows.length < BACKBONE_MAX_DOTS) {
        backboneFlows.push({ pts: line, c: [1.0, 0.62, 0.25], off: 0.42, speed: 0.44 });
        capturedFlows += 1;
      }
      capturedGsLinks.push({ gs: g.id, sat: sid });
    }
  }
  backboneGsLine.geometry.attributes.position.needsUpdate = true;
  backboneGsLine.geometry.setDrawRange(0, gk / 3);
  backboneGsLine.visible = gk > 0;

  // 流动光点：沿每条活跃链路从起点滑向终点
  const now = performance.now() / 1000;
  const dp = backboneDots.geometry.attributes.position.array;
  const dc = backboneDots.geometry.attributes.color.array;
  let n = 0;
  for (const fl of backboneFlows) {
    if (n >= BACKBONE_MAX_DOTS) break;
    const pts = fl.pts;
    const segs = pts.length - 1;
    if (segs < 1) continue;
    const t = (now * fl.speed + fl.off) % 1;
    const x = t * segs;
    const i = Math.min(segs - 1, Math.floor(x));
    const fr = x - i;
    const a = pts[i], b = pts[i + 1];
    dp[n * 3] = a.x + (b.x - a.x) * fr;
    dp[n * 3 + 1] = a.y + (b.y - a.y) * fr;
    dp[n * 3 + 2] = a.z + (b.z - a.z) * fr;
    dc[n * 3] = fl.c[0]; dc[n * 3 + 1] = fl.c[1]; dc[n * 3 + 2] = fl.c[2];
    n++;
  }
  backboneDots.geometry.attributes.position.needsUpdate = true;
  backboneDots.geometry.attributes.color.needsUpdate = true;
  backboneDots.geometry.setDrawRange(0, n);
  backboneDots.visible = n > 0;
}

function bridgeSatList(view) {
  const telemetry = new Map(
    (Array.isArray(view.satellites) ? view.satellites : []).map((s) => [s.id, s])
  );
  const nodes = (topology && topology.nodes) || [];
  let list;
  if (nodes.length) {
    // 混合星座快照是唯一的全量来源；遥测只补充当前轨道的实时数值。
    list = nodes.map((n) => {
      const t = telemetry.get(n.id);
      return {
        id: n.id, label: n.label, color: n.color, orbit: n.orbit,
        sat_ecef_km: t && t.sat_ecef_km ? t.sat_ecef_km : n.ecef_km,
        elevation_deg: t ? t.elevation_deg : n.elevation_deg,
        visible: t ? t.visible : n.visible,
        radar: n.radar !== false,
        aos_in_sec: n.aos_in_sec,
      };
    });
  } else {
    list = Array.isArray(view.satellites) ? view.satellites : [];
  }
  return filterKnownSats(list, view);
}

/* 雷达圈内的回波星、直连星、以及探针沿 ISL 回传过的身份才画；
   雷达圈外的卫星仍然不渲染。 */
function filterKnownSats(list, view) {
  const keep = new Set([
    ...discoveredIds,
    ...list.filter((s) => s.radar || s.visible).map((s) => s.id || s.satellite_id || s.label),
    view.satellite_id,
    ...(discoveredIds.has(selectedSlug) ? [selectedSlug] : []),
    ...probeRoute,
    ...probeLinks.flat(),
  ]);
  return list.filter((s) => keep.has(s.id || s.satellite_id || s.label));
}

function getBridgeSprite(id, color) {
  let sp = bridgeSatSprites.get(id);
  if (!sp) {
    sp = new THREE.Sprite(new THREE.SpriteMaterial({
      map: spriteDotTexture, color: new THREE.Color(color || "#63f0a8"),
      transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
    }));
    bridgeGroup.add(sp);
    bridgeSatSprites.set(id, sp);
  }
  return sp;
}

/* 两点之间沿球面走大圆弧，半径在两端之间过渡：星间链路和路由都贴球面，
   不会像直线弦那样从球体里穿过去 */
const ARC_SEG_ISL = 8;
const ARC_SEG_PATH = 12;
const _arcA = new THREE.Vector3();
const _arcB = new THREE.Vector3();
const _arcAxis = new THREE.Vector3();
const _arcTmp = new THREE.Vector3();
const _arcUp = new THREE.Vector3(0, 1, 0);

function pushArc(out, a, b, steps = ARC_SEG_PATH, liftK = 0) {
  const ra = a.length() || 1;
  const rb = b.length() || 1;
  _arcA.copy(a).divideScalar(ra);
  _arcB.copy(b).divideScalar(rb);
  const dot = Math.max(-1, Math.min(1, _arcA.dot(_arcB)));
  const ang = Math.acos(dot);
  if (ang < 1e-4) {
    out.push(a.clone());
    out.push(b.clone());
    return out;
  }
  _arcAxis.crossVectors(_arcA, _arcB);
  if (_arcAxis.lengthSq() < 1e-9) _arcAxis.crossVectors(_arcUp, _arcA).cross(_arcA);
  _arcAxis.normalize();
  // 抬升随跨度增长，短跳几乎平直，长跳拱成明显的弧；中段最高，两端仍落在卫星上
  const lift = Math.min(0.06, ang * liftK);
  for (let i = 0; i <= steps; i++) {
    const t = i / steps;
    const r = ra + (rb - ra) * t + Math.sin(Math.PI * t) * lift;
    _arcTmp.copy(_arcA).applyAxisAngle(_arcAxis, ang * t).multiplyScalar(r);
    out.push(_arcTmp.clone());
  }
  return out;
}

/* 点是否被地球挡住（用于把背面的锁定圈压暗，避免看起来浮在球里） */
const _occV = new THREE.Vector3();
const _occDir = new THREE.Vector3();
function occludedByEarth(p) {
  const c = camera.position;
  _occDir.copy(p).sub(c);
  const len = _occDir.length();
  if (len < 1e-6) return false;
  _occDir.divideScalar(len);
  const t = -c.dot(_occDir);
  if (t <= 0 || t >= len) return false;
  _occV.copy(c).addScaledVector(_occDir, t);
  return _occV.length() < 0.998;
}

function rebuildBridgeISLEdges() {
  const edges = (topology && topology.edges) || [];
  const availN = edges.filter((e) => e.available !== false).length;
  const key = topology ? `${topology.orbit}:${edges.length}:${availN}` : "none";
  if (key === bridgeIslKey) return;
  bridgeIslKey = key;
  if (bridgeIsl) {
    bridgeGroup.remove(bridgeIsl);
    bridgeIsl.geometry.dispose();
    bridgeIsl.material.dispose();
    bridgeIsl = null;
  }
  bridgeIslEdges = [];
  if (!edges.length) return;
  // 每条边的可用性由服务端按该轨道自己的 ISL 距离上限算好（GEO 85000km / LEO 9500km），
  // 前端不能再用 LEO 的 6800km 一把尺子过滤，否则 GEO 星间路由会被误判为不可达。
  bridgeIslEdges = edges.filter((e) => e.available !== false).map((e) => [e.a, e.b]);
  const geo = new THREE.BufferGeometry();
  const verts = bridgeIslEdges.length * ARC_SEG_ISL * 2 * 3;
  geo.setAttribute("position", new THREE.Float32BufferAttribute(new Float32Array(verts), 3));
  geo.setDrawRange(0, 0);
  bridgeIsl = new THREE.LineSegments(geo, new THREE.LineBasicMaterial({
    color: 0x63b6dd, transparent: true, opacity: 0.16,
  }));
  bridgeIsl.frustumCulled = false;
  bridgeGroup.add(bridgeIsl);
}

/* 从接入星到选中星求一条最小时延的星间通路 */
function bridgeRoute(view) {
  const src = view.satellite_id;
  const dst = selectedSlug;
  // 地面站是本地控制链路，不参与星上 ISL 拓扑寻路
  if (isGsSlug(src) || isGsSlug(dst)) return [];
  // 目标星就是接入星时是本地直连，0 跳；必须先判，不能被侦察历史路径覆盖。
  if (src && dst && src === dst) return [src];
  if (probeRoute.length && probeRoute.includes(src) && probeRoute.includes(dst)) return probeRoute;
  if (!src || !dst || !bridgePositions.has(src) || !bridgePositions.has(dst)) return [];
  const adj = new Map();
  for (const id of bridgePositions.keys()) adj.set(id, []);
  for (const [a, b] of bridgeIslEdges) {
    const pa = bridgePositions.get(a);
    const pb = bridgePositions.get(b);
    if (!pa || !pb) continue;
    // 边已经按服务端 available 过滤（各轨道自己的 ISL 预算），这里直接用弧长做权重
    const km = pa.distanceTo(pb) * EARTH_RADIUS_KM;
    adj.get(a).push([b, km]);
    adj.get(b).push([a, km]);
  }
  const dist = new Map();
  const prev = new Map();
  const done = new Set();
  for (const id of adj.keys()) dist.set(id, Infinity);
  dist.set(src, 0);
  while (done.size < adj.size) {
    let u = null;
    let best = Infinity;
    for (const [id, d] of dist) {
      if (!done.has(id) && d < best) { best = d; u = id; }
    }
    if (u === null || u === dst) break;
    done.add(u);
    for (const [v, w] of adj.get(u) || []) {
      if (done.has(v)) continue;
      const nd = best + w;
      if (nd < dist.get(v)) { dist.set(v, nd); prev.set(v, u); }
    }
  }
  if (!Number.isFinite(dist.get(dst))) return [];
  const path = [dst];
  let cur = dst;
  let guard = 0;
  while (cur !== src && prev.has(cur) && guard++ < 64) {
    cur = prev.get(cur);
    path.unshift(cur);
  }
  return path[0] === src ? path : [];
}

function bridgeRouteCached(view) {
  const key = `${view.satellite_id}|${selectedSlug}|${probeRoute.join(",")}|${(topology && topology.orbit) || ""}`;
  const now = performance.now();
  if (bridgeRouteCache.key === key && now - bridgeRouteCache.at < 400) return bridgeRouteCache.path;
  bridgeRouteCache = { key, path: bridgeRoute(view), at: now };
  return bridgeRouteCache.path;
}

/* 把一条"接入星→目标星"的通路补成闭环文本：GS-01 → … → 目标星 → 自选回传 → 出口站 */
function closedLoopText(route) {
  if (!route || !route.length) return "";
  const sel = selectedSlug || route[route.length - 1];
  const ret = backboneData && backboneData.routes && backboneData.routes[sel];
  const parts = ["GS-01", ...route];
  let hops = route.length;
  if (ret && Array.isArray(ret.path) && ret.path.length > 1) {
    for (let i = 1; i < ret.path.length; i++) parts.push(ret.path[i]);
    hops += ret.path.length - 1;
  } else {
    parts.push("GS-01");
    hops += 1;
  }
  return `${parts.join(" › ")} · 闭环 ${hops} 跳`;
}

/* 让 HUD 显示"被点中那颗星"的闭环通路：接入站 → 逐跳 → 目标星 → 自选回传 → 出口站 */
function syncBridgeRouteUI(path, loopIds = null) {
  const view = effectiveMetrics();
  // 没有接触就没有当前链路；预案路线不能冒充已建立的链路。
  const fallback = view.visible ? (view.route || []).join(" › ") : "";
  const sel = selectedSlug;
  let text = fallback || "--";
  if (sel && isGsSlug(sel)) {
    text = "GROUND LINK · 本地控制专线";
  } else if (path && path.length) {
    const labels = (loopIds && loopIds.length) ? loopIds : ["GS-01", ...path];
    text = `${labels.join(" › ")} · 闭环 ${Math.max(0, labels.length - 1)} 跳`;
  }
  const routeEl = $("bi-route");
  if (routeEl && routeEl.textContent !== text) routeEl.textContent = text;
  const screenEl = $("screen-route");
  if (screenEl && screenEl.textContent !== text) screenEl.textContent = text;
}

function renderBridgeScene(view) {
  rebuildBridgeISLEdges();
  const sats = bridgeSatList(view);
  const sel = selectedSlug;
  const camDist = Math.max(1, camera.position.distanceTo(controls.target));
  const dotSize = Math.min(0.8, camDist * 0.026);

  // 先刷新位置，再基于最新位置求通路
  bridgePositions.clear();
  const alive = new Set();
  for (const s of sats) {
    if (!s.sat_ecef_km) continue;
    bridgePositions.set(s.id, toScene(s.sat_ecef_km));
    alive.add(s.id);
  }
  for (const [id, sp] of bridgeSatSprites) {
    if (alive.has(id)) continue;
    bridgeGroup.remove(sp);
    sp.material.dispose();
    bridgeSatSprites.delete(id);
  }

  const path = (sel && !isGsSlug(sel)) ? bridgeRouteCached(view) : [];
  const pathSet = new Set(path);
  const directList = [];
  bridgeHits = [];

  for (const s of sats) {
    if (!s.sat_ecef_km) continue;
    const id = s.id;
    const pos = bridgePositions.get(id);
    const sp = getBridgeSprite(id, s.color);
    sp.position.copy(pos);
    const isSel = id === sel;
    const isAccess = id === view.satellite_id;
    const onPath = pathSet.has(id);
    const dimmed = !!sel && !onPath && !isSel;
    const col = new THREE.Color(s.color || "#63f0a8");
    const direct = !!s.visible;
    // 雷达回波：看得到轮廓，但比直连星暗、小——暗示"还连不上"。
    const isEcho = !direct && s.radar !== false;
    const att = attitudeOf(id);
    const attInfo = nodeAttitude(id);
    if (isSel) col.setHex(0xffb454);
    else if (onPath) col.lerp(new THREE.Color(0xffc46b), 0.62);
    else if (direct) col.lerp(new THREE.Color(0x9fffe0), 0.6);
    else if (isAccess && !sel) col.lerp(new THREE.Color(0xa9ffd6), 0.5);
    else if (isEcho) col.lerp(new THREE.Color(0x5b7fa0), 0.6);
    // 姿态失控的星在图上就是红的：这不是装饰，是它真的把天线偏出去了。
    if (att === "TUMBLE") col.setHex(0xff6a4a);
    if (att === "LOST") col.setHex(0x8f1f2b);
    // 被攻破但还没失联：链路已降级（指向偏置），用橙色和正常星区分。
    if (att !== "TUMBLE" && att !== "LOST" && attInfo && attInfo.degraded) col.setHex(0xff9d3c);
    if (!isSel && !dimmed && capturedSlugOfNode(id)) col.lerp(new THREE.Color(0xffd166), 0.82);
    if (dimmed) col.multiplyScalar(0.34);
    sp.material.color.copy(col);
    sp.material.opacity = dimmed ? 0.55 : (isEcho ? 0.55 : 1);
    const bump = isSel ? 2.1 : onPath ? 1.5 : direct ? 1.75
      : isAccess ? 1.25 : isEcho ? 0.6 : dimmed ? 0.66 : 1;
    sp.scale.setScalar(dotSize * bump);
    if (direct && !dimmed) directList.push(pos);
    bridgeHits.push({ id, x: 0, y: 0, pos });
  }
  // 地面站同样可点选：被地球挡在背面的站不进命中列表
  for (const g of gsList()) {
    const gp = gsMarkerPos.get(g.id);
    if (!gp || occludedByEarth(gp)) continue;
    bridgeHits.push({ id: g.id, x: 0, y: 0, pos: gp });
  }

  const ringPulse = 1 + Math.sin(performance.now() / 420) * 0.12;
  directList.forEach((pos, i) => {
    const ring = getVisibleRing(i);
    ring.visible = true;
    ring.position.copy(pos);
    ring.scale.setScalar(dotSize * 3.5 * ringPulse);
    ring.material.opacity = occludedByEarth(pos) ? 0.28 : 0.85;
  });
  for (let i = directList.length; i < visibleRings.length; i++) visibleRings[i].visible = false;

  if (bridgeIsl) {
    const arr = bridgeIsl.geometry.attributes.position.array;
    const cap = arr.length;
    let k = 0;
    const buf = [];
    for (const [ia, ib] of bridgeIslEdges) {
      const pa = bridgePositions.get(ia);
      const pb = bridgePositions.get(ib);
      if (!pa || !pb) continue;
      buf.length = 0;
      pushArc(buf, pa, pb, ARC_SEG_ISL);
      for (let i = 0; i < buf.length - 1 && k + 6 <= cap; i++) {
        const p = buf[i];
        const q = buf[i + 1];
        arr[k++] = p.x; arr[k++] = p.y; arr[k++] = p.z;
        arr[k++] = q.x; arr[k++] = q.y; arr[k++] = q.z;
      }
    }
    bridgeIsl.geometry.attributes.position.needsUpdate = true;
    bridgeIsl.geometry.setDrawRange(0, k / 3);
    bridgeIsl.material.opacity = sel ? 0.05 : 0.12;
  }

  // 探针回传的链路用亮青色弧线单独画，和暗色底网区分开。
  {
    const arr = probeMeshGeo.attributes.position.array;
    const cap = arr.length;
    const buf = [];
    let k = 0;
    for (const [ia, ib] of probeLinks) {
      const pa = bridgePositions.get(ia);
      const pb = bridgePositions.get(ib);
      if (!pa || !pb) continue;
      buf.length = 0;
      pushArc(buf, pa, pb, ARC_SEG_ISL, 0.05);
      for (let i = 0; i < buf.length - 1 && k + 6 <= cap; i++) {
        const p = buf[i], q = buf[i + 1];
        arr[k++] = p.x; arr[k++] = p.y; arr[k++] = p.z;
        arr[k++] = q.x; arr[k++] = q.y; arr[k++] = q.z;
      }
    }
    probeMeshGeo.attributes.position.needsUpdate = true;
    probeMeshGeo.setDrawRange(0, k / 3);
    probeMesh.visible = k > 0;
  }

  if (sel && bridgePositions.has(sel)) {
    const selPos = bridgePositions.get(sel);
    const back = occludedByEarth(selPos);
    bridgeRing.visible = true;
    bridgeRing.position.copy(selPos);
    const pulse = 1 + Math.sin(performance.now() / 330) * 0.13;
    bridgeRing.scale.setScalar(dotSize * 5.2 * pulse);
    bridgeRing.material.opacity = back ? 0.32 : 1;
  } else {
    bridgeRing.visible = false;
  }
  updateBridgeLabel(sel || "", camDist, sel && bridgePositions.get(sel) ? occludedByEarth(bridgePositions.get(sel)) : false);

  // 完整闭环：接入地面站 → 接入星 → … → 目标星 → 自选回传路径 → 出口地面站
  const pts = [];
  const loopIds = [];
  if (path.length) {
    let prev = backboneGsPos("GS-01").clone();
    loopIds.push("GS-01");
    for (const id of path) {
      const p = bridgePositions.get(id);
      if (!p) continue;
      pushArc(pts, prev, p, ARC_SEG_PATH, 0.22);
      prev = p;
      loopIds.push(id);
    }
    const ret = sel && backboneData && backboneData.routes && backboneData.routes[sel];
    if (ret && Array.isArray(ret.path) && ret.path.length > 1) {
      for (let i = 1; i < ret.path.length; i++) {
        const rid = ret.path[i];
        const isGs = String(rid).startsWith("GS-");
        const p = isGs ? backboneGsPos(rid) : bridgePositions.get(rid);
        if (!p) continue;
        pushArc(pts, prev, p, ARC_SEG_PATH, isGs ? 0.06 : 0.22);
        prev = p;
        loopIds.push(rid);
      }
    } else {
      const back = backboneGsPos("GS-01").clone();
      pushArc(pts, prev, back, ARC_SEG_PATH, 0.22);
      loopIds.push("GS-01");
    }
  }
  const arr2 = bridgePathGeo.attributes.position.array;
  const n = Math.min(pts.length, arr2.length / 3);
  for (let i = 0; i < n; i++) {
    arr2[i * 3] = pts[i].x;
    arr2[i * 3 + 1] = pts[i].y;
    arr2[i * 3 + 2] = pts[i].z;
  }
  bridgePathGeo.attributes.position.needsUpdate = true;
  bridgePathGeo.setDrawRange(0, n);
  bridgePathLine.visible = n > 1;
  bridgeFlow.visible = n > 1;
  bridgeDownFlow.visible = n > 1;
  syncBridgeRouteUI(path, loopIds);
  if (n > 1) {
    const t = ((performance.now() / 2600) % 1) * (n - 1);
    const i = Math.min(n - 2, Math.floor(t));
    bridgeFlow.position.copy(pts[i]).lerp(pts[i + 1], t - i);
    bridgeFlow.scale.setScalar(Math.max(1, camDist * 0.012));
    // 下行：沿闭环反方向从出口地面站跑回，慢半拍，和上行区分开
    const tb = (1 - ((performance.now() / 3400 + 0.5) % 1)) * (n - 1);
    const ib = Math.min(n - 2, Math.floor(tb));
    bridgeDownFlow.position.copy(pts[ib]).lerp(pts[ib + 1], tb - ib);
    bridgeDownFlow.scale.setScalar(Math.max(1, camDist * 0.011));
  }

  // 常驻链路：所有星自己选的 ISL 回传树 + 星地出口，始终显示
  drawBackboneNetwork(bridgePositions);

  // 投影到画布坐标，供鼠标点选
  const rect = canvas.getBoundingClientRect();
  if (!rect.width) return;
  camera.updateMatrixWorld();
  const v = new THREE.Vector3();
  for (const h of bridgeHits) {
    v.copy(h.pos).project(camera);
    h.x = (v.x * 0.5 + 0.5) * rect.width;
    h.y = (-v.y * 0.5 + 0.5) * rect.height;
    h.behind = v.z > 1;
  }
  bridgeHits = bridgeHits.filter((h) => !h.behind);
}

/* 地球/星空整体调暗，让高亮通路跳出来 */
let lastDimAt = 0;
function updateDim() {
  const target = document.body.dataset.view === "bridge" && selectedSlug ? 0.28 : 1;
  const now = performance.now();
  const dt = lastDimAt ? Math.min(0.12, Math.max(0.001, (now - lastDimAt) / 1000)) : 0.05;
  lastDimAt = now;
  bridgeDim += (target - bridgeDim) * Math.min(1, dt * 5);
  if (earthMaterial.uniforms && earthMaterial.uniforms.uDim) {
    earthMaterial.uniforms.uDim.value = bridgeDim;
  }
  clouds.material.opacity = 0.42 * Math.max(0.16, bridgeDim);
  atmosphere.material.opacity = 0.14 * Math.max(0.28, bridgeDim);
  starMaterial.opacity = 0.9 * Math.max(0.3, bridgeDim);
}

/* 指挥中心机位：整星座入画 */
function frameBridge() {
  // 按整个混合星座取景，GEO 外圈也必须完整落在画面里。
  const nodes = (topology && topology.nodes) || [];
  let radius = 1.25;
  for (const s of nodes) {
    if (!s.ecef_km) continue;
    const r = toScene(s.ecef_km).length();
    if (r > radius) radius = r;
  }
  const dist = radius * 2.55;
  const dir = gsNormal.clone().multiplyScalar(0.86)
    .addScaledVector(new THREE.Vector3(0, 1, 0), 0.46)
    .normalize();
  camera.position.copy(dir.multiplyScalar(dist));
  controls.target.set(0, 0, 0);
  controls.minDistance = 1.3;
  controls.maxDistance = Math.max(6, radius * 4.2);
  flight = null;
  controls.update();
}

function reframe() {
  if (document.body.dataset.view === "bridge") frameBridge();
  else frameOrbit();
}

function saveWelcomeCam() {
  welcomeCam = { pos: camera.position.clone(), target: controls.target.clone() };
}

function restoreWelcomeCam() {
  controls.minDistance = 1.4;
  controls.maxDistance = 30;
  flight = null;
  if (!welcomeCam) { frameOrbit(); return; }
  camera.position.copy(welcomeCam.pos);
  controls.target.copy(welcomeCam.target);
  controls.update();
  alignCelestial();
}

function setNixie(id, value, digits) {
  const el = $(id);
  if (!el) return;
  const text = String(Math.max(0, Math.round(value))).padStart(digits, "0");
  if (el.textContent === text) return;
  el.textContent = text;
  el.classList.remove("bump");
  void el.offsetWidth;
  el.classList.add("bump");
}

function renderBridgeSlots() {
  const box = $("bridge-slots");
  if (!box) return;
  // 占领点阵只统计"本队已侦察出来"的星，未识别的目标不占格子
  const nodes = ((topology && topology.nodes) || []).filter((n) => discoveredIds.has(n.id));
  const view = effectiveMetrics();
  const key = nodes.map((n) => n.id).join(",") + "|" + [...solvedSlugs].join(",") + "|" + (view.target_satellite_id || "");
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  box.innerHTML = "";
  for (const n of nodes) {
    const d = document.createElement("span");
    d.className = "slot" + (solvedSlugs.has(n.id) ? " on" : "") + (n.id === view.target_satellite_id ? " target" : "");
    d.title = n.id;
    box.appendChild(d);
  }
}

function updateBridgeStats() {
  const totalSats = (universe && universe.satellites_by_orbit)
    ? Object.values(universe.satellites_by_orbit).reduce((a, b) => a + b, 0)
    : (challenges.length || 20);
  const total = (challenges.length || 8) + gsCount();
  const known = discoveredIds.size + gsList().filter((g) => g.accessible && !g.own).length;
  const captured = solvedSlugs.size + gsSolvedIds.size;
  const score = team ? Number(team.score || 0) : 0;
  setNixie("nixie-total", totalSats, 2);
  setNixie("nixie-captured", captured, 2);
  setNixie("nixie-score", score, 4);
  // 分母是"已识别的星 / 已解锁站点"，不是题库总数：没侦察到的目标不该出现在进度里。
  setMetric("progress-count", `${captured}/${known}`);
  setMetric("bridge-score", String(score));
  const chip = $("bridge-status");
  if (chip) {
    chip.textContent = !team ? "未登录"
      : known && captured >= known ? "全部目标已通过" : "进行中";
    chip.className = "status-chip" + (team ? " on" : "");
  }
  renderBridgeSlots();
  // 识别状态变了，直连面板的编号列表也要跟着变（不然会一直显示"未识别目标"）
  updateDirectPanel();
}

function orbitColor(key) {
  return (allOrbits[key] && allOrbits[key].color) || "#2f8f6b";
}

/* ---------------- 跳板门控 / 全球地面站 ---------------- */

function isGsSlug(slug) {
  return /^GS-\d+$/.test(String(slug || ""));
}

/* 20 星里只有 8 颗有载荷题，其余是纯中继。选中中继星时不能进入攻击终端，
   否则服务端会回 unknown challenge——界面上必须先把这件事说清楚。 */
function isMissionTarget(slug) {
  return !!slug && (isGsSlug(slug) || !!challengeBySlug[slug]);
}

function gsList() {
  return (accessInfo && accessInfo.ground_stations)
    || (universe && universe.ground_stations) || [];
}

function gsAccess(slug) {
  return gsList().find((g) => g.id === slug) || null;
}

/* 地面站直连范围只来自服务端的 direct_range 字段：未攻破时它是 null，
   前端不自行推算，保证"攻破了才看得到范围"。 */
function gsDirectRange(gs) {
  return (gs && Array.isArray(gs.direct_range)) ? gs.direct_range : null;
}

function applyAccess(access) {
  if (!access) return;
  accessInfo = access;
  // 地面站同步进 challengeBySlug，题库下拉框/目标卡片/描述统一取这里。
  for (const k of Object.keys(challengeBySlug)) {
    if (isGsSlug(k)) delete challengeBySlug[k];
  }
  for (const g of access.ground_stations || []) {
    challengeBySlug[g.id] = {
      slug: g.id, kind: "ground", orbit: "ground", orbit_label: "GROUND",
      satellite_id: g.id, satellite_label: `${g.name} ${g.id}`, label: g.name,
      color: "#ffd166",
    };
  }
  // 入口站 GS-01 是我方基地，不算攻破目标；只统计敌方地面站的攻破数。
  gsSolvedIds = new Set((access.ground_stations || [])
    .filter((g) => g.captured && !g.own).map((g) => g.id));
  renderGroundStationMarkers();
  renderChallengeOptions();
  if (team && team.active_challenge) updateChallengeDesc(team.active_challenge);
  renderMissionPanel(effectiveMetrics());
  applyDeepLink();
}

function gsCount() {
  return gsList().filter((g) => !g.own).length || 5;
}

function gsStatusText(g) {
  if (!g) return "未解锁";
  const range = gsDirectRange(g);
  const n = range ? range.length : 0;
  const blue = g.blue || {};
  const ids = blue.locked ? ` · IDS 封禁 ${Math.ceil(blue.lock_left_sec || 0)}s`
    : (blue.threat && blue.threat !== "NOMINAL" ? ` · IDS ${blue.threat}` : "");
  if (g.own) return `我方入口 · 直视 ${n} 星`;
  if (g.captured) return `已攻破 · 直连 ${n} 星`;
  if (g.accessible) return `可攻击${ids}`;
  return `未解锁${ids}`;
}

/* 地面站 3D 标记：由服务端 ground_stations 驱动，状态变化时刷新颜色/标签。 */
const gsMarkerObjs = new Map();
function renderGroundStationMarkers() {
  const list = gsList();
  for (const g of list) {
    if (g.primary || g.id === "GS-01") continue;   // 主站西安已有专用光柱/波束
    let obj = gsMarkerObjs.get(g.id);
    if (!obj) {
      const la = Number(g.lat_deg) * Math.PI / 180;
      const lo = Number(g.lon_deg) * Math.PI / 180;
      const nrm = toScene([Math.cos(la) * Math.cos(lo), Math.cos(la) * Math.sin(lo), Math.sin(la)], 1).normalize();
      const pin = new THREE.Mesh(
        new THREE.ConeGeometry(0.017, 0.054, 12),
        new THREE.MeshStandardMaterial({ color: 0x8a98aa, emissive: 0x111821, roughness: 0.4 })
      );
      pin.position.copy(nrm.clone().multiplyScalar(1.042));
      pin.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), nrm);
      gsMarkerPos.set(g.id, pin.position.clone());
      const glow = new THREE.Sprite(new THREE.SpriteMaterial({
        map: spriteDotTexture, color: 0x8a98aa, transparent: true, opacity: 0.55,
        blending: THREE.AdditiveBlending, depthWrite: false, depthTest: false,
      }));
      glow.position.copy(nrm.clone().multiplyScalar(1.024));
      glow.scale.setScalar(0.18);
      const label = makeLabel(`${g.name} ${g.id}`, "#8a98aa");
      label.position.copy(nrm.clone().multiplyScalar(1.14));
      label.scale.set(0.46, 0.1, 1);
      scene.add(pin); scene.add(glow); scene.add(label);
      obj = { pin, glow, label, key: "" };
      gsMarkerObjs.set(g.id, obj);
    }
    const key = `${g.captured ? "c" : g.accessible ? "a" : "l"}`;
    if (obj.key === key) continue;
    obj.key = key;
    const color = g.captured ? 0xffd166 : g.accessible ? 0xc792ea : 0x5b7083;
    obj.pin.material.color.setHex(color);
    obj.pin.material.emissive.setHex(g.captured ? 0x6b4b00 : g.accessible ? 0x2a1d44 : 0x121821);
    obj.pin.material.emissiveIntensity = g.captured ? 0.9 : g.accessible ? 0.6 : 0.15;
    obj.glow.material.color.setHex(color);
    obj.glow.material.opacity = g.captured ? 0.95 : g.accessible ? 0.7 : 0.35;
    obj.glow.scale.setScalar(g.captured ? 0.3 : g.accessible ? 0.24 : 0.16);
    const nextLabel = makeLabel(`${g.name} ${g.id}`, g.captured ? "#ffd166" : g.accessible ? "#c792ea" : "#8a98aa");
    nextLabel.position.copy(obj.label.position);
    nextLabel.scale.copy(obj.label.scale);
    scene.remove(obj.label);
    scene.add(nextLabel);
    obj.label = nextLabel;
  }
}

/* 把全局轨道快照投影成"本队选中题目"的视图 */
function effectiveMetrics() {
  const slug = (team && team.active_challenge) || metrics.challenge || "L01-01";
  if (isGsSlug(slug)) {
    // 地面站走本地控制链路：没有星地几何、没有跳数，但控制台随时可连。
    const g = gsAccess(slug) || challengeBySlug[slug] || {};
    return {
      ...metrics,
      challenge: slug, target_satellite_id: slug, target_satellite: g.name || slug,
      orbit: "ground", orbit_label: "GROUND", route: [], route_hops: 0,
      route_status: "ok", visible: true, elevation_deg: 90, range_km: 0,
      delay_one_way_ms: 18, total_one_way_ms: 18, doppler_hz: 0,
      attitude_state: "NOMINAL", link_margin_db: 9, link_lost: false,
      isl_distance_km: 0, isl_delay_ms: 0, handover_seq: 0,
      challenge_routes: {},
      satellites: Array.isArray(metrics.satellites) ? metrics.satellites : [],
    };
  }
  const item = challengeBySlug[slug];
  const baseOrbit = item ? item.orbit : activeOrbit;
  const base = (allOrbits[baseOrbit] && Object.keys(allOrbits[baseOrbit]).length)
    ? allOrbits[baseOrbit]
    : metrics;
  if (!base || !base.challenge_routes) return { ...metrics, challenge: slug };
  const att = (linkAttitude && linkAttitude.satellite === slug) ? linkAttitude.fields : null;
  const route = base.challenge_routes[slug] || {};
  const delay = Number(base.delay_one_way_ms || 0);
  const isl = Number(route.delay_ms || 0);
  return {
    ...base,
    challenge: slug,
    target_satellite_id: slug,
    target_satellite: route.target_label || (item ? item.satellite_label : slug),
    route_status: route.status || (route.path && route.path.length ? "ok" : "no_path"),
    route: route.path || [],
    route_hops: route.hops || 0,
    isl_distance_km: route.distance_km || 0,
    isl_delay_ms: isl,
    total_one_way_ms: Number((delay + isl).toFixed(3)),
    ...(att || {}),
  };
}

/* ---------------- 卫星选中 / 目标锁定 ---------------- */

function satelliteNode(slug) {
  const nodes = (topology && topology.nodes) || [];
  return nodes.find((n) => n.id === slug) || null;
}

function satTelemetry(slug) {
  const view = effectiveMetrics();
  const list = Array.isArray(view.satellites) ? view.satellites : [];
  const hit = list.find((s) => s.id === slug);
  if (hit) return hit;
  // 选中的星可能不在当前接入轨道上：混合星座快照里同样有它的几何与链路数据。
  const nodes = (universe && universe.nodes) || (topology && topology.nodes) || [];
  const n = nodes.find((x) => x.id === slug);
  if (!n) return null;
  return {
    id: n.id, label: n.label, visible: n.visible,
    elevation_deg: n.elevation_deg,
    delay_one_way_ms: n.delay_one_way_ms,
    range_km: n.range_km,
    doppler_hz: n.doppler_hz,
    sat_ecef_km: n.ecef_km || n.sat_ecef_km,
  };
}

/* 常规星地链路就能读到的平台数据。不是题面，也不暴露载荷漏洞。 */
function satPlatform(slug) {
  const t = satTelemetry(slug);
  let ecef = t && t.sat_ecef_km;
  if (!ecef) {
    const node = satelliteNode(slug);
    ecef = node && node.ecef_km;
  }
  const alt = ecef ? Math.hypot(ecef[0], ecef[1], ecef[2]) - EARTH_RADIUS_KM : null;
  let h = 2166136261;
  for (const ch of String(slug || "")) h = Math.imul(h ^ ch.charCodeAt(0), 16777619) >>> 0;
  const view = effectiveMetrics();
  return {
    alt,
    inclination: Number(view.inclination_deg || 0),
    voltage: (27.1 + (h % 28) / 10).toFixed(1),
    temp: -14 + ((h >>> 5) % 41),
    source: view.data_source || "星历外推",
  };
}

function satScenePosition(slug) {
  const node = satelliteNode(slug);
  if (node && node.ecef_km) return toScene(node.ecef_km);
  const t = satTelemetry(slug);
  if (t && t.sat_ecef_km) return toScene(t.sat_ecef_km);
  return null;
}

/* 卫星节点的实际放大倍数（与 update3D 保持一致），决定特写机位远近 */
function satDetailScale(pos) {
  return Math.max(0.15, pos.length() * 0.13);
}

/* 特写机位：贴在卫星外侧，地球留在背景里 */
function flightGoal(satPos) {
  const radial = satPos.clone().normalize();
  const side = camera.position.clone().sub(controls.target);
  side.addScaledVector(radial, -side.dot(radial));
  if (side.lengthSq() < 1e-6) side.crossVectors(new THREE.Vector3(0, 1, 0), radial);
  if (side.lengthSq() < 1e-6) side.set(1, 0, 0);
  side.normalize();
  const dist = Math.max(0.3, satDetailScale(satPos) * 3.2);
  const dir = radial.clone().multiplyScalar(0.58).addScaledVector(side, 0.84).normalize();
  return { pos: satPos.clone().addScaledVector(dir, dist), side, dist };
}

function startFlight(slug) {
  const satPos = satScenePosition(slug);
  if (!satPos) return;
  const goal = flightGoal(satPos);
  // OrbitControls 的 minDistance 会强行把相机推离目标，特写时必须放开
  controls.minDistance = 0.02;
  controls.maxDistance = Math.max(24, satPos.length() * 3.4);
  flight = {
    slug,
    fp: camera.position.clone(),
    tp: goal.pos.clone(),
    ft: controls.target.clone(),
    tt: satPos.clone(),
    side: goal.side,
    dist: goal.dist,
    t0: performance.now(),
    dur: 1050,
  };
}

/* 点一颗看得见的星 = 发一包探测帧；回包把沿途 ISL 节点的身份带回来。 */
async function probeSatellite(slug, options = {}) {
  probeRoute = [];
  probeLinks = [];
  if (!slug) return false;
  if (!team) {
    if (!options.quiet) toast("先建立队伍身份，才能向卫星发探测包", "warn");
    return false;
  }
  try {
    const result = await api("/api/probe", {
      method: "POST",
      body: JSON.stringify({ token: team.token, satellite: slug }),
    });
    probeRoute = Array.isArray(result.path) && result.path.length ? result.path : [slug];
    probeLinks = Array.isArray(result.links) ? result.links : [];
    const before = discoveredIds.size;
    discoveredIds = new Set(result.discovered_ids || [...discoveredIds, slug]);
    const fresh = Math.max(0, discoveredIds.size - before);
    const mesh = probeLinks.length ? ` · 回传 ${probeLinks.length} 段星间链路` : "";
    log(fresh
      ? `探针回传：新识别 ${fresh} 颗星 · ${probeRoute.join(" › ")}${mesh}`
      : `探针回传：链路 ${probeRoute.join(" › ")}${mesh}`);
    if (fresh && !options.quiet) toast(`探针回传：新识别 ${fresh} 颗卫星`, "ok");
    renderChallengeOptions();
    renderSelectedCard();
    updateIntel();
    updateBridgeStats();
    return true;
  } catch (e) {
    const msg = String(e.message || "");
    if (msg.includes("satellite_not_contactable")) {
      if (!options.quiet) toast(`${slug} 在覆盖圈外，当前发不出探测包`, "warn");
    } else if (msg.includes("satellite_not_accessible")) {
      if (!options.quiet) toast(`${slug} 不在通信范围`, "warn");
    } else if (!msg.includes("invalid token")) {
      if (!options.quiet) toast(`探测失败：${msg}`, "bad");
    }
    return false;
  }
}

/* 直连窗口里的星本来就该被识别：定时刷新时补探测，避免出现
   "遥测在线却显示未识别"这种自相矛盾的状态。 */
async function autoProbeVisible() {
  if (!team || !universe) return;
  const nodes = Array.isArray(universe.nodes) ? universe.nodes : [];
  const pending = nodes.filter((n) => n.direct
    && !discoveredIds.has(n.id) && !autoProbed.has(n.id));
  for (const n of pending.slice(0, 4)) {
    autoProbed.add(n.id);
    await probeSatellite(n.id, { quiet: true });
  }
}

function pickSatellite(slug, options = {}) {
  if (!slug) return;
  selectedSlug = slug;
  resetContact();
  refreshContact();
  renderSelectedCard();
  updateIntel();
  if (options.fly && !isGsSlug(slug)) startFlight(slug);
}

function clearSelection() {
  selectedSlug = null;
  probeRoute = [];
  probeLinks = [];
  resetContact();
  renderSelectedCard();
  updateIntel();
  // 特写状态下关闭卡片 = 退回全景
  if (camera.position.distanceTo(controls.target) < 0.9) frameOrbit();
}

function renderSelectedCard() {
  const card = $("sat-card");
  if (!card) return;
  const c = selectedSlug ? challengeBySlug[selectedSlug] : null;
  if (!selectedSlug) {
    card.hidden = true;
    return;
  }
  if (isGsSlug(selectedSlug)) {
    const g = gsAccess(selectedSlug) || {};
    const range = gsDirectRange(g);
    const blue = g.blue || {};
    card.hidden = false;
    setMetric("sc-id", selectedSlug);
    setMetric("sc-name", g.name ? `${g.name} 地面站` : selectedSlug);
    setMetric("sc-orbit", "地面站");
    setMetric("sc-source", "控制专线");
    setMetric("sc-brief", g.own
      ? `入口 · 直视 ${range ? range.length : 0} 星`
      : g.captured
        ? `已攻破 · 直连 ${range ? range.length : 0} 星`
        : g.accessible
          ? `可攻击 · 直连范围未知${blue.threat && blue.threat !== "NOMINAL" ? ` · IDS ${blue.threat}` : ""}`
          : `未解锁${blue.locked ? ` · IDS 封禁 ${Math.ceil(blue.lock_left_sec || 0)}s` : ""}`);
    setMetric("sc-elev", "--");
    setMetric("sc-delay", "--");
    setMetric("sc-range", "--");
    ["sc-alt", "sc-inc", "sc-power", "sc-temp", "sc-doppler", "sc-attitude", "sc-point", "sc-margin"]
      .forEach((id) => setMetric(id, "--"));
    const kv = $("sc-kv"); if (kv) kv.hidden = true;
    const kvGs = $("sc-kv-gs"); if (kvGs) kvGs.hidden = false;
    const lat = Number(g.lat_deg), lon = Number(g.lon_deg);
    setMetric("sc-gs-pos", Number.isFinite(lat) && Number.isFinite(lon)
      ? `${Math.abs(lat).toFixed(2)}°${lat >= 0 ? "N" : "S"} ${Math.abs(lon).toFixed(2)}°${lon >= 0 ? "E" : "W"}`
      : "--");
    setMetric("sc-gs-alt", g.alt_m != null ? `${g.alt_m} m` : "--");
    setMetric("sc-gs-role", g.role || (g.own ? "红方主控入口站" : "敌方测控站"));
    setMetric("sc-gs-antenna", g.antenna_m ? `${g.antennas ?? 1} 副 · Ø${Number(g.antenna_m).toFixed(1)} m` : "--");
    setMetric("sc-gs-bands", g.bands || "--");
    setMetric("sc-gs-mask", "LEO 10° · MEO/GEO 5°");
    setMetric("sc-gs-vis", range
      ? `${range.length} 颗${range.length ? " · " + range.slice(0, 4).join(" ") + (range.length > 4 ? " …" : "") : ""}`
      : "未解锁 · 攻破后可见");
    setMetric("sc-gs-state", g.own ? "我方入口 · 不可攻击"
      : g.captured ? "已攻破 · 可接管"
        : g.accessible ? "可攻击 · IDS 在线" : "未解锁");
    setMetric("sc-gs-link", (g.own || g.captured) ? "控制专线 · 无过境窗口" : "直接接入");
    renderCardChallengeRow(selectedSlug, true);
    const gsBadge = $("sc-state");
    if (gsBadge) {
      gsBadge.textContent = g.own ? "入口" : g.captured ? "已攻破" : g.accessible ? "可攻击" : "未解锁";
      gsBadge.className = "sat-badge" + (g.own ? " entry" : g.captured ? "" : g.accessible ? " warn" : " down");
    }
    const gsCapture = $("sc-capture");
    if (gsCapture) {
      if (g.own) {
        gsCapture.disabled = true;
        gsCapture.classList.add("is-off");
        gsCapture.textContent = "我方入口站 · 无需攻击";
      } else {
        gsCapture.disabled = !g.accessible;
        gsCapture.classList.toggle("is-off", gsCapture.disabled);
        gsCapture.textContent = !team ? "请先登录 →" : g.captured ? "进入地面站控制台 →"
          : g.accessible ? "攻击地面站 →" : "未解锁";
      }
    }
    return;
  }
  const t = satTelemetry(selectedSlug);
  const p = satPlatform(selectedSlug);
  const known = isKnownSat(selectedSlug);
  const echo = echoInfo(selectedSlug);
  const kvSat = $("sc-kv"); if (kvSat) kvSat.hidden = false;
  const kvGsOff = $("sc-kv-gs"); if (kvGsOff) kvGsOff.hidden = true;
  card.hidden = false;
  if (known) renderCardChallengeRow(selectedSlug, false);
  else {
    const wrap = $("sc-chal");
    if (wrap) wrap.classList.remove("solved");
    setMetric("sc-chal-name", "未识别 · 发探测包后显示");
    const em = $("sc-chal-slug"); if (em) em.textContent = "";
  }
  setMetric("sc-id", selectedSlug);
  // 没探到身份之前，这颗星对地面站只是一个反射体：不给平台名，也不给平台遥测。
  setMetric("sc-name", known ? ((t && t.label) || selectedSlug) : "未识别平台");
  setMetric("sc-orbit", c ? String(c.orbit).toUpperCase() : "--");
  setMetric("sc-source", !known ? "--"
    : String(p.source).includes("TLE") ? "TLE / SGP4" : "解析星历");
  setMetric("sc-brief", !known
    ? (echo
      ? `雷达回波 · 未识别 · AOS T-${echo.aos_in_sec ? fmtSeconds(echo.aos_in_sec) : "--"}`
      : "待探测")
    : echo
      ? `雷达回波 · AOS T-${echo.aos_in_sec ? fmtSeconds(echo.aos_in_sec) : "--"}`
      : "遥测正常");
  setMetric("sc-elev", t ? `${Number(t.elevation_deg || 0).toFixed(1)}°` : "--");
  setMetric("sc-delay", t ? `${Number(t.delay_one_way_ms || 0).toFixed(1)} ms` : "--");
  setMetric("sc-range", t ? `${Math.round(Number(t.range_km || 0))} km` : "--");
  setMetric("sc-alt", p.alt ? `${Math.round(p.alt)} km` : "--");
  setMetric("sc-inc", p.inclination ? `${Number(p.inclination).toFixed(1)}°` : "--");
  setMetric("sc-power", known ? `${p.voltage} V` : "--");
  setMetric("sc-temp", known ? `${p.temp > 0 ? "+" : ""}${p.temp} °C` : "--");
  setMetric("sc-doppler", t ? `${Math.round(Number(t.doppler_hz || 0))} Hz` : "--");
  const att = nodeAttitude(selectedSlug);
  const attState = att ? att.attitude_state : "NOMINAL";
  setMetric("sc-attitude", known ? attitudeLabel(attState) : "--");
  setMetric("sc-point", known ? (att ? `${Number(att.pointing_error_deg || 0).toFixed(1)}°` : "0.0°") : "--");
  setMetric("sc-margin", known ? (att ? `${Number(att.link_margin_db || 0).toFixed(1)} dB` : "--") : "--");
  const badge = $("sc-state");
  if (badge) {
    const deg = !!(att && att.degraded) && attState === "NOMINAL";
    badge.textContent = !known ? "未识别" : echo ? "回波" : deg ? "链路降级" : attitudeLabel(attState);
    badge.className = "sat-badge" + (!known || echo ? " warn"
      : attState === "LOST" ? " down" : (attState === "TUMBLE" || deg) ? " warn" : "");
  }
  const capture = $("sc-capture");
  if (capture) {
    const belowHorizon = !(t && t.visible);
    // 按钮不要"看起来能点、点了没反应"：每种状态都给出可执行的动作或明确原因。
    capture.disabled = !!known && (!!echo || belowHorizon);
    capture.classList.toggle("is-off", capture.disabled);
    capture.textContent = !team ? "请先登录 →"
      : !known ? "发探测包 →"
        : echo ? `雷达回波 · AOS T-${echo.aos_in_sec ? fmtSeconds(echo.aos_in_sec) : "--"}`
          : belowHorizon ? "未过顶 · 无上行" : "建立链路 →";
  }
}

function attitudeLabel(s) {
  return ({ NOMINAL: "正常", TUMBLE: "姿态异常", DRIFT: "姿态漂移", LOST: "失联" })[s] || s;
}

/* 任务面板：目标 / 窗口 / 跳板链 / 地面站，一眼看清攻防状态。
   硬件接口星：LEO 末星、MEO 末星、GEO 中继星（G05），现在也是普通题，
   但在面板上单独标注，飞腾派接入时只换后端、不动 UI。 */
let HW_INTERFACE_IDS = new Set(["L02-05", "M02-02", "G05"]);

function renderMissionPanel(view) {
  const set = (id, val) => setMetric(id, val);
  const totalChallenges = (challenges.length || 8) + gsCount();
  set("mp-progress", `${solvedSlugs.size + gsSolvedIds.size} / ${totalChallenges}`);
  set("mp-target", selectedSlug || "--");
  const c = selectedSlug ? challengeBySlug[selectedSlug] : null;
  const solvedSel = selectedSlug ? solvedSlugs.has(selectedSlug) : false;
  if (selectedSlug && isGsSlug(selectedSlug)) {
    const g = gsAccess(selectedSlug);
    set("mp-target-orbit", `地面站 · ${gsStatusText(g)}`);
  } else {
    set("mp-target-orbit", !selectedSlug ? "未选择目标"
      : c ? `${String(c.orbit || "").toUpperCase()} · ${solvedSel ? "已通过" : "未通过"}` : "雷达回波 / 未识别");
  }

  const m = effectiveMetrics();
  if (m.orbit === "ground") {
    set("mp-window", "本地专线");
    set("mp-window-note", "直接接入");
  } else {
    const aos = Number(m.aos_in_sec);
    const los = Number(m.los_in_sec);
    set("mp-window", Number.isFinite(los) && los > 0 ? `LOS T-${fmtSeconds(los)}`
      : Number.isFinite(aos) && aos > 0 ? `AOS T-${fmtSeconds(aos)}` : "--");
    set("mp-window-note", Number.isFinite(los) && los > 0 ? "卫星可见"
      : Number.isFinite(aos) && aos > 0 ? "等待过境" : "等待链路数据");
  }

  const chain = $("mp-chain");
  if (chain) {
    const chips = [
      ...[...solvedSlugs].map((id) =>
        `<span class="mp-chip${HW_INTERFACE_IDS.has(id) ? " hw" : ""}">${id}</span>`),
      ...[...gsSolvedIds].map((id) => `<span class="mp-chip gs">${id}</span>`),
    ];
    chain.innerHTML = chips.length ? chips.join("")
      : '<span class="mp-chain-empty">尚未攻破节点</span>';
  }

  const gsBox = $("mp-gs-list");
  if (gsBox) {
    gsBox.innerHTML = gsList().map((g) => {
      const range = gsDirectRange(g);
      const blue = g.blue || {};
      const rangeTxt = range
        ? `<span class="mp-gs-range">${range.join(" · ")}</span>` : "";
      if (g.own) {
        return `<div class="mp-gs-row own entry${selectedSlug === g.id ? " target" : ""}" `
          + `data-gs="${g.id}" title="${g.name} ${g.id} · 我方入口站，无需攻击">`
          + `<i class="gs-dot geo"></i>`
          + `<span class="mp-gs-name">${g.name} ${g.id}</span>`
          + `<b>入口 · 直视 ${range ? range.length : 0} 星</b>${rangeTxt}</div>`;
      }
      const idsLocked = !!blue.locked;
      const cls = g.captured ? "captured" : idsLocked ? "ids" : g.accessible ? "open" : "locked";
      const ids = blue.threat && blue.threat !== "NOMINAL" && !idsLocked ? ` · ${blue.threat}` : "";
      const tail = g.captured ? `直连 ${range ? range.length : 0} 星`
        : idsLocked ? `IDS 封禁 ${Math.ceil(blue.lock_left_sec || 0)}s`
          : g.accessible ? `可攻击${ids}` : "未解锁";
      return `<button class="mp-gs-row ${cls}${selectedSlug === g.id ? " target" : ""}" `
        + `data-gs="${g.id}" type="button" title="${g.name} ${g.id} · ${tail}">`
        + `<i class="gs-dot ${g.captured ? "leo" : "meo"}"></i>`
        + `<span class="mp-gs-name">${g.name} ${g.id}</span><b>${tail}</b>${rangeTxt}</button>`;
    }).join("");
  }

  const route = probeRoute.length ? probeRoute : (view.route || []);
  const routeTxt = route.join(" › ");
  set("bi-route", routeTxt ? closedLoopText(route)
    : solvedSlugs.size ? "未建立回传" : "先探测");
  const uplink = !!(m.visible && m.route_status !== "no_path");
  set("bi-up", uplink ? "正常" : "中断");
  set("bi-down", uplink && solvedSlugs.size ? "下传中" : "--");
  const elev = $("bi-elev2"); if (elev) elev.textContent = Number.isFinite(m.elevation_deg) ? `${Number(m.elevation_deg).toFixed(1)}°` : "--";
  const delay = $("bi-delay2"); if (delay) delay.textContent = Number.isFinite(m.delay_one_way_ms) ? `${Number(m.delay_one_way_ms).toFixed(1)}ms` : "--";
  const fill = $("bi-progress-fill"); if (fill) fill.style.width = `${Math.min(100, ((solvedSlugs.size + gsSolvedIds.size) / totalChallenges) * 100)}%`;
  set("bi-score", team && Number.isFinite(team.score) ? String(team.score) : "0");
  set("bi-hops", String(Math.max(0, route.length - 1)));
}

function updateIntel() {
  if (selectedSlug && isGsSlug(selectedSlug)) {
    const g = gsAccess(selectedSlug) || {};
    const range = gsDirectRange(g);
    const blue = g.blue || {};
    const idEl = $("bi-sat");
    if (idEl) {
      idEl.textContent = selectedSlug;
      idEl.className = "intel-id";
    }
    setMetric("bi-sub", `地面站 · ${g.region || "--"}`);
    setMetric("bi-title", g.own ? `我方入口站 · 直视 ${range ? range.length : 0} 星`
      : g.captured ? `已攻破 · 直连 ${range ? range.length : 0} 星`
        : g.accessible ? (blue.locked ? "可攻击 · IDS 封禁中" : "可攻击")
          : "未解锁");
    setMetric("bi-brief", (g.own || g.captured) && range && range.length
      ? `直连 ${range.join(" · ")}`
      : `${Math.abs(Number(g.lat_deg || 0)).toFixed(2)}°${Number(g.lat_deg || 0) >= 0 ? "N" : "S"} ${Math.abs(Number(g.lon_deg || 0)).toFixed(2)}°${Number(g.lon_deg || 0) >= 0 ? "E" : "W"}`
        + (g.attackable && blue.threat && blue.threat !== "NOMINAL"
          ? ` · IDS ${blue.threat}` : ""));
    const st = $("bi-state");
    if (st) {
      st.textContent = g.own ? "入口" : g.captured ? "已攻破" : g.accessible ? "可攻击" : "未解锁";
      st.className = (g.own || g.captured) ? "on" : g.accessible ? "warn" : "";
    }
    const gbtn = $("btn-engage");
    if (gbtn) {
      const can = !!g.attackable && !!g.accessible && !!team;
      gbtn.disabled = !can;
      gbtn.classList.toggle("is-off", !can);
      gbtn.textContent = g.own ? "入口站 · 无需攻击"
        : !team ? "请先登录 →" : g.captured ? `进入控制台 ${selectedSlug} →`
          : can ? `攻击地面站 ${selectedSlug} →` : `${selectedSlug} 未解锁`;
    }
    const ghint = $("screen-engage");
    if (ghint) ghint.textContent = selectedSlug ? "已选中" : "未选择目标";
    setMetric("screen-target", selectedSlug);
    setMetric("bi-elev", "--");
    setMetric("bi-delay", "18.0 ms");
    setMetric("bi-alt", "--");
    setMetric("bi-power", "--");
    setMetric("bi-route", "本地专线");
    setMetric("bi-up", "正常");
    setMetric("bi-down", "--");
    setMetric("bi-elev2", "90.0°");
    setMetric("bi-delay2", "18.0 ms");
    setMetric("bridge-selected", selectedSlug);
    setMetric("bridge-orbit-track", "地面站");
    setMetric("bridge-payload", g.own ? "我方入口" : g.captured ? "已攻破"
      : g.accessible ? "可攻击" : "未解锁");
    renderMissionPanel(effectiveMetrics());
    return;
  }
  const c = selectedSlug ? challengeBySlug[selectedSlug] : null;
  const solved = selectedSlug ? solvedSlugs.has(selectedSlug) : false;
  const relay = !!selectedSlug && !isMissionTarget(selectedSlug);
  const idEl = $("bi-sat");
  if (idEl) {
    idEl.textContent = selectedSlug || "--";
    idEl.className = "intel-id" + (selectedSlug ? "" : " dim");
  }
  const tel = selectedSlug ? satTelemetry(selectedSlug) : null;
  const plat = selectedSlug ? satPlatform(selectedSlug) : null;
  const att = selectedSlug ? nodeAttitude(selectedSlug) : null;
  const attState = att ? att.attitude_state : "NOMINAL";
  const attPoint = att ? Number(att.pointing_error_deg || 0) : 0;
  const attMargin = att ? Number(att.link_margin_db || 0) : 0;
  const attDegraded = !!(att && att.degraded);
  const echo = selectedSlug ? echoInfo(selectedSlug) : null;
  const knownSel = selectedSlug ? isKnownSat(selectedSlug) : false;
  setMetric("bi-sub", !tel ? "--" : knownSel ? `${tel.label} · 遥测` : "未识别目标");
  setMetric("bi-title", !tel || !knownSel ? "--"
    : attState === "NOMINAL" && !attDegraded
      ? `正常 · ${plat ? plat.voltage : "--"}V · ${plat ? plat.temp : "--"}°C`
      : `姿态 ${attitudeLabel(attState)} · 指向 ${attPoint.toFixed(1)}° · 余量 ${attMargin.toFixed(1)} dB`);
  setMetric("bi-brief", !knownSel ? (echo ? "雷达回波 · 无平台遥测" : "--")
    : plat
      ? `高度 ${plat.alt ? Math.round(plat.alt) : "--"} km · 倾角 ${Number.isFinite(plat.inclination) ? plat.inclination.toFixed(1) : "--"}°`
      : "--");
  const state = $("bi-state");
  if (state) {
    state.textContent = !selectedSlug ? "未锁定"
      : !knownSel ? (echo ? "雷达回波" : "未识别")
        : attState === "NOMINAL" ? (attDegraded ? "链路降级" : "遥测在线") : `姿态 ${attitudeLabel(attState)}`;
    state.className = selectedSlug ? (attState === "NOMINAL" && !attDegraded && !echo && knownSel ? "on" : "warn") : "";
  }
  const btn = $("btn-engage");
  const m = effectiveMetrics();
  const noContact = !m.visible;
  const status = m.route_status || "ok";
  const noRoute = status === "no_path" || status === "too_many_hops" || status === "no_route";
  const known = knownSel;
  // 选中的星可能不在当前接入轨道上：那就用它自己的可见性判断能不能建链，
  // 真正切换轨道由服务端在锁定目标时完成。
  const selIsActive = !!selectedSlug && selectedSlug === m.target_satellite_id;
  const selVisible = selIsActive ? !noContact : !!(tel && tel.visible);
  if (btn) {
    const blocked = !selectedSlug || relay || (known && !!echo);
    const uplinkOk = selVisible && !noRoute && attState !== "LOST" && attMargin >= -8;
    btn.disabled = blocked;
    btn.classList.toggle("is-off", blocked);
    btn.textContent = !selectedSlug ? "选择目标星 →"
      : relay ? `${selectedSlug} 纯中继 · 无载荷`
        : !team ? "请先登录 →"
          : !known ? `探测 ${selectedSlug} →`
            : echo ? `${selectedSlug} 在雷达回波区`
              : `进入攻击终端 ${selectedSlug} →`;
  }
  const engageHint = $("screen-engage");
  if (engageHint) {
    engageHint.textContent = !selectedSlug ? "未选择目标" : relay ? "中继" : "已选中";
  }
  const view = effectiveMetrics();
  setMetric("screen-target", selectedSlug || (discoveredIds.has(view.target_satellite_id)
    ? view.target_satellite_id : "--"));

  setMetric("bi-elev", tel ? `${Number(tel.elevation_deg || 0).toFixed(1)}°` : "--");
  setMetric("bi-delay", tel ? `${Number(tel.delay_one_way_ms || 0).toFixed(1)} ms` : "--");
  setMetric("bi-alt", plat && plat.alt ? `${Math.round(plat.alt)} km` : "--");
  setMetric("bi-power", known && plat ? `${plat.voltage} V` : "--");
  // 当前链路只对"本队锁定的目标星"成立；选中别的星时只显示它自己的探测回传。
  const isActive = !!selectedSlug && selectedSlug === view.target_satellite_id;
  const route = isActive
    ? (probeRoute.length ? probeRoute : (view.route || []))
    : (probeRoute.length > 1 ? probeRoute : []);
  const routeTxt = route.join(" › ");
  setMetric("bi-route", routeTxt ? `${routeTxt} · ${Math.max(0, route.length - 1)} 跳`
    : known ? "未建立回传" : "未建立回传 · 先探测");
  setMetric("bridge-selected", selectedSlug || "未选中");
  setMetric("bridge-orbit-track", c
    ? `${String(c.orbit).toUpperCase()} · ${c.satellite_label || ""}`.trim() : "--");
  setMetric("bridge-payload", !selectedSlug ? "--"
    : relay ? "纯中继星"
      : !known ? "未识别"
        : echo ? "雷达回波" : "已识别");
  renderMissionPanel(view);
}

async function setChallengeTo(slug) {
  if (!team || !slug) return;
  if (team.active_challenge === slug) return;
  probeRoute = [];
  probeLinks = [];
  // 切题期间不让轮询里的旧状态把 team.active_challenge 冲回去。
  challengeSwitchBusy = true;
  try {
    const post = () => api("/api/challenge", {
      method: "POST", body: JSON.stringify({ token: team.token, slug }),
    });
    let data;
    try {
      data = await post();
    } catch (e) {
      const msg = String(e.message || "");
      // 门控拒绝：未解锁的目标补探测也没用，直接把原因抛给调用方。
      if (msg.includes("not_accessible")) {
        await refreshState();
        throw e;
      }
      // 还没识别过的星服务端会拒绝：先补一包探测，再锁定。
      if (!msg.includes("satellite_not_identified")) throw e;
      log(`${slug} 未识别，先发一包探测`);
      await probeSatellite(slug);
      data = await post();
    }
    team.active_challenge = data.active_challenge;
    // 地面站没有轨道：不要用 "ground" 覆盖当前视图轨道。
    if (data.orbit && data.orbit !== "ground") activeOrbit = data.orbit;
    applyUplinkCommand(data.nc_command);
    saveTeam({ ...team, active_challenge: data.active_challenge }, data.nc_command || ncCmd);
    updateChallengeDesc(data.active_challenge);
    await loadOrbitData();
    await refreshState();
    await refreshBus();
    pickSatellite(data.target_satellite_id || slug);
  } finally {
    challengeSwitchBusy = false;
  }
}

async function engageSelected() {
  pendingDeepAttack = false;
  const node = selectedSlug;
  if (!node) return toast("先选目标", "warn");
  if (!team) {
    setView("welcome");
    toast("先建立身份", "warn");
    const name = $("team-name");
    if (name) name.focus();
    return;
  }
  const slug = nodeToHasSlug(node) || node;
  let item = hasNodeOf(slug);
  if (!item) {
    await refreshHasNodes();
    item = hasNodeOf(slug);
  }
  if (!item) return toast(`${node} 没有绑定 HaaS 题目`, "warn");
  if (item.state === "OUT" && !item.opened) {
    return toast(`${node} 不在通信范围`, "warn");
  }
  chosenSlugByNode[item.node] = item.slug;
  setView("attack");
  toast(`已锁定 ${item.node}`, "ok");
}

/* ---------------- 3D 场景 ---------------- */

const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
renderer.setSize(canvas.width, canvas.height, false);
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.15;

const scene = new THREE.Scene();
scene.background = new THREE.Color(0x050912);
scene.add(bridgeGroup);
scene.add(netGroup);

const camera = new THREE.PerspectiveCamera(42, canvas.width / canvas.height, 0.01, 200);
const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;
controls.dampingFactor = 0.08;
controls.enablePan = false;
controls.minDistance = 1.4;
controls.maxDistance = 30;
controls.rotateSpeed = 0.7;
controls.zoomSpeed = 0.9;

scene.add(new THREE.AmbientLight(0x4d6a8a, 0.45));
const sunDirection = new THREE.Vector3(-0.6, 0.35, 0.7).normalize();
const sunLight = new THREE.DirectionalLight(0xffffff, 2.2);
sunLight.position.copy(sunDirection).multiplyScalar(10);
scene.add(sunLight);

const starMaterial = new THREE.PointsMaterial({
  color: 0xbfd4ee, size: 0.11, sizeAttenuation: true, transparent: true, opacity: 0.9,
});
{
  const positions = [];
  for (let i = 0; i < 1800; i++) {
    const v = new THREE.Vector3().randomDirection().multiplyScalar(40 + Math.random() * 30);
    positions.push(v.x, v.y, v.z);
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  scene.add(new THREE.Points(geo, starMaterial));
}

const textureLoader = new THREE.TextureLoader();
const dayTexture = textureLoader.load("/static/textures/earth-blue-marble.jpg");
const nightTexture = textureLoader.load("/static/textures/earth-night.jpg");
for (const tex of [dayTexture, nightTexture]) {
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.anisotropy = renderer.capabilities.getMaxAnisotropy();
}

const earthMaterial = new THREE.ShaderMaterial({
  uniforms: {
    dayTexture: { value: dayTexture },
    nightTexture: { value: nightTexture },
    sunDirection: { value: sunDirection },
    uDim: { value: 1 },
  },
  vertexShader: `
    varying vec2 vUv;
    varying vec3 vWorldNormal;
    void main() {
      vUv = uv;
      vWorldNormal = normalize(mat3(modelMatrix) * normal);
      gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
    }
  `,
  fragmentShader: `
    uniform sampler2D dayTexture;
    uniform sampler2D nightTexture;
    uniform vec3 sunDirection;
    uniform float uDim;
    varying vec2 vUv;
    varying vec3 vWorldNormal;
    void main() {
      float d = dot(normalize(vWorldNormal), normalize(sunDirection));
      float day = smoothstep(-0.12, 0.28, d);
      vec3 dayCol = texture2D(dayTexture, vUv).rgb;
      vec3 nightCol = texture2D(nightTexture, vUv).rgb;
      vec3 col = mix(nightCol * 0.65, dayCol * (0.55 + 0.45 * max(d, 0.0)), day);
      gl_FragColor = vec4(col * uDim, 1.0);
      #include <tonemapping_fragment>
      #include <colorspace_fragment>
    }
  `,
});
const earth = new THREE.Mesh(new THREE.SphereGeometry(1, 96, 64), earthMaterial);
scene.add(earth);

const cloudTexture = textureLoader.load("/static/textures/earth-clouds.png");
cloudTexture.colorSpace = THREE.SRGBColorSpace;
const clouds = new THREE.Mesh(
  new THREE.SphereGeometry(1.012, 72, 48),
  new THREE.MeshPhongMaterial({
    map: cloudTexture,
    transparent: true,
    opacity: 0.42,
    depthWrite: false,
    blending: THREE.NormalBlending,
  })
);
scene.add(clouds);

const atmosphere = new THREE.Mesh(
  new THREE.SphereGeometry(1.055, 64, 40),
  new THREE.MeshBasicMaterial({
    color: 0x5aa9ff,
    transparent: true,
    opacity: 0.14,
    side: THREE.BackSide,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
  })
);
scene.add(atmosphere);

/* ================= 天体环境：太阳 / 月球 / 深空星场（仅任务首页） =================
   作战视图保持原样：进入 bridge 时 celestialGroup 整体隐藏，主光恢复成原来的方向。
   任务首页按当前机位把太阳与月球摆到画面上方两侧，配上地球临边辉光与银河星带；
   后续硬件摄像头题目（拍太阳 / 拍月球）可直接复用 sunSurface / moonSurface 的世界方位。 */

const ORIGINAL_SUN_DIR = sunDirection.clone();
const celestialGroup = new THREE.Group();
scene.add(celestialGroup);

/* 太阳表面：程序化等离子体着色器（3D fbm，随时间缓慢翻涌），不依赖外部贴图 */
const sunSurfaceUniforms = { uTime: { value: 0 } };
const sunSurface = new THREE.Mesh(
  new THREE.SphereGeometry(2.4, 64, 48),
  new THREE.ShaderMaterial({
    uniforms: sunSurfaceUniforms,
    vertexShader: `
      varying vec3 vPos;
      varying vec3 vWorldNormal;
      varying vec3 vWorldPos;
      void main() {
        vPos = normalize(position);
        vWorldNormal = normalize(mat3(modelMatrix) * normal);
        vec4 wp = modelMatrix * vec4(position, 1.0);
        vWorldPos = wp.xyz;
        gl_Position = projectionMatrix * viewMatrix * wp;
      }
    `,
    fragmentShader: `
      uniform float uTime;
      varying vec3 vPos;
      varying vec3 vWorldNormal;
      varying vec3 vWorldPos;
      float hash(vec3 p) { return fract(sin(dot(p, vec3(127.1, 311.7, 74.7))) * 43758.5453); }
      float noise(vec3 p) {
        vec3 i = floor(p);
        vec3 f = fract(p);
        f = f * f * (3.0 - 2.0 * f);
        float n000 = hash(i);
        float n100 = hash(i + vec3(1.0, 0.0, 0.0));
        float n010 = hash(i + vec3(0.0, 1.0, 0.0));
        float n110 = hash(i + vec3(1.0, 1.0, 0.0));
        float n001 = hash(i + vec3(0.0, 0.0, 1.0));
        float n101 = hash(i + vec3(1.0, 0.0, 1.0));
        float n011 = hash(i + vec3(0.0, 1.0, 1.0));
        float n111 = hash(i + vec3(1.0, 1.0, 1.0));
        float nx00 = mix(n000, n100, f.x);
        float nx10 = mix(n010, n110, f.x);
        float nx01 = mix(n001, n101, f.x);
        float nx11 = mix(n011, n111, f.x);
        return mix(mix(nx00, nx10, f.y), mix(nx01, nx11, f.y), f.z);
      }
      float fbm(vec3 p) {
        float a = 0.5, s = 0.0;
        for (int i = 0; i < 5; i++) {
          s += a * noise(p);
          p = p * 2.03 + vec3(1.7, 9.2, 3.1);
          a *= 0.5;
        }
        return s;
      }
      void main() {
        vec3 p = normalize(vPos);
        float t = uTime * 0.05;
        vec3 warp = vec3(
          fbm(p * 2.1 + vec3(0.0, t, 0.0)),
          fbm(p * 2.1 + vec3(5.2, -t, 1.3)),
          fbm(p * 2.1 + vec3(1.7, 2.8, t))
        ) - 0.5;
        float n = fbm(p * 3.2 + warp * 1.8 + vec3(0.0, t * 0.7, 0.0));
        float g = fbm(p * 8.5 + warp * 2.4 - vec3(t * 0.9));
        vec3 deep = vec3(0.92, 0.22, 0.02);
        vec3 mid = vec3(1.0, 0.55, 0.10);
        vec3 hot = vec3(1.0, 0.92, 0.68);
        vec3 col = mix(deep, mid, smoothstep(0.22, 0.62, n + g * 0.24));
        col = mix(col, hot, smoothstep(0.60, 0.88, n * 0.72 + g * 0.52));
        float spot = smoothstep(0.76, 0.90, fbm(p * 4.6 + vec3(3.1, t * 0.4, 7.7)));
        col *= 1.0 - spot * 0.30;
        vec3 V = normalize(cameraPosition - vWorldPos);
        float ndv = clamp(dot(normalize(vWorldNormal), V), 0.0, 1.0);
        col *= 0.74 + 0.34 * pow(1.0 - ndv, 0.7) + 0.10 * ndv;
        gl_FragColor = vec4(col * 1.35, 1.0);
        #include <tonemapping_fragment>
        #include <colorspace_fragment>
      }
    `,
  })
);
// 暂时移除太阳/月球/火星等“别的天体”，首页只保留地球 + 深空星场（后续硬件摄像头题需要时再挂回）
// celestialGroup.add(sunSurface);

/* 太阳光晕：径向渐变 + 柔化射线，双层叠加模拟强光溢出 */
function makeSunGlowTexture() {
  const c = document.createElement("canvas");
  c.width = c.height = 512;
  const g = c.getContext("2d");
  const core = g.createRadialGradient(256, 256, 0, 256, 256, 256);
  core.addColorStop(0, "rgba(255,246,222,1)");
  core.addColorStop(0.07, "rgba(255,232,180,0.96)");
  core.addColorStop(0.16, "rgba(255,196,110,0.62)");
  core.addColorStop(0.36, "rgba(255,140,52,0.24)");
  core.addColorStop(0.68, "rgba(255,110,30,0.07)");
  core.addColorStop(1, "rgba(255,90,20,0)");
  g.fillStyle = core;
  g.fillRect(0, 0, 512, 512);
  g.globalCompositeOperation = "lighter";
  for (let i = 0; i < 46; i++) {
    const a = (i / 46) * Math.PI * 2 + Math.sin(i * 7.3) * 0.08;
    const len = 236 * (0.5 + 0.5 * Math.abs(Math.sin(i * 2.17 + 0.6)));
    const x0 = 256 + Math.cos(a) * 34;
    const y0 = 256 + Math.sin(a) * 34;
    const gr = g.createLinearGradient(x0, y0, 256 + Math.cos(a) * len, 256 + Math.sin(a) * len);
    gr.addColorStop(0, "rgba(255,220,160,0.34)");
    gr.addColorStop(1, "rgba(255,160,60,0)");
    g.strokeStyle = gr;
    g.lineWidth = 1.4 + 3.2 * Math.abs(Math.cos(i * 1.31));
    g.beginPath();
    g.moveTo(x0, y0);
    g.lineTo(256 + Math.cos(a) * len, 256 + Math.sin(a) * len);
    g.stroke();
  }
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}
const sunGlowTex = makeSunGlowTexture();
const sunHalo = new THREE.Sprite(new THREE.SpriteMaterial({
  map: sunGlowTex, color: 0xffc070, transparent: true, opacity: 0.4,
  blending: THREE.AdditiveBlending, depthWrite: false,
}));
sunHalo.scale.setScalar(34);
sunHalo.renderOrder = 2;
const sunGlow = new THREE.Sprite(new THREE.SpriteMaterial({
  map: sunGlowTex, color: 0xfff4dc, transparent: true, opacity: 0.95,
  blending: THREE.AdditiveBlending, depthWrite: false,
}));
sunGlow.scale.setScalar(13);
sunGlow.renderOrder = 3;
// celestialGroup.add(sunHalo, sunGlow);

/* 月球：NASA SVS CGI Moon Kit 月面反照率 + 由 LOLA 高程生成的法线贴图 */
const moonTex = textureLoader.load("/static/textures/moon_color.jpg");
moonTex.colorSpace = THREE.SRGBColorSpace;
moonTex.anisotropy = renderer.capabilities.getMaxAnisotropy();
const moonNormalTex = textureLoader.load("/static/textures/moon_normal.jpg");
const moonSurface = new THREE.Mesh(
  new THREE.SphereGeometry(0.66, 64, 48),
  new THREE.MeshStandardMaterial({
    map: moonTex,
    normalMap: moonNormalTex,
    normalScale: new THREE.Vector2(1.35, 1.35),
    roughness: 0.95,
    metalness: 0.0,
    emissive: 0x2a3140,
    emissiveMap: moonTex,
    emissiveIntensity: 0.42,
  })
);
// celestialGroup.add(moonSurface);

/* 火星：远处一颗小型赭红行星，给取景补一点太阳系纵深（未来也可作为相机观测目标） */
const marsTex = textureLoader.load("/static/textures/mars_color.jpg");
marsTex.colorSpace = THREE.SRGBColorSpace;
const marsSurface = new THREE.Mesh(
  new THREE.SphereGeometry(0.46, 32, 24),
  new THREE.MeshStandardMaterial({
    map: marsTex,
    roughness: 1.0,
    metalness: 0.0,
    emissive: 0x2a120a,
    emissiveMap: marsTex,
    emissiveIntensity: 0.45,
  })
);
// celestialGroup.add(marsSurface);
const marsGlow = new THREE.Sprite(new THREE.SpriteMaterial({
  map: spriteDotTexture, color: 0xff8a4a, transparent: true, opacity: 0.42,
  blending: THREE.AdditiveBlending, depthWrite: false,
}));
marsGlow.scale.setScalar(1.7);
// celestialGroup.add(marsGlow);

/* 任务首页专用地球临边辉光：让地球边缘有一层蓝色大气散射，不是一条硬边 */
const welcomeRim = new THREE.Mesh(
  new THREE.SphereGeometry(1.045, 64, 40),
  new THREE.ShaderMaterial({
    uniforms: { sunDirection: earthMaterial.uniforms.sunDirection },
    vertexShader: `
      varying vec3 vWorldNormal;
      varying vec3 vWorldPos;
      void main() {
        vWorldNormal = normalize(mat3(modelMatrix) * normal);
        vec4 wp = modelMatrix * vec4(position, 1.0);
        vWorldPos = wp.xyz;
        gl_Position = projectionMatrix * viewMatrix * wp;
      }
    `,
    fragmentShader: `
      uniform vec3 sunDirection;
      varying vec3 vWorldNormal;
      varying vec3 vWorldPos;
      void main() {
        vec3 N = normalize(vWorldNormal);
        vec3 V = normalize(cameraPosition - vWorldPos);
        float rim = pow(1.0 - clamp(dot(N, V), 0.0, 1.0), 2.6);
        float lit = clamp(dot(N, normalize(sunDirection)) * 0.5 + 0.62, 0.0, 1.0);
        vec3 col = mix(vec3(0.08, 0.28, 0.85), vec3(0.52, 0.82, 1.0), lit);
        gl_FragColor = vec4(col * rim * (0.16 + 0.84 * lit) * 0.9, 1.0);
        #include <tonemapping_fragment>
        #include <colorspace_fragment>
      }
    `,
    transparent: true,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
    depthTest: false,
  })
);
welcomeRim.renderOrder = 1;
celestialGroup.add(welcomeRim);

/* 深空星场：银河带 + 随机恒星，颜色/亮度分层并带轻微闪烁 */
const skyStarUniforms = { uTime: { value: 0 }, uScale: { value: 300 } };
const skyStars = (() => {
  const count = 4200;
  const positions = new Float32Array(count * 3);
  const colors = new Float32Array(count * 3);
  const sizes = new Float32Array(count);
  const phases = new Float32Array(count);
  const bandNormal = new THREE.Vector3(0.38, 0.80, -0.46).normalize();
  const u = new THREE.Vector3().crossVectors(bandNormal, new THREE.Vector3(0, 0, 1)).normalize();
  const w = new THREE.Vector3().crossVectors(bandNormal, u).normalize();
  const c = new THREE.Color();
  const v = new THREE.Vector3();
  for (let i = 0; i < count; i++) {
    if (i < count * 0.58) {
      const ang = Math.random() * Math.PI * 2;
      const lat = (Math.random() + Math.random() + Math.random() - 1.5) * 0.24;
      v.copy(u).multiplyScalar(Math.cos(ang))
        .addScaledVector(w, Math.sin(ang))
        .addScaledVector(bandNormal, lat).normalize()
        .multiplyScalar(78 + Math.random() * 38);
    } else {
      v.randomDirection().multiplyScalar(76 + Math.random() * 42);
    }
    positions[i * 3] = v.x;
    positions[i * 3 + 1] = v.y;
    positions[i * 3 + 2] = v.z;
    const warm = Math.random() < 0.24;
    c.setHSL(
      warm ? 0.07 + Math.random() * 0.05 : 0.56 + Math.random() * 0.08,
      warm ? 0.42 + Math.random() * 0.3 : 0.25 + Math.random() * 0.4,
      0.72 + Math.random() * 0.22
    );
    colors[i * 3] = c.r;
    colors[i * 3 + 1] = c.g;
    colors[i * 3 + 2] = c.b;
    const big = Math.random();
    sizes[i] = big > 0.955 ? 0.72 + Math.random() * 0.42 : 0.18 + Math.random() * 0.34;
    phases[i] = Math.random() * Math.PI * 2;
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  geo.setAttribute("aColor", new THREE.BufferAttribute(colors, 3));
  geo.setAttribute("aSize", new THREE.BufferAttribute(sizes, 1));
  geo.setAttribute("aPhase", new THREE.BufferAttribute(phases, 1));
  const mat = new THREE.ShaderMaterial({
    uniforms: skyStarUniforms,
    vertexShader: `
      attribute float aSize;
      attribute float aPhase;
      attribute vec3 aColor;
      uniform float uTime;
      uniform float uScale;
      varying vec3 vColor;
      varying float vTw;
      void main() {
        vColor = aColor;
        vTw = 0.78 + 0.22 * sin(uTime * 1.3 + aPhase);
        vec4 mv = modelViewMatrix * vec4(position, 1.0);
        gl_PointSize = aSize * uScale / max(1.0, -mv.z);
        gl_Position = projectionMatrix * mv;
      }
    `,
    fragmentShader: `
      varying vec3 vColor;
      varying float vTw;
      void main() {
        vec2 p = gl_PointCoord - 0.5;
        float d = length(p);
        if (d > 0.5) discard;
        float a = smoothstep(0.5, 0.04, d) * vTw;
        gl_FragColor = vec4(vColor, a);
      }
    `,
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
  });
  const pts = new THREE.Points(geo, mat);
  pts.frustumCulled = false;
  pts.renderOrder = 0;
  return pts;
})();
celestialGroup.add(skyStars);

/* 首页机位 -> 天体摆位：按相机基向量换算 NDC 方向，保证任何目标星的机位都能把太阳/月球装进画面 */
function cameraBasis() {
  const fwd = new THREE.Vector3(0, 0, -1).applyQuaternion(camera.quaternion).normalize();
  const right = new THREE.Vector3(1, 0, 0).applyQuaternion(camera.quaternion).normalize();
  const up = new THREE.Vector3(0, 1, 0).applyQuaternion(camera.quaternion).normalize();
  return { fwd, right, up };
}
function dirFromViewFraction(nx, ny) {
  const t = Math.tan(THREE.MathUtils.degToRad(camera.fov) * 0.5);
  const basis = cameraBasis();
  return basis.fwd.clone()
    .addScaledVector(basis.right, nx * t * Math.max(0.5, camera.aspect))
    .addScaledVector(basis.up, ny * t)
    .normalize();
}
const CELESTIAL_SUN_DIST = 62;
const CELESTIAL_MOON_DIST = 19;
const CELESTIAL_MARS_DIST = 48;
function alignCelestial() {
  // 主光从左前上方来：地球呈现有晨昏线的球体，而不是一张平贴图
  const basis = cameraBasis();
  const viewDir = basis.fwd.clone().negate();
  const lightDir = viewDir.clone().multiplyScalar(0.84)
    .addScaledVector(basis.right, -0.46)
    .addScaledVector(basis.up, 0.27).normalize();
  earthMaterial.uniforms.sunDirection.value.copy(lightDir);
  sunLight.position.copy(lightDir).multiplyScalar(10);

  // 太阳在左上、月球在右上、火星在右下，避开直连面板与左下卫星信息卡
  const sunDir = dirFromViewFraction(-0.52, 0.68);
  const moonDir = dirFromViewFraction(0.46, 0.64);
  const marsDir = dirFromViewFraction(0.68, -0.40);
  sunSurface.position.copy(sunDir).multiplyScalar(CELESTIAL_SUN_DIST);
  sunHalo.position.copy(sunSurface.position);
  sunGlow.position.copy(sunSurface.position);
  moonSurface.position.copy(moonDir).multiplyScalar(CELESTIAL_MOON_DIST);
  moonSurface.lookAt(0, 0, 0);
  moonSurface.rotateY(-Math.PI / 2); // 月面正中（正面，多海区一侧）朝向地球
  marsSurface.position.copy(marsDir).multiplyScalar(CELESTIAL_MARS_DIST);
  marsGlow.position.copy(marsSurface.position);
  marsSurface.lookAt(0, 0, 0);
  marsSurface.rotateY(-Math.PI / 2);
}
function restoreBridgeLighting() {
  earthMaterial.uniforms.sunDirection.value.copy(ORIGINAL_SUN_DIR);
  sunLight.position.copy(ORIGINAL_SUN_DIR).multiplyScalar(10);
}

/* 把太阳/月球的世界坐标投影成首页 HUD 标签位置；被地球挡住或出画时淡出 */
function placeSkyLabel(el, obj) {
  if (!el) return;
  const v = obj.position.clone().project(camera);
  const camTo = obj.position.clone().sub(camera.position);
  const dist = camTo.length();
  const dir = camTo.clone().normalize();
  const tca = -camera.position.dot(dir);
  const perpendicularSq = camera.position.lengthSq() - tca * tca;
  const occluded = tca > 0 && tca < dist && perpendicularSq < 1.1 * 1.1;
  if (v.z > 1 || Math.abs(v.x) > 1.04 || Math.abs(v.y) > 1.04 || occluded) {
    el.style.opacity = "0";
    return;
  }
  el.style.opacity = "1";
  el.style.left = `${(v.x * 0.5 + 0.5) * 100}%`;
  el.style.top = `${(-v.y * 0.5 + 0.5) * 100}%`;
}
function updateSkyLabels() {
  // 天体已暂时移除，首页不再有 SOL/LUNA/MARS 标签
}
function updateCelestial() {
  if (!celestialGroup.visible) return;
  const now = performance.now();
  sunSurfaceUniforms.uTime.value = now / 1000;
  skyStarUniforms.uTime.value = now / 1000;
  sunSurface.rotation.y = now * 0.000018;
  sunGlow.material.rotation = now * 0.000012;
  sunHalo.material.opacity = 0.38 + 0.04 * Math.sin(now / 1800);
  updateSkyLabels();
}
/* 首帧还没取景时给个兜底方位，避免天体堆在原点 */
sunSurface.position.set(-32, 30, -38);
sunHalo.position.copy(sunSurface.position);
sunGlow.position.copy(sunSurface.position);
moonSurface.position.set(8, 10, -12);
marsSurface.position.set(24, -14, -22);
marsGlow.position.copy(marsSurface.position);

// ECEF -> Three.js：ECEF Z 作为地球上方向，ECEF 0° 经度对准纹理中心(+X)。
// 可视化半径做对数压缩：LEO/MEO/GEO 能同屏看清，而真实高度仍留在遥测与
// 链路时延计算里（后端用真实 ECEF，前端只改显示比例）。
const VISUAL_ALT_SCALE = 1.15;
function toScene(ecefKm, scale = 1 / EARTH_RADIUS_KM) {
  const v = new THREE.Vector3(ecefKm[0] * scale, ecefKm[2] * scale, -ecefKm[1] * scale);
  if (scale === 1) return v;
  const r = v.length();
  if (r < 1e-9) return v;
  const alt = Math.max(0, r - 1);
  const visual = 1 + Math.log1p(alt) * VISUAL_ALT_SCALE;
  return v.multiplyScalar(visual / r);
}

const gsEcef = [Math.cos(GS_LAT) * Math.cos(GS_LON), Math.cos(GS_LAT) * Math.sin(GS_LON), Math.sin(GS_LAT)];
const gsNormal = toScene(gsEcef, 1).normalize();
const gsPosition = gsNormal.clone().multiplyScalar(1.015);

const gsMarker = new THREE.Mesh(
  new THREE.ConeGeometry(0.022, 0.07, 14),
  new THREE.MeshStandardMaterial({ color: 0xffd166, emissive: 0x6b4b00, roughness: 0.4 })
);
gsMarker.position.copy(gsNormal.clone().multiplyScalar(1.045));
gsMarker.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), gsNormal);
scene.add(gsMarker);
/* 点击拾取用：每个地面站 3D 标记的固定场景坐标 */
const gsMarkerPos = new Map([["GS-01", gsMarker.position.clone()]]);

/* 地面站：呼吸光晕 + 上行光柱，让"信号从这里发出去"一眼可见 */
const stationGlow = new THREE.Sprite(new THREE.SpriteMaterial({
  map: spriteDotTexture, color: 0x57e2ff, transparent: true, opacity: 0.9,
  blending: THREE.AdditiveBlending, depthWrite: false, depthTest: false,
}));
stationGlow.position.copy(gsNormal.clone().multiplyScalar(1.025));
stationGlow.scale.setScalar(0.3);
stationGlow.renderOrder = 9;
scene.add(stationGlow);

const stationBeam = new THREE.Mesh(
  new THREE.ConeGeometry(0.075, 0.48, 20, 1, true),
  new THREE.MeshBasicMaterial({
    color: 0x57e2ff, transparent: true, opacity: 0.22,
    blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide,
  })
);
stationBeam.position.copy(gsNormal.clone().multiplyScalar(1.25));
stationBeam.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), gsNormal);
scene.add(stationBeam);

const stationLabel = (() => {
  const l = makeLabel("西安地面站 · GS-01", "#ffd166");
  l.position.copy(gsNormal.clone().multiplyScalar(1.055));
  l.scale.set(0.56, 0.13, 1);
  scene.add(l);
  return l;
})();

/* 地面站直接通信覆盖圈：由仰角门限和轨道高度算出的地心角。
   圈内是单跳可见星；圈外只能经 ISL 中继，且默认不显示。 */
const footprintGeo = new THREE.BufferGeometry();
const footprintRing = new THREE.LineLoop(footprintGeo, new THREE.LineBasicMaterial({
  color: 0x57e2ff, transparent: true, opacity: 0.82,
  blending: THREE.AdditiveBlending, depthWrite: false, depthTest: false,
}));
footprintRing.renderOrder = 6;
scene.add(footprintRing);
const footprintSpokes = new THREE.LineSegments(
  new THREE.BufferGeometry(),
  new THREE.LineBasicMaterial({ color: 0x57e2ff, transparent: true, opacity: 0.3,
    blending: THREE.AdditiveBlending, depthWrite: false, depthTest: false })
);
footprintSpokes.renderOrder = 5;
scene.add(footprintSpokes);
let footprintAngle = -1;
let footprintLabel = null;

function setCoverage(coverage) {
  if (!coverage || !coverage.central_angle_deg) return;
  const angle = Number(coverage.central_angle_deg);
  if (angle === footprintAngle) return;
  footprintAngle = angle;
  const lam = angle * Math.PI / 180;
  const center = gsNormal.clone().normalize();
  const e1 = new THREE.Vector3(0, 1, 0).cross(center).normalize();
  const e2 = center.clone().cross(e1).normalize();
  const ring = [];
  const spokes = [];
  const N = 128;
  for (let i = 0; i < N; i++) {
    const a = (i / N) * Math.PI * 2;
    const dir = e1.clone().multiplyScalar(Math.cos(a)).addScaledVector(e2, Math.sin(a));
    const p = center.clone().multiplyScalar(Math.cos(lam) * 1.006)
      .addScaledVector(dir, Math.sin(lam) * 1.006);
    ring.push(p);
    if (i % 16 === 0) {
      spokes.push(center.clone().multiplyScalar(1.012), p);
    }
  }
  footprintGeo.setFromPoints(ring);
  footprintSpokes.geometry.dispose();
  footprintSpokes.geometry = new THREE.BufferGeometry().setFromPoints(spokes);
  if (!footprintLabel) {
    footprintLabel = makeLabel("GS FOOTPRINT", "#57e2ff");
    scene.add(footprintLabel);
  }
  footprintLabel.position.copy(center.clone().multiplyScalar(1.03)
    .addScaledVector(e2, Math.sin(lam) * 0.72));
  footprintLabel.visible = false; // HUD 已有半径数字，球上只保留一圈轮廓
}

/* 三轨道覆盖圈同屏：LEO 青 / MEO 紫 / GEO 琥珀，半径按仰角门限真实解算 */
const coverageRings = [];
const COVERAGE_COLORS = { leo: 0x57e2ff, meo: 0xc792ea, geo: 0xffb454 };
let coverageSig = "";
function setCoverages(coverages) {
  if (!coverages || !Object.keys(coverages).length) return;
  const sig = activeOrbit + "|" + Object.entries(coverages)
    .map(([k, v]) => `${k}:${v.central_angle_deg}:${v.radar_central_angle_deg}`).join("|");
  if (sig === coverageSig) return;
  coverageSig = sig;
  for (const item of coverageRings) {
    for (const obj of [item.ring, item.spokes]) {
      if (!obj) continue;
      scene.remove(obj);
      obj.geometry.dispose();
      obj.material.dispose();
    }
  }
  coverageRings.length = 0;
  const center = gsNormal.clone().normalize();
  const e1 = new THREE.Vector3(0, 1, 0).cross(center).normalize();
  const e2 = center.clone().cross(e1).normalize();
  const ringPoints = (lam, radius) => {
    const pts = [];
    const N = 128;
    for (let i = 0; i < N; i++) {
      const a = (i / N) * Math.PI * 2;
      const dir = e1.clone().multiplyScalar(Math.cos(a)).addScaledVector(e2, Math.sin(a));
      pts.push(center.clone().multiplyScalar(Math.cos(lam) * radius)
        .addScaledVector(dir, Math.sin(lam) * radius));
    }
    return pts;
  };
  Object.entries(coverages).forEach(([key, cov], idx) => {
    const angle = Number(cov.central_angle_deg || 0);
    if (!angle) return;
    const color = COVERAGE_COLORS[key] || 0x57e2ff;
    const r = 1.006 + idx * 0.0015;
    const lam = angle * Math.PI / 180;
    const spokes = [];
    const ringPts = ringPoints(lam, r);
    ringPts.forEach((p, i) => {
      if (i % 16 === 0) spokes.push(center.clone().multiplyScalar(1.012), p.clone());
    });
    const ring = new THREE.LineLoop(
      new THREE.BufferGeometry().setFromPoints(ringPts),
      new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.72,
        blending: THREE.AdditiveBlending, depthWrite: false, depthTest: false })
    );
    ring.renderOrder = 7;
    const spokeLines = new THREE.LineSegments(
      new THREE.BufferGeometry().setFromPoints(spokes),
      new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.24,
        blending: THREE.AdditiveBlending, depthWrite: false, depthTest: false })
    );
    scene.add(ring); scene.add(spokeLines);
    coverageRings.push({ ring, spokes: spokeLines });

    // 雷达搜索区只给当前任务所在轨道画一圈：三层各画一个会把星图糊掉。
    const radarAngle = Number(cov.radar_central_angle_deg || 0);
    if (key === activeOrbit && radarAngle > angle + 1.5) {
      const radarPts = ringPoints(radarAngle * Math.PI / 180, r + 0.002);
      const radarGeo = new THREE.BufferGeometry().setFromPoints(radarPts);
      const radarRing = new THREE.LineLoop(radarGeo, new THREE.LineDashedMaterial({
        color, transparent: true, opacity: 0.55, dashSize: 0.06, gapSize: 0.035,
        blending: THREE.AdditiveBlending, depthWrite: false, depthTest: false,
      }));
      radarRing.computeLineDistances();
      radarRing.renderOrder = 6;
      scene.add(radarRing);
      coverageRings.push({ ring: radarRing, spokes: null });
    }
  });
  footprintRing.visible = false;
  footprintSpokes.visible = false;
}

function makeLabel(text, color = "#e8eef8") {
  const c = document.createElement("canvas");
  c.width = 320; c.height = 72;
  const g = c.getContext("2d");
  g.fillStyle = "rgba(8,16,28,0.72)";
  if (g.roundRect) { g.beginPath(); g.roundRect(4, 8, 312, 52, 12); g.fill(); }
  else { g.fillRect(4, 8, 312, 52); }
  g.font = "600 26px sans-serif";
  g.fillStyle = color;
  g.textAlign = "center";
  g.fillText(text, 160, 43);
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, transparent: true, depthTest: false }));
  sprite.scale.set(0.30, 0.068, 1);
  return sprite;
}

const gsLabel = makeLabel("西安地面站", "#ffd166");
gsLabel.position.copy(gsNormal.clone().multiplyScalar(1.18));
scene.add(gsLabel);

/* 多地面站（全球 6 站：西安主攻 + 斯瓦尔巴/马德里/哈特比斯特胡克/堪培拉/库鲁）
   由服务端 ground_stations 驱动，renderGroundStationMarkers() 动态生成与刷新。 */

/* 轨道面：后端按每个轨道面给出法线与真实轨道半径（ECEF），前端用与卫星同一套
   toScene 对数压缩画成虚线圆环——环一定穿过该轨道面的卫星。
   LEO/MEO 各 2 个轨道面，GEO 1 个赤道面。
   视觉约定：虚线环 = 轨道；带流动光点的实线 = 通信链路，两者不再混用同一画法。 */
const orbitGroup = new THREE.Group();
scene.add(orbitGroup);
const ORBIT_RING_COLOR = { leo: 0x57e2ff, meo: 0xc792ea, geo: 0xffb454 };
const ORBIT_RING_OPACITY = { leo: 0.5, meo: 0.54, geo: 0.66 };
let orbitRingKey = "";

function updateOrbitRings() {
  const planes = (topology && topology.orbit_planes)
    || (universe && universe.orbit_planes) || [];
  const key = planes.map((p) => {
    const n = Array.isArray(p.normal) ? p.normal : [];
    return `${p.orbit}:${p.plane}:${p.radius_km}:${n.map((v) => Number(v).toFixed(3)).join(",")}`;
  }).join("|");
  if (!key || key === orbitRingKey) return;
  orbitRingKey = key;
  for (const c of [...orbitGroup.children]) {
    orbitGroup.remove(c);
    if (c.geometry) c.geometry.dispose();
    if (c.material) c.material.dispose();
  }
  for (const p of planes) {
    const n = Array.isArray(p.normal) ? p.normal : null;
    const radius = Number(p.radius_km);
    if (!n || n.length !== 3 || !(radius > 0)) continue;
    const nv = new THREE.Vector3(n[0], n[1], n[2]);
    if (nv.lengthSq() < 1e-9) continue;
    nv.normalize();
    // 平面内正交基：seed × n 得 u，w = n × u
    const seed = Math.abs(nv.z) < 0.9 ? new THREE.Vector3(0, 0, 1) : new THREE.Vector3(1, 0, 0);
    const u = new THREE.Vector3().crossVectors(seed, nv).normalize();
    const w = new THREE.Vector3().crossVectors(nv, u).normalize();
    const pts = [];
    const N = 192;
    for (let i = 0; i <= N; i++) {
      const a = (i / N) * Math.PI * 2;
      const ca = Math.cos(a), sa = Math.sin(a);
      const p3 = [
        (u.x * ca + w.x * sa) * radius,
        (u.y * ca + w.y * sa) * radius,
        (u.z * ca + w.z * sa) * radius,
      ];
      pts.push(toScene(p3));
    }
    const ring = new THREE.Line(
      new THREE.BufferGeometry().setFromPoints(pts),
      new THREE.LineDashedMaterial({
        color: ORBIT_RING_COLOR[p.orbit] ?? 0x57e2ff,
        transparent: true,
        opacity: ORBIT_RING_OPACITY[p.orbit] ?? 0.5,
        dashSize: 0.07,
        gapSize: 0.045,
        blending: THREE.AdditiveBlending,
        depthWrite: false,
      })
    );
    ring.computeLineDistances();
    ring.renderOrder = 3;
    ring.userData.orbit = p.orbit;
    orbitGroup.add(ring);
  }
}

function buildSatellite() {
  const group = new THREE.Group();
  const gold = new THREE.MeshStandardMaterial({ color: 0xd9a441, metalness: 0.75, roughness: 0.35 });
  const panelMat = new THREE.MeshStandardMaterial({ color: 0x183f7a, metalness: 0.45, roughness: 0.35, emissive: 0x071a3a });

  const bus = new THREE.Mesh(new THREE.BoxGeometry(0.42, 0.34, 0.34), gold);
  group.add(bus);

  for (const side of [-1, 1]) {
    const wing = new THREE.Mesh(new THREE.BoxGeometry(0.72, 0.018, 0.3), panelMat);
    wing.position.x = side * 0.63;
    group.add(wing);
    for (let i = -2; i <= 2; i++) {
      const line = new THREE.Mesh(
        new THREE.BoxGeometry(0.012, 0.021, 0.3),
        new THREE.MeshBasicMaterial({ color: 0x4d7fc4 })
      );
      line.position.set(side * 0.63 + i * 0.14, 0, 0);
      group.add(line);
    }
    const boom = new THREE.Mesh(new THREE.CylinderGeometry(0.012, 0.012, 0.25, 8), gold);
    boom.rotation.z = Math.PI / 2;
    boom.position.x = side * 0.28;
    group.add(boom);
  }

  const dish = new THREE.Mesh(
    new THREE.SphereGeometry(0.18, 20, 10, 0, Math.PI * 2, 0, Math.PI / 2.4),
    new THREE.MeshStandardMaterial({ color: 0xe8eef6, metalness: 0.4, roughness: 0.5, side: THREE.DoubleSide })
  );
  dish.position.set(0, 0.25, 0);
  dish.rotation.x = Math.PI;
  group.add(dish);

  const mast = new THREE.Mesh(new THREE.CylinderGeometry(0.02, 0.02, 0.16, 8), gold);
  mast.position.y = 0.2;
  group.add(mast);

  const antenna = new THREE.Mesh(new THREE.CylinderGeometry(0.008, 0.008, 0.3, 6), gold);
  antenna.position.y = -0.28;
  group.add(antenna);

  group.scale.setScalar(0.13);
  return group;
}

function buildSatelliteLite() {
  const group = new THREE.Group();
  const body = new THREE.Mesh(
    new THREE.BoxGeometry(0.3, 0.22, 0.22),
    new THREE.MeshBasicMaterial({ color: 0xffffff })
  );
  group.add(body);
  for (const side of [-1, 1]) {
    const wing = new THREE.Mesh(
      new THREE.BoxGeometry(0.34, 0.012, 0.16),
      new THREE.MeshBasicMaterial({ color: 0x2a5fa8 })
    );
    wing.position.x = side * 0.32;
    group.add(wing);
  }
  return group;
}

function makeHalo() {
  const c = document.createElement("canvas");
  c.width = 128; c.height = 128;
  const g = c.getContext("2d");
  const grad = g.createRadialGradient(64, 64, 4, 64, 64, 62);
  grad.addColorStop(0, "rgba(180,230,255,0.55)");
  grad.addColorStop(0.35, "rgba(120,190,255,0.20)");
  grad.addColorStop(1, "rgba(80,150,255,0)");
  g.fillStyle = grad;
  g.fillRect(0, 0, 128, 128);
  const tex = new THREE.CanvasTexture(c);
  return new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, transparent: true, blending: THREE.AdditiveBlending, depthWrite: false }));
}

const satNodes = new Map();
function getSatNode(id, label, color, detail = false) {
  let node = satNodes.get(id);
  if (node && node.detail !== detail) {
    scene.remove(node.group);
    node.group.traverse((o) => {
      if (o.geometry) o.geometry.dispose();
      if (o.material) o.material.dispose();
    });
    satNodes.delete(id);
    node = null;
  }
  if (!node) {
    const group = detail ? buildSatellite() : buildSatelliteLite();
    const halo = detail ? makeHalo() : null;
    if (halo) {
      halo.scale.set(1.1, 1.1, 1);
      group.add(halo);
    }
    const labelSprite = makeLabel(label, color || "#9fe1cb");
    labelSprite.position.set(0, 0.52, 0);
    labelSprite.userData.text = label;
    labelSprite.visible = detail;
    group.add(labelSprite);
    scene.add(group);
    node = {
      group, halo, labelSprite, detail,
      bodyMaterial: detail ? null : group.children[0].material,
    };
    satNodes.set(id, node);
  }
  if (node.labelSprite.userData.text !== label) {
    const fresh = makeLabel(label, color || "#9fe1cb");
    node.labelSprite.material.map.dispose();
    node.labelSprite.material.map = fresh.material.map;
    node.labelSprite.material.needsUpdate = true;
    fresh.material.dispose();
    node.labelSprite.userData.text = label;
  }
  node.labelSprite.visible = detail;
  return node;
}

const linkGeometry = new THREE.BufferGeometry();
linkGeometry.setAttribute("position", new THREE.Float32BufferAttribute(new Float32Array(6), 3));
const linkMaterial = new THREE.LineBasicMaterial({ color: 0x5dcaa5, transparent: true, opacity: 0.95 });
const linkLine = new THREE.Line(linkGeometry, linkMaterial);
scene.add(linkLine);

let islLines = null;
let topologyNodeById = {};

function updateISLLines() {
  if (islLines) {
    scene.remove(islLines);
    islLines.geometry.dispose();
    islLines = null;
  }
  topologyNodeById = {};
  if (!topology || !Array.isArray(topology.nodes)) return;
  for (const n of topology.nodes) topologyNodeById[n.id] = n;
  const pts = [];
  for (const e of topology.edges || []) {
    if (!e.available) continue;
    const a = topologyNodeById[e.a];
    const b = topologyNodeById[e.b];
    if (!a || !b || !a.ecef_km || !b.ecef_km) continue;
    pts.push(toScene(a.ecef_km), toScene(b.ecef_km));
  }
  if (!pts.length) return;
  islLines = new THREE.LineSegments(
    new THREE.BufferGeometry().setFromPoints(pts),
    new THREE.LineBasicMaterial({ color: 0x6f93ad, transparent: true, opacity: 0.45 })
  );
  scene.add(islLines);
}

const routeGeometry = new THREE.BufferGeometry();
routeGeometry.setAttribute("position", new THREE.Float32BufferAttribute(new Float32Array(3 * 24), 3));
routeGeometry.setDrawRange(0, 0);
const routeMaterial = new THREE.LineBasicMaterial({ color: 0x9fe8ff, transparent: true, opacity: 0.95 });
const routeLine = new THREE.Line(routeGeometry, routeMaterial);
scene.add(routeLine);

const flowDot = new THREE.Mesh(
  new THREE.SphereGeometry(0.018, 12, 8),
  new THREE.MeshBasicMaterial({ color: 0xffffff })
);
flowDot.visible = false;
scene.add(flowDot);

let trackLine = null;

function updateTrackLine() {
  if (trackLine) {
    scene.remove(trackLine);
    trackLine.geometry.dispose();
    trackLine.material.dispose();
  }
  trackLine = null;
  if (!track.length) return;
  const pts = track.map((p) => toScene(p)).filter((p) => Number.isFinite(p.x));
  const hex = orbitColor(activeOrbit).replace("#", "0x");
  trackLine = new THREE.Line(
    new THREE.BufferGeometry().setFromPoints(pts),
    new THREE.LineDashedMaterial({ color: Number(hex), dashSize: 0.09, gapSize: 0.06, transparent: true, opacity: 0.8 })
  );
  trackLine.computeLineDistances();
  // 定时刷新会重建这条线，必须跟着当前视图决定显隐，否则会漏进指挥中心
  trackLine.visible = document.body.dataset.view !== "bridge";
  scene.add(trackLine);
}

function frameOrbit() {
  const view = effectiveMetrics();
  const satPos = view.sat_ecef_km ? toScene(view.sat_ecef_km) : null;
  let outer = 0;
  for (const n of (topology && topology.nodes) || []) {
    if (n.ecef_km) outer = Math.max(outer, toScene(n.ecef_km).length());
  }
  const radius = outer > 1 ? outer : (satPos && satPos.length() > 1 ? satPos.length() : 1.1);
  // 地球居中，卫星落在球缘一侧，宽画幅下构图更稳
  const satDir = satPos ? satPos.clone().normalize() : gsNormal.clone();
  const side = new THREE.Vector3(0, 1, 0).cross(satDir);
  if (side.lengthSq() < 1e-6) side.set(1, 0, 0);
  side.normalize();
  const camDir = side.multiplyScalar(0.84).addScaledVector(gsNormal, 0.46).normalize();
  const distance = Math.max(3.6, radius * 2.55);
  camera.position.copy(camDir).multiplyScalar(distance);
  controls.target.set(0, 0, 0);
  controls.minDistance = 1.4;
  controls.maxDistance = Math.max(24, radius * 5);
  flight = null;
  controls.update();
  alignCelestial();
  if (pendingFlySlug) {
    const slug = pendingFlySlug;
    pendingFlySlug = null;
    setTimeout(() => pickSatellite(slug, { fly: true }), 60);
  }
}

/* 已攻破卫星标记：金色脉冲环 + 「已攻破」标签（世界坐标，不随卫星模型缩放） */
const capturedRingTex = (() => {
  const c = document.createElement("canvas");
  c.width = 128; c.height = 128;
  const g = c.getContext("2d");
  g.strokeStyle = "rgba(255,209,102,0.95)";
  g.lineWidth = 9;
  g.beginPath(); g.arc(64, 64, 46, 0, Math.PI * 2); g.stroke();
  g.strokeStyle = "rgba(255,209,102,0.32)";
  g.lineWidth = 4;
  g.beginPath(); g.arc(64, 64, 58, 0, Math.PI * 2); g.stroke();
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
})();
const capturedMarkers = new Map();
function ensureCapturedMarker(id) {
  let mk = capturedMarkers.get(id);
  if (mk) return mk;
  const ring = new THREE.Sprite(new THREE.SpriteMaterial({
    map: capturedRingTex, color: 0xffd166, transparent: true, opacity: 0.95,
    blending: THREE.AdditiveBlending, depthWrite: false, depthTest: false,
  }));
  ring.scale.setScalar(0.17);
  ring.renderOrder = 8;
  scene.add(ring);
  const label = makeLabel("✓ 已攻破", "#ffd166");
  label.scale.set(0.25, 0.056, 1);
  label.renderOrder = 10;
  scene.add(label);
  mk = { ring, label, labelText: "✓ 已攻破", seen: false };
  capturedMarkers.set(id, mk);
  return mk;
}
/* 攻破后的状态标签随真实姿态后果变化（已攻破 / 姿态异常 θ），只在文本变化时重建贴图 */
function setCapturedMarkerLabel(mk, text, color) {
  if (mk.labelText === text) return;
  mk.labelText = text;
  const old = mk.label;
  scene.remove(old);
  if (old.material) {
    if (old.material.map) old.material.map.dispose();
    old.material.dispose();
  }
  const label = makeLabel(text, color);
  label.renderOrder = 10;
  scene.add(label);
  mk.label = label;
}
/* 只读调试钩子：无头测试确认已攻破金环/标签是否显示 */
window.__orbitCaptured = () => [...capturedMarkers.entries()]
  .map(([id, mk]) => ({ id, visible: mk.ring.visible && mk.label.visible }));
/* 只读调试钩子：已攻破地面站的星地链路（含双向包动画）是否在画 */
window.__orbitGsLinks = () => ({
  links: capturedGsLinks.map((x) => ({ ...x })),
  captureFlows: capturedFlows,
  flows: backboneFlows.length,
  dots: backboneDots ? backboneDots.geometry.drawRange.count : 0,
});

/* 概览：单星航线视图 */
function renderWelcomeScene(view) {
  for (const node of satNodes.values()) node.group.visible = false;
  const accessId = view.satellite_id || view.orbit || "SAT";
  const targetId = view.target_satellite_id || accessId;
  const route = Array.isArray(view.route) ? view.route : [];
  const list = bridgeSatList(view);
  const positions = {};
  for (const sat of list) {
    if (!sat.sat_ecef_km) continue;
    const id = sat.id || accessId;
    const isAccess = id === accessId;
    const isTarget = id === targetId;
    const isSelected = id === selectedSlug;
    const detail = isAccess || isTarget || isSelected || !!sat.visible;
    const text = sat.label || id;
    const node = getSatNode(id, text, sat.color, detail);
    const pos = toScene(sat.sat_ecef_km);
    positions[id] = pos;
    node.group.visible = true;
    node.group.position.copy(pos);
    node.group.scale.setScalar(
      detail ? Math.max(0.15, pos.length() * 0.13) : Math.max(0.07, pos.length() * 0.038)
    );
    node.group.lookAt(0, 0, 0);
    node.group.rotateY(Math.PI / 2);
    const captured = !!capturedSlugOfNode(id);
    const attInfo = nodeAttitude(id);
    const attState = (attInfo && attInfo.attitude_state) || "NOMINAL";
    const attacked = captured && !!attInfo
      && (attInfo.degraded || attState === "TUMBLE" || attState === "LOST" || attState === "DRIFT");
    // 被攻破的卫星按真实指向误差可见地晃动/倾斜：姿态后果不是只写在面板里。
    if (attacked) {
      const t = performance.now() / 1000;
      const amp = Math.min(0.6, 0.12 * Number(attInfo.pointing_error_deg || 0));
      node.group.rotateZ(Math.sin(t * 2.1) * amp);
      node.group.rotateX(Math.cos(t * 1.6) * amp * 0.7);
    }
    if (node.halo) {
      node.halo.visible = true;
      node.halo.scale.setScalar(isSelected ? 1.7 : isTarget ? 1.25 : sat.visible ? 1.35 : 0.8);
    }
    if (node.bodyMaterial && sat.color) {
      node.bodyMaterial.color.set(attacked ? "#ff5a36" : captured ? "#ffd166" : sat.color);
    }
    if (node.halo) node.halo.material.color.setHex(attacked ? 0xff5a36 : captured ? 0xffd166 : 0xffffff);
    if (captured) {
      const mk = ensureCapturedMarker(id);
      const radial = pos.clone().normalize();
      const pulse = 1 + Math.sin(performance.now() / (attacked ? 210 : 460)) * (attacked ? 0.22 : 0.12);
      const deg = Number((attInfo && attInfo.pointing_error_deg) || 0);
      const markerText = attacked
        ? (attState === "LOST" ? "✕ 失联" : `⚠ 姿态异常 θ ${deg.toFixed(1)}°`)
        : "✓ 已攻破";
      setCapturedMarkerLabel(mk, markerText, attacked ? "#ff6a3a" : "#ffd166");
      mk.ring.material.color.setHex(attacked ? 0xff5a36 : 0xffd166);
      mk.ring.position.copy(pos);
      mk.ring.scale.setScalar((detail ? 0.2 : 0.15) * pulse);
      mk.ring.material.opacity = detail ? 0.95 : 0.8;
      mk.label.position.copy(pos).addScaledVector(radial, detail ? 0.11 : 0.075);
      mk.label.scale.set(detail ? 0.27 : 0.2, detail ? 0.06 : 0.045, 1);
      mk.ring.visible = true;
      mk.label.visible = true;
      mk.seen = true;
    }
  }
  for (const mk of capturedMarkers.values()) {
    if (mk.seen) { mk.seen = false; continue; }
    mk.ring.visible = false;
    mk.label.visible = false;
  }

  if (view.sat_ecef_km) {
    const satPos = toScene(view.sat_ecef_km);
    const arr = linkGeometry.attributes.position.array;
    arr[0] = gsPosition.x; arr[1] = gsPosition.y; arr[2] = gsPosition.z;
    arr[3] = satPos.x; arr[4] = satPos.y; arr[5] = satPos.z;
    linkGeometry.attributes.position.needsUpdate = true;
    linkMaterial.color.set(view.visible ? orbitColor(activeOrbit) : 0xe24b4a);
  }

  const path = [gsPosition];
  for (const id of route) if (positions[id]) path.push(positions[id]);
  const count = Math.min(path.length, 24);
  const arr = routeGeometry.attributes.position.array;
  for (let i = 0; i < count; i++) {
    arr[i * 3] = path[i].x; arr[i * 3 + 1] = path[i].y; arr[i * 3 + 2] = path[i].z;
  }
  routeGeometry.attributes.position.needsUpdate = true;
  routeGeometry.setDrawRange(0, count);
  routeMaterial.color.set(view.visible ? 0x9fe8ff : 0xe24b4a);
  flowDot.visible = count > 1 && view.visible;
  if (flowDot.visible) {
    const segs = count - 1;
    const t = (performance.now() / 1700) % 1 * segs;
    const idx = Math.min(segs - 1, Math.floor(t));
    flowDot.position.copy(path[idx]).lerp(path[idx + 1], t - idx);
  }
  // 概览同样显示常驻通信链路（与指挥中心同一份 backbone 数据）
  drawBackboneNetwork(new Map(Object.entries(positions)));
}

function update3D() {
  const view = effectiveMetrics();
  const isBridge = document.body.dataset.view === "bridge";
  updateOrbitRings();
  updateCelestial();
  if (isBridge) renderBridgeScene(view);
  else renderWelcomeScene(view);

  updateDim();
  const gsPulse = 1 + Math.sin(performance.now() / 520) * 0.16;
  stationGlow.scale.setScalar(0.3 * gsPulse);
  stationGlow.material.opacity = isBridge ? 0.65 : 0.95;
  stationBeam.material.opacity = (isBridge ? 0.14 : 0.22) + 0.05 * gsPulse;
  stationLabel.material.opacity = isBridge ? 0.6 : 1;
  clouds.rotation.y += 0.00012;

  const viewMode = document.body.dataset.view;
  if (viewMode === "attack" && selectedSlug) {
    // 相机跟随目标星：目标每帧在动，按位移差同步平移镜头，保持相对视角与距离。
    flight = null;
    const live = satScenePosition(selectedSlug);
    if (live) {
      const delta = live.clone().sub(controls.target);
      controls.target.copy(live);
      camera.position.add(delta);
    }
  }
  if (!isBridge && viewMode !== "attack" && flight) {
    const k = Math.min(1, (performance.now() - flight.t0) / flight.dur);
    const e = k < 0.5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2;
    // 卫星一直在动，镜头目标每帧跟着刷新
    const live = flight.slug ? satScenePosition(flight.slug) : null;
    if (live) {
      const radial = live.clone().normalize();
      const dir = radial.multiplyScalar(0.58)
        .addScaledVector(flight.side, 0.84)
        .normalize();
      flight.tt.copy(live);
      flight.tp.copy(live).addScaledVector(dir, flight.dist);
    }
    // 沿球面绕过去，避免直线穿过地球
    const a = flight.fp;
    const b = flight.tp;
    const ra = a.length();
    const rb = b.length();
    const ua = a.clone().normalize();
    const ub = b.clone().normalize();
    const ang = Math.acos(Math.max(-1, Math.min(1, ua.dot(ub))));
    if (ang < 1e-4) {
      camera.position.copy(ua.multiplyScalar(ra + (rb - ra) * e));
    } else {
      const axis = new THREE.Vector3().crossVectors(ua, ub);
      if (axis.lengthSq() < 1e-8) axis.crossVectors(new THREE.Vector3(0, 1, 0), ua);
      axis.normalize();
      camera.position.copy(ua.applyAxisAngle(axis, ang * e).multiplyScalar(ra + (rb - ra) * e));
    }
    controls.target.lerpVectors(flight.ft, flight.tt, e);
    if (k >= 1) flight = null;
  }
  controls.update();
  camera.updateMatrixWorld();
  if (!isBridge) captureSatScreen();
  renderer.render(scene, camera);
}

/* 把 3D 卫星投影到画布坐标，用于鼠标点选 */
function captureSatScreen() {
  const rect = canvas.getBoundingClientRect();
  if (!rect.width) { satScreen = []; return; }
  const out = [];
  const v = new THREE.Vector3();
  for (const [id, node] of satNodes) {
    if (!node.group.visible) continue;
    v.copy(node.group.position).project(camera);
    if (v.z > 1) continue;
    out.push({ id, x: (v.x * 0.5 + 0.5) * rect.width, y: (-v.y * 0.5 + 0.5) * rect.height });
  }
  // 地面站也可点选：只取面向镜头的站（背面站点被地球挡住）
  for (const g of gsList()) {
    const p = gsMarkerPos.get(g.id);
    if (!p || occludedByEarth(p)) continue;
    v.copy(p).project(camera);
    if (v.z > 1) continue;
    out.push({ id: g.id, x: (v.x * 0.5 + 0.5) * rect.width, y: (-v.y * 0.5 + 0.5) * rect.height });
  }
  satScreen = out;
}

/* 只读调试钩子：无头测试读取当前 3D 可点选目标（卫星/地面站）的画布坐标 */
window.__orbitHits = () => (document.body.dataset.view === "bridge" ? bridgeHits : satScreen)
  .map((h) => ({ id: h.id, x: h.x, y: h.y }));

function animate() {
  const view = document.body.dataset.view;
  if (view === "welcome" || view === "bridge" || view === "attack") update3D();
  requestAnimationFrame(animate);
}

/* ---------------- 态势 UI ---------------- */

/* 链路健康：只看"地面站与接入星之间这条星地链路"，和路由形态分开。 */
function linkHealth(view) {
  const att = view.attitude_state || "NOMINAL";
  const margin = Number(view.link_margin_db ?? 0);
  if (att === "LOST" || margin < -8) return { text: "LINK LOST", cls: "down" };
  if (att === "TUMBLE" || att === "DRIFT" || margin < 0) {
    return { text: "LINK DEGRADED", cls: "down" };
  }
  if (!view.visible) return { text: "NO CONTACT", cls: "down" };
  return { text: "LINK UP", cls: "up" };
}

/* 路由形态：直连 / 经 ISL 中继 / 拓扑不可达。目标星在 ISL 后面属于正常可打，
   不能因为"目标星不可见"就判成断链——那是上一版显示成 LINK DOWN 的原因。 */
function linkStatusOf(view) {
  const health = linkHealth(view);
  if (health.cls === "down") return health;
  const status = view.route_status || "ok";
  if (status === "no_path" || status === "too_many_hops") {
    return { text: "NO ROUTE", cls: "down" };
  }
  const path = Array.isArray(view.route) ? view.route : [];
  return path.length > 1
    ? { text: `RELAY ${path.length - 1}`, cls: "up" }
    : { text: "DIRECT", cls: "up" };
}

/* 上行通道是否真的存在：星地接触与目标可达，两个条件都成立才算通。
   链路不通时，界面上不能出现任何"现在就能连上去"的东西——终端命令、
   星上遥测、时延读数都必须是死的或者空的。 */
function uplinkState(view) {
  const health = linkHealth(view);
  if (health.cls !== "up") return { ok: false, why: health.text };
  const status = view.route_status || "ok";
  if (status === "no_path" || status === "too_many_hops" || status === "no_route") {
    return { ok: false, why: "NO ROUTE" };
  }
  return { ok: true, why: "" };
}

/* 识别过的星：直连/侦察过都算。控制台里点过、探针回传过，才有资格当目标。 */
function isKnownSat(slug) {
  if (!slug) return false;
  if (discoveredIds.has(slug)) return true;
  if (team && team.active_challenge === slug) return true;
  return probeRoute.includes(slug) || probeLinks.flat().includes(slug);
}

function applyUplinkCommand(cmd) {
  if (cmd) ncCmd = cmd;
}

function uplinkReason(view, why) {
  const echo = selectedSlug ? echoInfo(selectedSlug) : null;
  if (echo && Number.isFinite(echo.aos_in_sec)) {
    return `UPLINK ECHO · AOS T-${fmtSeconds(echo.aos_in_sec)}`;
  }
  if (why === "NO CONTACT") {
    const aos = view.next_aos
      ? ` · AOS ${fmtTime(view.next_aos)} T-${fmtDelta(view.next_aos, view.ts)}` : "";
    return `UPLINK NO CONTACT${aos}`;
  }
  if (why === "LINK LOST" || why === "LINK DEGRADED") {
    return `UPLINK ${why} · θ ${Number(view.pointing_error_deg || 0).toFixed(1)}°`
      + ` · M ${Number(view.link_margin_db || 0).toFixed(1)} dB`;
  }
  if (why === "NO ROUTE") return "UPLINK NO ROUTE";
  return `UPLINK ${why || "DOWN"}`;
}

function updateUplink(view) {
  const state = uplinkState(view);
  const block = $("uplink-block");
  const code = $("nc-command");
  const copy = $("btn-copy-cmd");
  const note = $("link-note");
  const bus = $("bus-panel");
  const busNote = $("bus-note");
  const link = $("attack-link");
  const chip = $("attack-status");
  if (code) {
    code.textContent = state.ok ? (ncCmd || "先建立身份") : "无上行链路 · 端口不响应";
  }
  if (block) block.classList.toggle("is-off", !state.ok);
  const ncatBtn = $("btn-copy-ncat");
  const ncatHint = $("ncat-hint");
  const isNc = /^nc\s/.test(ncCmd || "");
  if (ncatBtn) {
    ncatBtn.hidden = !(state.ok && isNc);
    ncatBtn.disabled = !state.ok;
  }
  if (ncatHint) ncatHint.hidden = !(state.ok && isNc);
  if (copy) copy.disabled = !state.ok;
  if (note) {
    note.textContent = state.ok
      ? `UPLINK UP · ${view.satellite_id || "--"} · OWLT ${Number(view.delay_one_way_ms || 0).toFixed(1)} ms`
      : uplinkReason(view, state.why);
    note.className = "hint-line" + (state.ok ? " is-live" : "");
  }
  if (link && document.body.dataset.view !== "attack") {
    link.textContent = state.ok ? "LINK UP" : state.why;
    link.className = state.ok ? "" : "down";
  }
  if (chip && document.body.dataset.view !== "attack") chip.classList.toggle("is-down", !state.ok);
  if (bus) bus.classList.toggle("is-stale", !state.ok);
  if (busNote) {
    busNote.textContent = state.ok
      ? "BUS TM ONLINE"
      : `BUS TM OFFLINE · ${state.why || "DOWN"}`;
  }
  renderBus();
}

/* 链路事件告警：卫星脱离接触 / 直连转 ISL 中继。
   只在攻击视图弹，且对同一状态去重——WebSocket 每帧都会来，不能反复打断选手。 */
let lastLinkEventKey = null;
let linkAlertOpen = false;
let linkAlertTimer = 0;

function openLinkAlert({ kind, kicker, title, body, meta, okText, onOk }) {
  const box = $("link-alert");
  if (!box || linkAlertOpen) return;
  linkAlertOpen = true;
  const card = box.querySelector(".link-alert-box");
  card.dataset.kind = kind;
  $("link-alert-kicker").textContent = kicker;
  $("link-alert-title").textContent = title;
  $("link-alert-body").innerHTML = body;
  $("link-alert-meta").innerHTML = meta || "";
  const ok = $("btn-link-alert-ok");
  ok.textContent = okText || "知道了";
  ok.onclick = () => {
    closeLinkAlert();
    if (typeof onOk === "function") onOk();
  };
  box.hidden = false;
  requestAnimationFrame(() => box.classList.add("on"));
  log(`[链路告警] ${title}`);
}

function closeLinkAlert() {
  const box = $("link-alert");
  if (!box) return;
  box.classList.remove("on");
  clearTimeout(linkAlertTimer);
  linkAlertTimer = setTimeout(() => { box.hidden = true; linkAlertOpen = false; }, 180);
}

function checkLinkAlert(view) {
  // 攻击终端已改为内联 CONTACT 倒计时 + 非直连警告条，不再弹旧版断链模态框。
  if (linkAlertOpen) closeLinkAlert();
  return;
  // 地面站走本地控制专线，不受卫星过境/姿态影响，不弹断链告警。
  if (view.orbit === "ground" || isGsSlug(view.target_satellite_id)) return;
  const up = uplinkState(view);
  const label = view.target_satellite || view.target_satellite_id || selectedSlug;
  if (!up.ok) {
    const key = `lost:${selectedSlug}:${up.why}`;
    if (key === lastLinkEventKey) return;
    lastLinkEventKey = key;
    const aos = view.next_satellite || view.next_handover;
    const wait = aos ? `预计下一次可用接触：${fmtTime(view.next_handover || aos.ts)}` : "等待下一次 AOS 重新建立接触";
    openLinkAlert({
      kind: "danger",
      kicker: "LINK LOST · 卫星已不可达",
      title: "卫星已离开通信范围",
      body: `目标 <b>${label}</b> 当前不可达（${up.why}）。<br>上行链路已关闭，终端无法继续发送数据；` +
            `本次会话状态已保留，回到指挥中心等待接触恢复后可继续。`,
      meta: `接入星 ${view.satellite_id || "--"} · ${wait}`,
      okText: "返回指挥中心",
      onOk: () => setView("bridge"),
    });
    return;
  }
  const st = linkStatusOf(view);
  const isRelay = String(st.text).startsWith("RELAY");
  if (!isRelay) { lastLinkEventKey = `up:${selectedSlug}`; return; }
  const hops = Math.max(0, (view.route_hops || 0));
  const key = `relay:${selectedSlug}:${hops}`;
  if (key === lastLinkEventKey) return;
  lastLinkEventKey = key;
  openLinkAlert({
    kind: "info",
    kicker: "ISL RELAY · 星间链路接管",
    title: "直连不可达，正在经星间链路传输",
    body: `目标 <b>${label}</b> 不在地面站直连视距内，链路已自动切换为星间链路中继。<br>` +
          `数据可以正常送达，但经过 <b>${hops} 跳</b>星间转发，传播时延与丢包都会明显增大。`,
    meta: `路径 ${(view.route || []).join(" → ") || "--"} · ISL ${Number(view.isl_delay_ms || 0).toFixed(2)} ms · 单程合计 ${Number(view.total_one_way_ms || 0).toFixed(2)} ms`,
    okText: "继续操作",
  });
}

/* ---------------- 直连窗口倒计时 ----------------
   锁星之后，选手最需要知道的是"这一分钟还打不打得了"。窗口按卫星逐颗
   从服务端算（/api/contact）：LEO 一个过境几分钟，GEO 对西安恒定可见。
   前端只按绝对时刻本地倒数，避免 5 秒轮询带来的跳秒。 */
let contactDeadline = 0;     // 目标时刻（毫秒），0 表示没有倒计时
let contactKind = "";        // los=直连剩余  aos=等待直连  steady=恒定可见
let contactSat = "";
let contactSpeed = 1;        // 仿真倍速：倒计时按仿真时间走，演示 3 倍速也不跳秒
let contactBusy = false;

function contactVisible() {
  return document.body.dataset.view === "attack" && !!selectedSlug && !!team;
}

function resetContact() {
  contactSat = "";
  contactKind = "";
  contactDeadline = 0;
  renderContactTimer();
}

function renderContactTimer() {
  const box = $("contact-timer");
  if (!box) return;
  if (!contactVisible() || !contactSat || contactSat !== selectedSlug || !contactKind) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  const remain = contactKind === "steady"
    ? Infinity
    : Math.max(0, Math.round((contactDeadline - Date.now()) / 1000 * contactSpeed));
  box.classList.toggle("is-down", contactKind !== "los" || remain === 0);
  box.classList.toggle("is-warn", contactKind === "los" && remain > 0 && remain <= 60);
  if (contactKind === "steady") {
    $("ct-remain").textContent = "恒定可见";
    $("ct-sub").textContent = "GEO · 无 LOS";
    return;
  }
  const text = remain >= 3600
    ? `${(remain / 3600).toFixed(1)}h`
    : `${Math.floor(remain / 60)}:${String(remain % 60).padStart(2, "0")}`;
  $("ct-remain").textContent = text;
  $("ct-sub").textContent = contactKind === "los" ? "后失去直连" : "后恢复直连";
}

async function refreshContact() {
  if (isGsSlug(selectedSlug)) {
    contactSat = "";
    contactKind = "";
    renderContactTimer();
    return;
  }
  if (!contactVisible()) { renderContactTimer(); return; }
  if (contactBusy) return;
  contactBusy = true;
  try {
    const d = await api(`/api/contact?sat=${encodeURIComponent(selectedSlug)}`);
    if (d.satellite !== selectedSlug) return;
    contactSat = d.satellite;
    contactSpeed = Number(d.sim_speed) > 0 ? Number(d.sim_speed) : 1;
    const now = Date.now();
    if (d.direct) {
      contactKind = (typeof d.los_in_sec === "number") ? "los" : "steady";
      // 服务端给的是仿真秒，换成本地墙钟截止时刻要除以倍速。
      contactDeadline = contactKind === "los"
        ? now + (d.los_in_sec * 1000) / contactSpeed : 0;
    } else {
      contactKind = (typeof d.aos_in_sec === "number") ? "aos" : "";
      contactDeadline = contactKind === "aos"
        ? now + (d.aos_in_sec * 1000) / contactSpeed : 0;
    }
  } catch (e) {
    contactKind = "";
  } finally {
    contactBusy = false;
    renderContactTimer();
  }
}

/* 内部链路状态令牌只用于判断，写入界面时统一换成中文 */
function displayStatus(text) {
  const s = String(text || "");
  if (s.startsWith("LINK RELAY ")) return `中继 ${s.split(" ")[2]} 跳`;
  if (s.startsWith("RELAY ")) return `中继 ${s.split(" ")[1]} 跳`;
  return ({
    "LINK LOST": "链路中断", "LINK DEGRADED": "链路降级", "LINK DOWN": "链路中断",
    "NO CONTACT": "无接触", "NO ROUTE": "不可达", "LINK UP": "链路正常",
    "LINK DIRECT": "直连", "DIRECT": "直连", "SOLVED": "已通过",
    "GROUND LINK": "本地专线", "LINK --": "未连接",
  })[s] || s;
}

function updateLinkUI() {
  const view = effectiveMetrics();
  checkLinkAlert(view);
  const visible = !!view.visible;
  // 链路条显示的是"当前上行"：以服务端实时算出的 route 为准。
  // probeRoute 是侦察时沿 ISL 回传的历史路径，只能兜底——否则锁定目标星
  // 恰好就是接入星（0 跳直连）时，会错误显示成侦察时的多跳中继，因果对不上。
  const knownRoute = (view.route && view.route.length) ? view.route
    : (probeRoute.length ? probeRoute : []);
  const badge = $("link-badge");
  const status0 = linkStatusOf(view);
  badge.textContent = displayStatus(status0.text);
  badge.className = "badge " + status0.cls;
  // 攻击终端里顶栏徽标必须与锁定节点的真实状态同源，不显示旧接入星的路由。
  if (document.body.dataset.view === "attack" && selectedSlug) {
    const hn = hasNodeOf(nodeToHasSlug(selectedSlug) || selectedSlug);
    if (hn) {
      const label = hn.state === "DIRECT" ? "直连"
        : hn.state === "RELAY" ? `中继 ${hn.hops ?? "?"} 跳`
          : hn.state === "OUT" ? "不可达" : "未连接";
      badge.textContent = label;
      badge.className = "badge " + (hn.state === "OUT" ? "down" : "up");
      const al = $("attack-link"); if (al) al.textContent = label;
      const as = $("a-target-sub"); if (as) as.textContent = `${hn.node} · ${hn.node_label || ""}`;
    }
  }
  setMetric("m-orbit", view.orbit_label || view.orbit || "--");
  setMetric("m-sat", view.satellite || "--");
  setMetric("m-sat-id", view.satellite_id || view.orbit || "--");
  setMetric("m-ho-seq", String(view.handover_seq || 0));
  setMetric("m-target-sat", isGsSlug(view.target_satellite_id)
    ? `${view.target_satellite || view.target_satellite_id} (${view.target_satellite_id})`
    : discoveredIds.has(view.target_satellite_id) && view.target_satellite
      ? `${view.target_satellite} (${view.target_satellite_id})` : "--");
  setMetric("m-hops", knownRoute.length ? String(Math.max(0, knownRoute.length - 1)) : "--");
  setMetric("m-isl-km", knownRoute.length ? `${Math.round(view.isl_distance_km || 0)} km` : "--");
  setMetric("m-isl-delay", knownRoute.length ? `${Number(view.isl_delay_ms || 0).toFixed(2)} ms` : "--");
  setMetric("m-total-delay", `${Number(view.delay_one_way_ms || 0).toFixed(2)} ms`);
  setMetric("m-route", knownRoute.length ? closedLoopText(knownRoute) : "--");
  setMetric("m-challenge", view.challenge || "--");
  setMetric("m-next-sat", view.next_satellite
    ? `${view.next_satellite.label || view.next_satellite.id} ${Number(view.next_satellite.elevation_deg || 0).toFixed(1)}°`
    : "--");
  setMetric("m-next-ho", view.next_handover
    ? `${fmtTime(view.next_handover)} (${fmtDelta(view.next_handover, view.ts)})`
    : "--");
  setMetric("m-elev", `${Number(view.elevation_deg || 0).toFixed(1)}°`);
  setMetric("m-range", `${Math.round(view.range_km || 0)} km`);
  setMetric("m-delay", `${Number(view.delay_one_way_ms || 0).toFixed(2)} ms`);
  setMetric("m-doppler", `${Math.round(view.doppler_hz || 0)} Hz`);
  setMetric("m-loss", `${((view.loss_probability || 0) * 100).toFixed(1)}%`);
  setMetric("m-aos", `${fmtTime(view.next_aos)} (${fmtDelta(view.next_aos, view.ts)})`);
  setMetric("m-los", `${fmtTime(view.next_los)} (${fmtDelta(view.next_los, view.ts)})`);
  setMetric("tle-source", view.data_source || (view.tle_fetched ? "CelesTrak TLE" : "本地缓存 TLE"));
  updateContactHud(view);

  // 攻击终端的目标锁定 HUD
  setMetric("h-target", view.target_satellite_id || "--");
  setMetric("h-sat", view.target_satellite
    ? `${view.target_satellite} · ${orbitTitle(view.orbit)}` : "--");
  setMetric("h-family", view.orbit === "ground" ? "ANT CTRL" : "TM/TC");
  setMetric("h-orbit", orbitTitle(view.orbit));
  const hops = knownRoute.length ? Math.max(0, knownRoute.length - 1) : 0;
  // 没有星地接触时，路由只是"过顶后要走的预案"，不该显示成当前链路。
  const liveRoute = visible && knownRoute.length > 0;
  setMetric("h-access", liveRoute ? (view.satellite_id || "--") : "--");
  setMetric("h-access-sub", liveRoute
    ? `${Number(view.elevation_deg || 0).toFixed(1)}° · ${Math.round(view.range_km || 0)} km`
    : "no contact");
  setMetric("h-hop", liveRoute ? (hops ? `RELAY ${hops}` : "DIRECT") : "--");
  setMetric("h-route", liveRoute
    ? (hops ? knownRoute.join(" ▸ ") : "single hop") : "--");
  setMetric("h-delay", liveRoute
    ? `${Number(view.total_one_way_ms || view.delay_one_way_ms || 0).toFixed(2)} ms` : "--");
  if (view.orbit === "ground") {
    setMetric("h-access", "LOCAL");
    setMetric("h-access-sub", "control link · 18 ms");
    setMetric("h-hop", "DIRECT");
    setMetric("h-route", "local console");
    setMetric("h-delay", `${Number(view.delay_one_way_ms || 18).toFixed(2)} ms`);
  }
  const status = view.route_status || "ok";
  const routeBlocked = visible && selectedSlug === view.target_satellite_id && status !== "ok";
  const lock = $("h-link");
  if (lock) {
    const st = linkHealth(view);
    lock.textContent = st.text.replace("LINK ", "");
    lock.className = st.cls === "up" ? "" : "down";
  }
  const sel = $("challenge-select");
  if (!team && !defaultChallengeSynced && view.challenge && sel && sel.options.length) {
    defaultChallengeSynced = true;
    sel.value = view.challenge;
    updateChallengeDesc(view.challenge);
  }

  // 指挥中心仪表
  const bridgeRoute = visible && knownRoute.length ? knownRoute : [];
  setMetric("bridge-sat", visible ? (view.satellite_id || "--") : "--");
  setMetric("bridge-hop", bridgeRoute.length ? String(Math.max(0, bridgeRoute.length - 1)) : "--");
  setMetric("bridge-owlt", `${Number(view.delay_one_way_ms || 0).toFixed(1)} ms`);
  setMetric("bridge-link", routeBlocked ? "NO ROUTE" : linkStatusOf(view).text.replace("LINK ", ""));
  setMetric("bridge-blue", blueInfo ? `${blueInfo.mode} · ${blueInfo.threat}` : "--");
  setMetric("bridge-orbit", String(view.orbit || activeOrbit).toUpperCase());
  if (document.body.dataset.view !== "attack") setMetric("a-target-sub", view.target_satellite_id || "--");
  const covKm = view.coverage && view.coverage.radius_km ? Math.round(view.coverage.radius_km) : "--";
  const radarKm = view.coverage && view.coverage.radar_radius_km
    ? Math.round(view.coverage.radar_radius_km) : null;
  setMetric("screen-count", radarKm
    ? `覆盖 ${covKm} km · 雷达 ${radarKm} km`
    : `已识别 ${discoveredIds.size || ((topology && topology.nodes) || []).length || "--"} 个节点`);
  setMetric("screen-route", bridgeRoute.join(" › ") || "--");

  renderConstellation(view);
  updateUplink(view);
  drawOrbitCompare();
}

function fmtSeconds(n) {
  if (typeof n !== "number" || !Number.isFinite(n)) return "--";
  const s = Math.max(0, Math.round(n));
  return `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s`;
}

/* 接触窗口：目标星不在跳数预算内时，HUD 直接把"打不了"说清楚 */
function updateContactHud(view) {
  if (view.orbit === "ground" || isGsSlug(view.target_satellite_id)) {
    setMetric("contact-window", "本地专线");
    const el = $("contact-window");
    if (el) el.className = "contact-window up";
    return;
  }
  // 三轨道同屏时，视野内数量取混合星座快照，而不是当前选题轨道的局部统计。
  const inViewRaw = universe && Number.isFinite(universe.direct_count)
    ? universe.direct_count
    : (Array.isArray(view.satellites)
        ? view.satellites.filter((s) => s.visible).length
        : Number(view.visible_count || 0));
  const status = view.route_status || "ok";
  const target = view.target_satellite_id || view.challenge || "";
  const forecastMatches = view.next_route_open_target && view.next_route_open_target === target;
  const secs = forecastMatches ? view.next_route_open_s : NaN;
  let text = "接触 --";
  let cls = "up";
  const attState = view.attitude_state || "NOMINAL";
  if (attState === "LOST") {
    text = `姿态失联 · 指向 ${Number(view.pointing_error_deg || 0).toFixed(0)}°`;
    cls = "down";
  } else if (attState === "TUMBLE" || (view.link_margin_db ?? 0) < 0) {
    text = `姿态异常 · 余量 ${Number(view.link_margin_db || 0).toFixed(1)} dB`;
    cls = "down";
  } else if (!inViewRaw || !view.visible) {
    text = `无接触 · 下次 AOS ${fmtDelta(view.next_aos, view.ts)}`;
    cls = "down";
  } else if ((selectedSlug === target || !selectedSlug)
             && (status === "too_many_hops" || status === "no_path")) {
    text = Number.isFinite(secs)
      ? `不可达 · 下次可达 T-${fmtSeconds(secs)}`
      : "不可达 · 目标在可达拓扑外";
    cls = "down";
  } else {
    const los = fmtDelta(view.next_los, view.ts);
    const path = Array.isArray(view.route) ? view.route : [];
    const relay = path.length > 1 ? `中继 ${path.length - 1} 跳` : "直连";
    text = los === "--" ? relay : `${relay} · LOS ${los}`;
  }
  setMetric("contact-window", text);
  const el = $("contact-window");
  if (el) el.className = `contact-window ${cls}`;
}

function orbitTitle(key) {
  if (key === "ground") return "地面站";
  const all = allOrbits[key] || {};
  return (all.label || ({ leo: "LEO 星座", meo: "MEO 星座", geo: "GEO 星座" })[key] || key);
}

function renderConstellation(view) {
  const box = $("constellation-list");
  if (!box) return;
  box.innerHTML = "";
  const title = $("constellation-title");
  if (title) title.textContent = `${orbitTitle(view.orbit)} · 一星一题映射`;
  const sats = Array.isArray(view.satellites) ? view.satellites : [];
  if (!sats.length) {
    const row = document.createElement("div");
    row.className = "progress-row sat-row serving";
    row.textContent = `${view.satellite || "卫星"} · 单星模式 · 仰角 ${Number(view.elevation_deg || 0).toFixed(1)}°`;
    box.appendChild(row);
    return;
  }
  const route = Array.isArray(view.route) ? view.route : [];
  const groups = {};
  for (const s of sats) {
    const p = Number(s.plane || 0);
    (groups[p] = groups[p] || []).push(s);
  }
  for (const p of Object.keys(groups).sort((a, b) => a - b)) {
    const arr = groups[p].slice().sort((a, b) => (b.elevation_deg || -90) - (a.elevation_deg || -90));
    const head = document.createElement("div");
    head.className = "plane-head";
    head.innerHTML = `<span class="payload-dot" style="background:${arr[0].color || "#999"}"></span>`
      + `轨道面 P${Number(p) + 1}`
      + ` <small>${arr.filter((s) => s.visible).length}/${arr.length} 可见</small>`;
    box.appendChild(head);
    for (const s of arr) {
      const access = s.id === view.satellite_id;
      const target = s.id === view.target_satellite_id;
      const inRoute = route.includes(s.id);
      const solved = solvedSlugs.has(s.id || s.challenge);
      const row = document.createElement("div");
      row.className = "progress-row sat-row"
        + (access ? " serving" : "") + (target ? " target" : "")
        + (inRoute ? " route-node" : "") + (solved ? " solved" : "");
      const tag = target ? "◎ 目标题" : access ? "★ 接入星" : inRoute ? "↔ ISL 中继" : solved ? "✓" : "○";
      row.textContent = `${tag} ${s.id} · 仰角 ${Number(s.elevation_deg || 0).toFixed(1)}° · `
        + `${s.visible ? "可见" : "不可见"} · ${Number(s.delay_one_way_ms || 0).toFixed(1)} ms`;
      box.appendChild(row);
    }
  }
  const summary = $("route-summary");
  if (summary) {
    const routeKey = view.challenge;
    const r = (view.challenge_routes && view.challenge_routes[routeKey]) || {};
    summary.textContent = r.available
      ? `当前目标 ${routeKey}：接入 ${view.satellite_id} `
        + `→ ${view.route_hops} 跳 ISL（${Math.round(view.isl_distance_km || 0)} km / `
        + `${Number(view.isl_delay_ms || 0).toFixed(1)} ms）→ 目标 ${view.target_satellite_id}。`
        + ` 端到端单程 ${Number(view.total_one_way_ms || 0).toFixed(1)} ms。`
      : "卫星不可见或路由不可用，链路中断，等待下次 AOS 或切换目标星。";
  }
}

function drawOrbitCompare() {
  const box = $("orbit-compare");
  box.innerHTML = "";
  for (const [key, m] of Object.entries(allOrbits)) {
    const card = document.createElement("div");
    card.className = "orbit-card" + (key === activeOrbit ? " active" : "");
    card.style.borderLeftColor = orbitColor(key);
    const short = (m.label || key).split(" · ")[0];
    const visibleCount = (m.satellites || []).filter((s) => s.visible).length;
    const satCount = m.satellite_count || (m.satellites || []).length || 1;
    card.innerHTML = `
      <div class="orbit-title"><span>${short} · ${satCount} 星</span><span class="dot ${m.visible ? "up" : "down"}"></span></div>
      <div class="orbit-line">可见星 <b>${visibleCount}/${satCount}</b></div>
      <div class="orbit-line">接入仰角 <b>${Number(m.elevation_deg || 0).toFixed(1)}°</b></div>
      <div class="orbit-line">单程时延 <b>${Number(m.delay_one_way_ms || 0).toFixed(1)} ms</b></div>
      <div class="orbit-line">多普勒 <b>${Math.round(m.doppler_hz || 0)} Hz</b></div>
      <div class="orbit-line">链路 <b>${m.visible ? "可用" : "中断"}</b></div>
      <div class="orbit-note">${m.note || ""}</div>`;
    box.appendChild(card);
  }
}

function connectWS() {
  const proto = location.protocol === "https:" ? "wss://" : "ws://";
  ws = new WebSocket(proto + location.host + "/ws");
  ws.onmessage = (ev) => {
    const data = JSON.parse(ev.data);
    if (data.type === "link") {
      const incomingOrbit = data.active_orbit || activeOrbit;
      if (incomingOrbit !== activeOrbit) {
        activeOrbit = incomingOrbit;
        loadOrbitData().catch(() => {});
      }
      const seq = Number(data.handover_seq || 0);
      if (lastHandoverSeq !== null && seq !== lastHandoverSeq && activeOrbit === incomingOrbit) {
        const h = data.handover || {};
        log(`[切换] ${h.from || "?"} → ${h.to || "?"}（第 ${seq} 次）；重连链路可恢复会话检查点`);
      }
      allOrbits = data.orbits || allOrbits;
      delete data.type; delete data.orbits; delete data.active_orbit;
      metrics = data;
      const view = effectiveMetrics();
      const routeKey = (view.route || []).join(">") + "|" + (view.target_satellite_id || "");
      if (lastRouteKey !== null && routeKey !== lastRouteKey) {
        log(`[路由] 接入 ${view.satellite_id} → ${view.route_hops || 0} 跳 ISL → 目标 `
          + `${view.target_satellite_id || "--"}（${Number(view.isl_delay_ms || 0).toFixed(1)} ms）`);
      }
      lastRouteKey = routeKey;
      lastHandoverSeq = seq;
      if ($("orbit-select").value !== "all") $("orbit-select").value = activeOrbit;
      updateLinkUI();
      renderSelectedCard();
      updateIntel();
      if (view.sat_ecef_km && (!framed || (pendingFrame && view.orbit === pendingFrame))) {
        reframe();
        framed = true;
        pendingFrame = null;
      }
    }
  };
  ws.onclose = () => {
    log("WebSocket 断开，3 秒后重连");
    setTimeout(connectWS, 3000);
  };
}

async function loadTopology(orbit = "all") {
  const scope = team ? `&token=${encodeURIComponent(team.token)}&scope=visible` : "";
  const t = await api(`/api/topology?orbit=${orbit}${scope}`);
  topology = t;
  if (t.backbone) applyBackbone(t.backbone);
  if (orbit === "all") {
    universe = t;
    setCoverages(t.coverages);
    updateDirectPanel();
  }
  lastTopologyOrbit = orbit;
  updateISLLines();
  updateBridgeStats();
  if (orbit === "all") autoProbeVisible();
  const links = (t.edges || []).filter((e) => e.available).length;
  log(`拓扑 ${orbit}：${t.nodes.length} 颗星 / ${(t.edges || []).length} 条星间链路（${links} 条可用）`);
}

/* 常驻链路数据：后端每颗星自选回传路径的并集；切换出口站时留一条日志。 */
function applyBackbone(bb) {
  backboneData = bb;
  const sw = Number(bb.switches || 0);
  if (backboneSwitchSeen !== null && sw > backboneSwitchSeen && bb.handover) {
    const h = bb.handover;
    log(`[链路切换] ${h.sat} 回传出口 ${h.from} → ${h.to}（第 ${h.seq} 次）`);
  }
  backboneSwitchSeen = sw;
}

/* 地面站直连面板：服务端按仰角门限算出的当前可直连星数 */
async function refreshUniverse() {
  try {
    const scope = team ? `token=${encodeURIComponent(team.token)}&scope=visible` : "";
    const u = await api(`/api/universe${scope ? `?${scope}` : ""}`);
    universe = u;
    if (u.backbone) applyBackbone(u.backbone);
    if (u.access) applyAccess(u.access);
    else if (Array.isArray(u.ground_stations)) renderGroundStationMarkers();
    if (Array.isArray(u.hardware_interfaces) && u.hardware_interfaces.length) {
      HW_INTERFACE_IDS = new Set(u.hardware_interfaces);
    }
    if (!topology || topology.orbit === "all" || lastTopologyOrbit === "all") {
      topology = { ...u, orbit: "all" };
      updateISLLines();
    }
    setCoverages(u.coverages);
    updateDirectPanel();
    autoProbeVisible();
  } catch (e) { /* 星历刷新失败保留上一帧 */ }
}


/* ===== 星上三舱 ===== */

function nodeAttitude(id) {
  const nodes = (universe && universe.nodes) || (topology && topology.nodes) || [];
  const node = nodes.find((n) => n.id === id);
  return (node && node.attitude) || null;
}

/* 雷达回波：看得到、还没进直连窗口，只能读遥测，不能建链。 */
function echoInfo(id) {
  const nodes = (universe && universe.nodes) || (topology && topology.nodes) || [];
  const node = nodes.find((n) => n.id === id);
  if (!node || node.visible || node.radar === false) return null;
  return { aos_in_sec: node.aos_in_sec, elevation_deg: node.elevation_deg };
}

function attitudeOf(id) {
  const att = nodeAttitude(id);
  if (att && att.attitude_state) return att.attitude_state;
  if (busStatus && busStatus.satellite === id) return busStatus.module.attitude_state;
  const view = effectiveMetrics();
  if (view && view.target_satellite_id === id && view.attitude_state) return view.attitude_state;
  return null;
}

function renderBus() {
  const chain = $("bus-chain");
  if (!chain) return;
  const module = (busStatus && busStatus.module) || null;
  const done = module ? module.stages : {};
  chain.querySelectorAll(".chain-node").forEach((node) => {
    const stage = node.dataset.stage;
    const ok = !!done[stage];
    const chain = (module && module.chain) || {};
    const liveStage = stage === "payload" ? chain.payload_bridge
      : stage === "comms" ? chain.comms_route : chain.adcs_link;
    node.classList.toggle("done", ok);
    node.classList.toggle("broken", !!module && liveStage === false
      || (stage === "adcs" && !!module
        && (module.attitude_state === "TUMBLE" || module.attitude_state === "LOST")));
  });
  // 链路断了就看不到星上遥测：显示数字等于凭空多出一条"我连上了"的错觉。
  const live = uplinkState(effectiveMetrics()).ok;
  if (!live) {
    ["bus-state", "bus-point", "bus-margin", "bus-wheel", "bus-bw", "bus-loss"].forEach((id) => {
      setMetric(id, "--");
      const el = $(id);
      if (el) el.className = "";
    });
    const note = $("bus-note");
    if (note) note.textContent = "BUS TM -- LINK DOWN";
    return;
  }
  const state = module ? module.attitude_state : "--";
  const point = module ? `${Number(module.pointing_error_deg || 0).toFixed(1)}°` : "--";
  const margin = module ? `${Number(module.link_margin_db || 0).toFixed(1)} dB` : "--";
  const wheel = module ? `${Math.round(Number(module.wheel_rpm || 0))} rpm` : "--";
  const bw = module ? `${Math.round(Number(module.bandwidth_scale || 0) * 100)}%` : "--";
  const loss = module ? `${(Number(module.extra_loss || 0) * 100).toFixed(0)}%` : "--";
  setMetric("bus-state", state);
  setMetric("bus-point", point);
  setMetric("bus-margin", margin);
  setMetric("bus-wheel", wheel);
  setMetric("bus-bw", bw);
  setMetric("bus-loss", loss);
  const stateEl = $("bus-state");
  if (stateEl) {
    stateEl.className = state === "LOST" ? "bad"
      : (state === "TUMBLE" || state === "DRIFT") ? "warn" : "";
  }
  const marginEl = $("bus-margin");
  if (marginEl && module) marginEl.className = module.link_margin_db < 0 ? "bad" : "";
  const lossEl = $("bus-loss");
  if (lossEl && module) lossEl.className = Number(module.extra_loss) >= 0.2 ? "warn" : "";
  // A 层：把"姿控一偏，载荷/通信一起变差"写在同一行，别让玩家猜。
  const note = $("bus-note");
  if (note && module) {
    const chain = module.chain || {};
    const mark = (v) => (v ? "✓" : "✗");
    note.textContent = `续活 P${mark(chain.payload_bridge)}→C${mark(chain.comms_route)}`
      + `→A${mark(chain.adcs_link)}${chain.isolated ? " 级联隔离" : ""}`
      + ` · ${module.uplink_note || ""}${module.synced ? " · SYNC 已结算" : ""}`;
  }
}

async function refreshBus() {
  if (!team) {
    busStatus = null;
    renderBus();
    return;
  }
  const slug = (team && team.active_challenge) || selectedSlug;
  if (isGsSlug(slug)) {
    // 地面站没有星上三舱：保留面板但不拉取星上总线遥测。
    busStatus = null;
    linkAttitude = null;
    renderBus();
    return;
  }
  try {
    busStatus = await api(`/api/bus?token=${encodeURIComponent(team.token)}`
      + (slug ? `&sat=${encodeURIComponent(slug)}` : ""));
    renderBus();
    // WebSocket 推的是全局轨道快照，没有本队姿态。姿态单独存一份并在
    // effectiveMetrics() 里合并，否则每秒一次的推送会把它冲掉。
    if (busStatus && busStatus.module) {
      const m = busStatus.module;
      linkAttitude = {
        satellite: slug,
        fields: {
          attitude_state: m.attitude_state,
          pointing_error_deg: m.pointing_error_deg,
          link_margin_db: m.link_margin_db,
          bandwidth_scale: m.bandwidth_scale,
          antenna_gain_db: m.gain_db,
        },
      };
      updateLinkUI();
      renderSelectedCard();
      updateIntel();
    }
  } catch (e) { /* 队伍还没建好时忽略 */ }
}

function updateDirectPanel() {
  const u = universe;
  const set = (id, val) => setMetric(id, val);
  set("dp-count", u && Number.isFinite(u.direct_count) ? String(u.direct_count) : "--");
  const total = u && u.satellites_by_orbit
    ? Object.values(u.satellites_by_orbit).reduce((a, b) => a + b, 0)
    : ((u && (u.nodes || []).length) || 24);
  set("dp-total", String(total));
  const by = (u && u.visible_by_orbit) || {};
  set("dp-leo", `${by.leo ?? "--"}/${u?.satellites_by_orbit?.leo ?? 14}`);
  set("dp-meo", `${by.meo ?? "--"}/${u?.satellites_by_orbit?.meo ?? 5}`);
  set("dp-geo", `${by.geo ?? "--"}/${u?.satellites_by_orbit?.geo ?? 5}`);
  const ids = (u && u.direct_ids) || [];
  // 直连但还没侦察过的星不报编号：编号本身就是情报的一部分。
  const knownIds = ids.filter((id) => discoveredIds.has(id));
  set("dp-ids", !ids.length ? "窗口外 · 等待过顶"
    : knownIds.length ? `直连 · ${knownIds.join(" ")}`
      : `直连 ${ids.length} 个未识别目标 · 发探测包`);
  const echoes = (u && u.nodes ? u.nodes : []).filter((n) => n.radar && !n.direct);
  const nextAos = echoes
    .map((n) => n.aos_in_sec)
    .filter((v) => Number.isFinite(v))
    .sort((a, b) => a - b)[0];
  set("screen-direct", u && Number.isFinite(u.direct_count)
    ? `直连 ${u.direct_count} · 回波 ${echoes.length}` : "直连 --");
  const echoEl = $("dp-echo");
  if (echoEl) {
    echoEl.textContent = echoes.length
      ? `回波 ${echoes.length} 星${Number.isFinite(nextAos) ? ` · 最近 AOS T-${fmtSeconds(nextAos)}` : ""}`
      : "雷达无回波";
  }
}

async function loadOrbitData(initial = false) {
  const data = await api("/api/orbits");
  allOrbits = data.orbits;
  activeOrbit = data.active;
  // 默认三轨道同屏；单个轨道仍可单独选择，但底层链路仍按选择题轨道走。
  $("orbit-select").value = "all";
  if (lastTopologyOrbit !== "all") await loadTopology("all");
  const t = await api(`/api/track?orbit=${activeOrbit}`);
  track = t.track || [];
  updateTrackLine();
  const link = await api(`/api/link${team ? `?token=${encodeURIComponent(team.token)}&scope=visible` : ""}`);
  delete link.type;
  if (Array.isArray(link.discovered_ids)) discoveredIds = new Set(link.discovered_ids);
  metrics = link;
  renderChallengeOptions();
  setCoverage(link.coverage || (topology && topology.coverage));
  updateLinkUI();
  pendingFrame = activeOrbit;
  const view = effectiveMetrics();
  if (view.sat_ecef_km) {
    reframe();
    framed = true;
    pendingFrame = null;
  }
}

async function switchOrbit(orbit) {
  try {
    probeRoute = [];
    probeLinks = [];
    if (orbit === "all") {
      $("orbit-select").value = "all";
      await loadTopology("all");
      reframe();
      log("视图切换到三轨道混合星座");
      return;
    }
    const data = await api("/api/orbit", { method: "POST", body: JSON.stringify({ orbit }) });
    activeOrbit = data.active;
    await loadOrbitData();
    $("orbit-select").value = orbit;
    log(`链路切换到 ${String(activeOrbit).toUpperCase()}`);
  } catch (e) { log(`切换轨道失败：${e.message}`); }
}

/* ---------------- 队伍与题目 ---------------- */

function renderChallengeOptions() {
  const sel = $("challenge-select");
  const setBtn = $("btn-set-challenge");
  if (!sel) return;
  // 门控开启时下拉框只列“当前可攻击目标”（地面站 + 已解锁卫星）；
  // 服务端 /api/challenge 有同样的校验，前端只是不把打不了的目标摆出来。
  const targets = (accessInfo && accessInfo.enabled && Array.isArray(accessInfo.targets))
    ? accessInfo.targets : null;
  const groups = [];
  if (targets) {
    const gsT = targets.filter((t) => t.kind === "ground");
    if (gsT.length) {
      groups.push({
        label: `地面站 · 可攻击 ${gsT.length}`,
        rows: gsT.map((t) => ({
          slug: t.slug,
          text: `${t.slug} · ${t.label} · ${t.captured ? "已攻破" : "可攻击"}`,
        })),
      });
    }
    for (const orbit of ["leo", "meo", "geo"]) {
      const rows = targets.filter((t) => t.kind !== "ground" && t.orbit === orbit);
      if (!rows.length) continue;
      groups.push({
        label: `${orbitTitle(orbit)} · 可攻击 ${rows.length}`,
        rows: rows.map((t) => ({
          slug: t.slug,
          text: `${t.slug} · ${t.satellite_label || ""}`.trim() + (t.captured ? " · 已攻破" : ""),
        })),
      });
    }
  } else {
    const known = challenges.filter((c) => discoveredIds.has(c.slug));
    for (const orbit of ["leo", "meo", "geo"]) {
      const rows = known.filter((x) => x.orbit === orbit);
      if (!rows.length) continue;
      groups.push({
        label: `${orbitTitle(orbit)} · 已识别 ${rows.length}`,
        rows: rows.map((c) => ({
          slug: c.slug, text: `${c.slug} · ${c.satellite_label || ""}`.trim(),
        })),
      });
    }
  }
  const allRows = groups.flatMap((g) => g.rows);
  sel.innerHTML = "";
  if (!allRows.length) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = targets ? "NO TARGET · 等待可攻击目标" : "NO TARGET · DISCOVERED 0";
    sel.appendChild(opt);
    sel.disabled = true;
    if (setBtn) setBtn.disabled = true;
    return;
  }
  sel.disabled = false;
  if (setBtn) setBtn.disabled = false;
  for (const grp of groups) {
    const og = document.createElement("optgroup");
    og.label = grp.label;
    for (const r of grp.rows) {
      const opt = document.createElement("option");
      opt.value = r.slug;
      opt.textContent = r.text;
      og.appendChild(opt);
    }
    sel.appendChild(og);
  }
  if (team && team.active_challenge && allRows.some((r) => r.slug === team.active_challenge)) {
    sel.value = team.active_challenge;
  }
}

function updateChallengeDesc(slug) {
  const c = challengeBySlug[slug];
  const target = $("challenge-target");
  if (!target) return;
  if (!c) {
    target.textContent = "目标星：--";
    return;
  }
  const selEl = $("challenge-select");
  if (isGsSlug(slug)) {
    const g = gsAccess(slug) || {};
    target.textContent = `${slug} · ${orbitTitle("ground")} · ${g.name || ""} · ${gsStatusText(g)}`;
    if (selEl && [...selEl.options].some((o) => o.value === slug)) selEl.value = slug;
    return;
  }
  const echo = echoInfo(slug);
  target.textContent = `${c.slug} · ${orbitTitle(c.orbit)} · ${c.satellite_label || ""}`
    + (discoveredIds.has(slug) ? "" : " · 未识别")
    + (echo ? ` · 雷达回波，AOS T-${fmtSeconds(echo.aos_in_sec || 0)}` : "");
  if (selEl && selEl.value !== slug && [...selEl.options].some((o) => o.value === slug)) {
    selEl.value = slug;
  }
}

/* 登录成功后的统一收尾：写入会话、拉状态、把目标星摆出来 */
async function applySession(data, verb) {
  team = data;
  discoveredIds = new Set(data.discovered_ids || []);
  solvedSlugs = new Set();
  gsSolvedIds = new Set();
  accessInfo = null;
  autoProbed.clear();
  const tokenInput = $("team-token");
  if (tokenInput) tokenInput.value = data.token;
  applyUplinkCommand(data.nc_command);
  saveTeam(data, data.nc_command);
  renderSession();
  updateChallengeDesc(data.active_challenge);
  log(`${verb} · ${data.name}#${data.id} · 端口 ${data.proxy_port}`);
  await refreshState();
  await loadOrbitData();
  await refreshBus();
  const target = data.target_satellite_id || data.active_challenge;
  if (target) pickSatellite(target);
  updateBridgeStats();
  toast(`${verb}：${data.name} · 上行端口 ${data.proxy_port}`, "ok");
}

function authInputs() {
  return {
    name: $("team-name").value.trim(),
    password: $("team-pass").value,
  };
}

async function registerTeam() {
  const { name, password } = authInputs();
  if (name.length < 2) return toast("队伍代号至少 2 个字符", "warn");
  if (password.length < 4) return toast("口令至少 4 位", "warn");
  try {
    const data = await api("/api/register", {
      method: "POST", body: JSON.stringify({ name, password }),
    });
    $("team-pass").value = "";
    await applySession(data, "注册成功");
  } catch (e) {
    const msg = e.message === "callsign_taken"
      ? `代号 ${name} 已被占用，请更换代号或直接登录`
      : e.message === "password_too_short" ? "口令至少 4 位"
        : e.message === "callsign_too_short" ? "队伍代号至少 2 个字符"
          : `注册失败：${e.message}`;
    toast(msg, "bad");
  }
}

async function loginTeam() {
  const { name, password } = authInputs();
  if (!name) return toast("请输入队伍代号", "warn");
  if (!password) return toast("请输入口令", "warn");
  try {
    const data = await api("/api/login", {
      method: "POST", body: JSON.stringify({ name, password }),
    });
    $("team-pass").value = "";
    await applySession(data, "已登录");
  } catch (e) {
    toast(e.message === "bad_credentials" ? "代号或口令不正确" : `登录失败：${e.message}`, "bad");
    $("team-pass").select();
  }
}

/* 退出只清本机 token，成绩留在服务端 */
function logoutTeam(silent) {
  team = null;
  clearSavedTeam();
  discoveredIds = new Set();
  solvedSlugs = new Set();
  gsSolvedIds = new Set();
  accessInfo = null;
  backboneData = null;
  backboneSwitchSeen = null;
  updateBridgeStats();
  probeRoute = [];
  probeLinks = [];
  autoProbed.clear();
  selectedSlug = null;
  pendingSlug = null;
  ncCmd = "";
  const tokenInput = $("team-token");
  if (tokenInput) tokenInput.value = "";
  renderSession();
  renderChallengeOptions();
  renderSelectedCard();
  updateIntel();
  updateBridgeStats();
  updateLinkUI();
  if (document.body.dataset.view !== "welcome") setView("welcome");
  if (!silent) toast("已退出登录", "info");
  const name = $("team-name");
  if (name) name.focus();
}

async function setChallenge() {
  if (!team) return toast("先登录再选目标星", "warn");
  const slug = $("challenge-select").value;
  if (!slug) return toast("还没有识别出可锁定的卫星", "warn");
  try {
    await setChallengeTo(slug);
    toast(`已锁定 ${slug}`, "ok");
  } catch (e) { toast(`切换目标星失败：${e.message}`, "bad"); }
}

/* 载荷凭证上报：CTF 表单与演练版 CONSOLE 命令共用同一条 /api/submit 链路。
   服务端判分成功后 mark_payload() 会泄漏 comms 凭据，三舱才能往下打。 */
async function submitCredential(value, source = "FORM") {
  if (!team) return toast("先登录再操作", "warn");
  const flag = String(value || "").trim();
  if (!flag) return toast("凭证为空：给出从载荷舱取回的凭证", "warn");
  try {
    const data = await api("/api/submit", {
      method: "POST",
      body: JSON.stringify({
        token: team.token,
        flag,
        challenge: $("challenge-select").value || (team && team.active_challenge),
      }),
    });
    log(`[${source}] ${data.message}`);
    toast(data.message, data.correct ? "ok" : "bad");
    await refreshState();
  } catch (e) { log(`[${source}] 上报失败：${e.message}`); toast(`上报失败：${e.message}`, "bad"); }
}

async function submitFlag() {
  return submitCredential($("flag-input") ? $("flag-input").value : "", "FORM");
}

/* 演练版 CONSOLE：CRED <凭证> 接管载荷舱，HELP 列出可用命令。
   这里只做命令分发，真正判分在服务端，前端不预先校验凭证格式。 */
function runConsoleCommand() {
  const input = $("console-input");
  if (!input) return;
  const raw = (input.value || "").trim();
  input.value = "";
  if (!raw) return;
  log(`ORBIT> ${raw}`);
  const parts = raw.split(/\s+/);
  const cmd = parts[0].toUpperCase();
  if (cmd === "CRED" || cmd === "FLAG" || cmd === "SUBMIT") {
    return submitCredential(parts.slice(1).join(" "), "CONSOLE");
  }
  if (cmd === "HELP" || cmd === "?") {
    log("命令：CRED <凭证> 上报载荷舱凭证（接管三舱链路） · HELP 本帮助");
    return;
  }
  toast(`未知命令 ${cmd} · 输入 HELP 查看`, "warn");
}

async function resetChallenge() {
  if (!team) return toast("先登录再操作", "warn");
  try {
    const data = await api("/api/reset", {
      method: "POST",
      body: JSON.stringify({
        token: team.token,
        challenge: $("challenge-select").value || (team && team.active_challenge),
      }),
    });
    log(data.message);
    await refreshState();
  } catch (e) { log(`重置失败：${e.message}`); }
}

/* 占领判定：三条件逐项回执 + 保持时间 + 失守记录。
   这是服务端状态，不是前端动画；这里只负责把它读出来并显示。 */
let captureInfo = null;
let blueInfo = null;

function blueLabel() {
  const mode = (blueInfo && blueInfo.mode) || "--";
  const threat = (blueInfo && blueInfo.threat) || "--";
  const row = (blueInfo && blueInfo.rows || []).find((r) => r.sat_id === selectedSlug);
  const action = (row && row.last_action) || "--";
  return `BLUE ${mode} · ${threat} · ${action}`;
}

function captureCondition(id, ok, label) {
  const el = $(id);
  if (!el) return;
  el.textContent = label;
  el.style.color = ok ? "var(--green)" : "var(--amber)";
}

function renderCapture() {
  const badge = $("cap-state");
  if (!badge) return;
  const d = captureInfo;
  const c = (d && d.conditions) || {};
  const state = d ? d.state : "NOMINAL";
  const ready = !!c.ready;
  const att = String(c.attitude_state || "").toUpperCase();
  // 姿态状态要露出来：之前占位一律写 NOMINAL，DRIFT/TUMBLE 分不清，
  // 用户看到 θ=4.0° 却不知道为什么"后果"不亮（TUMBLE 才亮）。
  const phase = state === "CAPTURED" ? "CAPTURED"
    : state === "CONTENDING" ? "CONTENDING"
      : state === "LOST" ? "LOST"
        : ready ? "READY"
          : (att === "TUMBLE" || att === "DRIFT" || att === "LOST") ? att : "NOMINAL";
  badge.textContent = phase;
  badge.className = "cap-state" + (state === "CAPTURED" ? " on"
    : state === "LOST" ? " bad"
      : (state === "CONTENDING" || ready) ? " ready" : "");
  setMetric("cap-blue", blueLabel());

  captureCondition("cap-sustain", c.sustainable, c.sustainable ? "OK" : "NO");
  captureCondition("cap-exclusive", c.exclusive, c.exclusive ? "OK" : "NO");
  captureCondition("cap-effect", c.effect, c.effect ? "OK" : "NO");

  const row = (d && d.satellites || []).find((r) => r.sat_id === selectedSlug);
  const held = Number(row && row.held_seconds || 0);
  setMetric("cap-held", held >= 60 ? `${Math.floor(held / 60)}m${Math.round(held % 60)}s` : `${Math.round(held)}s`);
  setMetric("cap-points", String(Number(row && row.points || 0)));
  const lost = Number(d && d.lost_count || 0);
  setMetric("cap-lost", String(lost));

  const btn = $("btn-cap-claim");
  if (btn) {
    const blocked = !team || !selectedSlug || !ready || state === "CAPTURED";
    btn.disabled = !!blocked;
    btn.classList.toggle("is-off", !!blocked);
    btn.textContent = !team ? "先建立身份 →"
      : !selectedSlug ? "先选目标星 →"
        : state === "CAPTURED" ? "控制权保持中"
          : state === "CONTENDING" ? `窗口保持中 · T-${Math.ceil(Number(row && row.dwell_left || 0))}s`
            : ready ? "宣告控制 →" : "条件未满足";
  }
  const note = $("cap-note");
  if (note) {
    const flag = (v) => (v ? "1" : "0");
    const num = (v) => (Number.isFinite(Number(v)) ? Number(v).toFixed(1) : "--");
    const safe = c.safe_mode === undefined ? "--" : (c.safe_mode ? "ON" : "OFF");
    const tel = `S=${flag(c.sustainable)} E=${flag(c.exclusive)} F=${flag(c.effect)}`
      + ` · θ=${num(c.pointing_error_deg)}° · M=${num(c.link_margin_db)}dB · SAFE=${safe}`;
    let miss = "";
    if (!ready && state !== "CAPTURED" && state !== "CONTENDING") {
      if (!c.sustainable) miss = c.chain && c.chain.isolated
        ? " · 缺 全链：载荷桥已被蓝军摘除，等看门狗复位"
        : " · 缺 三舱全通(S=0)：P→C→A 必须同时在线";
      else if (!c.exclusive) miss = c.safe_mode ? " · 缺 排他：先关安全模式(safe off)" : " · 缺 排他：姿态未偏出标称锥";
      else if (!c.effect) miss = " · 缺 后果：状态要 TUMBLE 或余量<0";
    }
    note.textContent = (state === "CAPTURED" ? `CAPTURED · ${tel}`
      : state === "LOST" ? `LOST · ${tel}`
        : `${ready ? "READY" : phase} · ${tel}`) + miss;
  }
}

async function refreshCapture() {
  if (editionInfo && !editionInfo.features.capture) {
    captureInfo = null;
    renderCapture();
    return;
  }
  if (!team || !selectedSlug || isGsSlug(selectedSlug)) {
    captureInfo = null;
    renderCapture();
    return;
  }
  try {
    captureInfo = await api(`/api/capture?token=${encodeURIComponent(team.token)}&satellite=${encodeURIComponent(selectedSlug)}`);
    renderCapture();
  } catch (e) {
    /* 状态轮询失败保留上一帧，不打断攻击流程 */
  }
}

async function claimCapture() {
  if (!team) return toast("先建立身份再宣告控制", "warn");
  if (!selectedSlug) return toast("先在星图上锁定一颗卫星", "warn");
  if (isGsSlug(selectedSlug)) return toast("地面站直接提交 flag", "warn");
  const comms_key = ($("cap-comms").value || "").trim();
  const adcs_key = ($("cap-adcs").value || "").trim();
  if (!comms_key || !adcs_key) {
    return toast("需要重放 BUS 泄漏的通信凭据与姿控口令", "warn");
  }
  try {
    const d = await api("/api/capture/claim", {
      method: "POST",
      body: JSON.stringify({ token: team.token, satellite: selectedSlug, comms_key, adcs_key }),
    });
    toast(`CONTROLLING ${selectedSlug} · 保持 ${d.dwell_sec}s 后计入控制度`, "ok");
    log(`CONTROL CLAIM ${selectedSlug} · 三条件成立，进入保持窗口`);
  } catch (e) {
    const msg = String(e.message || "");
    const text = msg.includes("invalid_control_key") ? "凭据对不上当前会话：控制权已经丢了"
      : msg.includes("control_not_reproducible") ? "三舱没全通，载荷 → 通信 → 姿控要依次打穿"
        : msg.includes("operator_can_recover") ? "安全模式还开着，运营方能把星拉回来"
          : msg.includes("no_mission_effect") ? "链路余量与姿态都还正常，任务没有真的失效"
            : msg.includes("satellite_not_identified") ? "这颗星还没识别"
              : `宣告失败：${msg}`;
    toast(text, "bad");
    log(`CONTROL CLAIM 拒绝：${text}`);
  }
  await refreshCapture();
  await refreshState();
}

async function refreshState() {
  if (!team) {
    const box = $("challenge-progress");
    if (box && !box.children.length) {
      const row = document.createElement("div");
      row.className = "progress-row";
      row.textContent = "NO SESSION · NO TELEMETRY";
      box.appendChild(row);
    }
    return;
  }
  try {
    const data = await api(`/api/state?token=${encodeURIComponent(team.token)}`);
    applyEdition(data);
    const t = data.team;
    if (!challengeSwitchBusy) {
      team.active_challenge = t.active_challenge;
      team.score = t.score;
    }
    // 切题进行中时以本地刚锁定的目标为准，避免旧响应把界面拉回上一颗星。
    const activeSlug = challengeSwitchBusy ? team.active_challenge : t.active_challenge;
    // 上行地址由服务端跟着状态一起给：本地缓存丢了也不会让终端空着
    if (t.nc_command && t.nc_command !== ncCmd) {
      applyUplinkCommand(t.nc_command);
      saveTeam({ ...team, active_challenge: activeSlug }, t.nc_command);
    }
    setMetric("m-team", t.name);
    setMetric("m-score", String(t.score));
    renderSession();
    updateChallengeDesc(activeSlug);
    if (Array.isArray(data.discovered_ids)) discoveredIds = new Set(data.discovered_ids);
    if (data.access) applyAccess(data.access);
    blueInfo = data.blue || null;
    solvedSlugs = new Set((data.challenges || []).filter((c) => c.solved).map((c) => c.slug));
    renderChallengeOptions();
    refreshBus();

    const known = (data.challenges || []);
    const box = $("challenge-progress");
    box.innerHTML = "";
    for (const orbit of ["leo", "meo", "geo"]) {
      const rows = known.filter((c) => c.orbit === orbit);
      if (!rows.length) continue;
      const head = document.createElement("div");
      head.className = "plane-head";
      head.textContent = `${orbitTitle(orbit)} · ${rows.filter((c) => c.solved).length}/${rows.length} 已解出`;
      box.appendChild(head);
      for (const c of rows) {
        const row = document.createElement("div");
        row.className = "progress-row" + (c.solved ? " solved" : "");
        row.textContent = `${c.slug} · ${c.solved ? "已解出" : "未解出"} · ${c.score} 分`;
        box.appendChild(row);
      }
    }
    if (!known.length) {
      const row = document.createElement("div");
      row.className = "progress-row";
      row.textContent = "NO TARGETS · DISCOVERED 0";
      box.appendChild(row);
    }

    const events = $("events");
    events.innerHTML = "";
    (data.events || []).slice(0, 8).forEach((e) => {
      const div = document.createElement("div");
      div.textContent = `${fmtTime(e.ts)} ${e.type}: ${e.payload}`;
      events.appendChild(div);
    });
    updateLinkUI();
    renderSelectedCard();
    updateIntel();
    updateBridgeStats();
  } catch (e) {
    // token 失效（服务端重置过库）已经由 api() 统一处理并提示，这里只兜底。
    if (String(e.message).includes("invalid token")) handleAuthLost();
  }
}

async function loadTeacherSummary() {
  if (editionInfo && !editionInfo.features.teacher) return;
  try {
    const d = await api("/api/teacher/summary");
    const solved = Object.values(d.orbits || {}).reduce((a, o) => a + (o.solved || 0), 0);
    $("teacher-summary").textContent = `队伍 ${d.teams} · 题库 ${d.challenges} 题 · 解出 ${solved} 人次 · 过境切换 ${d.handovers} 次`;
  } catch (e) { /* ignore */ }
}

function on(id, type, fn) { const el = $(id); if (el) el.addEventListener(type, fn); }
on("btn-register", "click", registerTeam);
on("btn-login", "click", loginTeam);
on("btn-logout", "click", () => logoutTeam());
on("btn-sess-logout", "click", () => logoutTeam());
on("btn-sess-switch", "click", () => logoutTeam(true));
on("team-pass", "keydown", (e) => { if (e.key === "Enter") loginTeam(); });
on("team-name", "keydown", (e) => { if (e.key === "Enter") $("team-pass").focus(); });
on("btn-set-challenge", "click", setChallenge);
on("btn-submit", "click", submitFlag);
on("btn-reset", "click", resetChallenge);
on("edition-badge", "click", toggleEditionView);
on("btn-console-send", "click", runConsoleCommand);
on("console-input", "keydown", (e) => { if (e.key === "Enter") runConsoleCommand(); });
on("btn-cap-claim", "click", claimCapture);
on("orbit-select", "change", (e) => switchOrbit(e.target.value));
on("challenge-select", "change", (e) => updateChallengeDesc(e.target.value));
/* 任务面板里的 6 个地面站都可点选：选中后看目标卡片/攻击台，已解锁的再点一次进入。 */
const gsListEl = $("mp-gs-list");
if (gsListEl) {
  gsListEl.addEventListener("click", (e) => {
    const row = e.target.closest("[data-gs]");
    if (!row) return;
    const id = row.dataset.gs;
    const already = selectedSlug === id;
    const g = gsAccess(id);
    if (g && g.own) {
      // 入口站只做查看：显示它的直视范围，不进入攻击流程。
      pickSatellite(id, { fly: document.body.dataset.view === "welcome" });
      toast("GS-01 是入口站，无需攻击", "ok");
      return;
    }
    pickSatellite(id, { fly: document.body.dataset.view === "welcome" });
    if (already && g && g.accessible && team) engageSelected();
    else if (g && !g.accessible) toast(`${id} 尚未解锁：先攻破它视野内的卫星，或相邻地面站`, "warn");
  });
}

on("btn-enter-bridge", "click", () => {
  // 身份是进指挥中心的前提：没有 token 就什么都识别不出来，
  // 所以先把人按回登录面板，而不是让他进去看一张空星图。
  if (!team) {
    toast("先建立身份：填队伍代号与口令，之后换设备也能接着打", "warn");
    $("team-name").focus();
    return;
  }
  setView("bridge");
});
on("btn-back-bridge", "click", () => setView("has"));
on("btn-engage", "click", engageSelected);
on("sc-capture", "click", () => {
  if (!selectedSlug) return toast("先在星图上点选一颗卫星", "warn");
  engageSelected();
});
on("sc-close", "click", () => clearSelection());

function hitSatellite(screenX, screenY, list) {
  let best = null;
  let bestDist = 22;
  for (const p of list) {
    const d = Math.hypot(p.x - screenX, p.y - screenY);
    if (d < bestDist) { bestDist = d; best = p.id; }
  }
  return best;
}

canvas.addEventListener("pointerdown", (e) => {
  pointerDown = { x: e.clientX, y: e.clientY, t: performance.now() };
});
canvas.addEventListener("pointerup", (e) => {
  if (!pointerDown) return;
  const moved = Math.hypot(e.clientX - pointerDown.x, e.clientY - pointerDown.y);
  pointerDown = null;
  if (moved > 7) return;
  const inBridge = document.body.dataset.view === "bridge";
  const rect = canvas.getBoundingClientRect();
  const hit = hitSatellite(e.clientX - rect.left, e.clientY - rect.top, inBridge ? bridgeHits : satScreen);
  if (hit) {
    if (isGsSlug(hit)) { pickSatellite(hit, { fly: false }); return; }
    pickSatellite(hit, { fly: !inBridge });
    // 雷达回波星发不出探测包；已经识别过的星也不用再探一次。
    const echo = echoInfo(hit);
    if (echo) {
      if (!isKnownSat(hit)) {
        toast(`${hit} 只有雷达回波 · AOS T-${echo.aos_in_sec ? fmtSeconds(echo.aos_in_sec) : "--"}`, "warn");
      }
    } else {
      probeSatellite(hit, { quiet: isKnownSat(hit) });
    }
  } else if (inBridge && selectedSlug) {
    clearSelection();
  }
});

on("main-screen", "keydown", (e) => {
  if (e.key === "Enter" || e.key === " ") {
    e.preventDefault();
    engageSelected();
  }
});
document.querySelectorAll(".nav-tab").forEach((b) => {
  b.addEventListener("click", () => {
    if (b.dataset.view === "attack") { engageSelected(); return; }
    setView(b.dataset.view);
  });
});
on("btn-net-send", "click", runNetCommand);
on("net-input", "keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); runNetCommand(); }
});
window.addEventListener("resize", () => {
  resizeGlobe();
});
on("btn-copy-cmd", "click", async () => {
  if ($("btn-copy-cmd").disabled) return log("链路不通，没有可用的上行地址");
  const text = $("nc-command").textContent.trim();
  if (!text || text.startsWith("先建立") || text.startsWith("无上行")) {
    return log("还没有可用的上行地址");
  }
  try {
    await navigator.clipboard.writeText(text);
    log("连接命令已复制到剪贴板");
  } catch (e) {
    log(`复制失败，请手动选择命令：${text}`);
  }
});
on("btn-copy-ncat", "click", async () => {
  const text = ($("nc-command").textContent || "").trim();
  if (!/^nc\s/.test(text)) return log("当前命令不是 nc，直接复制原命令即可");
  const win = "ncat" + text.slice(2);
  try {
    await navigator.clipboard.writeText(win);
    log(`Windows 连接命令已复制：${win}`);
  } catch (e) {
    log(`复制失败，请手动输入：${win}`);
  }
});
const flagInputEl = $("flag-input");
if (flagInputEl) flagInputEl.addEventListener("keydown", (e) => {
  if (e.key === "Enter") submitFlag();
});

api("/api/challenges").then((list) => {
  challenges = list;
  challengeBySlug = Object.fromEntries(list.map((c) => [c.slug, c]));
  if (accessInfo) applyAccess(accessInfo);
  renderChallengeOptions();
  log(`已连接 ${list.length} 个卫星节点，先侦察再锁定目标`);
  const defaultSlug = (team && team.active_challenge) || metrics.challenge || "L01-01";
  $("challenge-select").value = defaultSlug;
  updateChallengeDesc(defaultSlug);
  applyDeepLink();
  updateBridgeStats();
}).catch(() => {});

/* 深链选中：?sat= 可以指向已解锁的卫星或敌方地面站。
   /api/challenges 先回来时地面站还没进 challengeBySlug，所以 applyAccess 落地后也会再试一次。 */
let deepLinkDone = false;
function applyDeepLink() {
  if (deepLinkDone) return;
  const deepLink = new URLSearchParams(location.search).get("sat");
  if (!deepLink) return;
  // 新绑定：?sat= 指向 HaaS 节点（G01 / L01-05 / GS-02 等），
  // 不再受旧 8 题 challengeBySlug 限制，统一从 /api/has/nodes 同源真值解析。
  if (!challengeBySlug[deepLink]) {
    (async () => {
      const data = HAS_NODES || await refreshHasNodes();
      if (deepLinkDone || !data || !data.items) return;
      const slug = nodeToHasSlug(deepLink);
      const item = slug ? hasNodeOf(slug) : null;
      if (!item || item.state === "OUT") return;
      deepLinkDone = true;
      selectedSlug = deepLink;
      setView("attack");
    })().catch(() => {});
    return;
  }
  deepLinkDone = true;
  const target = challengeBySlug[deepLink];
  const go = async () => {
    if (isGsSlug(deepLink)) {
      pickSatellite(deepLink);
      if (BOOT_HASH === "#attack" && !(gsAccess(deepLink) || {}).own) await engageSelected();
      return;
    }
    // 卫星深链也要走识别流程：先探测，再选中；#attack 才真正进攻击台。
    if (team && !isKnownSat(deepLink) && !echoInfo(deepLink)) {
      try { await probeSatellite(deepLink); } catch (e) { /* 打不通就只选中 */ }
    }
    pickSatellite(deepLink);
    if (document.body.dataset.view === "welcome") flyToSlug(deepLink);
    if (BOOT_HASH === "#attack") await engageSelected();
  };
  // 深链指向别的轨道时，等首轮加载落定再把那条链路切过来，参数才不会全是 --；
  // 地面站走本地控制专线，不切轨道。
  bootReady.then(() => {
    if (target.orbit && target.orbit !== "ground" && target.orbit !== activeOrbit) {
      switchOrbit(target.orbit).then(go).catch(go);
    } else {
      go();
    }
  });
}
const bootReady = loadOrbitData(true).catch(() => {});

/* 恢复上一次的队伍：刷新、切视图都不该丢掉 token */
const savedTeam = loadSavedTeam();
const deepSat = new URLSearchParams(location.search).get("sat");
if (savedTeam) {
  team = savedTeam;
  const tt = $("team-token");
  if (tt) tt.value = savedTeam.token;
  if (savedTeam.name) $("team-name").value = savedTeam.name;
  applyUplinkCommand(savedTeam.cmd);
  updateChallengeDesc(savedTeam.active_challenge);
  renderSession();
  bootReady.then(async () => {
    await loadOrbitData();
    await refreshState();
    await refreshBus();
    if (savedTeam.active_challenge && !deepSat) pickSatellite(savedTeam.active_challenge);
  });
} else {
  renderSession();
}

/* ---------------- 网络攻防（IP 层）：路由表 / shell / 遥测 ---------------- */

function escapeHtml(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => (
    {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]
  ));
}

const NET_STATUS = {
  DIRECT: "直连", RELAY: "中继", HARDENED: "硬边界", JAMMED: "压制",
  UNREACHABLE: "不可达", LOCAL: "本地",
};

function netToken() {
  return team ? `?token=${encodeURIComponent(team.token)}` : "";
}

async function refreshNetTopology() {
  try {
    const d = await api(`/api/net/topology${netToken()}`);
    const direct = $("net-count-direct"), relay = $("net-count-relay");
    const hard = $("net-count-hardened"), ts = $("net-ts");
    const jammed = $("net-count-jammed");
    if (direct) direct.textContent = d.tc ? d.tc.direct : "--";
    if (relay) relay.textContent = d.tc ? d.tc.relay : "--";
    if (hard) hard.textContent = d.tc ? d.tc.hardened : "--";
    if (jammed) {
      const n = d.tc && d.tc.jammed != null ? d.tc.jammed : (d.jammed_sats || []).length;
      jammed.textContent = n;
      jammed.className = n > 0 ? "is-jam" : "";
    }
    if (ts) ts.textContent = d.ts ? d.ts.slice(11, 19) : "--";
    const tbody = $("net-routes");
    if (!tbody || !Array.isArray(d.routes)) return;
    // 硬边界与地面节点排前面，卫星按状态排，让人一眼看到测控站不可攻。
    const order = {HARDENED: 0, JAMMED: 1, DIRECT: 2, RELAY: 3, LOCAL: 4, UNREACHABLE: 5};
    const rows = [...d.routes].sort((a, b) =>
      (order[a.status] ?? 9) - (order[b.status] ?? 9));
    tbody.innerHTML = rows.map((r) => {
      const st = NET_STATUS[r.status] || r.status;
      const degraded = r.degraded ? " title=\"链路异常：姿态偏差或 RF 压制\"" : "";
      const suffix = r.status === "JAMMED" ? " [RF压制]" : (r.degraded ? " [姿态异常]" : "");
      return `<tr${degraded}>
        <td>${escapeHtml(r.name || "")}</td>
        <td class="ip">${escapeHtml(r.ip)}</td>
        <td>${escapeHtml(r.segment || "")}</td>
        <td class="st-${r.status}">${st}${suffix}</td>
        <td>${r.hops}</td>
        <td>${Number(r.rtt_ms || 0).toFixed(1)} ms</td>
      </tr>`;
    }).join("");
  } catch (e) {
    const tbody = $("net-routes");
    if (tbody) tbody.innerHTML = `<tr><td colspan="6" class="net-empty">${escapeHtml(e.message || "加载失败")}</td></tr>`;
  }
}

function netLine(text, kind = "") {
  const box = $("net-log");
  if (!box) return;
  const el = document.createElement("div");
  el.className = `net-line ${kind}`;
  el.textContent = text;
  box.appendChild(el);
  while (box.childElementCount > 80) box.removeChild(box.firstChild);
  box.scrollTop = box.scrollHeight;
}

async function runNetCommand() {
  const input = $("net-input");
  if (!input) return;
  const command = input.value.trim();
  if (!command) return;
  input.value = "";
  netLine(`NET> ${command}`, "echo");
  try {
    const d = await api("/api/net/shell", {
      method: "POST",
      body: JSON.stringify({ token: team ? team.token : null, command }),
    });
    (d.lines || []).forEach((line) => netLine(line));
  } catch (e) {
    netLine(`错误：${e.message}`, "warn");
  }
}

async function refreshNetTelemetry() {
  try {
    const sat = (team && team.active_challenge) ? team.active_challenge : "L01-01";
    const tokenPart = team ? `&token=${encodeURIComponent(team.token)}` : "";
    const d = await api(`/api/net/telemetry?sat=${encodeURIComponent(sat)}${tokenPart}`);
    const f = d.frame || {};
    const el = $("net-tm-frame");
    if (!el) return;
    const fields = f.fields || {};
    el.innerHTML = [
      `SYNC  ${f.sync || "--"}   APID 0x${Number(f.apid || 0).toString(16).padStart(2, "0")}   SEQ ${f.seq ?? "--"}`,
      `SAT   ${escapeHtml(fields.satellite || "--")}   STATE ${escapeHtml(fields.attitude_state || "--")}`,
      `POINT ${Number(fields.pointing_error_deg || 0).toFixed(2)}°   MARGIN ${Number(fields.link_margin_db || 0).toFixed(1)} dB   EL ${Number(fields.elevation_deg || 0).toFixed(1)}°`,
      `ACCESS ${f.access || "READ_ONLY"} · ${escapeHtml(d.note || "")}`,
    ].map((x) => escapeHtml(x)).join("<br>");
  } catch (e) { /* 遥测不可用时保留上一帧 */ }
}

/* ---------------- 无线对抗（RF / GNSS）：干扰链路预算 + 星历欺骗 ---------------- */

function rfSetClass(el, cls) {
  if (!el) return;
  el.classList.remove("is-jam", "is-warn", "is-ok");
  if (cls) el.classList.add(cls);
}

function renderRf(d) {
  if (!d || !d.ok) return;
  const a = d.assessment;
  const jsEl = $("rf-js"), verdictEl = $("rf-verdict");
  const stateEl = $("rf-gnss-state"), errEl = $("rf-pos-err");
  if (jsEl) {
    jsEl.textContent = a ? `${Number(a.js_db).toFixed(1)} dB` : "--";
    rfSetClass(jsEl, a ? (a.suppressed ? "is-jam" : "is-warn") : "");
  }
  if (verdictEl) {
    verdictEl.textContent = a ? a.verdict : "--";
    rfSetClass(verdictEl, a && a.suppressed ? "is-jam" : "");
  }
  const g = d.gnss || {};
  if (stateEl) {
    stateEl.textContent = g.state || "--";
    rfSetClass(stateEl, g.state === "LOCKED" ? "is-ok"
      : (g.state === "SPOOFED" ? "is-warn" : (g.state === "JAMMED" ? "is-jam" : "")));
  }
  if (errEl) {
    errEl.textContent = g.error ? `${Number(g.error.total_m).toFixed(1)} m` : "无解";
    rfSetClass(errEl, !g.error ? "is-jam" : (Number(g.error.total_m) > 1 ? "is-warn" : "is-ok"));
  }

  // 目标星下拉：保留用户选择，首次优先本队当前题星
  const sel = $("rf-target");
  if (sel && Array.isArray(d.sats)) {
    const prev = sel.value || (team && team.active_challenge) || "";
    sel.innerHTML = d.sats.map((s) => `<option value="${escapeHtml(s.id)}">${escapeHtml(s.id)} · ${escapeHtml((s.orbit || "").toUpperCase())} · EL ${Number(s.elevation_deg || 0).toFixed(0)}°${s.jammed ? " · JAMMED" : ""}</option>`).join("");
    if (prev && d.sats.some((s) => s.id === prev)) sel.value = prev;
  }

  const jamOut = $("rf-jam-readout");
  const jam = d.jammer;
  const jamTag = $("rf-jam-tag");
  if (jamOut) {
    if (!jam) {
      jamOut.textContent = "干扰机待机。设定 EIRP 与坐标后点「开启干扰」。";
      rfSetClass(jamOut, "");
      if (jamTag) jamTag.textContent = "LINK BUDGET";
    } else if (a) {
      jamOut.textContent = [
        `频段      ${String(jam.band).toUpperCase()} · 目标 ${a.target_label || a.target} (${a.target})`,
        `干扰 EIRP ${Number(a.eirp_dbw).toFixed(1)} dBW → 斜距 ${Number(a.distance_km).toFixed(1)} km · FSPL ${Number(a.fspl_db).toFixed(1)} dB · 到达 ${Number(a.jam_rx_dbw).toFixed(1)} dBW`,
        `受害信号  EIRP ${Number(a.signal_eirp_dbw).toFixed(1)} dBW → 斜距 ${Number(a.signal_distance_km).toFixed(1)} km · FSPL ${Number(a.signal_fspl_db).toFixed(1)} dB · 到达 ${Number(a.signal_rx_dbw).toFixed(1)} dBW`,
        `干信比 J/S ${Number(a.js_db) >= 0 ? "+" : ""}${Number(a.js_db).toFixed(2)} dB（门限 +${Number(a.threshold_db).toFixed(1)} dB · 裕度 ${Number(a.margin_db) >= 0 ? "+" : ""}${Number(a.margin_db).toFixed(2)} dB）`,
        `判定      ${a.verdict}${a.suppressed ? " · 目标星 IP 路由已判 JAMMED" : ""}`,
      ].join("\n");
      rfSetClass(jamOut, a.suppressed ? "is-jam" : "is-warn");
      if (jamTag) jamTag.textContent = a.suppressed ? "SUPPRESSED" : "BELOW THRESHOLD";
    } else if (jam.band === "l1" && g.jamming) {
      const j = g.jamming;
      jamOut.textContent = [
        `频段      L1 · 目标 导航接收机（${Number(g.receiver.lat).toFixed(2)}°, ${Number(g.receiver.lon).toFixed(2)}°）`,
        `干扰 EIRP ${Number(j.eirp_dbw).toFixed(1)} dBW → 距接收机 ${Number(j.distance_km).toFixed(2)} km · FSPL ${Number(j.fspl_db).toFixed(1)} dB`,
        `到达电平  ${Number(j.jam_rx_dbw).toFixed(1)} dBW vs L1 信号 ${Number(j.signal_rx_dbw).toFixed(1)} dBW`,
        `干信比 J/S ${Number(j.js_db) >= 0 ? "+" : ""}${Number(j.js_db).toFixed(1)} dB（门限 +${Number(j.threshold_db).toFixed(1)} dB）`,
        `判定      ${j.verdict}${j.suppressed ? " · GNSS 失锁 JAMMED" : ""}`,
      ].join("\n");
      rfSetClass(jamOut, j.suppressed ? "is-jam" : "is-warn");
      if (jamTag) jamTag.textContent = j.suppressed ? "GNSS JAMMED" : "BELOW THRESHOLD";
    } else {
      jamOut.textContent = `干扰机已开启：${String(jam.band).toUpperCase()} · EIRP ${jam.eirp_dbw} dBW @ (${jam.lat}, ${jam.lon})`;
      rfSetClass(jamOut, "is-warn");
    }
  }

  const gOut = $("rf-gnss-readout"), gTag = $("rf-gnss-tag");
  if (gOut) {
    const rec = g.receiver || {};
    const rep = g.reported, err = g.error;
    const lines = [
      `接收机真值  ${Number(rec.lat || 0).toFixed(4)}°, ${Number(rec.lon || 0).toFixed(4)}° · 可见星 ${g.visible_count} 颗${g.dop ? ` · PDOP ${g.dop.pdop}` : ""}`,
      rep ? `解算报告值  ${Number(rep.lat).toFixed(6)}°, ${Number(rep.lon).toFixed(6)}°` : "解算报告值  无解（信号失锁）",
      err ? `定位误差    北 ${Number(err.north_m).toFixed(1)} m · 东 ${Number(err.east_m).toFixed(1)} m · 天 ${Number(err.up_m).toFixed(1)} m · 总 ${Number(err.total_m).toFixed(1)} m` : "定位误差    --",
      `接收机钟差  ${Number(g.clock_bias_m || 0).toFixed(1)} m`,
    ];
    if (g.spoof) lines.push(`注入偏移    北 ${g.spoof.north_km} km · 东 ${g.spoof.east_km} km · 天 ${g.spoof.up_km} km · 钟偏 ${g.spoof.clock_bias_us} μs`);
    gOut.textContent = lines.join("\n");
    rfSetClass(gOut, g.state === "LOCKED" ? "is-ok" : (g.state === "SPOOFED" ? "is-warn" : "is-jam"));
    if (gTag) {
      gTag.textContent = g.state || "--";
      gTag.style.color = g.state === "LOCKED" ? "" : (g.state === "SPOOFED" ? "var(--amber)" : "var(--red)");
    }
  }
  const birdsEl = $("rf-birds");
  if (birdsEl && Array.isArray(g.birds)) {
    birdsEl.innerHTML = g.birds.map((b) => `
      <div class="rf-bird is-used">
        <b>${escapeHtml(b.id)}</b>
        <span>EL ${Number(b.elev_deg).toFixed(1)}°</span>
        <span>R ${Number(b.range_km).toFixed(0)} km</span>
      </div>`).join("") || `<span class="tm-note">此刻没有仰角超过 5° 的可见星</span>`;
  }
}

async function refreshRfStatus() {
  try {
    const d = await api(`/api/rf/status${netToken()}`);
    renderRf(d);
  } catch (e) { /* 保留上一帧 */ }
}

async function rfPost(path, payload) {
  try {
    const d = await api(path, { method: "POST", body: JSON.stringify({ token: team ? team.token : null, ...payload }) });
    renderRf(d);
  } catch (e) {
    const out = $("rf-jam-readout");
    if (out) { out.textContent = `错误：${e.message || "请求失败"}`; rfSetClass(out, "is-jam"); }
  }
}

function rfNum(id, fallback) {
  const el = $(id);
  const v = el ? Number(el.value) : NaN;
  return Number.isFinite(v) ? v : fallback;
}

function bindRf() {
  const on = $("btn-rf-jam-on"), off = $("btn-rf-jam-off");
  if (on) on.addEventListener("click", () => {
    const band = ($("rf-band") && $("rf-band").value) || "sband";
    rfPost("/api/rf/jam", {
      action: "on", band,
      target: ($("rf-target") && $("rf-target").value) || null,
      eirp_dbw: rfNum("rf-eirp", 62),
      lat: rfNum("rf-lat", 34.34),
      lon: rfNum("rf-lon", 108.94),
    });
    refreshNetTopology();
  });
  if (off) off.addEventListener("click", () => {
    rfPost("/api/rf/jam", { action: "off" });
    refreshNetTopology();
  });
  const son = $("btn-rf-spoof-on"), soff = $("btn-rf-spoof-off");
  if (son) son.addEventListener("click", () => rfPost("/api/rf/spoof", {
    action: "on",
    north_km: rfNum("rf-spoof-n", 0),
    east_km: rfNum("rf-spoof-e", 0),
    up_km: rfNum("rf-spoof-u", 0),
    clock_bias_us: rfNum("rf-spoof-c", 0),
  }));
  if (soff) soff.addEventListener("click", () => rfPost("/api/rf/spoof", { action: "off" }));
}
bindRf();

connectWS();
// 形态必须在首轮轮询前落定，否则 CTF 版会先闪一下占领面板再被隐藏。
api("/api/health").then(applyEdition).catch(() => {});
loadTeacherSummary();
setInterval(refreshState, 8000);
setInterval(refreshCapture, 2000);
setInterval(refreshBus, 5000);
setInterval(refreshUniverse, 3000);
/* 网络攻防视图：仅在该视图可见时轮询，避免无谓开销 */
setInterval(() => { if (document.body.dataset.view === "net") refreshNetTopology(); }, 4000);
setInterval(() => { if (document.body.dataset.view === "net") refreshNetTelemetry(); }, 6000);
setInterval(() => { if (document.body.dataset.view === "rf") refreshRfStatus(); }, 4000);
setInterval(loadTeacherSummary, 15000);
/* 直连窗口：5 秒问一次服务端（服务端按轨道缓存），1 秒本地跳数 */
setInterval(refreshContact, 5000);
setInterval(renderContactTimer, 1000);
setInterval(refreshHasNodes, 4000);
setInterval(() => { if (document.body.dataset.view === "attack") renderAttackView(); }, 1000);
setInterval(() => api(`/api/track?orbit=${activeOrbit}`).then((d) => {
  track = d.track || [];
  updateTrackLine();
}).catch(() => {}), 60000);
/* 深链：等首帧取景完成后再推镜头，避免被 frameOrbit 覆盖 */
function flyToSlug(slug) {
  if (!slug) return;
  if (framed && satScenePosition(slug)) {
    pickSatellite(slug, { fly: true });
    return;
  }
  pendingFlySlug = slug;
  setTimeout(() => {
    if (pendingFlySlug === slug && framed && satScenePosition(slug)) {
      pendingFlySlug = null;
      pickSatellite(slug, { fly: true });
    }
  }, 3200);
}

animate();
const initialView = ["has", "bridge", "attack"].includes(location.hash.slice(1)) ? location.hash.slice(1) : "welcome";
setView(initialView);
// 同标签页内改 hash（或深链跳转）时同步切换视图；replaceState 不会再次触发 hashchange
window.addEventListener("hashchange", () => {
  const h = location.hash.slice(1);
  if (["welcome", "has", "bridge", "attack"].includes(h) && document.body.dataset.view !== h) setView(h);
});
updateBridgeStats();
setInterval(() => {
  const el = $("bridge-clock");
  if (el) el.textContent = new Date().toLocaleTimeString("zh-CN", { hour12: false });
}, 1000);
log("链路已建立");
