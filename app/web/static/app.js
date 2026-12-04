"use strict";
// Giao diện web Agent Tạo Video. Mọi dữ liệu hiển thị đều lấy từ máy chủ local; không có dữ liệu mẫu.

const TOKEN = document.querySelector('meta[name="app-token"]').content;
const view = document.getElementById("view");
const state = { tab: "overview", jobId: null, dirty: false, timer: null, sourceSearch: "", sourceCategory: "",
  keep: {}, jobLive: false, draftFiles: {}, prodFilter: "all" };
// Mở lại đúng công việc sau khi tải lại trang (#job=<mã>). Tiến độ luôn đọc lại từ máy chủ.
(() => {
  const m = /^#job=([A-Za-z0-9_\-]+)$/.exec(location.hash || "");
  if (m) { state.jobId = m[1]; state.tab = "jobs"; }
})();
function syncHash() {
  const want = state.tab === "jobs" && state.jobId ? `#job=${state.jobId}` : "";
  if ((location.hash || "") !== want) history.replaceState(null, "", want || location.pathname + location.search);
}

const STATUS_TEXT = {
  QUEUED: "Đang chờ", RUNNING: "Đang chạy", DONE: "Xong", FAILED: "Lỗi", NEEDS_USER: "Cần anh xem",
  CANCELLED: "Đã hủy", INTERRUPTED: "Bị gián đoạn",
  PREPARED: "Đã chuẩn bị", SUBMITTING: "Đang bấm tạo", SUBMITTED: "Đã gửi", GENERATING: "Flow đang tạo",
  READY: "Flow đã xong", DOWNLOADED: "Đã tải về", VERIFIED: "Đạt kiểm tra", QC_FAILED: "Không đạt kiểm tra",
  UNKNOWN: "Không rõ đã gửi chưa", ABORTED_BEFORE_SUBMIT: "Dừng trước khi gửi", REJECTED: "Đã bỏ",
  FAILED_SUBMIT: "Gửi lỗi",
};
const KIND_TEXT = { flow_login: "Đăng nhập Flow", flow_check: "Kiểm tra (không tốn credit)",
  flow_generate: "Tạo clip (tốn credit)", flow_resume: "Tiếp tục/tải clip đã gửi",
  flow_sync_options: "Đồng bộ lựa chọn từ Flow (không tạo)", flow_config_check: "Kiểm tra cấu hình trên Flow (không tạo)" };

// ---------- tiện ích ----------
function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function tag(status) {
  const cls = ["DONE", "VERIFIED", "LOGGED_IN"].includes(status) ? "ok"
    : ["FAILED", "QC_FAILED", "UNKNOWN", "FAILED_SUBMIT", "INTERRUPTED"].includes(status) ? "bad"
    : ["NEEDS_USER", "NEEDS_LOGIN", "PAUSED", "SUBMITTING"].includes(status) ? "warn" : "";
  return `<span class="tag ${cls}">${esc(STATUS_TEXT[status] || status)}</span>`;
}
// Trạng thái của công việc (khác trạng thái lần tạo/tác vụ, ví dụ READY, REJECTED).
const JOB_STATUS_TEXT = {
  DRAFT: "Nháp", READY: "Đang chờ chạy", RUNNING: "Đang chạy", PAUSED: "Đã tạm dừng", NEEDS_USER: "Cần can thiệp",
  REVIEW: "Chờ anh duyệt", APPROVED: "Đã duyệt", REJECTED: "Đã loại", COMPLETED: "Hoàn tất", FAILED: "Lỗi", CANCELLED: "Đã hủy",
};
function jobTag(status, progressLabel) {
  const cls = ["APPROVED", "COMPLETED"].includes(status) ? "ok"
    : ["FAILED", "REJECTED"].includes(status) ? "bad"
    : ["NEEDS_USER", "PAUSED", "REVIEW"].includes(status) ? "warn" : "";
  const text = status === "RUNNING" && progressLabel ? progressLabel : (JOB_STATUS_TEXT[status] || STATUS_TEXT[status] || status);
  return `<span class="tag ${cls}">${esc(text)}</span>`;
}
function stageText(it) {
  const st = it.stage || "";
  return st && st !== (JOB_STATUS_TEXT[it.status] || "") ? st : "";
}
function when(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return isNaN(d) ? esc(iso) : d.toLocaleString("vi-VN");
}
function size(bytes) {
  if (bytes == null) return "—";
  const units = ["B", "KB", "MB", "GB"]; let i = 0, n = bytes;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(i ? 1 : 0)} ${units[i]}`;
}
function toast(message, bad = false) {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.className = "toast" + (bad ? " bad" : "");
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.add("hidden"), bad ? 9000 : 4000);
}
async function api(method, path, body, raw) {
  const opts = { method, headers: {} };
  if (method !== "GET") opts.headers["X-App-Token"] = TOKEN;
  if (raw) { opts.body = raw; opts.headers["Content-Type"] = "application/octet-stream"; }
  else if (body !== undefined) { opts.body = JSON.stringify(body); opts.headers["Content-Type"] = "application/json"; }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch (_) { /* không phải JSON */ }
  if (!res.ok) throw new Error(errText(data, res.status));
  return data;
}
function errText(data, status) {
  let detail = data && (data.detail ?? data.message ?? data.error);
  if (Array.isArray(detail)) detail = detail.map(d => `${(d.loc || []).slice(1).join(".")}: ${d.msg}`).join("; ");
  else if (detail && typeof detail === "object") detail = detail.message || JSON.stringify(detail);
  return detail || `Lỗi ${status}`;
}
// Tải file lên POST /api/uploads (trường "file") với tiến độ thật của trình duyệt.
function uploadFile(file, onProgress, url = "/api/uploads") {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.setRequestHeader("X-App-Token", TOKEN);
    xhr.upload.onprogress = e => { if (e.lengthComputable && onProgress) onProgress(e.loaded, e.total); };
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch (_) { /* không phải JSON */ }
      if (xhr.status >= 200 && xhr.status < 300 && data && data.file_id) resolve(data);
      else reject(new Error(xhr.status >= 200 && xhr.status < 300 ? "Máy chủ không trả về mã file." : errText(data, xhr.status)));
    };
    xhr.onerror = () => reject(new Error("Mất kết nối khi tải file lên."));
    xhr.onabort = () => reject(new Error("Đã hủy tải file lên."));
    const fd = new FormData();
    fd.append("file", file);
    xhr.send(fd);
  });
}
// Tiêu đề trang ở đầu vùng nội dung (đổi theo tab).
const PAGE_HEAD = {
  overview: ["Tổng quan", "Trạng thái hệ thống và sản xuất"],
  jobs: ["Sản xuất video", "Theo dõi tiến độ, xem và duyệt video đã tạo"],
  sources: ["Nguồn video", "Google Sheet · tab “Trang tính1” (chỉ đọc)"],
  prompts: ["Prompt mẫu", "Nạp quy tắc và prompt mẫu để AI học theo khi viết kịch bản"],
  voices: ["Giọng nói", "Hồ sơ giọng cá nhân để đọc kịch bản video"],
  schedule: ["Lịch tự động","Tự tạo công việc theo giờ · luôn dừng ở bước Chờ duyệt"],
  queue: ["Hàng đợi", "Mỗi lúc chỉ một tác vụ điều khiển Flow"],
  settings: ["Cài đặt", "Cấu hình tạo video và thư mục dữ liệu"],
};
function setPageHead() {
  const [title, sub] = state.tab === "jobs" && state.jobId ? ["Chi tiết video", ""] : (PAGE_HEAD[state.tab] || ["", ""]);
  document.getElementById("pageTitle").textContent = title;
  document.getElementById("pageSub").textContent = sub;
  document.title = title ? `${title} · Agent Tạo Video` : "Agent Tạo Video";
}
// Trạng thái đăng nhập Flow → [màu, chữ]. Trạng thái lạ thì hiện nguyên văn.
const LOGIN_TEXT = { LOGGED_IN: ["ok", "Đã đăng nhập"], NEEDS_LOGIN: ["warn", "Cần đăng nhập"],
  LOGIN_REQUIRED: ["warn", "Cần đăng nhập"], LOGIN_BLOCKED_BY_GOOGLE: ["bad", "Google chặn"],
  PLAIN_WINDOW_OPEN: ["warn", "Đang mở cửa sổ đăng nhập"] };
function loginInfo(st) { return LOGIN_TEXT[st] || ["warn", st || "Chưa rõ"]; }
// Số video cần anh xem (chờ duyệt + cần can thiệp) trên mục “Sản xuất video”.
function setNavBadge(counts) {
  const el = document.getElementById("navBadge");
  if (!el || !counts) return;
  const n = (counts.review || 0) + (counts.intervention || 0);
  el.textContent = n > 99 ? "99+" : String(n);
  el.title = `${counts.review || 0} chờ duyệt · ${counts.intervention || 0} cần can thiệp`;
  el.classList.toggle("hidden", !n);
}
function renderSideStatus(s) {
  const el = document.getElementById("sideStatus");
  if (!el) return;
  let html;
  if (!s) html = '<div class="ss-item"><span class="sdot bad"></span>Ứng dụng<b>Mất kết nối</b></div>';
  else {
    const [lc, lt] = loginInfo(s.login && s.login.state);
    const paused = !!s.queue.paused, w = s.worker || {};
    html = `<div class="ss-item"><span class="sdot ${lc}"></span>Google Flow<b>${esc(lt)}</b></div>
      <div class="ss-item"><span class="sdot ${paused ? "warn" : w.alive ? "ok" : "bad"}"></span>Tự động
        <b>${paused ? "Tạm dừng" : w.alive ? "Đang bật" : "Bộ xử lý dừng"}</b></div>
      ${paused && s.queue.reason ? `<div class="ss-task">${esc(s.queue.reason)}</div>` : ""}
      ${w.current_task ? `<div class="ss-task">Đang làm: ${esc(w.current_task)}</div>` : ""}
      <button type="button" class="btn" data-queue="${paused ? "resume" : "pause"}">${paused ? "Bật lại tự động" : "Tạm dừng tự động"}</button>`;
  }
  if (el._html !== html) { el._html = html; el.innerHTML = html; }
}
function goJob(jobId) {
  state.jobId = jobId; state.tab = "jobs"; state.dirty = false;
  document.querySelectorAll("#tabs button").forEach(x => x.classList.toggle("active", x.dataset.tab === "jobs"));
  return render();
}
function goTab(tab) {
  state.tab = tab; state.dirty = false;
  document.querySelectorAll("#tabs button").forEach(x => x.classList.toggle("active", x.dataset.tab === tab));
  return render();
}
// Giữ trạng thái mở/đóng của các <details data-keep> qua các lần vẽ lại.
function keepOpen(key, dflt = false) { return (state.keep[key] ?? dflt) ? "open" : ""; }
function bindKeep(root) {
  root.querySelectorAll("details[data-keep]").forEach(dt => listen(dt, "toggle", () => { state.keep[dt.dataset.keep] = dt.open; }, "keep"));
}
// Gắn sự kiện thay cho addEventListener: phần tử được giữ lại qua lần vẽ lại sẽ không bị gắn trùng nhiều lần.
function listen(node, type, fn, key = type) {
  const slot = "_ev_" + key;
  if (node[slot]) node.removeEventListener(node[slot].type, node[slot].fn);
  node[slot] = { type, fn };
  node.addEventListener(type, fn);
}

// ---------- vẽ lại không giật ----------
// Khi làm mới cùng một trang, chỉ sửa những chỗ khác (giữ nguyên phần tử, ảnh, video, vị trí cuộn, mục đang mở)
// thay vì xoá hết rồi vẽ lại. Đổi trang khác thì vẽ mới hoàn toàn.
const FORM_TAGS = new Set(["INPUT", "TEXTAREA", "SELECT"]);
function setHTML(el, html) {
  if (!el) return;
  if (!state.morph || !el.firstChild) { el.innerHTML = html; return; }
  const tpl = document.createElement("template");
  tpl.innerHTML = html;
  morphChildren(el, tpl.content);
}
function sameNode(a, b) {
  if (a.nodeType !== b.nodeType || a.nodeName !== b.nodeName) return false;
  return a.nodeType !== 1 || (a.id || "") === (b.id || "");
}
function morphChildren(from, to) {
  let a = from.firstChild, b = to.firstChild;
  while (b) {
    const nextB = b.nextSibling;
    if (!a) { from.appendChild(b); b = nextB; continue; }
    const nextA = a.nextSibling;
    if (!sameNode(a, b)) from.replaceChild(b, a);
    else if (a.nodeType === 1) morphEl(a, b);
    else if (a.nodeValue !== b.nodeValue) a.nodeValue = b.nodeValue;
    a = nextA; b = nextB;
  }
  while (a) { const n = a.nextSibling; from.removeChild(a); a = n; }
}
function morphEl(a, b) {
  const formy = FORM_TAGS.has(a.tagName) || a.querySelector("input, textarea, select");
  if (!formy && a.isEqualNode(b)) return;
  // Vùng do JS tự quản (ô tải file đang tải, đã có file…): giữ nguyên nếu vẫn là cùng một vùng.
  const own = a.getAttribute("data-keep-dom");
  if (own && own === b.getAttribute("data-keep-dom")) return;
  const isDetails = a.tagName === "DETAILS";   // mở/đóng là do anh bấm, không đổi theo lần làm mới
  const oldCls = [...a.classList];
  for (const { name, value } of [...b.attributes]) {
    if (!(isDetails && name === "open") && a.getAttribute(name) !== value) a.setAttribute(name, value);
  }
  for (const { name } of [...a.attributes]) {
    if (!(isDetails && name === "open") && !b.hasAttribute(name)) a.removeAttribute(name);
  }
  const keepCls = b.getAttribute("data-keep-class");
  if (keepCls) keepCls.split(/\s+/).forEach(c => { if (oldCls.includes(c)) a.classList.add(c); });
  // Ô được điền sau (data-fill): giữ nội dung cũ, hàm điền sẽ cập nhật tiếp → không nháy “Đang tải…”.
  const fill = a.getAttribute("data-fill");
  if (!(fill && fill === b.getAttribute("data-fill"))) morphChildren(a, b);
  if (a === document.activeElement) return;
  if (a.tagName === "INPUT") {
    if (a.type === "checkbox" || a.type === "radio") a.checked = b.hasAttribute("checked");
    else if (a.type !== "file") a.value = b.getAttribute("value") ?? "";
  } else if (a.tagName === "TEXTAREA") a.value = b.textContent;
  else if (a.tagName === "SELECT") {
    const o = [...a.options].find(x => x.hasAttribute("selected")) || a.options[0];
    if (o) a.value = o.value;
  }
}
function plain(v) {
  if (v == null || v === "") return "";
  if (Array.isArray(v)) return v.map(plain).filter(Boolean).join("; ");
  // Ý phân tích có dẫn chứng: {text, evidence, supported} → chỉ hiện câu chữ; dẫn chứng đã có dòng riêng.
  if (typeof v === "object" && typeof v.text === "string") return v.text;
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}
function jsonDetails(value, title = "Dữ liệu gốc (JSON)") {
  let text;
  try { text = JSON.stringify(value, null, 2); } catch (_) { text = String(value); }
  return `<details><summary>${esc(title)}</summary><pre class="log">${esc(text)}</pre></details>`;
}
async function act(fn, okMessage) {
  if (state.acting) { toast("Đang xử lý thao tác trước, chờ một chút rồi bấm lại.", true); return null; }
  state.acting = true;
  document.body.classList.add("acting");
  try {
    const out = await fn();
    if (okMessage) toast(typeof okMessage === "function" ? okMessage(out) : okMessage);
    state.dirty = false;
    await render();
    return out;
  } catch (e) { toast(e.message, true); return null; }
  finally { state.acting = false; document.body.classList.remove("acting"); }
}

// ---------- điều hướng ----------
document.getElementById("tabs").addEventListener("click", e => {
  const b = e.target.closest("button[data-tab]");
  if (!b) return;
  state.tab = b.dataset.tab; state.dirty = false;
  if (state.tab === "jobs") state.jobId = null;   // bấm tab “Công việc” → về bảng Mục sản xuất video
  document.querySelectorAll("#tabs button").forEach(x => x.classList.toggle("active", x === b));
  render();
});
view.addEventListener("input", () => { state.dirty = true; });
// Nút bật/tạm dừng tự động duy nhất (ở thanh bên).
document.getElementById("sideStatus").addEventListener("click", async e => {
  const b = e.target.closest("button[data-queue]");
  if (!b) return;
  if (b.dataset.queue === "resume") await act(() => api("POST", "/api/queue/resume"), "Đã bật lại tự động.");
  else await act(() => api("POST", "/api/queue/pause", { reason: "Anh tạm dừng tự động" }),
    "Đã tạm dừng tự động. Bước đang chạy (nếu có) sẽ làm xong rồi dừng.");
  refreshBanner();
});
(document.getElementById("btnNewVideo") || { addEventListener() {} }).addEventListener("click", () => openProduction({}));

// Mỗi lúc chỉ vẽ một lần; yêu cầu đến trong lúc đang vẽ được gộp thành một lần vẽ tiếp theo.
let renderBusy = null, renderAgain = false;
function render() {
  if (renderBusy) { renderAgain = true; return renderBusy; }
  renderBusy = (async () => {
    do { renderAgain = false; await renderOnce(); } while (renderAgain);
  })().finally(() => { renderBusy = null; });
  return renderBusy;
}
async function renderOnce() {
  const page = state.tab + ":" + (state.tab === "jobs" ? (state.jobId || "") : "");
  state.morph = page === state.lastPage;   // cùng trang → chỉ sửa chỗ khác; đổi trang → vẽ mới
  state.lastPage = page;
  syncHash();
  document.querySelectorAll("#tabs button").forEach(x => x.classList.toggle("active", x.dataset.tab === state.tab));
  setPageHead();
  try {
    if (state.tab === "overview") await renderOverview();
    else if (state.tab === "jobs") await renderJobs();
    else if (state.tab === "sources") await renderSources();
    else if (state.tab === "queue") await renderQueue();
    else if (state.tab === "schedule") await renderSchedule();
    else if (state.tab === "prompts") await renderPrompts();
    else if (state.tab === "voices") await renderVoices();
    else if (state.tab === "settings") await renderSettings();
  } catch (e) {
    state.lastPage = null;
    view.innerHTML = `<div class="note bad">Không tải được dữ liệu: ${esc(e.message)}</div>`;
  } finally { state.morph = false; }
}
async function refreshBanner() {
  const el = document.getElementById("banner");
  try {
    const s = await api("GET", "/api/status");
    const parts = [];
    if (s.shutting_down) parts.push("Ứng dụng đang tắt an toàn.");
    if (s.queue.unknown_attempts) parts.push(`Có ${s.queue.unknown_attempts} lần tạo không rõ đã gửi chưa – xem mục Sản xuất video.`);
    if (s.worker.lock_busy) parts.push("Flow đang bị tiến trình khác giữ: " + s.worker.lock_busy);
    el.textContent = parts.join(" · ");
    el.classList.toggle("hidden", !parts.length);
    renderSideStatus(s);
    return s;
  } catch (e) {
    el.textContent = "Mất kết nối với ứng dụng (có thể ứng dụng đã tắt). Chạy lại Start.cmd.";
    el.classList.remove("hidden");
    renderSideStatus(null);
    return null;
  }
}
function schedule() {
  clearTimeout(state.timer);
  state.timer = setTimeout(async () => {
    const s = await refreshBanner();
    const busy = !!(s && (s.worker.current_task || (s.queue.counts.QUEUED || 0) > 0));
    // Chỉ hoãn làm mới khi anh đang gõ/chọn trong ô nhập. Nút hay mục mở rộng vừa bấm vẫn giữ focus
    // trong trình duyệt; tính cả chúng thì trang đứng yên mãi ở bước cũ.
    const ae = document.activeElement;
    const focused = view.contains(ae) && ae.matches("input, textarea, select, [contenteditable]");
    // Trang công việc chỉ tự làm mới khi có tác vụ đang chạy (và một lần ngay sau khi xong).
    // Công việc sản xuất đang chạy/chờ chạy: theo dõi liên tục theo dữ liệu máy chủ.
    const jobLive = state.tab === "jobs" && state.jobLive;
    const jobsDue = ["jobs", "settings"].includes(state.tab) && (busy || state.wasBusy || jobLive);
    state.wasBusy = busy;
    const playing = [...view.querySelectorAll("video, audio")].some(m => !m.paused && !m.ended);
    if (!state.dirty && !focused && !playing && !state.acting && !renderBusy
        && (["overview", "queue"].includes(state.tab) || jobsDue)) await render();
    schedule();
  }, 4000);
}

// ---------- Tổng quan ----------
const OV_STATS = [["all", "Tổng số video", "accent"], ["processing", "Đang xử lý", ""], ["review", "Chờ anh duyệt", "warn"],
  ["intervention", "Cần can thiệp", "warn"], ["approved", "Đã duyệt", "ok"]];
async function renderOverview() {
  const [s, rev, inter] = await Promise.all([refreshBanner(),
    api("GET", "/api/production/items?bucket=review").catch(() => null),
    api("GET", "/api/production/items?bucket=intervention").catch(() => null)]);
  if (!s) return;
  const counts = (rev && rev.counts) || (inter && inter.counts) || null;
  setNavBadge(counts);
  const login = s.login;
  const [lc, lt] = loginInfo(login.state);
  const w = s.worker;
  const fw = s.flow_window || { mode: "hidden" };
  const t = s.tools;
  const stats = counts ? `<div class="stats">${OV_STATS.map(([k, label, cls]) => `<button type="button" class="stat ${counts[k] ? cls : ""}"
      data-stat="${k}" title="Xem danh sách"><span class="lbl">${esc(label)}</span><span class="num">${esc(counts[k] ?? 0)}</span></button>`).join("")}</div>`
    : '<div class="note warn">Không đọc được số liệu sản xuất.</div>';
  const todoAll = [...((inter && inter.items) || []), ...((rev && rev.items) || [])];
  const todo = todoAll;   // hiện đủ; danh sách dài thì cuộn bằng con lăn trong khung (style .todo)
  const todoHtml = todo.length ? `<div class="todo">${todo.map(it => {
      const review = (it.actions || []).includes("review");
      return `<div class="todo-item">
        ${it.thumbnail_url ? `<img class="thumb" src="${esc(it.thumbnail_url)}" alt="" loading="lazy">` : '<div class="thumb ph" aria-hidden="true">▶</div>'}
        <div class="grow"><div class="cell-title">${esc(it.name || it.job_id)}</div>
          <div class="cell-sub">${jobTag(it.status)} ${esc(it.error && it.error.title ? it.error.title : stageText(it))}</div></div>
        <button type="button" class="btn ${review ? "primary" : ""}" data-open-job="${esc(it.job_id)}">${review ? "Xem và duyệt" : "Mở"}</button></div>`;
    }).join("")}</div>`
    : '<div class="empty">Không có video nào cần anh xử lý.</div>';
  const tool = (name, value) => value ? `<span class="tag ok" title="${esc(value)}">${name}</span>` : `<span class="tag bad">${name}: thiếu</span>`;
  const taskCounts = Object.entries(s.queue.counts).map(([k, v]) => `${esc(STATUS_TEXT[k] || k)} ${v}`).join(" · ") || "chưa có";
  setHTML(view, `${stats}
  <div class="ov-grid">
    <div class="ov-col">
      <div class="card">
        <div class="card-head"><h3>Cần anh xử lý</h3>
          ${todo.length ? `<span class="muted">${todo.length} video${todo.length > 6 ? " · lăn chuột để xem hết" : ""}</span>` : ""}</div>
        ${todoHtml}
      </div>
      <div class="card stack">
        <div class="card-head"><h3>Hệ thống</h3><button class="btn" id="btnOpenData">Mở thư mục dữ liệu</button></div>
        <dl class="kv">
          <dt>Thư mục dữ liệu</dt><dd><span class="mono">${esc(s.data_dir)}</span> <span class="muted">· còn ${s.free_gb ?? "?"} GB</span></dd>
          <dt>Bộ xử lý</dt><dd>${w.alive ? "đang chạy" : "đã dừng"}${w.current_task ? ` · đang làm <span class="mono">${esc(w.current_task)}</span>` : ""}</dd>
          <dt>Tác vụ</dt><dd>${taskCounts}</dd>
          <dt>Công cụ</dt><dd class="pills">${tool("FFmpeg", t.ffmpeg)}${tool("ffprobe", t.ffprobe)}${tool("Google Chrome", t.chrome)}${tool("Playwright", t.playwright)}</dd>
          <dt>Viết kịch bản</dt><dd>${esc(s.connector.message)}</dd>
        </dl>
        ${w.last_error ? `<div class="note warn">Lỗi gần nhất: ${esc(w.last_error)}</div>` : ""}
        ${s.on_system_drive ? '<div class="note warn">Thư mục dữ liệu đang ở ổ hệ thống. Nên chuyển sang ổ khác trong Cài đặt để chứa video.</div>' : ""}
        <div class="row"><button class="btn danger" id="btnShutdown">Tắt ứng dụng an toàn</button>
          <span class="muted">Chờ tác vụ đang chạy xong rồi mới tắt.</span></div>
      </div>
    </div>
    <div class="ov-col">
      <div class="card stack">
        <div class="card-head"><h3>Google Flow</h3><span class="tag ${lc}">${esc(lt)}</span></div>
        <div class="muted">Kiểm tra lúc ${when(login.at)}${login.note ? ` · ${esc(login.note)}` : ""}</div>
        ${login.state === "LOGIN_BLOCKED_BY_GOOGLE" ? '<div class="note bad">Google từ chối đăng nhập trong cửa sổ có công cụ tự động. Dùng nút “Đăng nhập bằng Chrome thường”.</div>' : ""}
        ${login.state === "PLAIN_WINDOW_OPEN" ? '<div class="note warn">Cửa sổ Chrome đăng nhập đang mở. Đăng nhập xong, mở Flow, rồi <b>đóng cửa sổ Chrome đó</b> để ứng dụng kiểm tra.</div>' : ""}
        <div class="muted">Nút đăng nhập mở <b>Chrome thường</b> (không có công cụ tự động) với profile riêng của ứng dụng; anh tự đăng nhập rồi đóng cửa sổ.
          Ứng dụng không đọc, không xuất và không yêu cầu mật khẩu hay cookie.</div>
        <div class="row">
          <button class="btn primary" id="btnLogin">Đăng nhập bằng Chrome thường</button>
          <button class="btn" id="btnLoginVerify">Kiểm tra lại</button>
        </div>
        <details data-keep="login-more" ${keepOpen("login-more")}><summary>Tuỳ chọn khác</summary>
          <div class="row">
            <label class="field">Chờ tối đa (phút)<input id="loginMinutes" class="num" type="number" min="5" max="180" value="30"></label>
            <button class="btn" id="btnLoginAuto">Mở cửa sổ tự động (xem/chụp Flow)</button>
            <button class="btn" id="btnLoginStop">Dừng cửa sổ đăng nhập</button>
          </div></details>
      </div>
      <div class="card stack">
        <div class="card-head"><h3>Cửa sổ Flow</h3>${fw.active
          ? `<span class="tag ${fw.visible ? "warn" : "ok"}">${fw.visible ? "Đang hiện" : "Chạy ngầm"}${fw.pending ? " · đang chuyển…" : ""}</span>`
          : '<span class="tag">Không chạy</span>'}</div>
        <div class="seg" role="radiogroup" aria-label="Kiểu cửa sổ Flow">
          <label class="seg-item"><input type="radio" name="flowWin" value="hidden" ${fw.mode === "hidden" ? "checked" : ""}> Chạy ngầm</label>
          <label class="seg-item"><input type="radio" name="flowWin" value="visible" ${fw.mode === "visible" ? "checked" : ""}> Hiện cửa sổ</label>
        </div>
        <div class="muted">Chạy ngầm: cửa sổ Chrome nằm ngoài màn hình, anh vẫn dùng máy bình thường. Cửa sổ đăng nhập luôn hiện.</div>
        ${fw.error ? `<div class="note warn">Không đổi được cửa sổ: ${esc(fw.error)}</div>` : ""}
        ${fw.active ? `<div class="row">
          <button class="btn" id="btnWinShow" ${fw.visible ? "disabled" : ""}>Hiện cửa sổ để xem</button>
          <button class="btn" id="btnWinHide" ${fw.visible ? "" : "disabled"}>Ẩn lại</button></div>` : ""}
      </div>
    </div>
  </div>
  <details class="card advanced" data-keep="ov-data" ${keepOpen("ov-data")}>
    <summary>Dữ liệu được gửi đi đâu</summary>
    <div class="stack">
      <div class="note">“Chạy local” nghĩa là ứng dụng, hàng đợi và file nằm trên máy này. Việc tạo video vẫn do Google Flow trên máy chủ của Google thực hiện; không có mô hình AI nào chạy offline trong phiên bản này.</div>
      <div class="table-wrap"><table><tr><th>Dịch vụ</th><th>Gửi gì</th><th>Khi nào</th></tr>
        ${s.data_flows.map(f => `<tr><td>${esc(f.service)}</td><td>${esc(f.sent)}</td><td>${esc(f.when)}</td></tr>`).join("")}
      </table></div>
    </div>
  </details>
  <p class="foot-note">Giới hạn mặc định: tối đa ${s.limits.max_attempts_per_scene} lần tạo/cảnh, ${s.limits.max_attempts_per_job} lần/công việc,
    ngân sách ${esc(s.limits.credit_budget_per_job)} credit/công việc. Ứng dụng không tự mua hay nạp credit.</p>`);
  bindKeep(view);
  view.querySelectorAll("[data-stat]").forEach(b => b.onclick = () => { state.prodFilter = b.dataset.stat; state.jobId = null; goTab("jobs"); });
  view.querySelectorAll("[data-open-job]").forEach(b => b.onclick = () => goJob(b.dataset.openJob));
  const loginMinutes = () => parseInt(document.getElementById("loginMinutes").value, 10) || 30;
  document.getElementById("btnLogin").onclick = () => act(() => api("POST", "/api/flow/login",
    { timeout_minutes: loginMinutes(), mode: "plain" }),
    "Đã xếp tác vụ. Cửa sổ Chrome sẽ hiện ra; đăng nhập xong hãy đóng cửa sổ đó.");
  document.getElementById("btnLoginVerify").onclick = () => act(() => api("POST", "/api/flow/login",
    { timeout_minutes: 5, mode: "verify" }),
    "Đã xếp tác vụ. Ứng dụng mở profile ở chế độ tự động, chỉ đọc trang Flow rồi đóng (không bấm gì).");
  document.getElementById("btnLoginAuto").onclick = () => act(() => api("POST", "/api/flow/login",
    { timeout_minutes: loginMinutes(), mode: "automated" }),
    "Đã xếp tác vụ mở cửa sổ tự động. Cửa sổ này dùng để xem Flow khi đã đăng nhập; Google có thể chặn đăng nhập trong nó.");
  document.getElementById("btnLoginStop").onclick = () => act(() => api("POST", "/api/flow/login/stop"), "Đã yêu cầu đóng cửa sổ đăng nhập.");
  document.querySelectorAll("input[name=flowWin]").forEach(r => r.onchange = async () => {
    const out = await act(() => api("POST", "/api/flow/window-mode", { mode: r.value }),
      r.value === "hidden" ? "Đã chọn chạy ngầm. Áp dụng từ lần mở Flow kế tiếp." : "Đã chọn hiện cửa sổ. Áp dụng từ lần mở Flow kế tiếp.");
    if (out) render();
  });
  for (const [id, action] of [["btnWinShow", "show"], ["btnWinHide", "hide"]]) {
    const b = document.getElementById(id);
    if (b) b.onclick = async () => {
      const out = await act(() => api("POST", "/api/flow/window", { action }));
      if (out && !out.ok) toast(out.message);
      render();
    };
  }
  document.getElementById("btnOpenData").onclick = () => act(() => api("POST", "/api/open-data-folder"));
  document.getElementById("btnShutdown").onclick = async () => {
    if (!confirm("Tắt ứng dụng? Tác vụ đang chạy (nếu có) sẽ được chạy xong trước.")) return;
    const out = await act(() => api("POST", "/api/shutdown"));
    if (out) view.innerHTML = `<div class="note">${esc(out.note)} Khi cửa sổ dòng lệnh đóng lại là đã tắt xong. Mở lại bằng Start.cmd.</div>`;
  };
}

// ---------- Công việc: bảng “Mục sản xuất video” ----------
const PROD_FILTERS = [["all", "Tất cả"], ["processing", "Đang xử lý"], ["review", "Chờ duyệt"],
  ["intervention", "Cần can thiệp"], ["approved", "Đã duyệt"]];
function secs(v) {
  if (v == null || v === "" || isNaN(Number(v))) return "";
  return `${Number(v).toLocaleString("vi-VN", { maximumFractionDigits: 2 })} giây`;
}
async function renderJobs() {
  if (state.jobId) {
    setHTML(view, `<div class="row"><button class="btn" type="button" id="btnBackList">← Danh sách sản xuất</button></div>
      <div id="jobDetail" data-fill="job"><p class="muted">Đang tải…</p></div>`);
    document.getElementById("btnBackList").onclick = () => { state.jobId = null; state.dirty = false; render(); };
    try { await renderJobDetail(document.getElementById("jobDetail"), state.jobId); }
    catch (e) {
      state.jobLive = false;
      document.getElementById("jobDetail").innerHTML = `<div class="card problem stack" role="alert">
        <h2 class="problem-title">Không mở được công việc này</h2>
        <details><summary>Chi tiết kỹ thuật</summary><pre class="log">${esc(e.message)}</pre></details></div>`;
    }
    return;
  }
  await renderProdTable();
}

function prodRow(it) {
  const name = esc(it.name || it.job_id);
  const thumb = it.thumbnail_url ? `<img class="thumb" src="${esc(it.thumbnail_url)}" alt="" loading="lazy">`
    : '<div class="thumb ph" aria-hidden="true">▶</div>';
  const ref = it.reference_seconds != null ? secs(it.reference_seconds) : '<span class="tag warn">Chưa rõ – cần nguồn</span>';
  const target = it.target_seconds != null ? secs(it.target_seconds) : '<span class="muted">—</span>';
  const actual = it.actual_seconds != null ? `<div class="cell-sub">Thực tế: ${secs(it.actual_seconds)}</div>` : "";
  const total = it.scenes_total;
  const scenes = total ? `<b>${esc(it.scenes_downloaded ?? 0)}/${esc(total)}</b> đã tải
      ${it.scenes_submitted != null && it.scenes_submitted !== it.scenes_downloaded ? `<div class="muted">đã gửi ${esc(it.scenes_submitted)}</div>` : ""}
      ${it.plan_changes ? `<div class="muted">kế hoạch đổi ${esc(it.plan_changes)} lần</div>` : ""}`
    : '<span class="muted">chưa lập kế hoạch</span>';
  const acts = it.actions || [];
  const id = esc(it.job_id);
  const btns = [
    acts.includes("review") ? `<button class="btn primary" type="button" data-row-act="review" data-id="${id}">Xem và duyệt</button>` : "",
    acts.includes("detail") && !acts.includes("review") ? `<button class="btn" type="button" data-row-act="detail" data-id="${id}">Xem chi tiết</button>` : "",
    acts.includes("pause") ? `<button class="btn" type="button" data-row-act="pause" data-id="${id}">Tạm dừng</button>` : "",
    acts.includes("resume") ? `<button class="btn" type="button" data-row-act="resume" data-id="${id}" data-status="${esc(it.status)}">Tiếp tục</button>` : "",
    acts.includes("download") && it.download_url ? `<a class="btn" href="${esc(it.download_url)}" download>Tải video</a>` : "",
    acts.includes("delete") ? `<button class="btn danger" type="button" data-row-act="delete" data-id="${id}" data-name="${name}">Xoá</button>` : "",
  ].join("");
  return `<tr data-row="${id}">
    <td>${thumb}</td>
    <td><div class="cell-title">${name}${it.is_revision ? ' <span class="tag">Bản sửa</span>' : ""}</div>
      <div class="cell-sub">Cập nhật ${when(it.updated_at)}</div></td>
    <td class="num-cell"><div><span class="muted">Gốc:</span> ${ref}</div><div><span class="muted">Mục tiêu:</span> ${target}</div>${actual}</td>
    <td>${scenes}</td>
    <td>${jobTag(it.status)}${stageText(it) ? `<div class="cell-sub">${esc(stageText(it))}</div>` : ""}
      ${it.error && it.error.title ? `<div class="cell-sub" style="color:var(--bad)">${esc(it.error.title)}</div>` : ""}</td>
    <td><div class="row">${btns}</div></td>
  </tr>`;
}

async function renderProdTable() {
  const f = state.prodFilter || "all";
  const [data, st] = await Promise.all([
    api("GET", `/api/production/items?${new URLSearchParams({ bucket: f })}`),
    api("GET", "/api/status").catch(() => null),
  ]);
  const items = Array.isArray(data.items) ? data.items : [];
  const counts = data.counts || {};
  // Bảng tự cập nhật theo dữ liệu máy chủ (không tải lại trang) khi còn việc đang xử lý.
  state.jobLive = (counts.processing || 0) > 0;
  setNavBadge(counts);
  const paused = !!(st && st.queue && st.queue.paused);
  const chips = PROD_FILTERS.map(([k, t]) => `<button type="button" class="chip ${k === f ? "active" : ""}" data-filter="${k}"
      aria-pressed="${k === f}">${esc(t)} <span class="count">${esc(counts[k] ?? 0)}</span></button>`).join("");
  setHTML(view, `<div class="card stack">
      ${paused ? `<div class="note warn">Tự động đang tạm dừng${st.queue.reason ? `: ${esc(st.queue.reason)}` : ""}. Công việc giữ nguyên tiến độ.</div>` : ""}
      <div class="chips" role="group" aria-label="Lọc theo trạng thái">${chips}</div>
      ${items.length ? `<div class="table-wrap"><table class="prod">
        <tr><th></th><th>Video</th><th>Thời lượng</th><th>Cảnh</th><th>Trạng thái</th><th></th></tr>
        ${items.map(prodRow).join("")}</table></div>`
      : `<div class="empty">${f === "all" ? "Chưa có video nào. Bấm “Tạo video” để bắt đầu." : "Không có công việc nào ở mục này."}</div>`}
      <div class="foot-note">“Đã tải” chỉ đếm clip đã về máy và đạt kiểm tra file; cảnh mới “đã gửi” lên Flow chưa tính là xong.</div>
    </div>
    <details class="card advanced" data-keep="jobs-adv" ${keepOpen("jobs-adv")}>
      <summary>Nâng cao / Chẩn đoán</summary>
      <div class="stack" id="jobsAdv" data-fill="adv"><p class="muted">Đang tải…</p></div>
    </details>`);
  view.querySelectorAll("[data-filter]").forEach(b => b.onclick = () => { state.prodFilter = b.dataset.filter; state.dirty = false; render(); });
  view.querySelectorAll("[data-row-act]").forEach(b => b.onclick = () => {
    const id = b.dataset.id, a = b.dataset.rowAct;
    const base = `/api/jobs/${encodeURIComponent(id)}`;
    if (a === "detail" || a === "review") return goJob(id);
    if (a === "pause") return act(() => api("POST", `${base}/pause`), "Đã yêu cầu tạm dừng. Sẽ dừng sau bước hiện tại.");
    if (a === "resume") {
      if (b.dataset.status === "DRAFT") return goJob(id);
      return act(() => api("POST", `${base}/resume`), "Đã cho chạy tiếp.");
    }
    if (a === "delete") return deleteJob(id, b.dataset.name || id);
  });
  bindKeep(view);
  const adv = view.querySelector('details[data-keep="jobs-adv"]');
  const fillAdv = () => renderJobsAdvanced(document.getElementById("jobsAdv"));
  if (adv.open) await fillAdv();
  listen(adv, "toggle", () => { if (adv.open) fillAdv(); }, "adv");
}

async function renderJobsAdvanced(box) {
  if (!box) return;
  let jobs = [];
  try { ({ jobs } = await api("GET", "/api/jobs")); }
  catch (e) { setHTML(box, `<div class="note bad">${esc(e.message)}</div>`); return; }
  setHTML(box, `<div class="row"><button class="btn" type="button" id="btnTestJob">+ Công việc thử Flow (1 cảnh)</button></div>
    <div class="muted">Danh sách đầy đủ, gồm cả công việc thử Flow và công việc làm thủ công.</div>
    <div class="table-wrap"><table><tr><th>Mã</th><th>Loại</th><th>Tên</th><th>Cảnh</th><th>Trạng thái</th><th></th></tr>
    ${(jobs || []).map(j => `<tr><td class="mono">${esc(j.job_id)}</td>
      <td>${esc(j.job_kind === "flow_test" ? "Thử Flow" : j.auto ? "Tự động" : "Thủ công")}</td>
      <td>${esc(j.recipe_name || "")}</td><td>${esc(j.scene_count ?? 0)}</td><td>${jobTag(j.status, j.progress_label)}</td>
      <td><button class="btn" type="button" data-adv-open="${esc(j.job_id)}">Mở</button></td></tr>`).join("")
      || '<tr><td colspan="6" class="muted">Chưa có công việc.</td></tr>'}</table></div>`);
  box.querySelectorAll("[data-adv-open]").forEach(b => b.onclick = () => goJob(b.dataset.advOpen));
  document.getElementById("btnTestJob").onclick = () => act(async () => {
    const out = await api("POST", "/api/jobs/flow-test"); state.jobId = out.job_id; return out;
  }, "Đã có công việc thử Flow.");
}

function settingsText(s) {
  return `${esc(s.model)} · ${esc(s.resolution)} · ${esc(s.duration_seconds)} giây · ${esc(s.aspect_ratio)} · ${esc(s.outputs ?? 1)} bản · ${s.expect_audio ? "có tiếng" : "không tiếng"}`;
}

function attemptBlock(a, title) {
  const qc = a.qc;
  const unknownHelp = a.status === "UNKNOWN" ? `
    <div class="note warn">Ứng dụng không chắc yêu cầu đã được gửi lên Flow hay chưa, nên <b>không tự gửi lại</b> (tránh tốn credit hai lần).
      Hãy mở Flow trong cửa sổ đăng nhập, xem dự án có clip đang tạo hay không, rồi chọn:</div>
    <div class="row">
      <button class="btn" data-resolve="submitted" data-att="${esc(a.generation_attempt_id)}">Flow có clip đang tạo</button>
      <button class="btn" data-resolve="ready" data-att="${esc(a.generation_attempt_id)}">Flow có clip đã xong</button>
      <button class="btn" data-resolve="not-submitted" data-att="${esc(a.generation_attempt_id)}">Không có gì được gửi</button>
      <button class="btn" data-resolve="failed" data-att="${esc(a.generation_attempt_id)}">Flow báo lỗi</button>
    </div>` : "";
  const canResume = ["SUBMITTED", "GENERATING", "READY", "DOWNLOADED"].includes(a.status);
  return `<div class="card stack">
    <div class="row spread"><h3>${esc(title)}</h3><div>${tag(a.status)} <span class="mono muted">${esc(a.generation_attempt_id)}</span></div></div>
    <div class="muted">${a.requested_config && state.genView ? `Yêu cầu: ${esc(cfgLine(a.requested_config, state.genView))}` : settingsText(a.settings)}
      · ${esc(a.estimated_credits)} credit (${esc(a.credit_source)}) · ${when(a.created_at)}</div>
    ${a.actual_config && state.genView ? `<div class="muted">Đọc lại trên Flow trước khi bấm tạo: ${esc(actualLine(a.actual_config, state.genView))}</div>` : ""}
    ${a.error_message ? `<div class="note ${a.status === "VERIFIED" ? "" : "warn"}">${esc(a.error_message)}</div>` : ""}
    ${unknownHelp}
    ${a.output_url ? `<video controls preload="metadata" src="${esc(a.output_url)}"></video>` : ""}
    ${qc ? `<div>Kiểm tra bằng ffprobe: ${qc.passed_automatic_checks ? '<span class="tag ok">ĐẠT</span>' : '<span class="tag bad">KHÔNG ĐẠT</span>'}
        <span class="muted">${esc(Object.entries(qc.info || {}).map(([k, v]) => `${k}=${v}`).join(", "))}</span>
        ${(qc.errors || []).length ? `<div class="note bad">${esc(qc.errors.join("; "))}</div>` : ""}
        ${(qc.warnings || []).length ? `<div class="note warn">${esc(qc.warnings.join("; "))}</div>` : ""}
        <div class="muted">Kiểm tra tự động chỉ xem thông số file. Khuôn mặt, giọng, khẩu hình và nội dung cần anh xem bằng mắt.</div></div>` : ""}
    <div class="row">
      ${canResume ? `<button class="btn" data-resume="${esc(a.generation_attempt_id)}">Tiếp tục / tải clip về (không bấm tạo lại)</button>` : ""}
      ${a.status === "VERIFIED" ? `<button class="btn danger" data-reject="${esc(a.generation_attempt_id)}">Bỏ clip này để tạo lại</button>` : ""}
    </div>
  </div>`;
}

function generatePanel(scene, budgetLeft) {
  const c = scene.check;
  if (!scene.can_generate) {
    return `<div class="note warn">Chưa tạo được: ${esc(scene.generate_blockers.join(" "))}</div>`;
  }
  const cost = c.credit_cost;
  return `<div class="confirm stack" data-scene="${esc(scene.scene_id)}">
    <h3>Cho phép tạo cảnh này trên Flow (tốn credit)</h3>
    <div>Thiết lập đã kiểm tra: ${settingsText(c.settings)}</div>
    <div>Chi phí đọc từ màn hình Flow: ${cost != null ? `<b>${esc(cost)} credit</b> <span class="muted">(“${esc(c.credit_text || "")}”)</span>` : '<b>không đọc được</b> – xem ảnh chụp và nhập con số anh thấy trên Flow'}</div>
    <div class="muted">Lần kiểm tra ${esc(c.check_id)} lúc ${when(c.at)} (hết hạn sau 60 phút). Ngân sách công việc còn khoảng ${esc(budgetLeft)} credit.
      Nếu lúc bấm tạo Flow hiển thị chi phí khác, ứng dụng sẽ dừng và không bấm.</div>
    <div class="row">
      ${cost == null ? `<label class="field">Chi phí anh thấy trên Flow<input class="num" type="number" min="0" data-f="assume"></label>` : ""}
      <label class="field">Mức tối đa cho phép (credit)<input class="num" type="number" min="1" data-f="allow" value="${cost != null ? esc(cost) : ""}"></label>
    </div>
    <label class="row"><input type="checkbox" data-f="confirm"> Tôi đồng ý dùng credit cho đúng 1 lần tạo này.</label>
    <div class="row"><button class="btn credit" data-generate="${esc(scene.scene_id)}" data-check="${esc(c.check_id)}">Tạo 1 lần trên Flow</button></div>
  </div>`;
}

function sceneBlock(scene, budgetLeft, job, gv, opts = {}) {
  const c = scene.check;
  const sid = esc(scene.scene_id);
  const locked = !!scene.open_attempt;
  return `<div class="card stack" data-scene-card="${sid}">
    <div class="row spread"><h3>Cảnh ${sid}</h3><span class="muted">Đã dùng ${esc(scene.attempts_used)}/${esc(job.max_attempts_per_scene)} lần tạo</span></div>
    <div class="row spread"><div><b>Cấu hình:</b> ${esc(scene.gen.line)}</div>
      ${scene.gen.overridden.length ? '<span class="tag warn">có ghi đè ở cảnh</span>' : '<span class="tag">kế thừa</span>'}</div>
    <div class="muted">Nguồn: ${esc(sourceSummary(scene, gv))}</div>
    ${(scene.gen.problems.errors || []).map(p => `<div class="note bad">${esc(p.message)}</div>`).join("")}
    ${(scene.gen.problems.warnings || []).map(p => `<div class="note warn">${esc(p.message)}</div>`).join("")}
    <details ${state.openEditor === "cfg:" + scene.scene_id ? "open" : ""} data-editor="cfg:${sid}"><summary>Sửa cấu hình cho cảnh này</summary>
      <form class="stack" data-override-form="${sid}">
        <div class="muted">Mỗi ô để “Kế thừa” sẽ lấy theo công việc. Chỉ ô anh chọn giá trị khác mới là ghi đè cho cảnh này.
          Lưu xong, lần kiểm tra cũ hết hiệu lực; cần kiểm tra lại (không tốn credit) trước khi tạo.</div>
        ${locked ? '<div class="note warn">Cảnh đang có lần tạo chưa xong nên chưa đổi cấu hình được.</div>' : ""}
        <div data-cf-body>${cfgEditor(gv, scene.gen.values, { inherit: { values: sceneInherited(scene, job) }, override: scene.override || {} })}</div>
        <div class="row"><button class="btn primary" type="submit" ${locked ? "disabled" : ""}>Lưu ghi đè cho cảnh này</button>
          ${scene.gen.overridden.length ? `<button class="btn" type="button" data-inherit="${sid}" ${locked ? "disabled" : ""}>Quay lại kế thừa</button>` : ""}</div>
      </form>
    </details>
    <details ${state.openEditor === scene.scene_id ? "open" : ""} data-editor="${sid}"><summary>Sửa prompt</summary>
      <form class="stack" data-scene-form="${sid}">
        <textarea name="prompt" maxlength="6000" ${locked ? "disabled" : ""}>${esc(scene.prompt)}</textarea>
        <div class="muted">Prompt không đảm bảo giữ chính xác khuôn mặt, giọng hay khẩu hình.</div>
        <div class="row"><button class="btn primary" type="submit" ${locked ? "disabled" : ""}>Lưu prompt</button></div>
      </form>
    </details>
    <div class="mono muted">${esc(scene.prompt.slice(0, 220))}${scene.prompt.length > 220 ? "…" : ""}</div>
    <div class="row">
      <button class="btn" data-check-scene="${sid}" ${locked ? "disabled" : ""}>Kiểm tra trên Flow (không tốn credit)</button>
      <span class="muted">Mở Flow, chọn thiết lập, điền prompt, đọc chi phí rồi dừng trước nút tạo.</span>
    </div>
    ${c ? `<div class="stack">
      <div>Lần kiểm tra gần nhất: <span class="mono">${esc(c.check_id)}</span> · ${when(c.at)}
        ${c.problem ? `<span class="tag warn">không dùng được</span>` : '<span class="tag ok">hợp lệ</span>'}</div>
      ${c.problem ? `<div class="note warn">${esc(c.problem)}</div>` : ""}
      <div class="muted">Các bước đã qua: ${esc((c.passed_steps || []).join(", ") || "—")}</div>
      ${c.screenshot_url ? `<details><summary>Ảnh chụp màn hình Flow lúc kiểm tra</summary><img class="shot" src="${esc(c.screenshot_url)}" alt="Ảnh chụp Flow"></details>` : ""}
    </div>` : ""}
    ${c && c.config ? `<div class="muted">Cấu hình lúc kiểm tra: ${esc(cfgLine(c.config, gv))}${c.actual ? ` · đọc lại trên Flow: ${esc(actualLine(c.actual, gv))}` : ""}</div>` : ""}
    ${scene.verified_attempt ? attemptBlock(scene.verified_attempt, "Clip đã đạt") : ""}
    ${scene.open_attempt ? attemptBlock(scene.open_attempt, "Lần tạo đang mở") : generatePanel(scene, budgetLeft)}
    ${opts.noImport ? "" : importBlock(scene)}
  </div>`;
}

// Nhập clip tự tạo/tải từ Flow cho một cảnh (dùng trong khối cảnh hoặc trong “Công cụ nâng cao”).
function importBlock(scene, title) {
  const sid = esc(scene.scene_id);
  return `<details data-keep="import:${sid}" ${keepOpen("import:" + scene.scene_id)}><summary>${esc(title || "Nhập clip tôi tự tạo/tải từ Flow")}</summary>
      <div class="stack">
        <div class="muted">Dùng khi anh đã tự tạo clip trên Flow. File được chép vào thư mục công việc rồi kiểm tra bằng ffprobe.${scene.open_attempt ? " File sẽ được gắn vào lần tạo đang mở." : ""}</div>
        <div class="row"><input type="file" accept=".mp4,.webm,.mov,video/*" data-import-file="${sid}" aria-label="File clip cho cảnh ${sid}">
          <label class="field">Credit đã dùng<input class="num" type="number" min="0" value="0" data-import-credits="${sid}"></label>
          <button class="btn" data-import="${sid}" data-att="${esc(scene.open_attempt ? scene.open_attempt.generation_attempt_id : "")}">Nhập clip</button></div>
      </div>
    </details>`;
}

async function renderJobDetail(el, jobId) {
  const d = await api("GET", `/api/jobs/${encodeURIComponent(jobId)}`);
  const gv = await genView(true);
  const job = d.job;
  for (const k of ["scenes", "attempts", "tasks"]) if (!Array.isArray(d[k])) d[k] = [];
  const budgetLeft = job.credit_budget != null ? job.credit_budget - (d.credits_committed || 0) : "?";
  let files = { files: [] };
  try { files = await api("GET", `/api/jobs/${encodeURIComponent(jobId)}/files`); } catch (_) { /* thư mục chưa có */ }
  const ctx = { d, gv, job, budgetLeft, files, jobId };
  const isTest = job.job_kind === "flow_test";
  // Chỉ theo dõi liên tục khi máy chủ báo công việc đang chạy hoặc đang chờ chạy.
  state.jobLive = ["RUNNING", "READY"].includes(job.status);
  setHTML(el, isTest ? flowTestPage(ctx) : productionPage(ctx));
  bindJobDetail(el, jobId, d, gv);
  bindProductionPage(el, jobId, d);
  bindKeep(el);
}

// Thẻ đầu trang cũ: thông tin, cấu hình của công việc, thư mục, ZIP. opts.title / opts.showError.
function manualHeader(ctx, opts = {}) {
  const { d, gv, job } = ctx;
  return `<div class="card stack">
      <div class="row spread"><h2>${esc(opts.title || job.recipe_name || job.job_id)}</h2>${opts.noTag ? "" : jobTag(job.status)}</div>
      ${opts.noMeta ? "" : `<div class="muted mono">${esc(job.job_id)}</div>
      ${job.source_video_url ? `<div>Nguồn: STT ${esc(job.source_stt)} · ${esc(job.category)} · <a href="${esc(job.source_video_url)}" target="_blank" rel="noopener noreferrer">link TikTok trong Sheet</a> <span class="muted">(ứng dụng tự tải video này về máy để phân tích, không đăng lại)</span></div>` : ""}
      ${job.transformation_request ? `<div>Yêu cầu: ${esc(job.transformation_request)}</div>` : ""}`}
      ${opts.showError !== false && job.error_message ? `<div class="note warn"><b>Dừng ở bước ${esc(job.current_step || "?")}</b> (${esc(job.error_code)}): ${esc(job.error_message)}${job.user_action ? `<br>Anh cần: ${esc(job.user_action)}` : ""}</div>` : ""}
      <div class="muted">Credit đã cam kết: ${esc(d.credits_committed)}/${esc(job.credit_budget ?? "chưa đặt")} · Thư mục: <span class="mono">${esc(d.folder)}</span></div>
      <div><b>Cấu hình tạo video:</b> ${job.gen_config ? `${esc(job.gen_config_line)} <span class="muted">(${job.gen_config_custom
        ? "cấu hình riêng của công việc" : "bản chụp mặc định hệ thống lúc tạo"})</span>`
        : '<span class="muted">lưu theo từng cảnh (công việc tạo trước khi có tính năng cấu hình)</span>'}</div>
      <details data-editor="jobcfg" ${state.openEditor === "jobcfg" ? "open" : ""}><summary>Áp dụng cấu hình mới cho công việc</summary>
        <form class="stack" id="jobCfgForm">
          <div class="note">Chỉ cảnh <b>chưa gửi</b> lên Flow nhận cấu hình mới. Cảnh đã có clip đạt hoặc đang tạo giữ nguyên cấu hình
            đang dùng và không bị tạo lại. Ghi đè ở từng cảnh vẫn giữ. Lần kiểm tra cũ của cảnh bị đổi sẽ hết hiệu lực.</div>
          <div data-cf-body>${cfgEditor(gv, job.gen_config || gv.default.values)}</div>
          <div class="row"><button class="btn primary" type="submit">Áp dụng cấu hình này</button>
            <button class="btn" type="button" id="btnJobCfgDefault">Dùng mặc định hệ thống hiện tại</button></div>
        </form>
      </details>
      <div class="row">
        <button class="btn" id="btnOpenFolder">Mở thư mục kết quả</button>
        <button class="btn" id="btnZip" data-zip>Tạo file ZIP</button>
        <button class="btn" id="btnRefresh">Làm mới</button>
      </div>
      <div data-zip-out></div>
    </div>`;
}
function scenesHtml(ctx, sceneOpts) {
  const { d, gv, job, budgetLeft } = ctx;
  return d.scenes.map(s => sceneBlock(s, budgetLeft, job, gv, sceneOpts)).join("") || '<div class="card muted">Chưa có cảnh. Thêm cảnh bên dưới.</div>';
}
function addSceneCard(ctx) {
  const { d, job } = ctx;
  return `<div class="card">
      <details><summary>Thêm cảnh mới</summary>
        <form class="stack" data-scene-form="__new">
          <label class="field">Mã cảnh (chữ, số, - hoặc _)<input name="scene_id" required pattern="[A-Za-z0-9_\\-]{1,40}" value="scene_${String(d.scenes.length + 1).padStart(2, "0")}"></label>
          <textarea name="prompt" maxlength="6000" placeholder="Prompt mô tả cảnh" aria-label="Prompt mô tả cảnh"></textarea>
          <div class="muted">Cảnh mới kế thừa cấu hình của công việc${job.gen_config ? ` (${esc(job.gen_config_line)})` : ""}. Thêm xong có thể ghi đè riêng.</div>
          <div class="row"><button class="btn primary" type="submit">Thêm cảnh</button></div>
        </form>
      </details>
    </div>`;
}
function attemptsCard(ctx) {
  const { d, gv } = ctx;
  return `<div class="card"><h3>Các lần tạo</h3>
      <div class="muted">Mỗi lần tạo giữ nguyên cấu hình đã yêu cầu và cấu hình đọc lại trên Flow lúc đó; đổi cấu hình sau này không sửa lịch sử.</div>
      <table><tr><th>Mã</th><th>Cảnh</th><th>Trạng thái</th><th>Cấu hình yêu cầu / đọc lại trên Flow</th><th>Credit</th><th>Lúc</th></tr>
      ${d.attempts.map(a => `<tr><td class="mono">${esc(a.generation_attempt_id)}</td><td>${esc(a.scene_id)}</td><td>${tag(a.status)}</td>
        <td>${a.requested_config ? esc(cfgLine(a.requested_config, gv)) : settingsText(a.settings)}
          ${a.actual_config ? `<div class="muted">Flow: ${esc(actualLine(a.actual_config, gv))}</div>` : ""}</td>
        <td>${esc(a.estimated_credits)} <span class="muted">(${esc(a.credit_source)})</span></td><td>${when(a.created_at)}</td></tr>`).join("") || '<tr><td colspan="6" class="muted">Chưa có.</td></tr>'}
      </table></div>`;
}
function tasksCard(ctx) {
  return `<div class="card"><h3>Tác vụ của công việc</h3>${taskTable(ctx.d.tasks || [])}</div>`;
}
function filesCard(ctx) {
  return `<div class="card"><h3>File trong thư mục công việc</h3>
      <table><tr><th>File</th><th>Dung lượng</th><th>Sửa lúc</th></tr>
      ${(ctx.files.files || []).map(f => `<tr><td><a href="${esc(f.url)}" target="_blank" rel="noopener">${esc(f.path)}</a></td><td>${size(f.size)}</td><td>${when(f.modified)}</td></tr>`).join("") || '<tr><td colspan="3" class="muted">Chưa có file.</td></tr>'}
      </table></div>`;
}

// ---------- Trang công việc thử Flow ----------
function flowTestPage(ctx) {
  const { d, job } = ctx;
  const needsUser = job.status === "NEEDS_USER";
  const friendly = needsUser ? friendlyCard(d, { recheck: true }) : "";
  return `${friendly}
    ${manualHeader(ctx, { showError: !friendly })}
    ${scenesHtml(ctx, { noImport: true })}
    ${addSceneCard(ctx)}
    ${attemptsCard(ctx)}
    ${filesCard(ctx)}
    <details class="card advanced" data-keep="adv:${esc(job.job_id)}" ${keepOpen("adv:" + job.job_id)}>
      <summary>Công cụ nâng cao</summary>
      <div class="stack">
        <div class="muted">Nhập clip tự tạo trên Flow và xem nhật ký tác vụ.</div>
        ${d.scenes.map(s => `<div class="card">${importBlock(s, `Nhập clip cho cảnh ${s.scene_id}`)}</div>`).join("") || '<div class="muted">Chưa có cảnh để nhập clip.</div>'}
        ${tasksCard(ctx)}
      </div>
    </details>`;
}

// ---------- Trang công việc sản xuất ----------
const STAGE_TEXT = { pending: "Chưa chạy", running: "Đang chạy", done: "Xong", blocked: "Bị chặn", skipped: "Bỏ qua" };
const STAGE_ICON = { pending: "", running: "●", done: "✓", blocked: "!", skipped: "–" };
const FINAL_STATUSES = ["REVIEW", "APPROVED", "REJECTED"];

function productionPage(ctx) {
  const { d, job } = ctx;
  const p = d.production || null;
  const final = d.final || null;
  const showFinal = FINAL_STATUSES.includes(job.status) || !!(final && final.video_url);
  return `${prodHeadCard(ctx)}
    ${friendlyCard(d)}
    ${needsFill(d) ? draftCard(ctx) : ""}
    ${p && p.reference ? referenceCard(ctx) : ""}
    ${showFinal ? finalCard(ctx) : ""}
    ${p && p.proof && (p.proof.editable || (p.proof.images || []).length) ? proofCard(ctx) : ""}
    ${p ? durationCard(p.duration) : ""}
    ${p && p.narration ? narrationCard(p.narration) : ""}
    ${p && job.status !== "DRAFT" ? scenesCard(ctx) : ""}
    ${p && job.status !== "DRAFT" ? progressCard(ctx) : ""}
    ${p ? analysisCard(p) : ""}
    ${p ? configCard(ctx) : ""}
    <details class="card advanced" data-keep="adv:${esc(job.job_id)}" ${keepOpen("adv:" + job.job_id, !p)}>
      <summary>Nâng cao / Chẩn đoán</summary>
      <div class="stack">
        <div class="muted">Điều khiển thủ công từng cảnh: kiểm tra/tạo trên Flow, nhập clip tự tạo, thêm cảnh, các lần tạo,
          mã tác vụ và nhật ký. Thường anh không cần dùng phần này khi sản xuất tự động.</div>
        <div class="muted">Mã công việc: <span class="mono">${esc(job.job_id)}</span></div>
        ${manualHeader(ctx, { title: "Cấu hình và thư mục", noTag: true, noMeta: true, showError: false })}
        ${scenesHtml(ctx)}
        ${addSceneCard(ctx)}
        ${attemptsCard(ctx)}
        ${tasksCard(ctx)}
        ${filesCard(ctx)}
      </div>
    </details>`;
}

function sourceLineHtml(d) {
  const j = d.job;
  const s = d.source || (d.production && d.production.source) || {};
  const kind = s.kind || j.source_kind;
  const parts = [];
  if (kind === "file") {
    parts.push(`file tải lên${s.file_name || s.name ? ` <b>${esc(s.file_name || s.name)}</b>` : ""}`);
  }
  if (j.source_stt || s.stt) parts.push(`STT ${esc(j.source_stt || s.stt)}${j.category ? ` · ${esc(j.category)}` : ""}`);
  const url = j.source_video_url || s.url;
  if (url) parts.push(`<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">link video nguồn</a>`);
  return parts.length ? `<div>Nguồn: ${parts.join(" · ")}</div>` : '<div class="muted">Nguồn: chưa có thông tin.</div>';
}

// Job nháp, hoặc job đang dừng vì thiếu thông tin chặn (vd. file gốc): hiện ô điền chỗ thiếu.
function needsFill(d) {
  const st = d.job.status;
  if (st === "DRAFT") return true;
  const missing = (d.readiness && Array.isArray(d.readiness.missing)) ? d.readiness.missing : [];
  return ["NEEDS_USER", "PAUSED"].includes(st) && missing.some(m => m.blocking);
}

// Xoá khỏi danh sách: thư mục được chuyển vào data/trash, không xoá vĩnh viễn; dữ liệu credit vẫn giữ.
async function deleteJob(jobId, name, after) {
  const ok = confirm(`Xoá “${name}” khỏi danh sách?\n\n` +
    "• Thư mục của mục này được chuyển vào data\\trash (không xoá vĩnh viễn, lấy lại được).\n" +
    "• Tác vụ đang chờ của mục này bị huỷ.\n" +
    "• Video nguồn đã tải lên, Sheet và dự án trên Flow không bị đụng tới.");
  if (!ok) return null;
  return act(async () => {
    const out = await api("POST", `/api/jobs/${encodeURIComponent(jobId)}/delete`, { confirm: true });
    if (after) after();
    return out;
  }, out => `Đã chuyển vào thùng rác: ${out.trash_folder}`);
}

function prodHeadCard(ctx) {
  const { d, job } = ctx;
  const p = d.production || {};
  const prof = d.profile || null;
  const title = (d.final && d.final.summary && d.final.summary.title) || job.recipe_name || job.job_id;
  const canPause = ["RUNNING", "READY"].includes(job.status) && p.auto !== false && !!d.production;
  const canResume = ["PAUSED", "NEEDS_USER"].includes(job.status) && !needsFill(d);
  return `<div class="card stack">
    <div class="row spread"><h2>${esc(title)}</h2>${jobTag(job.status, p.progress_label)}</div>
    ${p.progress_label && job.status !== "RUNNING" ? `<div class="muted">${esc(p.progress_label)}</div>` : ""}
    ${sourceLineHtml(d)}
    <div>Hồ sơ sản xuất: ${prof ? `<b>${esc(prof.name || prof.id)}</b>${prof.description ? ` <span class="muted">– ${esc(prof.description)}</span>` : ""}`
      : job.production_profile_id ? esc(job.production_profile_id) : '<span class="muted">chưa chọn</span>'}</div>
    ${job.transformation_request ? `<div>Yêu cầu thay đổi: ${esc(job.transformation_request)}</div>` : ""}
    ${p.pause_requested ? '<div class="note warn">Sẽ dừng sau bước hiện tại.</div>' : ""}
    <div class="row">
      ${canPause ? `<button class="btn" type="button" data-act="pause" ${p.pause_requested ? "disabled" : ""}>Tạm dừng</button>` : ""}
      ${canResume ? '<button class="btn primary" type="button" data-act="resume">Tiếp tục</button>' : ""}
      <button class="btn" type="button" data-act="refresh">Làm mới</button>
      ${job.status !== "RUNNING" ? '<button class="btn danger" type="button" data-act="delete">Xoá mục này</button>' : ""}
    </div>
  </div>`;
}

// Thẻ báo sự cố dễ hiểu. Chi tiết kỹ thuật nằm trong <details> đóng sẵn.
function friendlyCard(d, opts = {}) {
  const j = d.job;
  const fe = d.friendly_error || null;
  if (!fe && !(j.error_message && ["NEEDS_USER", "FAILED", "PAUSED"].includes(j.status))) return "";
  const title = (fe && fe.title) || "Công việc đang dừng, cần anh xem lại";
  const action = (fe && fe.action) || j.user_action || "";
  const detail = (fe && fe.detail) || j.error_message || "";
  const code = (fe && fe.code) || j.error_code || "";
  return `<div class="card problem stack" role="alert">
    <h2 class="problem-title">${esc(title)}</h2>
    ${action ? `<div class="problem-action">${esc(action)}</div>` : ""}
    ${opts.recheck ? `<div class="row"><button class="btn primary" type="button" data-act="recheck">Kiểm tra lại (không tốn credit)</button></div>` : ""}
    <details><summary>Chi tiết kỹ thuật</summary>
      <div class="stack">
        <div class="muted">Mã: <span class="mono">${esc(code || "—")}</span> · Bước: <span class="mono">${esc(j.current_step || "—")}</span></div>
        ${detail ? `<pre class="log">${esc(plain(detail))}</pre>` : ""}
      </div>
    </details>
  </div>`;
}

const MISSING_HELP = { upload: "Chọn file video nguồn", set_budget: "Nhập ngân sách credit (ít nhất 1)",
  edit_request: "Viết yêu cầu thay đổi", open_settings: "Cần chỉnh trong tab Cài đặt",
  open_voices: "Cần xử lý ở trang Giọng nói hoặc đổi giọng của công việc" };
function missingControl(m, d) {
  const j = d.job;
  switch (m.action) {
    case "upload": {
      const up = state.draftFiles[j.job_id];
      return uploadWidget("miss-upload", up);
    }
    case "set_budget":
      return `<label class="field">Ngân sách credit<input class="num" type="number" min="1" step="1" data-miss="set_budget"
        value="${esc(j.credit_budget != null && j.credit_budget >= 1 ? j.credit_budget : "")}"></label>`;
    case "edit_request":
      return `<label class="field">Yêu cầu thay đổi<textarea data-miss="edit_request" maxlength="4000">${esc(j.transformation_request || "")}</textarea></label>`;
    case "open_settings":
      return '<button class="btn" type="button" data-act="settings">Mở Cài đặt</button>';
    case "open_voices":
      return '<button class="btn" type="button" data-act="voices">Mở trang Giọng nói</button>';
  }
  return "";
}
// Hồ sơ "có thêm góc mặt người tham chiếu": anh chọn 1 khung hình gốc làm ảnh gắn vào Flow (không tốn credit).
const REF_LOCKED = ["RUNNING", "REVIEW", "APPROVED", "REJECTED", "CANCELLED"];
function proofCard(ctx) {
  const { d, job } = ctx;
  const pr = d.production.proof;
  const imgs = pr.images || [];
  const list = imgs.map(i => `<li><b>${esc(i.id)}</b> ${esc(i.note || i.name || "")} — ${i.skipped ? `<span class="warn">${esc(i.skipped)}</span>`
    : i.planned_scene ? `cảnh ${esc(i.planned_scene)}${i.at_seconds != null ? ` (từ giây ${Number(i.at_seconds).toFixed(1)})` : ""}${i.planned_source === "manual" ? ", anh chọn" : i.planned_source === "script" ? ", kịch bản gợi ý" : ", tự xếp"}`
    : "sẽ xếp khi có kịch bản"}</li>`).join("");
  return `<div class="card stack" data-proof-card>
    <div class="row spread"><h3>Ảnh minh chứng</h3><span class="muted">${imgs.length}/${esc(pr.max)} ảnh</span></div>
    <div class="muted">Chèn nguyên ảnh lên video lúc dựng (tối đa ${esc(pr.max_show_seconds)} giây mỗi ảnh, viền trắng giữa khung).
      Không gửi lên Flow, không tốn credit. Gỡ ảnh khỏi danh sách không xoá file ảnh trong thư mục công việc.</div>
    ${pr.needs_reassemble ? '<div class="note warn">Danh sách ảnh đã đổi so với video hiện tại. Bấm “Dựng lại” ở thẻ Video hoàn chỉnh để chèn lại (không tốn credit).</div>' : ""}
    ${pr.editable ? `${proofEditorHtml()}
      <div class="row"><button class="btn primary" type="button" data-proof-save>Lưu ảnh minh chứng</button></div>`
      : (list ? `<ul>${list}</ul>` : '<div class="muted">Không có ảnh minh chứng.</div>')
        + `<div class="muted">${job.status === "RUNNING" ? "Đang chạy: tạm dừng rồi mới sửa được ảnh." : "Công việc đã xong, không sửa ảnh nữa."}</div>`}
    ${pr.editable && list ? `<details><summary>Vị trí dự kiến</summary><ul>${list}</ul></details>` : ""}
  </div>`;
}

function referenceCard(ctx) {
  const { d, job } = ctx;
  const r = d.production.reference;
  const chosen = r.chosen || null;
  const locked = REF_LOCKED.includes(job.status);
  const frames = Array.isArray(r.frames) ? r.frames : [];
  const faces = (r.face_scene_ids || []).join(", ");
  const up = state.refUpload && state.refUpload.jobId === job.job_id ? state.refUpload : null;
  const fromUpload = chosen && chosen.source === "upload";
  return `<div class="card stack" data-reference>
    <h3>Ảnh người tham chiếu</h3>
    <div class="muted">Hồ sơ này quay phần lớn cảnh bằng tay và nguyên liệu, thêm ${faces ? `cảnh <b>${esc(faces)}</b>` : "cảnh mở đầu và cảnh kết"}
      thấy mặt người trong ảnh tham chiếu. Ảnh được gắn vào ô prompt trên Flow làm thành phần. ${esc(r.note || "")}</div>
    ${chosen ? `<div class="row"><img class="ref-pick" src="${esc(chosen.url || "")}" alt="Ảnh tham chiếu đã chọn">
        <div class="note ok">Đang dùng ${esc(chosen.label || (fromUpload ? "ảnh anh tải lên" : `khung ${Number(chosen.frame_index) + 1}`))}${chosen.consent_at ? ` · xác nhận lúc ${esc(chosen.consent_at)}` : ""}.</div></div>`
      : '<div class="note warn">Chưa có ảnh tham chiếu. Sản xuất sẽ dừng ở bước “Ảnh tham chiếu” cho tới khi anh tải ảnh gương mặt hoặc chọn khung hình.</div>'}
    ${!locked ? `<div class="stack">
        <div class="row"><label class="btn">Tải ảnh gương mặt…<input type="file" accept="image/jpeg,image/png,image/webp,.jpg,.jpeg,.png,.webp" hidden data-ref-file></label>
          <span class="muted">Ảnh rõ mặt, chính diện, đủ sáng; JPG, PNG, WEBP, tối đa 20 MB.</span></div>
        ${up ? `<label class="ref-frame"><input type="radio" name="ref-frame" value="upload" ${up.busy ? "disabled" : "checked"}>
            <img src="${esc(up.url || "")}" alt="Ảnh gương mặt vừa tải"><span>${up.busy ? "Đang tải lên…" : esc(up.name || "Ảnh tải lên")}</span></label>` : ""}
      </div>` : ""}
    ${frames.length ? `${!locked ? '<div class="muted">Hoặc chọn 1 khung hình trong video gốc:</div>' : ""}
      <div class="ref-grid">${frames.map(f => `<label class="ref-frame">
        <input type="radio" name="ref-frame" value="${f.index}" ${!up && chosen && !fromUpload && chosen.frame_index === f.index ? "checked" : ""} ${locked ? "disabled" : ""}>
        <img src="${esc(f.url || "")}" alt="Khung ${f.index + 1}" loading="lazy"><span>Khung ${f.index + 1}</span></label>`).join("")}</div>`
      : '<div class="muted">Chưa có khung hình gốc: các khung được lưu sau bước phân tích video nguồn.</div>'}
    ${!locked ? `<label class="row"><input type="checkbox" data-ref-consent>
        <span>Tôi có quyền dùng hình ảnh người này để tạo video. Tôi hiểu Flow không bảo đảm khuôn mặt giống hệt.</span></label>
      <div class="row"><button class="btn primary" type="button" data-ref-save>Lưu ảnh tham chiếu</button>
        <span class="muted">Không mở Flow, không tốn credit. Sau khi lưu, bấm “Tiếp tục” nếu sản xuất đang dừng.</span></div>`
      : '<div class="muted">Đang chạy hoặc đã xong: không đổi ảnh tham chiếu lúc này.</div>'}
  </div>`;
}

function draftCard(ctx) {
  const { d } = ctx;
  const r = d.readiness || null;
  const missing = (r && Array.isArray(r.missing)) ? r.missing : [];
  const isDraft = d.job.status === "DRAFT";
  return `<div class="card stack" data-draft>
    <h3>${isDraft ? "Bắt đầu sản xuất" : "Bổ sung thông tin còn thiếu"}</h3>
    ${missing.length ? `<div class="note warn">Còn thiếu ${missing.length} mục trước khi chạy được:</div>
      <ul class="missing">${missing.map(m => `<li class="stack">
        <div><b>${esc(m.label || m.field)}</b>${MISSING_HELP[m.action] ? ` <span class="muted">– ${esc(MISSING_HELP[m.action])}</span>` : ""}</div>
        ${missingControl(m, d)}</li>`).join("")}</ul>`
      : r && r.ready ? '<div class="note ok">Đã đủ thông tin. Anh bấm “Bắt đầu sản xuất” để chạy.</div>' : ""}
    <div class="muted">Ứng dụng không dùng quá ngân sách credit đã đặt. Nếu không đọc được chi phí trên Flow, ứng dụng dừng lại
      chứ không coi là 0 credit.</div>
    <div class="row"><button class="btn primary big" type="button" data-act="start">${isDraft ? "Bắt đầu sản xuất" : "Chạy tiếp với thông tin này"}</button></div>
  </div>`;
}

const REF_SOURCE_TEXT = { ffprobe: "đo bằng ffprobe trên file gốc", metadata: "lấy từ metadata" };
const CONF_TEXT = { high: "độ tin cậy cao", medium: "độ tin cậy trung bình", low: "độ tin cậy thấp" };
function durationCard(du) {
  if (!du || typeof du !== "object") return "";
  const ref = du.reference;
  const tol = du.tolerance_seconds;
  const act = du.actual_seconds;
  const diff = act != null && du.target_seconds != null ? Math.abs(Number(act) - Number(du.target_seconds)) : null;
  const inTol = diff != null && tol != null ? diff <= Number(tol) + 1e-6 : null;
  const hist = Array.isArray(du.history) ? du.history : [];
  return `<div class="card stack">
    <h3>Thời lượng</h3>
    <dl class="summary">
      <dt>Video tham chiếu</dt><dd>${ref && ref.seconds != null ? `<b>${secs(ref.seconds)}</b> <span class="muted">(${esc(REF_SOURCE_TEXT[ref.source] || ref.source || "nguồn không rõ")}${ref.confidence ? ", " + esc(CONF_TEXT[ref.confidence] || ref.confidence) : ""})</span>`
        : '<span class="tag warn">Chưa rõ</span> <span class="muted">Cần file video gốc để đo; ứng dụng không đoán từ tên hay chú thích.</span>'}</dd>
      <dt>Mục tiêu</dt><dd>${du.target_seconds != null ? `<b>${secs(du.target_seconds)}</b>${du.target_is_reference ? ' <span class="muted">(bằng video tham chiếu)</span>'
          : du.target_source === "scene_count" ? ' <span class="muted">(đưa về khoảng làm được với số cảnh đã chọn)</span>' : ""}`
        : du.legacy_plan ? '<span class="muted">Không có – công việc này lập cảnh trước khi có kế hoạch thời lượng</span>' : '<span class="muted">chờ đo video tham chiếu</span>'}
        ${tol != null ? ` <span class="muted">· cho phép lệch ±${esc(Number(tol).toLocaleString("vi-VN"))} giây</span>` : ""}</dd>
      <dt>Thực tế</dt><dd>${act != null ? `<b>${secs(act)}</b> ${inTol == null ? "" : inTol ? '<span class="tag ok">trong mức cho phép</span>' : '<span class="tag bad">lệch quá mức cho phép</span>'}`
        : '<span class="muted">chưa có video cuối</span>'}</dd>
      ${du.scene_count_requested && !du.planned_scenes ? `<dt>Số cảnh</dt><dd>${esc(du.scene_count_requested)} cảnh <span class="muted">(anh chọn, chờ lập kế hoạch)</span></dd>` : ""}
      ${du.planned_scenes ? `<dt>Kế hoạch</dt><dd>${esc(du.planned_scenes)} cảnh${du.scene_count_requested ? ' <span class="muted">(số cảnh anh chọn)</span>' : ""}${du.trim_seconds ? ` · cắt bớt tổng ${secs(du.trim_seconds)}, chia cho các cảnh` : ""}</dd>` : ""}
    </dl>
    ${du.summary ? `<div class="muted">${esc(plain(du.summary))}</div>` : ""}
    ${hist.length ? `<details data-keep="planhist"><summary>Lịch sử đổi kế hoạch (${hist.length})</summary>
      <ul>${hist.map(h => `<li>${when(h.at)}: ${esc(h.from ?? "—")} → ${esc(h.to ?? "—")} cảnh${h.reason ? ` – ${esc(h.reason)}` : ""}</li>`).join("")}</ul></details>` : ""}
  </div>`;
}

// Lời đọc bằng hồ sơ giọng (chế độ thuyết minh ngoài hình).
const NARR_CHECK_CLS = { ok: "ok", warn: "warn", fail: "bad", unknown: "" };
function narrationCard(n) {
  if (n.mode && n.mode !== "voiceover") return narrationSwitchCard(n);
  const rows = Array.isArray(n.scenes) ? n.scenes : [];
  const cost = Array.isArray(n.cost) ? n.cost : [];
  const voices = Array.isArray(n.voices) ? n.voices : [];
  const where = n.provider_kind === "local" ? "xử lý trên máy này" : n.provider_kind === "api" ? "gửi lời tới dịch vụ ngoài" : "";
  return `<div class="card stack">
    <h3>Lời đọc bằng giọng cá nhân</h3>
    <div>Giọng: <b>${esc(n.voice_name || "chưa chọn")}</b>${n.voice_source ? ` <span class="muted">(${n.voice_source === "job" ? "giọng riêng của công việc" : "giọng mặc định lúc tạo công việc"})</span>` : ""}
      ${n.provider ? `<span class="muted"> · ${esc([n.provider, n.model, where].filter(Boolean).join(" · "))}</span>` : ""}</div>
    ${cost.length ? `<div class="muted">Chi phí công cụ báo về: ${esc(cost.join("; "))}</div>` : ""}
    ${rows.length ? `${n.ok ? "" : '<div class="note warn">Lời đọc chưa đạt hoặc chưa hoàn tất. Xem kết quả từng cảnh bên dưới.</div>'}
      <ol class="script-scenes">${rows.map(r => `<li class="stack">
        <div><b>Cảnh ${esc(r.scene_id)}</b>${r.seconds != null ? ` <span class="muted">${secs(r.seconds)}</span>` : ' <span class="muted">(không có lời)</span>'}</div>
        ${r.text ? `<div>${esc(plain(r.text))}</div>` : ""}
        ${r.url ? `<div class="row"><audio controls preload="none" src="${esc(r.url)}"></audio><a class="btn" href="${esc(r.url)}" download="loi_doc_${esc(r.scene_id)}.wav">Tải</a></div>` : ""}
        ${(r.checks || []).length ? `<div class="muted">${r.checks.map(c => `<span class="tag ${NARR_CHECK_CLS[c.status] || ""}">${esc(c.label)}</span> ${esc(c.detail)}`).join("<br>")}</div>` : ""}
        ${(r.joins || []).length ? `<div class="muted">Nghe kỹ điểm nối ở giây: ${esc(r.joins.join(", "))}</div>` : ""}
      </li>`).join("")}</ol>` : '<div class="muted">Chưa đọc lời.</div>'}
    ${n.changeable ? (voices.length ? `<div class="row">
        <label class="field">Đổi giọng cho công việc này<select data-job-voice>${voices.map(v => `<option value="${esc(v.id)}" ${v.id === n.voice_profile_id ? "selected" : ""}>${esc(v.name)}${v.ready ? "" : " (công cụ chưa sẵn sàng)"}</option>`).join("")}</select></label>
        <button class="btn" type="button" data-job-voice-save>Đổi giọng</button></div>`
      : '<div class="row"><span class="muted">Chưa có hồ sơ giọng đã nghe duyệt.</span><button class="btn" type="button" data-act="voices">Mở trang Giọng nói</button></div>') : ""}
    <ul class="muted">${(n.limits || []).map(x => `<li>${esc(x)}</li>`).join("")}</ul>
  </div>`;
}

// Công việc đang để Flow tự đọc lời (hoặc không lời): mời chuyển sang đọc lời bằng giọng cá nhân.
function narrationSwitchCard(n) {
  const sw = n.switch || {};
  if (!sw.available) return "";   // đã gửi cảnh lên Flow hoặc đang chạy: không chuyển được, khỏi làm rối trang
  const voices = Array.isArray(n.voices) ? n.voices : [];
  const now = n.mode === "ai" ? "Flow tự đọc lời trong clip (giọng do Flow tạo)" : "không có lời thoại";
  let action = "";
  if (!voices.length) {
    action = '<div class="row"><span class="muted">Chưa có hồ sơ giọng đã nghe duyệt.</span><button class="btn" type="button" data-act="voices">Mở trang Giọng nói</button></div>';
  } else {
    const def = voices.find(v => v.is_default);
    action = `<div class="row">
        <label class="field">Giọng đọc<select data-job-voice>${voices.map(v => `<option value="${esc(v.id)}" ${def ? (v.id === def.id ? "selected" : "") : ""}>${esc(v.name)}${v.is_default ? " (mặc định)" : ""}${v.ready ? "" : " (công cụ chưa sẵn sàng)"}</option>`).join("")}</select></label>
        <button class="btn primary" type="button" data-job-voice-switch>Dùng giọng cá nhân cho video này</button></div>
      <div class="muted">Kịch bản sẽ được viết lại thành lời thuyết minh, đọc bằng giọng đã chọn rồi ghép lên video; tiếng của clip Flow bị tắt khi dựng. Không tốn credit.</div>`;
  }
  return `<div class="card stack">
    <h3>Lời đọc bằng giọng cá nhân</h3>
    <div>Công việc này: <b>${esc(now)}</b>.${n.default_voice ? ` Giọng mặc định hiện tại: <b>${esc(n.default_voice)}</b>.` : ""}</div>
    ${action}
  </div>`;
}

const SCENE_STATE_CLS = { downloaded: "ok", failed: "bad", unknown: "bad", submitting: "warn" };
const VOICE_TEXT = { same: ["Giọng khớp", "ok"], different: ["Giọng khác", "bad"], no_speech: ["Không có lời", ""],
  too_short: ["Lời quá ngắn để so", ""], no_audio: ["Không có âm thanh", ""], error: ["Không so được giọng", "warn"] };
function voiceBadge(v) {
  if (!v || !VOICE_TEXT[v.status]) return "";
  const [text, cls] = VOICE_TEXT[v.status];
  const score = v.score != null && (v.status === "same" || v.status === "different") ? ` (${Number(v.score).toFixed(2)})` : "";
  return `<div><span class="tag ${cls}">${esc(text + score)}</span></div>`;
}
function voiceNote(v) {
  if (!v || !v.verdict || v.verdict === "skipped" || v.verdict === "not_enough" && !v.message) return "";
  const cls = v.verdict === "mixed" ? "bad" : v.verdict === "consistent" ? "ok" : "warn";
  return `<div class="note ${cls}">Giọng đọc: ${esc(plain(v.message || ""))}${v.stale ? " (kết quả cũ, clip đã đổi sau lần kiểm tra)" : ""}</div>`;
}
function voiceRedoBox(r, last) {
  if (r && r.available) {
    const list = r.scenes.map(x => `cảnh ${esc(x.index ?? x.scene_id)}`).join(", ");
    return `<div class="note warn stack">
      <div>Có ${esc(r.scenes.length)} cảnh bị gắn “Giọng khác” (${list}). Tạo lại đúng những cảnh này trên Flow,
        <b>tốn khoảng ${esc(r.estimated_credits)} credit</b> (ước tính từ lần tạo trước). Sau đó ứng dụng so giọng lại và dựng lại video;
        bản video hiện tại được giữ trong final/previous. Clip mới <b>vẫn có thể lệch giọng</b> vì Flow chọn giọng ngẫu nhiên, nên không đảm bảo kết quả.</div>
      <div><button class="btn danger" type="button" data-voice-redo>Tạo lại cảnh lệch giọng (~${esc(r.estimated_credits)} credit)</button></div></div>`;
  }
  if (last && last.at) {
    return `<div class="note">Lần tạo lại gần nhất: ${last.scenes.map(esc).join(", ")} (xác nhận ${esc(last.confirmed_credits)} credit).</div>`;
  }
  return "";
}
function sceneRedoPanel(jobId, r) {
  const x = r.redo;
  if (!x || !x.available) return x && x.reason && r.status === "downloaded" ? `<div class="muted">${esc(x.reason)}</div>` : "";
  const key = `redo:${jobId}:${r.scene_id}`;
  return `<details class="scene-redo" data-keep="${esc(key)}" ${keepOpen(key)} data-scene="${esc(r.scene_id)}">
    <summary>Sửa cảnh này</summary>
    <div class="stack">
      <div class="muted">Chỉ cảnh ${esc(r.index ?? r.scene_id)} được tạo lại; các cảnh khác giữ nguyên clip. Tốn khoảng <b>${esc(x.credits)} credit</b> (ước tính).</div>
      <label class="field">Anh muốn đổi gì ở cảnh này?
        <textarea rows="2" maxlength="1000" data-redo-instr placeholder="Ví dụ: đổi sang góc quay cận cảnh hơn, bỏ chữ trên hình, ánh sáng ấm hơn…"></textarea></label>
      <div><button class="btn" type="button" data-redo-ai>Nhờ AI sửa prompt</button> <span class="muted" data-redo-changes></span></div>
      <label class="field">Prompt của cảnh (anh có thể tự sửa trực tiếp)
        <textarea rows="8" maxlength="8000" data-redo-prompt>${esc(x.prompt || "")}</textarea></label>
      <div><button class="btn danger" type="button" data-redo-go>Tạo lại cảnh này (~${esc(x.credits)} credit)</button></div>
    </div></details>`;
}
function scenesCard(ctx) {
  const p = ctx.d.production || {};
  let rows = Array.isArray(p.scene_states) ? p.scene_states : [];
  const planned = (p.duration && Array.isArray(p.duration.scenes)) ? p.duration.scenes : [];
  if (!rows.length && planned.length) rows = planned.map(x => ({ index: x.index, status: "pending", label: "Chưa tạo",
    gen_seconds: x.gen_seconds, use_seconds: x.use_seconds, start: x.start, end: x.end }));
  if (!rows.length) return "";
  const done = rows.filter(r => r.status === "downloaded").length;
  const sent = p.scenes_submitted;
  const cost = p.cost_estimate && p.cost_estimate.total != null ? p.cost_estimate.total : null;
  const num = v => Number(v).toLocaleString("vi-VN", { maximumFractionDigits: 2 });
  return `<div class="card stack">
    <div class="row spread"><h3>Các cảnh</h3>
      <span class="muted">${sent != null ? `đã gửi ${esc(sent)} · ` : ""}đã tải <b>${esc(done)}/${esc(rows.length)}</b>${cost != null ? ` · ước tính ${esc(cost)} credit` : ""}</span></div>
    ${voiceNote(p.voice)}
    ${voiceRedoBox(p.voice_redo, p.voice_redo_last)}
    ${p.scene_redo_last && p.scene_redo_last.at ? `<div class="note">Lần sửa cảnh gần nhất: ${esc(p.scene_redo_last.scene_id)} (xác nhận ${esc(p.scene_redo_last.confirmed_credits)} credit).</div>` : ""}
    <div class="table-wrap"><table class="scenes">
      <tr><th>Cảnh</th><th>Độ dài tạo</th><th>Dùng</th><th>Vị trí trong video</th><th>Trạng thái</th><th>Clip</th></tr>
      ${rows.map(r => `<tr>
        <td><b>${esc(r.index ?? "")}</b></td>
        <td>${secs(r.gen_seconds) || "—"}</td>
        <td>${secs(r.use_seconds) || "—"}</td>
        <td>${r.start != null && r.end != null ? `${esc(num(r.start))}–${esc(num(r.end))} giây` : "—"}</td>
        <td><span class="tag ${SCENE_STATE_CLS[r.status] || ""}">${esc(r.label || r.status || "")}</span>
          ${r.attempts ? `<div class="muted">${esc(r.attempts)} lần tạo</div>` : ""}
          ${voiceBadge(r.voice)}
          ${r.error ? `<div class="note warn">${esc(plain(r.error))}</div>` : ""}</td>
        <td>${r.clip_url ? `<video class="clip" controls preload="metadata" src="${esc(r.clip_url)}"></video>` : '<span class="muted">—</span>'}
          ${sceneRedoPanel(ctx.job.job_id, r)}</td>
      </tr>`).join("")}
    </table></div>
  </div>`;
}

function configCard(ctx) {
  const { d, job } = ctx;
  const p = d.production || {};
  const cost = p.cost_estimate;
  return `<details class="card" data-keep="cfg:${esc(job.job_id)}" ${keepOpen("cfg:" + job.job_id)}><summary>Cấu hình và ngân sách</summary>
    <div class="stack">
      <div>Cấu hình model: ${job.gen_config_line ? `${esc(job.gen_config_line)} <span class="muted">(${job.gen_config_custom ? "cấu hình riêng" : "mặc định đã lưu"})</span>` : '<span class="muted">chưa có</span>'}</div>
      <div>Ngân sách: ${p.credit_budget != null ? `${esc(p.credit_budget)} credit` : '<span class="muted">chưa cấp</span>'} · đã dùng ${esc(p.credits_used ?? d.credits_committed ?? 0)} credit${p.retries != null ? ` · thử lại tối đa ${esc(p.retries)} lần mỗi cảnh` : ""}</div>
      ${cost && cost.by_duration ? `<div class="muted">Chi phí đọc trên Flow: ${esc(Object.entries(cost.by_duration).map(([k, v]) => `clip ${k} giây = ${v} credit`).join(", "))}${cost.at ? ` (lúc ${when(cost.at)})` : ""}</div>` : ""}
    </div></details>`;
}

function progressCard(ctx) {
  const { d, job } = ctx;
  const p = d.production || {};
  const stages = Array.isArray(p.stages) ? p.stages : [];
  const used = p.credits_used ?? d.credits_committed;
  const budget = p.credit_budget ?? job.credit_budget;
  const total = Number(p.scenes_total) || 0;
  const done = Number(p.scenes_done) || 0;
  return `<div class="card stack">
    <h3>Tiến độ</h3>
    <div class="headline">${esc(p.progress_label || JOB_STATUS_TEXT[job.status] || job.status)}</div>
    ${total > 0 ? `<div class="row"><progress max="${total}" value="${Math.min(done, total)}" aria-label="Số cảnh đã tải"></progress>
      <span class="muted">${esc(done)}/${esc(total)} cảnh đã tải</span></div>` : ""}
    ${stages.length ? `<ol class="stepper">${stages.map((s, i) => {
      const st = STAGE_TEXT[s.status] ? s.status : "pending";
      return `<li class="st-${st}" ${p.current_stage && p.current_stage === s.key ? 'aria-current="step"' : ""}>
        <span class="dot" aria-hidden="true">${STAGE_ICON[st] || i + 1}</span>
        <div><div><b>${esc(s.label || s.key)}</b> <span class="muted">${esc(STAGE_TEXT[st])}</span></div>
          ${s.detail ? `<div class="muted">${esc(plain(s.detail))}</div>` : ""}</div></li>`;
    }).join("")}</ol>` : ""}
    <div class="muted">Credit đã dùng: <b>${esc(used ?? 0)}</b> / ${budget != null ? `${esc(budget)} credit` : "chưa đặt ngân sách"}</div>
  </div>`;
}

function qcHtml(qc) {
  if (!qc) return "";
  if (typeof qc !== "object") return `<div class="muted">Kiểm tra: ${esc(qc)}</div>`;
  const passed = qc.passed ?? qc.passed_automatic_checks;
  return `<div class="stack">
    ${passed != null ? `<div>Kiểm tra file: ${passed ? '<span class="tag ok">ĐẠT</span>' : '<span class="tag bad">KHÔNG ĐẠT</span>'}</div>` : ""}
    ${(Array.isArray(qc.errors) ? qc.errors : []).length ? `<div class="note bad">${esc(qc.errors.map(plain).join("; "))}</div>` : ""}
    ${(Array.isArray(qc.warnings) ? qc.warnings : []).length ? `<div class="note warn">${esc(qc.warnings.map(plain).join("; "))}</div>` : ""}
    ${jsonDetails(qc, "Chi tiết kiểm tra")}
  </div>`;
}

function finalCard(ctx) {
  const { d, job, jobId } = ctx;
  const fin = d.final || {};
  const sum = fin.summary || {};
  const review = d.review || null;
  const base = `/api/jobs/${encodeURIComponent(jobId)}`;
  return `<div class="card stack final">
    <div class="row spread"><h2>Video hoàn chỉnh</h2>${jobTag(job.status)}</div>
    ${fin.video_url ? `<video class="final-video" controls preload="metadata" src="${esc(fin.video_url)}"></video>`
      : '<div class="note">Chưa có file video cuối.</div>'}
    <dl class="summary">
      ${sum.title ? `<dt>Tiêu đề</dt><dd>${esc(plain(sum.title))}</dd>` : ""}
      <dt>Dành cho ai</dt><dd>${sum.audience ? esc(plain(sum.audience)) : '<span class="muted">—</span>'}</dd>
      <dt>Lợi ích</dt><dd>${sum.benefit ? esc(plain(sum.benefit)) : '<span class="muted">—</span>'}</dd>
    </dl>
    ${fin.overlays && fin.overlays.subtitles ? `<div class="note warn">Bản này còn phụ đề chèn trên hình (dựng theo cách cũ). Bấm “Dựng lại” để dựng lại từ các clip đã tải — không mở Flow, không tốn credit, bản cũ vẫn được giữ.</div>`
      : fin.overlays ? `<div class="muted">Không phụ đề, không chữ, không nhạc nền do ứng dụng chèn. ${((d.production || {}).narration || {}).mode === "voiceover"
          ? "Tiếng trong video là lời đọc bằng hồ sơ giọng; tiếng của clip Flow đã tắt. Không đồng bộ khẩu hình."
          : "Tiếng trong video là tiếng của clip Flow."}${fin.overlays.evidence_images ? ` Có chèn <b>${esc(fin.overlays.evidence_images)}</b> ảnh minh chứng anh cung cấp.` : ""}</div>` : ""}
    ${fin.actual_seconds != null ? `<div>Thời lượng thật (ffprobe): <b>${secs(fin.actual_seconds)}</b>${fin.gate && fin.gate.target_seconds != null ? ` · mục tiêu ${secs(fin.gate.target_seconds)}` : ""}</div>` : ""}
    ${fin.gate && Array.isArray(fin.gate.blocking) && fin.gate.blocking.length ? `<div class="note bad"><b>Chưa đủ điều kiện duyệt:</b><ul>${fin.gate.blocking.map(x => `<li>${esc(plain(x))}</li>`).join("")}</ul></div>` : ""}
    ${qcHtml(fin.qc)}
    ${review && review.note ? `<div class="note">Ghi chú duyệt: ${esc(review.note)}</div>` : ""}
    ${job.status === "REVIEW" ? `<div class="stack review">
      <label class="field">Ghi chú (bắt buộc khi yêu cầu sửa)<textarea data-review-note maxlength="4000" placeholder="Ví dụ: cảnh 2 nói chậm hơn, đổi câu mở đầu"></textarea></label>
      <div class="row">
        <button class="btn primary big" type="button" data-review="approve">Duyệt</button>
        <button class="btn" type="button" data-review="change">Yêu cầu sửa</button>
        <button class="btn danger" type="button" data-review="reject">Loại</button>
        <button class="btn" type="button" data-reassemble title="Nối lại các clip đã tải (kèm ảnh minh chứng nếu có); không mở Flow, không tốn credit">Dựng lại</button>
      </div>
      <div class="muted">Không tự đăng: “Duyệt” chỉ ghi nhận video đạt, ứng dụng không đăng video lên TikTok hay bất cứ đâu.
        “Yêu cầu sửa” tạo một lượt làm lại theo ghi chú của anh.</div>
    </div>` : ""}
    <div class="row">
      ${fin.video_url ? `<a class="btn" href="${esc(fin.download_url || base + "/final.mp4")}" download>Tải video</a>
        <button class="btn" type="button" data-zip>Tải ZIP (video + kịch bản)</button>` : ""}
    </div>
    <div data-zip-out></div>
  </div>`;
}

function claimText(c) {
  if (c == null) return "";
  if (typeof c !== "object") return String(c);
  return plain(c.text ?? c.claim ?? c.statement ?? c.content ?? "");
}
function claimEvidence(c) {
  if (!c || typeof c !== "object") return [];
  const ev = c.evidence_ids ?? c.evidence ?? c.sources ?? [];
  const list = Array.isArray(ev) ? ev : [ev];
  return list.map(x => (x && typeof x === "object") ? (x.id ?? x.evidence_id ?? JSON.stringify(x)) : x).filter(x => x != null && x !== "");
}
function analysisCard(p) {
  const a = p.analysis, s = p.script, ev = p.evidence;
  if (!a && !s && !ev && !p.dialogue) return "";
  let aHtml = "";
  if (a && typeof a === "object" && !Array.isArray(a)) {
    const claims = Array.isArray(a.claims) ? a.claims : [];
    aHtml = `<div class="stack"><h3>Phân tích video nguồn</h3>
      <dl class="summary">
        ${a.audience != null ? `<dt>Dành cho ai</dt><dd>${esc(plain(a.audience))}</dd>` : ""}
        ${a.benefit != null ? `<dt>Lợi ích</dt><dd>${esc(plain(a.benefit))}</dd>` : ""}
      </dl>
      ${claims.length ? `<div><b>Các ý chính</b></div><ul class="claims">${claims.map(c => {
        const ids = claimEvidence(c);
        return `<li>${esc(claimText(c)) || '<span class="muted">(không có nội dung)</span>'}
          <div class="muted">${ids.length ? `Bằng chứng: <span class="mono">${esc(ids.join(", "))}</span>` : '<span class="tag warn">chưa có bằng chứng</span>'}</div></li>`;
      }).join("")}</ul>` : ""}
      ${jsonDetails(a)}</div>`;
  } else if (a) aHtml = `<div class="stack"><h3>Phân tích video nguồn</h3>${jsonDetails(a)}</div>`;
  let eHtml = "";
  if (ev && typeof ev === "object") {
    const miss = Array.isArray(ev.missing) ? ev.missing : [];
    eHtml = `<div class="muted">Tư liệu nguồn: ${ev.has_content ? `có nội dung${ev.items_count != null ? ` (${esc(ev.items_count)} mục)` : ""}` : "chưa có nội dung"}${miss.length ? ` · còn thiếu: ${esc(miss.map(plain).join(", "))}` : ""}</div>`;
    const fd = (Array.isArray(ev.items) ? ev.items : []).find(i => i && i.kind === "frame_description");
    if (fd) eHtml += `<details data-keep="frames" ${keepOpen("frames", false)}><summary>${esc(fd.label || "Diễn biến hình ảnh")}</summary>
      <pre class="mono" style="white-space:pre-wrap">${esc(fd.text || "")}</pre></details>`;
  }
  let sHtml = "";
  const dl = p.dialogue && typeof p.dialogue === "object" ? p.dialogue : null;
  const spokenLabel = dl && dl.mode === "ai" ? "Lời thoại (Flow đọc)"
    : dl && dl.mode === "voiceover" ? "Lời đọc (giọng cá nhân)" : "Lời thuyết minh (chỉ lưu)";
  if (s && typeof s === "object" && !Array.isArray(s)) {
    const sc = Array.isArray(s.scenes) ? s.scenes : [];
    sHtml = `<details data-keep="script" ${keepOpen("script", true)}><summary>Kịch bản${s.title ? `: ${esc(plain(s.title))}` : ""}${sc.length ? ` (${sc.length} cảnh)` : ""}</summary>
      <ol class="script-scenes">${sc.map((x, i) => {
        if (!x || typeof x !== "object") return `<li>${esc(plain(x))}</li>`;
        const narration = x.narration_vi ?? x.narration ?? x.voiceover ?? x.text;
        const prompt = x.prompt ?? x.visual_prompt;
        return `<li class="stack"><div><b>Cảnh ${esc(x.scene_id ?? x.id ?? i + 1)}</b>${x.duration_seconds != null ? ` <span class="muted">${esc(x.duration_seconds)} giây</span>` : ""}</div>
          ${narration != null ? `<div>${spokenLabel}: ${esc(plain(narration)) || '<span class="muted">(không nói)</span>'}</div>` : ""}
          ${prompt != null ? `<div class="mono muted">${esc(plain(prompt))}</div>` : ""}</li>`;
      }).join("")}</ol>
      ${jsonDetails(s)}</details>`;
  } else if (s) sHtml = `<div class="stack"><h3>Kịch bản</h3>${jsonDetails(s)}</div>`;
  const dHtml = dl ? `<div class="muted">Lời thoại: <b>${esc(dl.label || dl.mode)}</b>${dl.voice_label ? ` · ${esc(dl.voice_label)}` : ""}</div>` : "";
  return `<div class="card stack">${aHtml}${eHtml}${dHtml}${sHtml}</div>`;
}

// Ô tải file dùng chung (biểu mẫu sản xuất và mục “thiếu file” ở công việc nháp).
// Ảnh minh chứng: items = [{id?, file_id?, name, note, scene_id, url, busy, info}] (mảng được sửa tại chỗ).
const PROOF_MAX = 5;
function proofEditorHtml() {
  return `<div class="proof-list" data-proof-list data-fill="proof"></div>
    <div class="row">
      <label class="btn" data-proof-add>Thêm ảnh…<input type="file" accept="image/jpeg,image/png,image/webp,.jpg,.jpeg,.png,.webp" multiple hidden data-proof-pick></label>
      <span class="muted" data-proof-count></span>
    </div>`;
}
function bindProofEditor(root, items, opts = {}) {
  const list = root.querySelector("[data-proof-list]");
  const pick = root.querySelector("[data-proof-pick]");
  const scenes = Array.isArray(opts.scenes) ? opts.scenes : null;
  const changed = () => { state.dirty = true; if (opts.onChange) opts.onChange(); };
  const draw = () => {
    setHTML(list, items.map((it, k) => `<div class="proof-item" data-k="${k}">
        ${it.url ? `<img class="proof-thumb" src="${esc(it.url)}" alt="Ảnh minh chứng ${esc(it.name || "")}">`
          : '<div class="proof-thumb empty">Ảnh</div>'}
        <div class="stack grow">
          <div class="row spread"><b>${esc(it.id || "Ảnh mới")}</b><span class="muted small">${esc(it.name || "")}</span></div>
          ${it.busy ? '<div class="muted">Đang tải lên…</div>' : ""}
          ${it.missing ? '<div class="note bad">Không thấy file ảnh trên máy. Gỡ ảnh này rồi tải lại.</div>' : ""}
          <label class="field">Ghi chú (ảnh nói về điều gì)<input data-proof-note maxlength="300" value="${esc(it.note || "")}" placeholder="Ví dụ: hoá đơn mua nguyên liệu, giấy chứng nhận ATTP"></label>
          ${scenes && scenes.length ? `<label class="field">Chèn vào cảnh<select data-proof-scene>
              <option value="">Tự chọn${it.planned ? ` (đang xếp: ${esc(it.planned)})` : ""}</option>
              ${scenes.map(s => `<option value="${esc(s.id)}" ${s.id === it.scene_id ? "selected" : ""}>${esc(s.id)}${s.label ? " · " + esc(s.label) : ""}</option>`).join("")}
            </select></label>` : ""}
          ${it.skipped ? `<div class="note warn">${esc(it.skipped)}</div>` : ""}
          <div><button class="btn danger" type="button" data-proof-remove>Gỡ ảnh</button></div>
        </div>
      </div>`).join("") || '<div class="muted">Chưa có ảnh minh chứng.</div>');
    root.querySelector("[data-proof-count]").textContent = `${items.length}/${PROOF_MAX} ảnh · JPG, PNG, WEBP, tối đa 20 MB mỗi ảnh`;
    root.querySelector("[data-proof-add]").classList.toggle("hidden", items.length >= PROOF_MAX);
    list.querySelectorAll(".proof-item").forEach(row => {
      const it = items[Number(row.dataset.k)];
      row.querySelector("[data-proof-note]").oninput = e => { it.note = e.target.value; changed(); };
      const sel = row.querySelector("[data-proof-scene]");
      if (sel) sel.onchange = () => { it.scene_id = sel.value || null; changed(); };
      row.querySelector("[data-proof-remove]").onclick = () => {
        if (it.busy) { toast("Ảnh đang tải lên, chờ xong rồi gỡ.", true); return; }
        items.splice(items.indexOf(it), 1); changed(); draw();
      };
    });
  };
  pick.onchange = async () => {
    const files = Array.from(pick.files || []);
    pick.value = "";
    const room = PROOF_MAX - items.length;
    if (files.length > room) toast(`Chỉ thêm được ${room} ảnh nữa (tối đa ${PROOF_MAX}).`, true);
    const jobs = files.slice(0, Math.max(0, room)).map(async file => {
      const it = { name: file.name, note: "", scene_id: null, url: URL.createObjectURL(file), busy: true };
      items.push(it); changed(); draw();
      try {
        const out = await uploadFile(file, null, "/api/uploads/image");
        it.file_id = out.file_id; it.name = out.name || file.name;
      } catch (e) {
        items.splice(items.indexOf(it), 1);
        toast(`Ảnh ${file.name}: ${e.message}`, true);
      } finally {
        it.busy = false; draw();
      }
    });
    await Promise.all(jobs);
  };
  draw();
  return { busy: () => items.some(i => i.busy), redraw: draw };
}

function uploadWidget(key, done) {
  return `<div class="upload stack" data-upload="${esc(key)}" data-keep-dom="up:${esc(key)}:${esc(done ? done.file_id : "")}" ${done ? `data-file-id="${esc(done.file_id)}"` : ""}>
    <label class="field">Chọn file video<input type="file" accept="video/*,.mp4,.mov,.webm,.mkv" data-up-input></label>
    <progress class="${done ? "" : "hidden"}" max="100" value="${done ? 100 : 0}" data-up-bar aria-label="Tiến độ tải lên"></progress>
    <div class="muted" data-up-msg aria-live="polite">${done ? `Đã tải lên: ${esc(done.name)} (${size(done.size)})` : ""}</div>
  </div>`;
}
function bindUpload(box, onDone) {
  if (!box) return;
  const input = box.querySelector("[data-up-input]");
  const bar = box.querySelector("[data-up-bar]");
  const msg = box.querySelector("[data-up-msg]");
  listen(input, "change", async () => {
    const file = input.files[0];
    if (!file) return;
    delete box.dataset.fileId;
    box.dataset.busy = "1";
    bar.classList.remove("hidden"); bar.value = 0;
    msg.textContent = `Đang tải lên ${file.name}…`;
    try {
      const out = await uploadFile(file, (loaded, total) => {
        const pct = Math.round(loaded / total * 100);
        bar.value = pct;
        msg.textContent = `Đang tải lên ${pct}% (${size(loaded)} / ${size(total)})`;
      });
      bar.value = 100;
      box.dataset.fileId = out.file_id;
      const info = { file_id: out.file_id, name: out.name || file.name, size: out.size ?? file.size };
      msg.textContent = `Đã tải lên: ${info.name} (${size(info.size)})`;
      if (onDone) onDone(info);
    } catch (e) {
      bar.classList.add("hidden");
      msg.textContent = "Tải lên không được: " + e.message;
      toast(e.message, true);
    } finally {
      delete box.dataset.busy;
    }
  });
}

async function zipInto(btn, jobId) {
  const card = btn.closest(".card");
  const out = card && card.querySelector("[data-zip-out]");
  try {
    btn.disabled = true;
    toast("Đang đóng gói…");
    const z = await api("POST", `/api/jobs/${encodeURIComponent(jobId)}/zip`);
    if (out) out.innerHTML = `<div class="note ok">Đã tạo ${esc(z.name)} (${size(z.size)}). <a href="${esc(z.url)}" download>Tải ZIP</a></div>`;
  } catch (e) { toast(e.message, true); }
  finally { btn.disabled = false; }
}

function job_status_review(d) { return !!(d.job && d.job.status === "REVIEW"); }

function bindProductionPage(el, jobId, d) {
  const base = `/api/jobs/${encodeURIComponent(jobId)}`;
  el.querySelectorAll("[data-zip]").forEach(b => b.onclick = () => zipInto(b, jobId));
  const on = (name, fn) => el.querySelectorAll(`[data-act="${name}"]`).forEach(b => b.onclick = () => fn(b));
  on("refresh", () => { state.dirty = false; render(); });
  on("settings", () => goTab("settings"));
  on("voices", () => goTab("voices"));
  const jv = el.querySelector("[data-job-voice-save]");
  if (jv) jv.onclick = async () => {
    const pick = el.querySelector("[data-job-voice]");
    if (!pick || !pick.value) { toast("Chọn một hồ sơ giọng đã nghe duyệt.", true); return; }
    if (!confirm("Đổi giọng riêng của công việc này? Lời đã đọc (nếu có) sẽ được đọc lại bằng giọng mới khi chạy tiếp.")) return;
    jv.disabled = true;
    const out = await act(() => api("POST", `${base}/voice`, { voice_profile_id: pick.value }),
      o => `Công việc dùng giọng “${o.name}”. Bấm “Tiếp tục” để chạy.`);
    if (!out) jv.disabled = false;
  };
  const js = el.querySelector("[data-job-voice-switch]");
  if (js) js.onclick = async () => {
    const pick = el.querySelector("[data-job-voice]");
    if (!pick || !pick.value) { toast("Chọn một hồ sơ giọng đã nghe duyệt.", true); return; }
    if (!confirm("Chuyển công việc này sang đọc lời bằng giọng cá nhân? Kịch bản sẽ được viết lại thành lời thuyết minh.")) return;
    js.disabled = true;
    const out = await act(() => api("POST", `${base}/voice`, { voice_profile_id: pick.value }),
      o => `Công việc dùng giọng “${o.name}”. Bấm “Tiếp tục” để chạy.`);
    if (!out) js.disabled = false;
  };
  on("pause", () => act(() => api("POST", `${base}/pause`), "Đã yêu cầu tạm dừng. Sẽ dừng sau bước hiện tại."));
  on("resume", () => act(() => api("POST", `${base}/resume`), "Đã cho chạy tiếp."));
  on("delete", () => deleteJob(jobId, (d.job && d.job.recipe_name) || jobId, () => { state.jobId = null; }));
  on("recheck", () => act(() => api("POST", `${base}/recheck-flow`),
    "Đã xếp tác vụ kiểm tra lại trên Flow (không bấm tạo, không tốn credit)."));
  const draft = el.querySelector("[data-draft]");
  if (draft) {
    bindUpload(draft.querySelector("[data-upload]"), info => { state.draftFiles[jobId] = info; });
    on("start", async b => {
      const body = {};
      const missing = ((d.readiness && d.readiness.missing) || []);
      const budgetEl = draft.querySelector('[data-miss="set_budget"]');
      if (budgetEl) {
        const raw = budgetEl.value.trim();
        if (!/^\d+$/.test(raw) || parseInt(raw, 10) < 1) { toast("Ngân sách credit phải là số nguyên từ 1 trở lên.", true); budgetEl.focus(); return; }
        body.credit_budget = parseInt(raw, 10);
      }
      const reqEl = draft.querySelector('[data-miss="edit_request"]');
      if (reqEl) {
        if (!reqEl.value.trim()) { toast("Anh viết yêu cầu thay đổi trước nhé.", true); reqEl.focus(); return; }
        body.request = reqEl.value.trim();
      }
      const up = draft.querySelector("[data-upload]");
      if (up) {
        if (up.dataset.busy) { toast("File đang tải lên, chờ xong rồi bấm lại.", true); return; }
        if (!up.dataset.fileId && missing.some(m => m.action === "upload")) { toast("Chọn file video nguồn trước.", true); return; }
        if (up.dataset.fileId) body.file_id = up.dataset.fileId;
      }
      b.disabled = true;
      const out = await act(() => api("POST", `${base}/start`, body), "Đã bắt đầu sản xuất. Tiến độ hiện ở trang này.");
      if (out) delete state.draftFiles[jobId];
      else b.disabled = false;
    });
  }
  const refBox = el.querySelector("[data-reference]");
  const refSave = refBox && refBox.querySelector("[data-ref-save]");
  const refFile = refBox && refBox.querySelector("[data-ref-file]");
  if (refFile) refFile.onchange = async () => {
    const file = (refFile.files || [])[0];
    refFile.value = "";
    if (!file) return;
    const up = { jobId, name: file.name, url: URL.createObjectURL(file), busy: true };
    state.refUpload = up; state.dirty = false; await render();
    try {
      const out = await uploadFile(file, null, "/api/uploads/image");
      up.file_id = out.file_id; up.name = out.name || file.name;
    } catch (e) {
      if (state.refUpload === up) state.refUpload = null;
      toast(`Ảnh ${file.name}: ${e.message}`, true);
    } finally {
      up.busy = false; state.dirty = false; await render();
    }
  };
  if (refSave) refSave.onclick = async () => {
    const pick = refBox.querySelector('input[name="ref-frame"]:checked');
    const up = state.refUpload && state.refUpload.jobId === jobId ? state.refUpload : null;
    if (up && up.busy) { toast("Ảnh gương mặt đang tải lên, chờ xong rồi lưu.", true); return; }
    if (!pick) { toast("Anh tải ảnh gương mặt hoặc chọn 1 khung hình thấy rõ mặt trước.", true); return; }
    if (!refBox.querySelector("[data-ref-consent]").checked) { toast("Cần đánh dấu xác nhận quyền dùng hình ảnh.", true); return; }
    refSave.disabled = true;
    const useUpload = pick.value === "upload" && up && up.file_id;
    const out = await act(() => useUpload
      ? api("POST", `${base}/reference/image`, { file_id: up.file_id, consent: true })
      : api("POST", `${base}/reference`, { frame_index: parseInt(pick.value, 10), consent: true }),
      "Đã lưu ảnh tham chiếu (không tốn credit).");
    if (out && useUpload) { state.refUpload = null; await render(); }
    if (!out) refSave.disabled = false;
  };
  const proofBox = el.querySelector("[data-proof-card]");
  const pr = d.production && d.production.proof;
  if (proofBox && pr && pr.editable && proofBox.querySelector("[data-proof-list]")) {
    const items = (pr.images || []).map(i => ({ id: i.id, name: i.name, note: i.note, scene_id: i.scene_id, url: i.url,
      missing: !i.exists, skipped: i.skipped, planned: i.planned_scene }));
    const ed = bindProofEditor(proofBox, items, { scenes: pr.scenes });
    const save = proofBox.querySelector("[data-proof-save]");
    save.onclick = async () => {
      if (ed.busy()) { toast("Ảnh đang tải lên, chờ xong rồi lưu.", true); return; }
      save.disabled = true;
      const body = { items: items.map(i => ({ ...(i.id ? { id: i.id } : { file_id: i.file_id }), note: (i.note || "").trim(),
        scene_id: i.scene_id || null })) };
      const out = await act(() => api("POST", `${base}/proof`, body),
        o => `Đã lưu ${o.count} ảnh minh chứng.${job_status_review(d) ? " Bấm “Dựng lại” để chèn vào video." : ""}`);
      if (!out) save.disabled = false;
    };
  }
  const reb = el.querySelector("[data-reassemble]");
  if (reb) reb.onclick = async () => {
    if (!confirm("Dựng lại video cuối từ các clip đã tải? Không mở Flow, không tốn credit. Bản cũ được giữ trong thư mục final/previous.")) return;
    reb.disabled = true;
    reb.textContent = "Đang dựng lại…";
    try {
      const out = await api("POST", `${base}/reassemble`);
      toast(`Đã dựng lại: ${out.seconds != null ? Number(out.seconds).toFixed(1) + " giây" : "xong"}, không phụ đề/nhạc.`);
      await render();
    } catch (e) {
      reb.disabled = false;
      reb.textContent = "Dựng lại";
      toast(e.message, true);
    }
  };
  const vr = el.querySelector("[data-voice-redo]");
  if (vr) vr.onclick = async () => {
    const r = (d.production || {}).voice_redo;
    if (!r || !r.available) return;
    const names = r.scenes.map(x => `cảnh ${x.index ?? x.scene_id}`).join(", ");
    const before = r.budget != null ? `Ngân sách hiện tại: ${r.budget} credit (đã dùng ${r.credits_used}). ` : `Đã dùng ${r.credits_used} credit. `;
    const lines = [
      `TẠO LẠI ${r.scenes.length} CẢNH TRÊN FLOW (${names})?`, "",
      `Ước tính ${r.estimated_credits} credit — số credit này sẽ bị trừ thật.`,
      `${before}Ngân sách sẽ đặt thành ${r.new_budget} credit (trần cho lần tạo lại này).`, "",
      "Sau khi tạo xong, ứng dụng so giọng lại và dựng lại video; bản cũ được giữ trong final/previous.",
      "Clip mới vẫn có thể lệch giọng, không đảm bảo. Tiếp tục?"];
    if (!confirm(lines.join("\n"))) return;
    const out = await act(() => api("POST", `${base}/voice-redo`, { confirm_credits: r.estimated_credits, scenes: r.scenes.map(x => x.scene_id) }),
      o => `Đã xếp tạo lại ${o.scenes.length} cảnh (ngân sách ${o.budget} credit). Theo dõi ở trang này.`);
    if (!out) vr.disabled = false;
  };
  el.querySelectorAll("details.scene-redo").forEach(box => {
    const sid = box.dataset.scene;
    const prow = ((d.production || {}).scene_states || []).find(x => x.scene_id === sid);
    const instrEl = box.querySelector("[data-redo-instr]"), promptEl = box.querySelector("[data-redo-prompt]");
    const ai = box.querySelector("[data-redo-ai]"), go = box.querySelector("[data-redo-go]"), note = box.querySelector("[data-redo-changes]");
    ai.onclick = async () => {
      const instruction = instrEl.value.trim();
      if (!instruction) { toast("Anh ghi rõ muốn đổi gì ở cảnh này trước nhé.", true); instrEl.focus(); return; }
      ai.disabled = true; ai.textContent = "AI đang sửa…"; note.textContent = "";
      state.acting = true;
      try {
        const out = await api("POST", `${base}/scenes/${encodeURIComponent(sid)}/revise`, { instruction });
        promptEl.value = out.prompt;
        state.dirty = true;
        note.textContent = out.changed ? (out.changes.length ? "Đã sửa: " + out.changes.join("; ") : "Đã sửa prompt.") : "AI không đổi gì so với prompt cũ.";
        toast(out.changed ? "AI đã viết lại prompt. Xem lại rồi bấm Tạo lại cảnh này." : "AI không đổi gì; thử diễn đạt khác.", !out.changed);
      } catch (e) { toast(e.message, true); }
      finally { state.acting = false; ai.disabled = false; ai.textContent = "Nhờ AI sửa prompt"; }
    };
    go.onclick = async () => {
      const r = prow && prow.redo;
      if (!r || !r.available) return;
      const prompt = promptEl.value.trim();
      if (!prompt) { toast("Prompt đang trống.", true); promptEl.focus(); return; }
      if (prompt === (r.prompt || "").trim() && !confirm("Prompt chưa đổi so với bản đang dùng. Vẫn tạo lại cảnh này (vẫn tốn credit)?")) return;
      const lines = [
        `TẠO LẠI CẢNH ${prow.index ?? sid} TRÊN FLOW?`, "",
        `Ước tính ${r.credits} credit — số credit này sẽ bị trừ thật. Chỉ cảnh này được tạo lại, các cảnh khác giữ nguyên.`,
        `Ngân sách sẽ đặt thành ${r.new_budget} credit (trần cho lần tạo lại này).`, "",
        "Sau khi tạo xong, ứng dụng so giọng lại và dựng lại video; bản cũ được giữ trong final/previous.",
        "Clip mới có thể vẫn chưa ưng ý (Flow cho kết quả khác nhau mỗi lần). Tiếp tục?"];
      if (!confirm(lines.join("\n"))) return;
      go.disabled = true;
      const out = await act(() => api("POST", `${base}/scenes/${encodeURIComponent(sid)}/redo`,
        { prompt, instruction: instrEl.value.trim(), confirm_credits: r.credits }),
        o => `Đã xếp tạo lại cảnh ${prow.index ?? o.scene_id} (ngân sách ${o.budget} credit). Theo dõi ở trang này.`);
      if (!out) go.disabled = false;
    };
  });
  el.querySelectorAll("[data-review]").forEach(b => b.onclick = async () => {
    const decision = b.dataset.review;
    const noteEl = el.querySelector("[data-review-note]");
    const note = noteEl ? noteEl.value.trim() : "";
    if (decision === "change" && !note) { toast("Anh ghi rõ cần sửa gì vào ô ghi chú trước nhé.", true); if (noteEl) noteEl.focus(); return; }
    if (decision === "approve" && !confirm("Duyệt video này? Ứng dụng chỉ ghi nhận là đạt, không tự đăng lên đâu cả.")) return;
    if (decision === "reject" && !confirm("Loại video này? File vẫn được giữ trong thư mục công việc.")) return;
    if (decision === "change" && !confirm("Gửi yêu cầu sửa? Ứng dụng sẽ tạo một lượt làm lại theo ghi chú.")) return;
    try {
      el.querySelectorAll("[data-review]").forEach(x => { x.disabled = true; });
      const out = await api("POST", `${base}/review`, { decision, note });
      state.dirty = false;
      toast(decision === "approve" ? "Đã duyệt. Không tự đăng." : decision === "reject" ? "Đã loại video." : "Đã gửi yêu cầu sửa.");
      if (out && out.new_job_id) await goJob(out.new_job_id);
      else await render();
    } catch (e) {
      el.querySelectorAll("[data-review]").forEach(x => { x.disabled = false; });
      toast(e.message, true);
    }
  });
}

function sceneFormBody(form, sceneId) {
  const f = new FormData(form);
  // Chỉ prompt: cấu hình của cảnh (kế thừa hoặc ghi đè) giữ nguyên.
  return {
    scene_id: sceneId === "__new" ? String(f.get("scene_id") || "").trim() : sceneId,
    prompt: String(f.get("prompt") || ""),
  };
}

function bindJobDetail(el, jobId, d, gv) {
  const base = `/api/jobs/${encodeURIComponent(jobId)}`;
  const jobForm = el.querySelector("#jobCfgForm");
  const jobOpts = { base: {} };
  cfgBind(jobForm, gv, jobOpts);
  const applyJob = (values, custom) => {
    if (!confirm("Áp dụng cấu hình cho các cảnh chưa gửi lên Flow? Cảnh đã có clip hoặc đang tạo giữ nguyên.")) return;
    act(() => api("POST", `${base}/config`, { values, custom }), out => `Đã đổi ${out.changed.length} cảnh`
      + (out.pinned.length ? `; giữ nguyên ${out.pinned.length} cảnh (${out.pinned.map(x => `${x.scene_id}: ${x.reason}`).join("; ")})` : "") + ".");
  };
  jobForm.onsubmit = async e => {
    e.preventDefault();
    const r = await cfgValidate(jobForm, gv, jobOpts);
    if (!r || r.errors.length) { toast("Còn ô không hợp lệ. Chọn lại các ô được đánh dấu đỏ.", true); return; }
    applyJob(cfgRead(jobForm, jobOpts).values, true);
  };
  el.querySelector("#btnJobCfgDefault").onclick = () => applyJob(gv.default.values, false);
  const sceneById = Object.fromEntries(d.scenes.map(x => [x.scene_id, x]));
  el.querySelectorAll("form[data-override-form]").forEach(form => {
    const scene = sceneById[form.dataset.overrideForm];
    const opts = { inherit: { values: sceneInherited(scene, d.job) }, override: scene.override || {} };
    cfgBind(form, gv, opts);
    form.onsubmit = async e => {
      e.preventDefault();
      const r = await cfgValidate(form, gv, opts);
      if (!r || r.errors.length) { toast("Còn ô không hợp lệ. Chọn lại các ô được đánh dấu đỏ.", true); return; }
      const { override } = cfgRead(form, opts);
      act(() => api("POST", `${base}/scenes/${encodeURIComponent(scene.scene_id)}/override`, { override }), out => out.note);
    };
  });
  el.querySelectorAll("[data-inherit]").forEach(b => b.onclick = () => {
    if (!confirm("Bỏ mọi ghi đè của cảnh này và lấy lại cấu hình của công việc?")) return;
    act(() => api("POST", `${base}/scenes/${encodeURIComponent(b.dataset.inherit)}/override`, { override: {} }),
      "Cảnh đã quay lại kế thừa cấu hình công việc. Cần kiểm tra lại trước khi tạo.");
  });
  el.querySelector("#btnOpenFolder").onclick = () => act(() => api("POST", `${base}/open-folder`));
  el.querySelector("#btnRefresh").onclick = () => { state.dirty = false; render(); };
  // Nút ZIP ([data-zip]) được gắn trong bindProductionPage.
  el.querySelectorAll("details[data-editor]").forEach(dt => listen(dt, "toggle", () => {
    state.openEditor = dt.open ? dt.dataset.editor : (state.openEditor === dt.dataset.editor ? null : state.openEditor);
  }));
  el.querySelectorAll("form[data-scene-form]").forEach(form => form.onsubmit = e => {
    e.preventDefault();
    const body = sceneFormBody(form, form.dataset.sceneForm);
    act(() => api("POST", `${base}/scenes`, body), out => out.note);
  });
  el.querySelectorAll("[data-check-scene]").forEach(b => b.onclick = () =>
    act(() => api("POST", `${base}/scenes/${encodeURIComponent(b.dataset.checkScene)}/check`),
      "Đã xếp tác vụ kiểm tra. Cửa sổ Chrome sẽ mở Flow; không bấm tạo."));
  el.querySelectorAll("[data-generate]").forEach(b => b.onclick = () => {
    const panel = b.closest(".confirm");
    const allow = parseInt(panel.querySelector('[data-f="allow"]').value, 10);
    const assumeEl = panel.querySelector('[data-f="assume"]');
    const confirmed = panel.querySelector('[data-f="confirm"]').checked;
    if (!confirmed) { toast("Cần đánh dấu ô đồng ý dùng credit.", true); return; }
    if (!(allow >= 1)) { toast("Nhập mức credit tối đa cho phép.", true); return; }
    const body = { allow_credits: allow, approved_check_id: b.dataset.check, confirm: true };
    if (assumeEl) {
      const v = parseInt(assumeEl.value, 10);
      if (!(v >= 0)) { toast("Nhập chi phí anh thấy trên Flow.", true); return; }
      body.assume_cost = v;
    }
    act(() => api("POST", `${base}/scenes/${encodeURIComponent(b.dataset.generate)}/generate`, body),
      "Đã xếp 1 lần tạo. Theo dõi trong cửa sổ Chrome và ở đây.");
  });
  el.querySelectorAll("[data-resolve]").forEach(b => b.onclick = () => {
    if (!confirm("Anh đã xem trên Flow và chắc chắn với lựa chọn này?")) return;
    act(() => api("POST", `/api/attempts/${encodeURIComponent(b.dataset.att)}/resolve`, { outcome: b.dataset.resolve }), "Đã ghi nhận.");
  });
  el.querySelectorAll("[data-resume]").forEach(b => b.onclick = () =>
    act(() => api("POST", `/api/attempts/${encodeURIComponent(b.dataset.resume)}/resume`), "Đã xếp tác vụ tiếp tục (không gửi lại yêu cầu tạo)."));
  el.querySelectorAll("[data-reject]").forEach(b => b.onclick = () => {
    const reason = prompt("Lý do bỏ clip (file vẫn được giữ):", "Muốn tạo lại");
    if (reason === null) return;
    act(() => api("POST", `/api/attempts/${encodeURIComponent(b.dataset.reject)}/reject`, { reason }), out => out.note);
  });
  el.querySelectorAll("[data-import]").forEach(b => b.onclick = async () => {
    const sid = b.dataset.import;
    const input = el.querySelector(`[data-import-file="${CSS.escape(sid)}"]`);
    const credits = parseInt(el.querySelector(`[data-import-credits="${CSS.escape(sid)}"]`).value, 10) || 0;
    const file = input.files[0];
    if (!file) { toast("Chọn file video trước.", true); return; }
    const q = new URLSearchParams({ filename: file.name, credits: String(credits) });
    if (b.dataset.att) q.set("attempt_id", b.dataset.att);
    b.disabled = true; toast("Đang chép và kiểm tra file…");
    await act(() => api("POST", `${base}/scenes/${encodeURIComponent(sid)}/import?${q}`, undefined, file),
      out => out.report.passed_automatic_checks ? "Đã nhập clip: đạt kiểm tra ffprobe." : "Đã nhập clip nhưng KHÔNG đạt kiểm tra.");
  });
}

// ---------- Nguồn ----------
async function renderSources() {
  const q = new URLSearchParams({ search: state.sourceSearch, category: state.sourceCategory });
  const d = await api("GET", `/api/sources?${q}`);
  const gv = await genView(true);
  setHTML(view, `
    <div class="card stack">
      <div class="toolbar">
        <div class="row grow">
          <input id="srcSearch" type="search" placeholder="Tìm STT, tên công thức, kênh" value="${esc(state.sourceSearch)}">
          <select id="srcCat"><option value="">Tất cả nhóm</option>${d.categories.map(c => `<option ${c === state.sourceCategory ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>
        </div>
        <button class="btn primary" id="btnSync">Đồng bộ Sheet</button>
      </div>
      <div class="muted">${d.total} dòng · đồng bộ lúc ${when(d.synced_at)}. ${esc(d.views_note)}
        Ứng dụng chỉ đọc tab “Trang tính1”, không ghi vào đó.</div>
      <details data-keep="src-manual" ${keepOpen("src-manual")}><summary>Tuỳ chọn cho nút “Tạo thủ công”</summary>
        <div class="stack">
          <div class="note">“Làm video này” mở biểu mẫu sản xuất tự động. Các ô dưới đây chỉ dùng cho nút “Tạo thủ công”.</div>
          <label class="field">Yêu cầu biến đổi cho công việc tạo thủ công (tuỳ chọn)<input id="srcRequest" class="wide" maxlength="4000" placeholder="Ví dụ: làm lại công thức theo phong cách của anh, 4 cảnh dọc 9:16"></label>
          <div class="muted">Công việc mới dùng mặc định hệ thống: ${esc(gv.line)}</div>
          <label class="row"><input type="checkbox" id="srcCustom" ${state.srcCustom ? "checked" : ""}> Dùng cấu hình riêng cho công việc này</label>
          <form id="srcCfgForm" class="stack ${state.srcCustom ? "" : "hidden"}"><div data-cf-body>${cfgEditor(gv, gv.default.values)}</div></form>
        </div>
      </details>
      <div class="table-wrap"><table>
      <tr><th>STT</th><th>Nhóm</th><th>Công thức</th><th>Lượt xem (Sheet)</th><th>Link</th><th></th></tr>
      ${d.rows.map(r => `<tr>
        <td>${esc(r.stt)}</td><td>${esc(r.category)}</td>
        <td><div class="cell-title">${esc(r.recipe_name)}</div><div class="cell-sub">${esc(r.channel)}${r.posted_date ? ` · ${esc(r.posted_date)}` : ""}</div></td>
        <td>${esc(r.views_raw)}</td>
        <td>${r.video_url ? `<a href="${esc(r.video_url)}" target="_blank" rel="noopener noreferrer">TikTok</a>` : '<span class="tag warn">thiếu link</span>'}
          ${r.duplicate_of_row ? `<span class="tag warn">trùng dòng ${esc(r.duplicate_of_row)}</span>` : ""}</td>
        <td><div class="row nowrap-btns"><button class="btn primary" type="button" data-make="${esc(r.stt)}" data-recipe="${esc(r.recipe_name)}">Làm video này</button>
          ${r.video_url ? `<button class="btn" data-stt="${esc(r.stt)}" title="Tạo công việc trống để tự thêm cảnh và prompt">Tạo thủ công</button>` : ""}</div></td></tr>`).join("") ||
        '<tr><td colspan="6" class="muted">Chưa có dữ liệu. Bấm “Đồng bộ Sheet”.</td></tr>'}
    </table></div>
    </div>`);
  bindKeep(view);
  document.getElementById("btnSync").onclick = () => act(() => api("POST", "/api/sheet/sync"),
    out => `Đã đọc ${out.rows} dòng (${out.duplicates} link trùng, ${out.missing_links} dòng thiếu link).`);
  const search = document.getElementById("srcSearch");
  search.onchange = () => { state.sourceSearch = search.value; render(); };
  document.getElementById("srcCat").onchange = e => { state.sourceCategory = e.target.value; render(); };
  const srcForm = document.getElementById("srcCfgForm");
  const srcOpts = { base: {} };
  cfgBind(srcForm, gv, srcOpts);
  document.getElementById("srcCustom").onchange = e => { state.srcCustom = e.target.checked; srcForm.classList.toggle("hidden", !e.target.checked); };
  view.querySelectorAll("button[data-make]").forEach(b => b.onclick = () => openProduction({ stt: b.dataset.make, recipe: b.dataset.recipe }));
  view.querySelectorAll("button[data-stt]").forEach(b => b.onclick = () => act(async () => {
    const body = { stt: b.dataset.stt, request: document.getElementById("srcRequest").value };
    if (state.srcCustom) {
      const r = await cfgValidate(srcForm, gv, srcOpts);
      if (!r || r.errors.length) throw new Error("Cấu hình riêng còn ô không hợp lệ. Chọn lại các ô được đánh dấu đỏ.");
      Object.assign(body, { custom: true, gen_config: cfgRead(srcForm, srcOpts).values });
    }
    const out = await api("POST", "/api/jobs", body);
    state.jobId = out.job_id; state.tab = "jobs";
    document.querySelectorAll("#tabs button").forEach(x => x.classList.toggle("active", x.dataset.tab === "jobs"));
    return out;
  }, "Đã tạo công việc. Thêm cảnh và prompt trong mục Sản xuất video."));
}

// ---------- Biểu mẫu “Tạo video” (sản xuất tự động) ----------
const PROD_DRAFT_KEY = "agentTaoVideo.productionDraft.v1";
function prodDraftLoad() {
  try { const raw = localStorage.getItem(PROD_DRAFT_KEY); const v = raw ? JSON.parse(raw) : null; return v && typeof v === "object" ? v : null; }
  catch (_) { return null; }
}
function prodDraftSave(v) { try { localStorage.setItem(PROD_DRAFT_KEY, JSON.stringify(v)); } catch (_) { /* bộ nhớ trình duyệt bị chặn */ } }
function prodDraftClear() { try { localStorage.removeItem(PROD_DRAFT_KEY); } catch (_) { /* bỏ qua */ } }
function isGenView(gv) { return !!(gv && gv.default && gv.default.values && gv.labels && gv.catalog && gv.providers && gv.compose); }

function modalEl() {
  let m = document.getElementById("modal");
  if (!m) { m = document.createElement("div"); m.id = "modal"; m.className = "modal hidden"; document.body.appendChild(m); }
  return m;
}
function closeProduction() {
  const modal = modalEl();
  modal.classList.add("hidden");
  modal.innerHTML = "";
  document.body.classList.remove("modal-open");
  clearTimeout(state.sttTimer);
  const back = state.prodReturnFocus;
  state.prodReturnFocus = null;
  if (back && document.contains(back)) try { back.focus(); } catch (_) { /* bỏ qua */ }
}
document.addEventListener("keydown", e => {
  if (e.key === "Escape" && !modalEl().classList.contains("hidden")) closeProduction();
});

async function openProduction(prefill = {}) {
  const modal = modalEl();
  state.prodReturnFocus = document.activeElement;
  modal.innerHTML = `<div class="modal-box" role="dialog" aria-modal="true" aria-label="Tạo video"><p class="muted">Đang tải biểu mẫu…</p></div>`;
  modal.classList.remove("hidden");
  document.body.classList.add("modal-open");
  let f = null, loadError = "";
  try { f = await api("GET", "/api/production/form"); } catch (e) { loadError = e.message; }
  f = f && typeof f === "object" ? f : {};
  let gv = isGenView(f.gen_config) ? f.gen_config : null;
  if (!gv) { try { const g = await genView(true); gv = isGenView(g) ? g : null; } catch (_) { gv = null; } }
  if (modal.classList.contains("hidden")) return; // người dùng đã đóng trong lúc tải
  renderProdForm(modal, f, gv, prodInitial(f, prefill), loadError, prefill);
}

function prodInitial(f, prefill) {
  const last = (f.last && typeof f.last === "object") ? f.last : {};
  const draft = prodDraftLoad() || {};
  const defs = (f.defaults && typeof f.defaults === "object") ? f.defaults : {};
  const has = v => v !== undefined && v !== null;
  const pick = (k, dflt) => has(draft[k]) ? draft[k] : has(last[k]) ? last[k] : dflt;
  const profiles = Array.isArray(f.profiles) ? f.profiles : [];
  let profileId = pick("profile_id", "");
  if (!profiles.some(p => p.id === profileId)) profileId = profiles.length ? profiles[0].id : "";
  const fromRow = has(prefill.stt) && prefill.stt !== "";
  const kind = fromRow ? "sheet" : pick("source_kind", "sheet");
  return {
    source_kind: ["sheet", "link", "file"].includes(kind) ? kind : "sheet",
    stt: fromRow ? String(prefill.stt) : String(pick("stt", "")),
    url: String(pick("url", "")),
    file: draft.file && draft.file.file_id ? draft.file : null,
    request: String(pick("request", "")),
    profile_id: profileId,
    credit_budget: pick("credit_budget", has(defs.credit_budget) ? defs.credit_budget : ""),
    retries: pick("retries", has(defs.retries) ? defs.retries : ""),
    target_seconds: pick("target_seconds", has(defs.target_seconds) ? defs.target_seconds : ""),
    tolerance_seconds: pick("tolerance_seconds", has(defs.tolerance_seconds) ? defs.tolerance_seconds : 1),
    scene_count: pick("scene_count", has(defs.scene_count) ? defs.scene_count : ""),
    custom: !!pick("custom", false),
    gen_config: pick("gen_config", null),
    dialogue: String(pick("dialogue", defs.dialogue || "ai")),
    voice: String(pick("voice", defs.voice || "female_north")),
    voice_profile_id: String(pick("voice_profile_id", "") || ""),
  };
}

function scriptModelHtml(sm) {
  if (!sm || typeof sm !== "object") return '<div class="note">Chưa đọc được trạng thái mô hình viết kịch bản.</div>';
  const who = [sm.name || sm.provider, sm.model].filter(Boolean).join(" · ");
  if (sm.configured) {
    return `<div class="note ok">Viết kịch bản bằng: <b>${esc(who || "đã cấu hình")}</b>
      ${sm.sends_to ? `<br>Gửi tới: ${esc(sm.sends_to)}` : ""}${sm.message ? `<br><span class="muted">${esc(sm.message)}</span>` : ""}</div>`;
  }
  return `<div class="note warn"><b>Chưa cấu hình mô hình viết kịch bản.</b>${sm.message ? ` ${esc(sm.message)}` : ""}
    ${sm.sends_to ? `<br>Gửi tới: ${esc(sm.sends_to)}` : ""}
    <br>Anh vẫn bấm “Bắt đầu sản xuất” được; ứng dụng sẽ dừng ở bước viết kịch bản và báo rõ cần làm gì.</div>`;
}

function dialogueFields(f, init) {
  const modes = Array.isArray(f.dialogue_modes) ? f.dialogue_modes : [];
  const voices = Array.isArray(f.voices) ? f.voices : [];
  if (!modes.length) return "";
  const own = Array.isArray(f.voice_profiles) ? f.voice_profiles : [];
  const def = own.find(v => v.is_default);
  const chosen = own.some(v => v.id === init.voice_profile_id) ? init.voice_profile_id : "";
  return `<fieldset class="stack"><legend>Lời thoại</legend>
    <label class="field">Lời thoại<select name="dialogue">${modes.map(m => `<option value="${esc(m.id)}" ${m.id === init.dialogue ? "selected" : ""}>${esc(m.name || m.id)}</option>`).join("")}</select></label>
    <label class="field" data-voice-row>Giọng đọc<select name="voice">${voices.map(v => `<option value="${esc(v.id)}" ${v.id === init.voice ? "selected" : ""}>${esc(v.name || v.id)}</option>`).join("")}</select></label>
    <div class="stack hidden" data-profile-voice-row>
      <label class="field">Hồ sơ giọng<select name="voice_profile_id">
        <option value="" ${chosen ? "" : "selected"}>Giọng mặc định${def ? ` (${esc(def.name)})` : " (chưa đặt)"}</option>
        ${own.map(v => `<option value="${esc(v.id)}" ${v.id === chosen ? "selected" : ""}>${esc(v.name)}${v.ready ? "" : " (công cụ chưa sẵn sàng)"}</option>`).join("")}
      </select></label>
      ${own.length ? "" : '<div class="note warn">Chưa có hồ sơ giọng nào đã nghe duyệt. Tạo và duyệt ở trang “Giọng nói” trước.</div>'}
    </div>
    <div class="muted" data-dialogue-desc></div>
  </fieldset>`;
}

// Xem trước số cảnh/thời lượng theo độ dài clip đang cấu hình. Cùng quy tắc với app/duration_plan.py:
// khi có từ 2 cảnh, mỗi cảnh phải dùng ít nhất một nửa clip. Kế hoạch thật lập trên máy chủ sau khi đo video gốc.
function durationAdvice(countText, targetText, clip) {
  const num = t => t === "" ? null : Number(String(t).replace(",", "."));
  const n = num(countText), t = num(targetText);
  if (n != null && (!Number.isInteger(n) || n < 1 || n > 30)) return { bad: true, text: "Số cảnh là số nguyên từ 1 đến 30." };
  if (t != null && (!isFinite(t) || t < 1 || t > 600)) return { bad: true, text: "Thời lượng là số giây từ 1 đến 600." };
  const fmt = x => Number(x.toFixed(2)).toLocaleString("vi-VN");
  if (!clip) return { bad: false, text: n == null ? "" : `${n} cảnh.` };
  const lo = n == null ? null : n === 1 ? 1 : n * clip / 2, hi = n == null ? null : n * clip;
  if (n == null && t == null) return { bad: false, text: `Số cảnh tự tính: thời lượng video gốc ÷ clip ${fmt(clip)} giây (làm tròn lên).` };
  if (n == null) {
    const k = Math.ceil(t / clip - 1e-9);
    return { bad: false, text: `Khoảng ${k} cảnh × ${fmt(clip)} giây, cắt bớt cho đúng ${fmt(t)} giây.` };
  }
  if (t == null) return { bad: false, text: `${n} cảnh × ${fmt(clip)} giây: video dài bằng video gốc nếu nằm trong khoảng ${fmt(lo)}–${fmt(hi)} giây; `
    + `gốc dài hơn thì video ${fmt(hi)} giây, ngắn hơn thì ${fmt(lo)} giây.` };
  if (t > hi + 1e-9) return { bad: true, text: `${n} cảnh × clip ${fmt(clip)} giây chỉ được ${fmt(hi)} giây, không đủ ${fmt(t)} giây. `
    + `Cần ít nhất ${Math.ceil(t / clip - 1e-9)} cảnh, hoặc giảm thời lượng.` };
  if (t < lo - 1e-9) return { bad: true, text: `${n} cảnh cho ${fmt(t)} giây thì mỗi cảnh chỉ dùng ${fmt(t / n)} giây, chưa tới một nửa clip ${fmt(clip)} giây. `
    + `Nên dùng tối đa ${Math.max(1, Math.floor(t / (clip / 2) + 1e-9))} cảnh, hoặc tăng thời lượng.` };
  return { bad: false, text: `${n} cảnh × clip ${fmt(clip)} giây → mỗi cảnh dùng khoảng ${fmt(t / n)} giây, tổng ${fmt(t)} giây.` };
}

function renderProdForm(modal, f, gv, init, loadError, prefill) {
  const profiles = Array.isArray(f.profiles) ? f.profiles : [];
  const cfgValues = (init.gen_config && typeof init.gen_config === "object" && gv) ? { ...gv.default.values, ...init.gen_config } : gv ? gv.default.values : null;
  // Máy chủ cũ (chưa khởi động lại sau khi cập nhật) không biết ô số cảnh → khoá ô, tránh bị bỏ qua âm thầm.
  const sceneOk = !!(f.defaults && typeof f.defaults === "object" && "scene_count" in f.defaults);
  const radio = (v, t) => `<label class="seg-item"><input type="radio" name="source_kind" value="${v}" ${init.source_kind === v ? "checked" : ""}> ${t}</label>`;
  modal.innerHTML = `<div class="modal-box" role="dialog" aria-modal="true" aria-labelledby="prodTitle">
    <form id="prodForm" class="stack" novalidate>
      <div class="row spread"><h2 id="prodTitle">Tạo video</h2>
        <button type="button" class="btn" data-close aria-label="Đóng biểu mẫu">Đóng</button></div>
      ${loadError ? `<div class="note warn">Chưa tải được biểu mẫu sản xuất từ máy chủ: ${esc(loadError)}</div>` : ""}
      ${scriptModelHtml(f.script_model)}
      <fieldset class="stack"><legend>Nguồn video</legend>
        <div class="seg" role="radiogroup" aria-label="Chọn nguồn video">${radio("sheet", "Từ Sheet")}${radio("link", "Từ link")}${radio("file", "Từ file")}</div>
        <div data-src="sheet" class="stack">
          <label class="field">STT trong Sheet<input name="stt" class="num" inputmode="numeric" maxlength="20" value="${esc(init.stt)}"></label>
          <div class="muted" data-recipe aria-live="polite">${prefill.recipe && String(prefill.stt) === init.stt ? `Công thức: <b>${esc(prefill.recipe)}</b>` : ""}</div>
        </div>
        <div data-src="link" class="stack">
          <label class="field">Link video<input name="url" type="url" class="wide" maxlength="2000" placeholder="https://www.tiktok.com/@kenh/video/..." value="${esc(init.url)}"></label>
        </div>
        <div data-src="file" class="stack">${uploadWidget("prod-file", init.file)}
          <div class="muted">File được chép vào thư mục dữ liệu trên máy này.</div></div>
      </fieldset>
      <label class="field">Yêu cầu thay đổi<textarea name="request" maxlength="4000" placeholder="Ví dụ: giữ công thức, đổi giọng kể thân thiện hơn">${esc(init.request)}</textarea></label>
      <fieldset class="stack"><legend>Số cảnh &amp; thời lượng</legend>
        <div class="fields">
          <label class="field">Số cảnh<input name="scene_count" class="num" type="number" min="1" max="30" step="1" inputmode="numeric" placeholder="tự tính" value="${sceneOk ? esc(init.scene_count ?? "") : ""}" ${sceneOk ? "" : "disabled"}></label>
          <label class="field">Thời lượng video (giây)<input name="target_seconds" class="num" type="number" min="1" max="600" step="0.1" inputmode="decimal" placeholder="bằng video gốc" value="${esc(init.target_seconds ?? "")}"></label>
          <label class="field">Cho phép lệch ± (giây)<input name="tolerance_seconds" class="num" type="number" min="0" max="10" step="0.1" inputmode="decimal" value="${esc(init.tolerance_seconds ?? 1)}"></label>
        </div>
        ${sceneOk ? "" : '<div class="note warn">Ô “Số cảnh” cần khởi động lại ứng dụng mới dùng được (máy chủ đang chạy bản cũ). Hiện số cảnh vẫn tự tính.</div>'}
        <div data-dur-preview aria-live="polite"></div>
        <div class="muted">Để trống số cảnh = tự tính theo thời lượng và độ dài clip của model. Để trống thời lượng = bằng video gốc
          (đo bằng ffprobe trên file gốc). Độ dài mỗi clip chỉnh ở “Cấu hình model”.</div>
      </fieldset>
      <div class="stack">
        <label class="field">Hồ sơ sản xuất<select name="profile_id" ${profiles.length ? "" : "disabled"}>
          ${profiles.length ? profiles.map(p => `<option value="${esc(p.id)}" ${p.id === init.profile_id ? "selected" : ""}>${esc(p.name || p.id)}</option>`).join("")
            : '<option value="">Chưa có hồ sơ nào</option>'}</select></label>
        <div class="muted" data-profile-desc></div>
      </div>
      <fieldset class="stack hidden" data-face-form><legend>Ảnh gương mặt tham chiếu</legend>
        <div class="muted">Ảnh anh tải lên là <b>gương mặt người xuất hiện</b> ở cảnh mở đầu và cảnh kết: ứng dụng gắn ảnh
          vào ô prompt trên Flow làm thành phần. Chọn ảnh rõ mặt, chính diện, đủ sáng, chỉ một người. Flow không bảo đảm
          khuôn mặt giống hệt; anh xem kỹ khi duyệt. Không tải ảnh thì sản xuất dừng ở bước “Ảnh tham chiếu” để anh tải ảnh
          hoặc chọn khung hình trong video gốc (chưa tốn credit).</div>
        <div class="row" data-face-box></div>
        <div class="row">
          <label class="btn" data-face-add>Chọn ảnh gương mặt…<input type="file" accept="image/jpeg,image/png,image/webp,.jpg,.jpeg,.png,.webp" hidden data-face-pick></label>
          <button class="btn danger hidden" type="button" data-face-remove>Bỏ ảnh</button>
          <span class="muted">JPG, PNG, WEBP, tối đa 20 MB.</span>
        </div>
        <label class="row"><input type="checkbox" data-face-consent>
          <span>Tôi có quyền dùng hình ảnh người trong ảnh này để tạo video.</span></label>
      </fieldset>
      ${dialogueFields(f, init)}
      <fieldset class="stack" data-proof-form><legend>Ảnh minh chứng (không bắt buộc)</legend>
        <div class="muted">Ví dụ hoá đơn, giấy chứng nhận, ảnh sản phẩm thật. Ứng dụng chèn <b>nguyên ảnh</b> lên video lúc dựng
          (khung viền trắng giữa màn hình, tối đa 3 giây mỗi ảnh) — ảnh không gửi lên Flow và không do AI vẽ lại.
          Kịch bản sẽ gợi ý cảnh phù hợp theo ghi chú; sau khi có cảnh anh vẫn chọn lại được trong trang chi tiết.</div>
        ${proofEditorHtml()}
      </fieldset>
      <fieldset class="stack"><legend>Cấu hình model</legend>
        ${gv ? `<div class="muted">Mặc định đã lưu: ${esc(gv.line || cfgLine(gv.default.values, gv))}</div>
          <label class="row"><input type="checkbox" name="custom" ${init.custom ? "checked" : ""}> Dùng cấu hình riêng cho video này</label>
          <div id="prodCfg" class="${init.custom ? "" : "hidden"}"><div data-cf-body>${cfgEditor(gv, cfgValues)}</div></div>`
          : '<div class="note warn">Chưa tải được cấu hình model; video sẽ dùng mặc định đã lưu.</div>'}
      </fieldset>
      <div class="fields">
        <label class="field">Ngân sách credit cho video này<input name="credit_budget" class="num" type="number" min="1" step="1" inputmode="numeric" value="${esc(init.credit_budget)}"></label>
        <label class="field">Số lần thử lại mỗi cảnh<input name="scene_retries" class="num" type="number" min="0" max="5" step="1" inputmode="numeric" value="${esc(init.retries)}"></label>
      </div>
      <div class="muted">Cần ngân sách từ 1 credit trở lên thì mới tạo được cảnh. Ứng dụng không dùng quá con số này cho video,
        và nếu không đọc được chi phí trên Flow thì ứng dụng dừng lại chứ không bao giờ coi là 0 credit.</div>
      <div data-form-msg aria-live="polite"></div>
      <div class="row">
        <button class="btn primary big" type="submit">Bắt đầu sản xuất</button>
        <button class="btn" type="button" data-clear-draft>Xóa nháp</button>
      </div>
    </form>
  </div>`;
  bindProdForm(modal, f, gv, init, prefill);
}

function bindProdForm(modal, f, gv, init, prefill) {
  const form = modal.querySelector("#prodForm");
  const profiles = Array.isArray(f.profiles) ? f.profiles : [];
  const cfgRoot = modal.querySelector("#prodCfg");
  if (!Array.isArray(state.prodProof)) state.prodProof = [];
  const proofEd = bindProofEditor(modal.querySelector("[data-proof-form]"), state.prodProof);
  const faceBox = modal.querySelector("[data-face-form]");
  const faceStyle = () => {
    const p = profiles.find(x => x.id === form.profile_id.value);
    return !!(p && p.values && p.values.style === "with_reference_person");
  };
  const drawFace = () => {
    const fc = state.prodFace;
    faceBox.classList.toggle("hidden", !faceStyle());
    setHTML(faceBox.querySelector("[data-face-box]"), fc
      ? `<img class="ref-pick" src="${esc(fc.url || "")}" alt="Ảnh gương mặt tham chiếu">
         <div class="muted">${fc.busy ? "Đang tải lên…" : `Đã tải lên: ${esc(fc.name || "")}`}</div>`
      : '<div class="muted">Chưa chọn ảnh gương mặt.</div>');
    faceBox.querySelector("[data-face-add]").firstChild.textContent = fc ? "Đổi ảnh khác…" : "Chọn ảnh gương mặt…";
    faceBox.querySelector("[data-face-remove]").classList.toggle("hidden", !fc || !!fc.busy);
  };
  faceBox.querySelector("[data-face-pick]").onchange = async e => {
    const file = (e.target.files || [])[0];
    e.target.value = "";
    if (!file) return;
    const fc = { name: file.name, url: URL.createObjectURL(file), busy: true };
    state.prodFace = fc; drawFace();
    try {
      const out = await uploadFile(file, null, "/api/uploads/image");
      fc.file_id = out.file_id; fc.name = out.name || file.name;
    } catch (err) {
      if (state.prodFace === fc) state.prodFace = null;
      toast(`Ảnh ${file.name}: ${err.message}`, true);
    } finally { fc.busy = false; drawFace(); }
  };
  faceBox.querySelector("[data-face-remove]").onclick = () => { state.prodFace = null; drawFace(); };
  const cfgOpts = { base: {} };
  let fileInfo = init.file;
  const msg = (text, bad) => {
    modal.querySelector("[data-form-msg]").innerHTML = text ? `<div class="note ${bad ? "bad" : ""}">${esc(text)}</div>` : "";
  };
  const kind = () => (form.querySelector('input[name="source_kind"]:checked') || {}).value || "sheet";
  const showKind = () => modal.querySelectorAll("[data-src]").forEach(p => p.classList.toggle("hidden", p.dataset.src !== kind()));
  const showProfile = () => {
    const p = profiles.find(x => x.id === form.profile_id.value);
    const box = modal.querySelector("[data-profile-desc]");
    if (!p) { box.innerHTML = ""; return; }
    const vals = p.values && typeof p.values === "object" ? Object.entries(p.values) : [];
    box.innerHTML = `${p.description ? esc(p.description) : ""}${vals.length
      ? `<details><summary>Thiết lập của hồ sơ</summary><div class="mono">${vals.map(([k, v]) => `${esc(k)}: ${esc(plain(v))}`).join("<br>")}</div></details>` : ""}`;
  };
  const showDialogue = () => {
    if (!form.dialogue) return;
    const m = (Array.isArray(f.dialogue_modes) ? f.dialogue_modes : []).find(x => x.id === form.dialogue.value);
    modal.querySelector("[data-dialogue-desc]").textContent = m && m.description ? m.description : "";
    modal.querySelector("[data-voice-row]").classList.toggle("hidden", form.dialogue.value !== "ai");
    modal.querySelector("[data-profile-voice-row]").classList.toggle("hidden", form.dialogue.value !== "voiceover");
  };
  const collect = () => {
    const v = {
      dialogue: form.dialogue ? form.dialogue.value : null, voice: form.voice ? form.voice.value : null,
      voice_profile_id: form.voice_profile_id ? form.voice_profile_id.value : "",
      source_kind: kind(), stt: form.stt.value.trim(), url: form.url.value.trim(), file: fileInfo || null,
      request: form.request.value, profile_id: form.profile_id.value || null,
      credit_budget: form.credit_budget.value.trim(), retries: form.scene_retries.value.trim(),
      target_seconds: form.target_seconds.value.trim(), tolerance_seconds: form.tolerance_seconds.value.trim(),
      scene_count: form.scene_count.value.trim(),
      custom: !!(form.custom && form.custom.checked), gen_config: null,
    };
    if (gv && cfgRoot) v.gen_config = cfgRead(cfgRoot, cfgOpts).values;
    return v;
  };
  const saveDraft = () => prodDraftSave(collect());
  const clipLen = () => {
    let v = gv && gv.default ? gv.default.values : null;
    if (form.custom && form.custom.checked && cfgRoot) { try { v = cfgRead(cfgRoot, cfgOpts).values; } catch (_) {} }
    const d = Number(v && v.duration_seconds);
    return isFinite(d) && d > 0 ? d : null;
  };
  const durCheck = () => durationAdvice(form.scene_count.value.trim(), form.target_seconds.value.trim(), clipLen());
  const showDur = () => {
    const a = durCheck();
    modal.querySelector("[data-dur-preview]").innerHTML = a.text ? `<div class="note ${a.bad ? "warn" : ""}">${esc(a.text)}</div>` : "";
  };
  const lookupStt = () => {
    clearTimeout(state.sttTimer);
    const stt = form.stt.value.trim();
    const box = modal.querySelector("[data-recipe]");
    if (!stt) { box.textContent = ""; return; }
    if (prefill.recipe && String(prefill.stt) === stt) { box.innerHTML = `Công thức: <b>${esc(prefill.recipe)}</b>`; return; }
    state.sttTimer = setTimeout(async () => {
      try {
        const d = await api("GET", `/api/sources?${new URLSearchParams({ search: stt, category: "" })}`);
        if (form.stt.value.trim() !== stt) return;
        const row = (d.rows || []).find(r => String(r.stt) === stt);
        box.innerHTML = row ? `Công thức: <b>${esc(row.recipe_name || "(không tên)")}</b>${row.video_url ? "" : ' <span class="tag warn">dòng này thiếu link</span>'}`
          : "Không thấy STT này trong Sheet đã đồng bộ.";
      } catch (_) { box.textContent = ""; }
    }, 350);
  };

  showKind(); showProfile(); showDialogue(); lookupStt(); showDur(); drawFace();
  if (gv && cfgRoot) cfgBind(cfgRoot, gv, cfgOpts);
  bindUpload(modal.querySelector('[data-upload="prod-file"]'), info => { fileInfo = info; saveDraft(); });
  modal.querySelector("[data-close]").onclick = closeProduction;
  let downOnBackdrop = false;
  modal.onmousedown = e => { downOnBackdrop = e.target === modal; };
  modal.onclick = e => { if (e.target === modal && downOnBackdrop) closeProduction(); };
  form.addEventListener("change", e => {
    if (e.target.name === "source_kind") showKind();
    if (e.target.name === "profile_id") { showProfile(); drawFace(); }
    if (e.target.name === "dialogue") showDialogue();
    if (e.target.name === "custom" && cfgRoot) cfgRoot.classList.toggle("hidden", !e.target.checked);
    showDur();
    if (!e.target.matches("[data-up-input]")) saveDraft();
  });
  form.addEventListener("input", e => {
    if (e.target.name === "stt") lookupStt();
    if (["scene_count", "target_seconds"].includes(e.target.name)) showDur();
    if (!e.target.matches("[data-up-input]")) saveDraft();
  });
  modal.querySelector("[data-clear-draft]").onclick = () => {
    if (!confirm("Xóa nháp và điền lại theo lần dùng gần nhất?")) return;
    prodDraftClear();
    renderProdForm(modal, f, gv, prodInitial(f, prefill), "", prefill);
  };
  form.onsubmit = async e => {
    e.preventDefault();
    msg("");
    const v = collect();
    let source;
    if (v.source_kind === "sheet") {
      if (!v.stt) { msg("Anh nhập STT của dòng trong Sheet.", true); form.stt.focus(); return; }
      source = { kind: "sheet", stt: v.stt };
    } else if (v.source_kind === "link") {
      if (!/^https?:\/\/\S+$/i.test(v.url)) { msg("Anh dán link video bắt đầu bằng http:// hoặc https://.", true); form.url.focus(); return; }
      source = { kind: "link", url: v.url };
    } else {
      const box = modal.querySelector('[data-upload="prod-file"]');
      if (box && box.dataset.busy) { msg("File đang tải lên, chờ xong rồi bấm lại.", true); return; }
      if (!fileInfo || !fileInfo.file_id) { msg("Anh chọn file video và chờ tải lên xong.", true); return; }
      source = { kind: "file", file_id: fileInfo.file_id };
    }
    if (proofEd.busy()) { msg("Ảnh minh chứng đang tải lên, chờ xong rồi bấm lại.", true); return; }
    const face = faceStyle() ? state.prodFace : null;
    if (face && face.busy) { msg("Ảnh gương mặt đang tải lên, chờ xong rồi bấm lại.", true); return; }
    if (face && !faceBox.querySelector("[data-face-consent]").checked) {
      msg("Cần đánh dấu xác nhận anh có quyền dùng hình ảnh người trong ảnh gương mặt.", true); return;
    }
    let budget = null;
    if (v.credit_budget !== "") {
      if (!/^\d+$/.test(v.credit_budget) || parseInt(v.credit_budget, 10) < 1) {
        msg("Ngân sách credit phải là số nguyên từ 1 trở lên.", true); form.credit_budget.focus(); return;
      }
      budget = parseInt(v.credit_budget, 10);
    } else if (!confirm("Chưa nhập ngân sách credit. Công việc vẫn được tạo nhưng sẽ dừng trước khi tạo cảnh cho đến khi anh đặt ngân sách. Tiếp tục?")) {
      form.credit_budget.focus(); return;
    }
    let retries = null;
    if (v.retries !== "") {
      if (!/^\d+$/.test(v.retries) || parseInt(v.retries, 10) > 5) { msg("Số lần thử lại là số nguyên từ 0 đến 5.", true); form.scene_retries.focus(); return; }
      retries = parseInt(v.retries, 10);
    }
    let target = null;
    if (v.target_seconds !== "") {
      const t = Number(v.target_seconds.replace(",", "."));
      if (!isFinite(t) || t < 1 || t > 600) { msg("Thời lượng mục tiêu là số giây từ 1 đến 600, hoặc để trống.", true); form.target_seconds.focus(); return; }
      target = t;
    }
    let sceneCount = null;
    if (v.scene_count !== "") {
      if (!/^\d+$/.test(v.scene_count) || parseInt(v.scene_count, 10) < 1 || parseInt(v.scene_count, 10) > 30) {
        msg("Số cảnh là số nguyên từ 1 đến 30, hoặc để trống để tự tính.", true); form.scene_count.focus(); return;
      }
      sceneCount = parseInt(v.scene_count, 10);
      const a = durCheck();
      if (a.bad && !confirm(a.text + "\n\nVẫn bắt đầu? (Nếu model không có độ dài clip khác phù hợp, công việc sẽ dừng ở bước lập kế hoạch, chưa tốn credit.)")) {
        form.scene_count.focus(); return;
      }
    }
    let tolerance = 1;
    if (v.tolerance_seconds !== "") {
      const t = Number(v.tolerance_seconds.replace(",", "."));
      if (!isFinite(t) || t < 0 || t > 10) { msg("Mức cho phép lệch là số giây từ 0 đến 10.", true); form.tolerance_seconds.focus(); return; }
      tolerance = t;
    }
    let genConfig = null;
    if (v.custom && gv && cfgRoot) {
      const r = await cfgValidate(cfgRoot, gv, cfgOpts);
      if (!r || r.errors.length) { msg("Cấu hình riêng còn ô không hợp lệ. Chọn lại các ô được đánh dấu đỏ.", true); return; }
      genConfig = cfgRead(cfgRoot, cfgOpts).values;
    }
    const body = { source, request: v.request.trim(), profile_id: v.profile_id, gen_config: genConfig,
      custom: !!(v.custom && genConfig), credit_budget: budget, retries,
      target_seconds: target, tolerance_seconds: tolerance, scene_count: sceneCount };
    if (v.dialogue) { body.dialogue = v.dialogue; if (v.voice) body.voice = v.voice; }
    if (v.dialogue === "voiceover" && v.voice_profile_id) body.voice_profile_id = v.voice_profile_id;
    body.proof_images = state.prodProof.filter(i => i.file_id).map(i => ({ file_id: i.file_id, note: (i.note || "").trim() }));
    if (face && face.file_id) body.reference_image = { file_id: face.file_id, consent: true };
    const btn = form.querySelector('button[type="submit"]');
    btn.disabled = true; btn.textContent = "Đang bắt đầu…";
    try {
      const out = await api("POST", "/api/production/start", body);
      if (!out || !out.job_id) throw new Error("Máy chủ không trả về mã công việc.");
      prodDraftClear();
      state.prodProof = [];
      state.prodFace = null;
      closeProduction();
      toast("Đã bắt đầu sản xuất. Tiến độ hiện ở trang công việc.");
      await goJob(out.job_id);
    } catch (err) {
      btn.disabled = false; btn.textContent = "Bắt đầu sản xuất";
      msg(err.message, true);
      toast(err.message, true);
    }
  };
  const first = form.querySelector('input[name="source_kind"]:checked');
  if (first) first.focus();
}

// ---------- Hàng đợi ----------
function taskTable(tasks) {
  if (!tasks.length) return '<p class="muted">Chưa có tác vụ.</p>';
  return `<div class="table-wrap"><table><tr><th>Tác vụ</th><th>Trạng thái</th><th>Tạo lúc</th><th>Chi tiết</th></tr>
    ${tasks.map(t => `<tr>
      <td><b>${esc(KIND_TEXT[t.kind] || t.kind)}</b><div class="mono muted">${esc(t.task_id)}${t.scene_id ? " · " + esc(t.scene_id) : ""}</div></td>
      <td>${tag(t.status)}${t.status === "QUEUED" ? ` <button class="btn" data-cancel="${esc(t.task_id)}">Hủy</button>` : ""}</td>
      <td>${when(t.created_at)}</td>
      <td>${t.error_message ? `<div class="note warn">${esc(t.error_message)}</div>` : ""}
        ${t.log ? `<details><summary>Nhật ký</summary><pre class="log">${esc(t.log)}</pre></details>` : ""}</td></tr>`).join("")}
  </table></div>`;
}
async function renderQueue() {
  const { tasks } = await api("GET", "/api/tasks?limit=100");
  const openLogs = new Set([...view.querySelectorAll("details[open][data-log]")].map(d => d.dataset.log));
  setHTML(view, `<div class="card stack">
      <div class="muted">Mỗi lúc chỉ một tác vụ điều khiển Flow. Tác vụ tạo clip chỉ có khi anh bấm “Tạo 1 lần trên Flow”. Bật/tạm dừng tự động ở thanh bên trái.</div>
      ${taskTable(tasks)}</div>`);
  view.querySelectorAll("details").forEach((d, i) => { d.dataset.log = String(i); if (openLogs.has(String(i))) d.open = true; });
  bindCancel(view);
}
function bindCancel(root) {
  root.querySelectorAll("[data-cancel]").forEach(b => b.onclick = () =>
    act(() => api("POST", `/api/tasks/${encodeURIComponent(b.dataset.cancel)}/cancel`), "Đã hủy tác vụ."));
}
view.addEventListener("click", e => {
  const b = e.target.closest("[data-cancel]");
  if (b && state.tab === "jobs") act(() => api("POST", `/api/tasks/${encodeURIComponent(b.dataset.cancel)}/cancel`), "Đã hủy tác vụ.");
});

// ---------- Cấu hình tạo video (dùng chung cho Cài đặt, công việc, cảnh) ----------
const CFG_BASIC = ["provider", "model", "compose", "resolution", "duration_seconds", "aspect_ratio", "outputs", "expect_audio"];
const CFG_ADV = ["fallback_model", "credit_limit", "retries"];
const CFG_INT = ["duration_seconds", "outputs", "credit_limit", "retries"];
const INHERIT = "__inherit";
const CAP_TEXT = { supported: "", unsupported: " (không hỗ trợ)", unverified: " (chưa xác minh)" };
const AUDIO_NOTE = "Flow không có công tắc âm thanh trong bảng cài đặt. Ô này không gửi gì lên Flow; ứng dụng chỉ dùng nó để kiểm tra clip tải về có tiếng hay không.";

async function genView(force) {
  if (force || !state.genView) state.genView = await api("GET", "/api/settings/gen-config");
  return state.genView;
}
function normName(s) { return String(s ?? "").normalize("NFC").trim().replace(/\s+/g, " ").toLowerCase(); }
function findModel(cat, name) { return ((cat && cat.models) || []).find(m => normName(m.display_name) === normName(name)) || null; }
function capStatus(model, field, value) {
  if (!model) return "unverified";
  const cap = model.capabilities[field];
  if (!cap) return "unverified";
  return (cap.values || {})[String(value)] || (cap.complete ? "unsupported" : "unverified");
}
// Lựa chọn của một trường theo model, đọc từ Flow. null = chưa có dữ liệu → ô nhập tự do.
function capChoices(model, field, values) {
  const cap = model && model.capabilities[field];
  if (!cap || !cap.values || !Object.keys(cap.values).length) return null;
  let list = Object.entries(cap.values).map(([v, st]) => ({ v, st }));
  if (field === "duration_seconds") {
    const allowed = (cap.by_resolution || {})[values.resolution || "*"];
    if (allowed) list = list.map(o => ({ v: o.v, st: allowed.includes(parseInt(o.v, 10)) ? "supported" : "unsupported" }));
    list.sort((a, b) => parseInt(a.v, 10) - parseInt(b.v, 10));
  }
  return list;
}
function cfgShow(field, value, gv) {
  if (value === null || value === undefined || value === "") {
    return { compose: "Theo Flow", fallback_model: "tắt", credit_limit: "không đặt riêng" }[field] || "—";
  }
  if (field === "provider") return gv.providers[value] || value;
  if (field === "compose") return gv.compose[value] || value;
  if (field === "duration_seconds") return `${value} giây`;
  if (field === "outputs") return `x${value}`;
  if (field === "expect_audio") return value ? "cần có tiếng" : "không cần tiếng";
  return String(value);
}
// Một dòng dễ đọc (giống genconfig.describe ở máy chủ).
function cfgLine(v, gv) {
  if (!v) return "—";
  const parts = [v.model || "?"];
  if (v.compose) parts.push(gv.compose[v.compose] || v.compose);
  parts.push(v.resolution || "độ phân giải theo Flow", `${v.duration_seconds} giây`, v.aspect_ratio || "?", `x${v.outputs}`,
    v.expect_audio ? "cần có tiếng" : "không cần tiếng");
  if (v.fallback_model) parts.push(`dự phòng ${v.fallback_model}`);
  return parts.join(" · ");
}
// Cấu hình đọc lại trên Flow (driver.read_actual).
function actualLine(a, gv) {
  if (!a) return "—";
  const parts = [a.model_text || "model ?"];
  if (a.compose) parts.push(gv.compose[a.compose] || a.compose);
  parts.push(a.resolution || "độ phân giải ?", a.duration_seconds != null ? `${a.duration_seconds} giây` : "thời lượng ?",
    a.aspect_ratio || "tỉ lệ ?", a.outputs != null ? `x${a.outputs}` : "số kết quả ?");
  return parts.join(" · ");
}

function cfgControl(field, value, gv, opts) {
  const model = findModel(gv.catalog, opts.values.model);
  const inh = opts.inherit;
  const isInherit = !!inh && !(field in opts.override);
  const shown = isInherit ? "" : field === "expect_audio" ? (value ? "1" : "0") : (value ?? "");
  const inhOpt = inh ? `<option value="${INHERIT}" ${isInherit ? "selected" : ""}>Kế thừa: ${esc(cfgShow(field, inh.values[field], gv))}</option>` : "";
  const ph = inh ? `placeholder="Kế thừa: ${esc(cfgShow(field, inh.values[field], gv))}"` : "";
  const sel = items => {
    if (!isInherit && shown !== "" && !items.some(o => String(o.v) === String(shown))) {
      items = [...items, { v: shown, t: `${shown} (chưa có trong danh mục)` }];
    }
    return `<select name="${field}">${inhOpt}${items.map(o => {
      const current = !isInherit && String(o.v) === String(shown);
      return `<option value="${esc(o.v)}" ${current ? "selected" : ""} ${o.off && !current ? "disabled" : ""}>${esc(o.t)}</option>`;
    }).join("")}</select>`;
  };
  const input = (type, extra = "") => `<input name="${field}" type="${type}" value="${esc(shown)}" ${ph} ${extra}>`;
  const models = (gv.catalog.models || []).map(m => ({ v: m.display_name,
    t: m.display_name + (m.available ? "" : " (không thấy ở lần đồng bộ gần nhất)") + (m.note ? ` – ${m.note}` : "") }));
  const fromCaps = (unit = "") => {
    const choices = capChoices(model, field, opts.values);
    if (!choices) return null;
    return sel(choices.map(o => ({ v: o.v, t: o.v + unit + CAP_TEXT[o.st], off: o.st === "unsupported" })));
  };
  switch (field) {
    case "provider":
      return sel(Object.entries(gv.providers).map(([v, t]) => ({ v, t })));
    case "model":
      return models.length ? sel(models) : input("text", 'maxlength="80"');
    case "compose": {
      const known = !!capChoices(model, "compose", opts.values);
      return sel([{ v: "", t: "Theo Flow (giữ nguyên)" }, ...Object.entries(gv.compose).map(([v, t]) => {
        const st = known ? capStatus(model, "compose", v) : "unverified";
        return { v, t: t + CAP_TEXT[st], off: st === "unsupported" };
      })]);
    }
    case "resolution": case "aspect_ratio":
      return fromCaps() || input("text", 'maxlength="10"');
    case "duration_seconds":
      return fromCaps(" giây") || input("number", 'min="1" max="60"');
    case "outputs":
      return fromCaps() || input("number", 'min="1" max="4"');
    case "expect_audio":
      return inh ? sel([{ v: "1", t: "Cần có tiếng" }, { v: "0", t: "Không cần tiếng" }])
        : `<label class="row"><input type="checkbox" name="expect_audio" ${value ? "checked" : ""}> Clip phải có tiếng</label>`;
    case "fallback_model":
      return models.length ? sel([{ v: "", t: "Tắt" }, ...models.filter(m => normName(m.v) !== normName(opts.values.model))])
        : input("text", `maxlength="80" ${inh ? "" : 'placeholder="Để trống = tắt"'}`);
    case "credit_limit":
      return input("number", `min="1" ${inh ? "" : 'placeholder="Không đặt riêng"'}`);
    case "retries":
      return input("number", 'min="0" max="5"');
  }
  return "";
}

function cfgField(field, value, gv, opts) {
  return `<div class="field" data-cf="${field}" data-keep-class="invalid warned">${esc(gv.labels[field])}${cfgControl(field, value, gv, opts)}<span class="cf-msg" data-fill="m"></span></div>`;
}
// opts.inherit = {values} khi sửa ghi đè của cảnh; opts.override = các trường đang ghi đè.
function cfgEditor(gv, values, opts = {}) {
  const o = { override: {}, inherit: null, ...opts, values };
  const fields = list => list.filter(k => !(o.inherit && k === "provider")).map(k => cfgField(k, values[k], gv, o)).join("");
  const model = findModel(gv.catalog, values.model);
  const audio = model && model.capabilities.audio_control;
  return `<div class="fields">${fields(CFG_BASIC)}</div>
    <div class="muted">${esc(audio && audio.toggle === "supported"
      ? "Flow có công tắc âm thanh cho model này, nhưng ứng dụng chưa điều khiển nó; ô “Âm thanh” chỉ dùng để kiểm tra clip."
      : AUDIO_NOTE)}</div>
    <details ${o.advancedOpen ? "open" : ""}><summary>Nâng cao: model dự phòng, giới hạn credit, số lần thử lại</summary>
      <div class="fields">${fields(CFG_ADV)}</div>
      <div class="muted">Model dự phòng mặc định tắt. Ứng dụng chỉ đổi sang model dự phòng khi nó giữ nguyên thời lượng, độ phân giải,
        tỉ lệ, số kết quả và chế độ tạo; nếu phải đổi những thứ đó, ứng dụng dừng để anh xem lại. Giới hạn credit là mức tối đa
        cho một lần tạo (ngoài ngân sách của công việc). Số lần thử lại là số lần tạo lại tối đa khi clip không đạt.</div>
    </details>
    <div data-cf-msgs data-fill="cf"></div>`;
}

// Đọc biểu mẫu. values = cấu hình đầy đủ để kiểm tra; override = chỉ các trường người dùng đặt riêng (khi sửa cảnh).
function cfgRead(root, opts) {
  const override = {};
  root.querySelectorAll("[data-cf]").forEach(w => {
    const field = w.dataset.cf;
    const el = w.querySelector(`[name="${field}"]`);
    if (!el) return;
    const raw = el.type === "checkbox" ? el.checked : el.value.trim();
    if (raw === INHERIT || (opts.inherit && raw === "" && el.tagName === "INPUT")) return;
    let v = raw;
    if (field === "expect_audio" && typeof raw === "string") v = raw === "1";
    else if (CFG_INT.includes(field)) v = raw === "" ? null : (/^\d+$/.test(raw) ? parseInt(raw, 10) : raw);
    else if (raw === "") v = null;
    override[field] = v;
  });
  const values = opts.inherit ? { ...opts.inherit.values, ...override } : { ...opts.base, ...override };
  return { values, override };
}

async function cfgValidate(root, gv, opts) {
  const { values } = cfgRead(root, opts);
  const box = root.querySelector("[data-cf-msgs]");
  const clear = () => root.querySelectorAll("[data-cf]").forEach(w => {
    w.classList.remove("invalid", "warned"); w.querySelector(".cf-msg").textContent = ""; });
  try {
    const r = await api("POST", "/api/settings/gen-config/validate", { values });
    clear();
    const mark = (list, cls) => list.forEach(p => {
      const w = root.querySelector(`[data-cf="${p.field}"]`);
      if (!w) return;
      w.classList.add(cls);
      const m = w.querySelector(".cf-msg");
      m.textContent = (m.textContent ? m.textContent + " " : "") + p.message;
    });
    mark(r.errors, "invalid");
    mark(r.warnings, "warned");
    root.dataset.cfErrors = String(r.errors.length);
    box.innerHTML = (r.errors.length ? `<div class="note bad">${r.errors.length} ô được đánh dấu đỏ không hợp lệ với model đã chọn.
        Ứng dụng không tự đổi giá trị; hãy chọn lại rồi mới lưu được.</div>` : "")
      + (r.unverified.length ? `<div class="note">Chưa xác minh với Flow: ${esc(r.unverified.map(u => u.message).join(" "))}
        Bấm “Đồng bộ lựa chọn từ Flow” trong Cài đặt để đọc danh mục thật.</div>` : "");
    return r;
  } catch (e) {
    clear();
    root.dataset.cfErrors = "1";
    box.innerHTML = `<div class="note bad">${esc(e.message)}</div>`;
    return null;
  }
}

// Gắn sự kiện: đổi model/độ phân giải thì vẽ lại lựa chọn theo model mới, GIỮ giá trị đang có và đánh dấu giá trị không hợp lệ.
function cfgBind(root, gv, opts) {
  const body = root.querySelector("[data-cf-body]");
  listen(root, "change", e => {
    if (!e.target.closest("[data-cf]")) return;
    if (["model", "resolution"].includes(e.target.name)) {
      const cur = cfgRead(root, opts);
      opts.override = cur.override;
      const adv = body.querySelector("details");
      body.innerHTML = cfgEditor(gv, cur.values, { inherit: opts.inherit, override: cur.override, advancedOpen: adv && adv.open });
    }
    cfgValidate(root, gv, opts);
  });
  return cfgValidate(root, gv, opts);
}

function capSummary(m, gv) {
  const caps = m.capabilities || {};
  const ok = f => Object.entries((caps[f] || {}).values || {}).filter(([, s]) => s === "supported").map(([v]) => v);
  const no = f => Object.entries((caps[f] || {}).values || {}).filter(([, s]) => s === "unsupported").map(([v]) => v);
  const row = (f, show = v => v) => {
    if (!caps[f]) return `${esc(gv.labels[f])}: <span class="muted">chưa xác minh</span>`;
    const bad = no(f);
    return `${esc(gv.labels[f])}: ${esc(ok(f).map(show).join(", ") || "—")}${bad.length ? ` <span class="muted">(không hỗ trợ: ${esc(bad.map(show).join(", "))})</span>` : ""}`;
  };
  const byRes = (caps.duration_seconds || {}).by_resolution || {};
  const dur = Object.keys(byRes).length
    ? `${esc(gv.labels.duration_seconds)}: ${Object.entries(byRes).map(([r, list]) => `${esc(r === "*" ? "" : r + ": ")}${esc(list.join(", "))} giây`).join(" · ")}`
    : row("duration_seconds");
  const durNote = (caps.duration_seconds || {}).note;
  const resNote = (caps.resolution || {}).note;
  const audio = caps.audio_control ? `Âm thanh: ${esc(caps.audio_control.note || caps.audio_control.toggle)}` : "Âm thanh: <span class=\"muted\">chưa xác minh</span>";
  const cost = caps.cost_sample && caps.cost_sample.credits != null
    ? `Chi phí mẫu: ${esc(caps.cost_sample.credits)} credit (ở ${esc(actualLine(caps.cost_sample.settings, gv))})` : "";
  return [row("compose", v => gv.compose[v] || v), row("aspect_ratio"),
          row("resolution") + (resNote ? ` <span class="muted">(${esc(resNote)})</span>` : ""),
          dur + (durNote ? ` <span class="muted">(${esc(durNote)})</span>` : ""), row("outputs"), audio, cost]
    .filter(Boolean).join("<br>");
}

async function renderGenConfigCard(el) {
  const gv = await genView(true);
  const d = gv.default, cat = gv.catalog, lc = gv.last_check;
  const busy = Object.keys(gv.open_tasks || {});
  const lcHtml = lc ? `${lc.ok ? '<span class="tag ok">khớp</span>' : `<span class="tag bad">không đạt${lc.code ? " · " + esc(lc.code) : ""}</span>`} ${when(lc.at)}
      <div>Yêu cầu: ${esc(cfgLine(lc.requested, gv))}</div>
      <div>Đọc lại trên Flow: ${esc(actualLine(lc.actual, gv))}</div>
      <div>Chi phí hiển thị trên Flow: ${lc.credit_cost != null ? `${esc(lc.credit_cost)} credit` : "không đọc được"}</div>
      ${lc.message ? `<div class="muted">${esc(lc.message)}</div>` : ""}` : '<span class="muted">Chưa kiểm tra lần nào.</span>';
  const se = gv.sync_error;
  setHTML(el, `
    <div class="row spread"><h2>Cấu hình tạo video mặc định</h2><span class="muted">Áp dụng cho công việc tạo mới</span></div>
    <div class="muted">Thứ tự ưu tiên: ghi đè ở cảnh → cấu hình riêng của công việc → mặc định hệ thống (ở đây). Công việc mới lưu
      bản chụp của mặc định lúc tạo, nên đổi mặc định không làm đổi công việc đã có.</div>
    <table>
      <tr><td>Phiên Flow</td><td>${tag(gv.session.state)} <span class="muted">${when(gv.session.at)} · ${esc(gv.session.note)}</span></td></tr>
      <tr><td>Danh mục model</td><td>${cat.verified
        ? `<span class="tag ok">đọc từ Flow</span> ${esc(cat.models.length)} model · đồng bộ lúc ${when(cat.synced_at)}`
        : '<span class="tag warn">chưa xác minh</span> Chưa đồng bộ từ Flow lần nào; các lựa chọn dưới đây chưa được kiểm chứng.'}
        ${cat.note ? `<div class="muted">${esc(cat.note)}</div>` : ""}</td></tr>
      <tr><td>Cấu hình đã lưu</td><td>${esc(gv.line)} <div class="muted">${d.source === "saved" ? "Lưu lúc " + when(d.saved_at) : "Chưa lưu lần nào; đang dùng giá trị khởi đầu trong config.toml."}</div></td></tr>
      <tr><td>Lần kiểm tra gần nhất</td><td>${lcHtml}</td></tr>
    </table>
    ${se ? `<div class="note bad">Đồng bộ gần nhất bị dừng lúc ${when(se.at)}${se.code ? ` (${esc(se.code)})` : ""}: ${esc(se.message)}
      ${se.user_action ? `<br>Anh cần: ${esc(se.user_action)}` : ""}<br>Danh mục cũ (nếu có) được giữ nguyên.</div>` : ""}
    ${gv.mismatch.map(m => `<div class="note warn">${esc(m)}</div>`).join("")}
    ${(gv.problems.errors || []).length ? `<div class="note bad">Cấu hình đã lưu không còn hợp lệ: ${esc(gv.problems.errors.map(e => e.message).join(" "))}</div>` : ""}
    ${busy.length ? `<div class="note">Đang chạy: ${esc(busy.map(k => KIND_TEXT[k] || k).join(", "))}. Xem cửa sổ Chrome và tab Hàng đợi; trang này tự làm mới khi xong.</div>` : ""}
    <form id="genForm" class="stack"><div data-cf-body>${cfgEditor(gv, d.values)}</div></form>
    <div class="row">
      <button class="btn" id="btnGenSync" ${gv.open_tasks.flow_sync_options ? "disabled" : ""}>Đồng bộ lựa chọn từ Flow</button>
      <button class="btn" id="btnGenCheck" ${gv.open_tasks.flow_config_check ? "disabled" : ""}>Kiểm tra cấu hình</button>
      <button class="btn primary" id="btnGenSave">Lưu mặc định</button>
    </div>
    <div class="muted">“Đồng bộ” và “Kiểm tra” mở Flow trong cửa sổ Chrome của ứng dụng, chỉ chọn và đọc lại bảng cài đặt:
      không điền prompt, không bấm tạo, không dùng credit. “Kiểm tra” dùng các giá trị đang hiện trong biểu mẫu (chưa cần lưu).</div>
    ${cat.models.length ? `<details><summary>Danh mục model đọc từ Flow (${esc(cat.models.length)})</summary>
      <table><tr><th>Model</th><th>Lựa chọn đã xác minh</th><th>Xác minh lúc</th></tr>
      ${cat.models.map(m => `<tr><td><b>${esc(m.display_name)}</b> ${m.available ? "" : '<span class="tag warn">không thấy ở lần đồng bộ gần nhất</span>'}
          ${m.note ? `<div class="muted">${esc(m.note)}</div>` : ""}<div class="mono muted">${esc(m.model_id)}</div></td>
        <td>${capSummary(m, gv)}</td><td>${when(m.verified_at)}</td></tr>`).join("")}
      </table></details>` : ""}`);
  const form = el.querySelector("#genForm");
  const opts = { base: {} };
  cfgBind(form, gv, opts);
  const values = () => cfgRead(form, opts).values;
  el.querySelector("#btnGenSync").onclick = () => act(() => api("POST", "/api/flow/sync-options"), out => out.note);
  el.querySelector("#btnGenCheck").onclick = () => act(() => api("POST", "/api/flow/config-check", { values: values() }), out => out.note);
  el.querySelector("#btnGenSave").onclick = async () => {
    const r = await cfgValidate(form, gv, opts);
    if (!r || r.errors.length) { toast("Còn ô không hợp lệ. Chọn lại các ô được đánh dấu đỏ trước khi lưu.", true); return; }
    await act(() => api("POST", "/api/settings/gen-config", { values: values() }), out => out.note);
  };
}

// Giá trị mà cảnh sẽ kế thừa nếu bỏ ghi đè (lấy từ công việc; với trường đang ghi đè thì xem cấu hình công việc).
function sceneInherited(scene, job) {
  const base = {};
  for (const [k, v] of Object.entries(scene.gen.values)) {
    base[k] = scene.gen.sources[k] === "scene" ? (job.gen_config && k in job.gen_config ? job.gen_config[k] : v) : v;
  }
  return base;
}
function sourceSummary(scene, gv) {
  const groups = {};
  for (const [k, src] of Object.entries(scene.gen.sources)) (groups[src] = groups[src] || []).push(gv.labels[k] || k);
  const entries = Object.entries(groups);
  if (entries.length === 1) return `tất cả theo ${gv.source_text[entries[0][0]] || entries[0][0]}`;
  return entries.map(([src, fields]) => `${fields.join(", ")}: ${gv.source_text[src] || src}`).join(" · ");
}

// ---------- Cài đặt ----------
async function renderSettings() {
  const s = await api("GET", "/api/settings");
  setHTML(view, `<div class="card stack" id="genCard" data-fill="gen"><p class="muted">Đang tải…</p></div><div class="card stack">
    <h2>Thư mục dữ liệu</h2>
    <div>Đang dùng: <span class="mono">${esc(s.data_dir_running)}</span></div>
    ${s.restart_needed ? `<div class="note warn">Đã chọn <span class="mono">${esc(s.data_dir_saved)}</span>. Tắt rồi mở lại ứng dụng để dùng thư mục này.</div>` : ""}
    <div class="muted">Video dung lượng lớn: nên chọn ổ khác ổ hệ thống ${esc(s.system_drive)}, còn trống ít nhất ${esc(s.min_free_gb)} GB.
      Đổi thư mục không di chuyển hay xóa dữ liệu cũ. Đăng nhập Flow lưu trong thư mục dữ liệu, nên ở thư mục mới anh cần đăng nhập lại.</div>
    <label class="field">Đường dẫn đầy đủ<input id="dataDir" class="wide" placeholder="F:\\AgentTaoVideo_Data" value="${esc(s.data_dir_saved || s.data_dir_running)}"></label>
    <div class="row"><button class="btn" id="btnCheckDir">Kiểm tra</button><button class="btn primary" id="btnSaveDir">Lưu lựa chọn</button></div>
    <div id="dirOut"></div>
  </div>`);
  const out = document.getElementById("dirOut");
  const show = r => {
    out.innerHTML = `<div class="note ${r.ok ? "ok" : "bad"}">${r.ok ? "Dùng được" : "Không dùng được"}: <span class="mono">${esc(r.path)}</span>
      ${r.free_gb != null ? ` · còn ${esc(r.free_gb)} GB` : ""}</div>
      ${(r.errors || []).map(x => `<div class="note bad">${esc(x)}</div>`).join("")}
      ${(r.warnings || []).map(x => `<div class="note warn">${esc(x)}</div>`).join("")}
      ${r.note ? `<div class="note">${esc(r.note)}</div>` : ""}`;
  };
  const value = () => document.getElementById("dataDir").value;
  document.getElementById("btnCheckDir").onclick = async () => {
    try { show(await api("POST", "/api/settings/data-dir/check", { path: value() })); } catch (e) { toast(e.message, true); }
  };
  document.getElementById("btnSaveDir").onclick = async () => {
    try { const r = await api("POST", "/api/settings/data-dir", { path: value() }); state.dirty = false; show(r); }
    catch (e) { toast(e.message, true); }
  };
  await renderGenConfigCard(document.getElementById("genCard"));
}

// Dán/mở liên kết #job=<mã> khi trang đang mở: chuyển thẳng tới công việc đó.
window.addEventListener("hashchange", () => {
  const m = /^#job=([A-Za-z0-9_\-]+)$/.exec(location.hash || "");
  if (m && m[1] !== state.jobId) goJob(m[1]);
});
render().then(() => { if (state.tab !== "overview") refreshBanner(); schedule(); });

// ---------- Lịch tự động tạo video ----------
const SCHED_STATUS = { created: ["ok", "Đã tạo"], partial: ["warn", "Tạo một phần"], failed: ["bad", "Lỗi"],
  skipped: ["", "Bỏ qua"], missed: ["warn", "Bỏ lỡ"] };
function schedWhen(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (isNaN(d)) return esc(iso);
  return esc(d.toLocaleString("vi-VN", { weekday: "short", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }));
}
function schedHistory(items) {
  if (!items.length) return '<p class="muted">Chưa có lần chạy nào.</p>';
  return `<div class="table-wrap"><table class="prod"><tr><th>Lúc</th><th>Kiểu</th><th>Kết quả</th><th>Công việc</th><th>Ghi chú</th></tr>
    ${items.map(e => {
      const [cls, txt] = SCHED_STATUS[e.status] || ["", e.status];
      const jobsHtml = (e.jobs || []).map(j => `<div><a href="#job=${esc(j.job_id)}" data-sched-job="${esc(j.job_id)}">STT ${esc(j.stt)}</a>
        ${j.name ? `<span class="muted">${esc(j.name)}</span>` : ""}${j.credit_budget ? ` <span class="muted">· tối đa ${esc(j.credit_budget)} credit</span>` : ""}</div>`).join("")
        + (e.errors || []).map(x => `<div class="note bad">STT ${esc(x.stt)}: ${esc(x.error)}</div>`).join("");
      const kind = e.trigger === "manual" ? "Chạy ngay" : "Theo giờ" + (e.slot ? " " + esc(e.slot.slice(11, 16)) : "");
      return `<tr><td>${schedWhen(e.at)}</td><td>${kind}</td>
        <td><span class="tag ${cls}">${esc(txt)}</span></td><td>${jobsHtml || "—"}</td><td class="muted">${esc(e.note || "")}</td></tr>`;
    }).join("")}</table></div>`;
}
async function renderSchedule() {
  const d = await api("GET", "/api/schedule");
  const s = d.settings, last = d.form_last || {};
  const profName = id => ((d.profiles || []).find(p => p.id === id) || {}).name || id || "mặc định";
  const voiceName = id => ((d.voices || []).find(v => v.id === id) || {}).name || id;
  const dlgName = id => ((d.dialogue_modes || []).find(m => m.id === id) || {}).name || id;
  const ownName = id => ((d.voice_profiles || []).find(v => v.id === id) || {}).name || "giọng mặc định";
  const opt = (v, t, sel) => `<option value="${esc(v)}" ${sel ? "selected" : ""}>${esc(t)}</option>`;
  const days = (d.weekday_text || []).map((t, i) => `<label class="seg-item"><input type="checkbox" name="wd" value="${i}" ${s.weekdays.includes(i) ? "checked" : ""}> ${esc(t)}</label>`).join("");
  const ref = s.reference_image;
  const budgetOn = s.credit_mode === "budget";
  const nextText = s.enabled ? (d.next_run ? schedWhen(d.next_run) : "—") : "Lịch đang tắt";
  setHTML(view, `<div class="card stack"><div class="row spread"><h2>Trạng thái lịch</h2>
      <span class="tag ${s.enabled ? "ok" : ""}">${s.enabled ? "Đang bật" : "Đang tắt"}</span></div>
    <div class="note">Tới giờ đã đặt, ứng dụng tự lấy video nguồn kế tiếp và tạo công việc giống hệt khi anh bấm “Tạo video”.
      Mọi video đều <b>dừng ở bước Chờ duyệt</b>: lịch không tự duyệt và không đăng bài.
      Lịch chỉ chạy khi <b>máy tính đang bật và ứng dụng đang mở</b>; giờ bị lỡ quá ${esc(d.grace_minutes)} phút thì ghi “bỏ lỡ”, không chạy bù.</div>
    <div class="fields">
      <div class="field">Lần chạy kế tiếp<b>${nextText}</b></div>
      <div class="field">Video nguồn chưa làm (theo cài đặt)<b>${esc(d.remaining)}</b></div>
      <div class="field">Credit lịch đã cấp hôm nay<b>${esc(d.credits_granted_today)}${budgetOn ? " / " + esc(s.daily_credit_cap) : ""}</b></div>
    </div>
    ${d.preview && d.preview.length ? `<div class="muted">Lần chạy tới sẽ lấy: ${d.preview.map(p => `STT ${esc(p.stt)}${p.name ? ` (${esc(p.name)})` : ""}`).join(", ")}</div>`
      : `<div class="note warn">Không còn video nguồn nào chưa làm theo cài đặt hiện tại${d.sheet_rows ? "" : " (chưa đồng bộ Sheet lần nào)"}.</div>`}
    ${d.running ? "" : '<div class="note warn">Bộ hẹn giờ không chạy trong phiên ứng dụng này.</div>'}
  </div>
  <form id="schedForm" class="card stack" novalidate>
    <label class="row"><input type="checkbox" name="enabled" ${s.enabled ? "checked" : ""}> <b>Bật lịch tự động</b></label>
    <fieldset class="stack"><legend>Thời gian</legend>
      <label class="field">Giờ chạy trong ngày (HH:MM, nhiều giờ cách nhau dấu phẩy)
        <input name="times" value="${esc(s.times.join(", "))}" placeholder="08:00, 20:00"></label>
      <div class="field">Ngày trong tuần<div class="seg">${days}</div></div>
      <label class="field">Số video mỗi lần chạy (1–${esc(d.max_per_run)})
        <input name="per_run" type="number" min="1" max="${esc(d.max_per_run)}" value="${esc(s.per_run)}"></label>
    </fieldset>
    <fieldset class="stack"><legend>Video nguồn</legend>
      <div class="seg"><label class="seg-item"><input type="radio" name="source_mode" value="sheet_next" ${s.source_mode === "sheet_next" ? "checked" : ""}> Dòng Sheet kế tiếp chưa làm</label>
        <label class="seg-item"><input type="radio" name="source_mode" value="stt_list" ${s.source_mode === "stt_list" ? "checked" : ""}> Danh sách STT của anh</label></div>
      <label class="field" data-src="sheet_next">Chỉ lấy danh mục<select name="category">${opt("", "Tất cả danh mục", !s.category)}${(d.categories || []).map(c => opt(c, c, c === s.category)).join("")}</select></label>
      <label class="field" data-src="stt_list">Các STT theo thứ tự muốn làm (cách nhau dấu phẩy hoặc xuống dòng)
        <textarea name="stt_list" rows="2">${esc(s.stt_list.join(", "))}</textarea></label>
      <label class="row"><input type="checkbox" name="sync_sheet" ${s.sync_sheet ? "checked" : ""}> Đồng bộ Sheet (chỉ đọc) trước mỗi lần chạy</label>
      <div class="muted">Bỏ qua dòng đã có công việc, dòng trùng và dòng không có link video.</div>
    </fieldset>
    <fieldset class="stack"><legend>Cách làm video</legend>
      <label class="field">Yêu cầu biến đổi<textarea name="request" rows="2" placeholder="Để trống = dùng yêu cầu của lần tạo video gần nhất">${esc(s.request)}</textarea></label>
      <label class="field">Hồ sơ sản xuất<select name="profile_id">${opt("", `Như lần tạo gần nhất (${profName(last.profile_id)})`, !s.profile_id)}${(d.profiles || []).map(p => opt(p.id, p.name, p.id === s.profile_id)).join("")}</select></label>
      <div class="stack" data-face>
        <div class="field">Ảnh gương mặt tham chiếu (cho hồ sơ có góc mặt)
          <div class="row"><span data-face-name>${ref ? `Đã chọn: <b>${esc(ref.name || ref.file_id)}</b>` : '<span class="muted">Chưa có ảnh: công việc sẽ dừng chờ anh chọn ảnh.</span>'}</span>
            <label class="btn">Chọn ảnh<input type="file" name="face" accept="image/png,image/jpeg,image/webp" hidden></label>
            ${ref ? '<button type="button" class="btn" id="schedFaceClear">Bỏ ảnh</button>' : ""}</div></div>
        <label class="row"><input type="checkbox" name="face_consent" ${ref ? "checked" : ""}> Tôi có quyền dùng hình ảnh người trong ảnh này</label>
      </div>
      <div class="fields">
        <label class="field">Lời thoại<select name="dialogue">${opt("", `Như lần gần nhất (${dlgName(last.dialogue || "ai")})`, !s.dialogue)}${(d.dialogue_modes || []).map(m => opt(m.id, m.name, m.id === s.dialogue)).join("")}</select></label>
        <label class="field" data-voice-preset>Giọng đọc<select name="voice">${opt("", `Như lần gần nhất (${voiceName(last.voice || "female_north")})`, !s.voice)}${(d.voices || []).map(v => opt(v.id, v.name, v.id === s.voice)).join("")}</select></label>
        <label class="field" data-voice-own>Hồ sơ giọng<select name="voice_profile_id">${opt("", `Như lần gần nhất (${ownName(last.voice_profile_id)})`, !s.voice_profile_id)}${(d.voice_profiles || []).map(v => opt(v.id, v.name, v.id === s.voice_profile_id)).join("")}</select></label>
      </div>
      <div class="muted">Thời lượng, số cảnh, cấu hình Flow và số lần thử lại lấy theo lần anh tạo video gần nhất bằng nút “Tạo video”.</div>
    </fieldset>
    <fieldset class="stack"><legend>Credit Google Flow</legend>
      <div class="seg"><label class="seg-item"><input type="radio" name="credit_mode" value="prepare" ${!budgetOn ? "checked" : ""}> Chỉ chuẩn bị (không tốn credit)</label>
        <label class="seg-item"><input type="radio" name="credit_mode" value="budget" ${budgetOn ? "checked" : ""}> Tự tạo trên Flow trong mức credit anh đặt</label></div>
      <div class="muted" data-credit="prepare">Mỗi công việc chạy tới lần kiểm tra trên Flow (không tốn credit) rồi dừng chờ anh cấp ngân sách.</div>
      <div class="stack" data-credit="budget">
        <div class="fields">
          <label class="field">Credit tối đa mỗi video<input name="credit_per_video" type="number" min="1" value="${esc(s.credit_per_video ?? "")}"></label>
          <label class="field">Trần credit mỗi ngày (cho lịch)<input name="daily_credit_cap" type="number" min="1" value="${esc(s.daily_credit_cap ?? "")}"></label>
        </div>
        <label class="row"><input type="checkbox" name="confirm_credit"> Tôi cho phép lịch tự tiêu credit Flow trong mức trên (mỗi video không quá mức mỗi video, cả ngày không quá trần).</label>
        ${s.credit_confirmed_at ? `<div class="muted">Anh đã xác nhận lúc ${schedWhen(s.credit_confirmed_at)}. Đổi mức credit thì cần tích xác nhận lại.</div>` : ""}
        <div class="note warn">Ứng dụng không mua thêm credit. Hết credit trên Flow thì công việc dừng và báo anh.</div>
      </div>
    </fieldset>
    <div class="row"><button class="btn primary" type="submit">Lưu lịch</button>
      <button class="btn" type="button" id="schedRunNow">Chạy ngay 1 lần (theo cài đặt đã lưu)</button></div>
  </form>
  <div class="card stack"><h3>Lịch sử chạy</h3>${schedHistory(d.history || [])}</div>`);

  const form = document.getElementById("schedForm");
  let face = ref ? { ...ref } : null;
  const faceName = form.querySelector("[data-face-name]");
  const sync = () => {
    const mode = form.querySelector('[name="source_mode"]:checked').value;
    form.querySelectorAll("[data-src]").forEach(x => { x.hidden = x.dataset.src !== mode; });
    const cm = form.querySelector('[name="credit_mode"]:checked').value;
    form.querySelectorAll("[data-credit]").forEach(x => { x.hidden = x.dataset.credit !== cm; });
    const pid = form.profile_id.value || last.profile_id;
    form.querySelector("[data-face]").hidden = !((d.profiles || []).find(p => p.id === pid) || {}).face;
    const dm = form.dialogue.value || last.dialogue || "ai";
    // .field là flex nên thuộc tính hidden không ẩn được: dùng class.
    form.querySelector("[data-voice-preset]").classList.toggle("hidden", dm !== "ai");
    form.querySelector("[data-voice-own]").classList.toggle("hidden", dm !== "voiceover");
  };
  form.addEventListener("change", sync);
  sync();
  form.face.onchange = async () => {
    const file = form.face.files[0];
    if (!file) return;
    try {
      const out = await uploadFile(file, null, "/api/uploads/image");
      face = { file_id: out.file_id, name: out.name };
      faceName.innerHTML = `Đã chọn: <b>${esc(out.name)}</b> <span class="muted">(bấm Lưu lịch để giữ)</span>`;
    } catch (e) { toast(e.message, true); }
  };
  const clear = document.getElementById("schedFaceClear");
  if (clear) clear.onclick = () => {
    face = null; form.face_consent.checked = false;
    faceName.innerHTML = '<span class="muted">Đã bỏ ảnh (bấm Lưu lịch để giữ).</span>';
  };
  form.onsubmit = e => {
    e.preventDefault();
    const num = v => v === "" ? null : Number(v);
    const faceVisible = !form.querySelector("[data-face]").hidden;
    const body = {
      enabled: form.enabled.checked,
      times: form.times.value.split(/[,;\s]+/).filter(Boolean),
      weekdays: [...form.querySelectorAll('[name="wd"]:checked')].map(x => Number(x.value)),
      per_run: num(form.per_run.value),
      source_mode: form.querySelector('[name="source_mode"]:checked').value,
      category: form.category.value, stt_list: form.stt_list.value, sync_sheet: form.sync_sheet.checked,
      request: form.request.value, profile_id: form.profile_id.value || null,
      dialogue: form.dialogue.value || null, voice: form.voice.value || null,
      voice_profile_id: form.voice_profile_id.value || null,
      reference_image: faceVisible && face ? { file_id: face.file_id, consent: form.face_consent.checked } : null,
      credit_mode: form.querySelector('[name="credit_mode"]:checked').value,
      credit_per_video: num(form.credit_per_video.value), daily_credit_cap: num(form.daily_credit_cap.value),
      confirm_credit: form.confirm_credit.checked,
    };
    act(() => api("POST", "/api/schedule", body), out => out.settings.enabled
      ? `Đã lưu. Lần chạy kế tiếp: ${out.next_run ? new Date(out.next_run).toLocaleString("vi-VN") : "—"}` : "Đã lưu (lịch đang tắt).");
  };
  document.getElementById("schedRunNow").onclick = () => {
    if (!confirm("Chạy lịch ngay 1 lần theo cài đặt ĐÃ LƯU? Ứng dụng sẽ tạo công việc cho video nguồn kế tiếp."
      + (budgetOn ? ` Mỗi video được tiêu tối đa ${s.credit_per_video} credit.` : " (Chỉ chuẩn bị, không tốn credit.)"))) return;
    act(() => api("POST", "/api/schedule/run-now"), out => {
      const txt = (SCHED_STATUS[out.entry.status] || ["", out.entry.status])[1];
      return `${txt}: ${out.entry.note || ""}`;
    });
  };
  view.querySelectorAll("[data-sched-job]").forEach(a => { a.onclick = ev => { ev.preventDefault(); goJob(a.dataset.schedJob); }; });
}
