"use strict";
// Tab "Giọng nói": hồ sơ giọng cá nhân (bản thu → tạo giọng → nghe thử → duyệt → mặc định).
// Dùng chung các hàm/biến của app.js (state, api, act, setHTML, esc, toast, render, view, uploadFile, when, size).

const VC_CHECK = { ok: ["ok", "Đạt"], warn: ["warn", "Chú ý"], fail: ["bad", "Lỗi"], unknown: ["", "Chưa kiểm tra"] };
const VC_HISTORY = { created: "Nhận bản thu", sample_sent: "Gửi bản thu ra ngoài", built: "Tạo giọng",
  build_failed: "Tạo giọng lỗi", preview: "Nghe thử", preview_failed: "Nghe thử lỗi", approved: "Duyệt giọng",
  default_set: "Đặt mặc định", default_removed: "Bỏ mặc định", renamed: "Đổi tên", archived: "Lưu trữ",
  restored: "Khôi phục", deleted: "Xóa" };
const VC_MAX_RECORD = 180;   // giây

function vcDraft() {
  if (!state.voiceDraft) state.voiceDraft = { name: "", relation: "own", owner: "", confirmed: false, transcript: "",
    file: null, url: null, from: "" };
  return state.voiceDraft;
}
function vcUi() {
  if (!state.voiceUi) state.voiceUi = { text: {}, provider: {}, sample: {}, transcript: {}, busy: "" };
  return state.voiceUi;
}

function vcChecks(checks) {
  if (!checks || !checks.length) return "";
  return `<ul class="vc-checks">${checks.map(c => {
    const [cls, label] = VC_CHECK[c.status] || ["", c.status];
    return `<li><span class="tag ${cls}">${esc(label)}</span> <b>${esc(c.label)}</b>: ${esc(c.detail)}</li>`;
  }).join("")}</ul>`;
}

// ---------- công cụ ----------
function vcProviderCard(d) {
  const rows = d.providers.map(p => {
    const chosen = d.selected_provider === p.id;
    return `<div class="stack" id="vcProv_${esc(p.id)}">
      <div class="row spread"><div class="row"><b>${esc(p.name)}</b>
          <span class="tag">${p.kind === "local" ? "Xử lý trên máy" : "Gọi API bên ngoài"}</span>
          <span class="tag ${p.configured ? "ok" : "warn"}">${p.configured ? "Đã kết nối" : "Chưa kết nối"}</span>
          ${chosen ? '<span class="tag ok">Đang chọn</span>' : ""}</div>
        <button type="button" class="btn" data-vc-provider="${chosen ? "" : esc(p.id)}">${chosen ? "Bỏ chọn" : "Chọn công cụ này"}</button></div>
      ${p.message ? `<div class="note warn">${esc(p.message)}</div>` : ""}
      <dl class="kv">
        <dt>Dữ liệu gửi đi</dt><dd>${esc(p.sends_to || "—")}</dd>
        <dt>Chi phí</dt><dd>${esc(p.cost_note || "Chưa rõ")}</dd>
        <dt>Điều kiện dùng</dt><dd>${esc(p.license_note || "Chưa rõ")}</dd>
        <dt>Xác minh chủ giọng</dt><dd>${esc(p.verification_note || "Chưa rõ")}</dd>
        ${p.sample_note ? `<dt>Bản thu mẫu</dt><dd>${esc(p.sample_note)}</dd>` : ""}
      </dl></div>`;
  }).join("");
  const tool = (ok, name, missing) => `<span class="tag ${ok ? "ok" : "warn"}" title="${esc(ok ? "Có" : missing)}">${esc(name)}${ok ? "" : ": thiếu"}</span>`;
  const anyReady = d.providers.some(p => p.configured);
  return `<div class="card stack" id="vcProviders"><h3>Công cụ tạo giọng</h3>
    ${anyReady ? "" : `<div class="note warn">${esc(d.not_configured)}</div>`}
    ${rows || '<p class="muted">Ứng dụng chưa có kết nối nào.</p>'}
    <div class="muted">Tài khoản Google Flow Pro không được coi là có dịch vụ nhân bản giọng. Ứng dụng không tự mua gói và không tự đổi sang dịch vụ trả phí.</div>
    <div class="row"><span class="muted">Công cụ kiểm tra:</span>
      ${tool(d.tools.vad, "Tách đoạn có lời", "Ước lượng khoảng lặng theo mức âm thanh.")}
      ${tool(d.tools.speaker_model, "So giọng người nói", "Không đánh dấu được nghi nhiều người nói và không so được độ giống.")}
      ${tool(d.tools.transcriber, "Máy nghe lại lời", "Không tự kiểm tra được thiếu/lặp từ.")}</div></div>`;
}

// ---------- thêm giọng ----------
function vcAddForm(d) {
  const f = vcDraft();
  const relations = Object.entries(d.relations).map(([k, label]) =>
    `<label class="row"><input type="radio" name="relation" value="${esc(k)}" ${f.relation === k ? "checked" : ""}> ${esc(label)}</label>`).join("");
  // dùng class "hidden" vì .field đặt display:flex sẽ đè thuộc tính hidden
  return `<form id="vcAdd" class="card stack" novalidate>
    <h3>Thêm giọng</h3>
    <div class="muted">Chỉ dùng giọng của chính mình hoặc giọng đã được chủ giọng cho phép. Nên thu ở nơi yên tĩnh, một người nói,
      không nhạc nền, giọng tự nhiên khoảng 10–60 giây.</div>
    <label class="field">Tên hồ sơ<input name="name" maxlength="80" class="wide" value="${esc(f.name)}" placeholder="vd. Giọng kể công thức"></label>
    <div id="vcSample" class="stack" data-keep-dom="vcsample"></div>
    <div class="stack">${relations}</div>
    <label class="field ${f.relation === "permitted" ? "" : "hidden"}" id="vcOwnerRow">Tên chủ giọng đã cho phép
      <input name="owner" maxlength="120" class="wide" value="${esc(f.owner)}"></label>
    <label class="row"><input type="checkbox" name="confirmed" ${f.confirmed ? "checked" : ""}> <span>${esc(d.consent_text)}</span></label>
    <label class="field">Lời đã nói trong bản thu (không bắt buộc, một số công cụ cần)
      <textarea name="transcript" rows="2" class="wide">${esc(f.transcript)}</textarea></label>
    <div class="row"><button class="btn primary" type="submit" id="vcSave">Lưu bản thu</button>
      <span class="muted" id="vcSaveNote">File gốc được giữ nguyên trên máy. Bước này không gửi gì ra ngoài.</span></div>
  </form>`;
}

function vcSetSample(file, from) {
  const f = vcDraft();
  if (f.url) URL.revokeObjectURL(f.url);
  f.file = file; f.from = from;
  f.url = file ? URL.createObjectURL(file) : null;
}

// Vùng chọn file / ghi âm do JS tự quản (không bị vẽ đè khi trang vẽ lại).
function vcPaintSample(d) {
  const box = document.getElementById("vcSample");
  if (!box) return;
  const f = vcDraft(), rec = state.voiceRec;
  box.innerHTML = `<div class="row">
      <label class="btn">Chọn file âm thanh<input type="file" id="vcFile" accept="${esc(d.sample_suffixes.join(","))},audio/*" hidden></label>
      <button type="button" class="btn ${rec ? "danger" : ""}" id="vcRecord">${rec ? "Dừng ghi âm" : "Ghi âm bằng micro"}</button>
      <span class="muted" id="vcRecTime">${rec ? "Đang ghi…" : ""}</span></div>
    ${f.file ? `<div class="muted">${esc(f.from)}: ${esc(f.file.name)} · ${esc(size(f.file.size))}</div>
      <div class="row"><audio controls src="${esc(f.url)}"></audio><button type="button" class="btn" id="vcDrop">Bỏ bản này</button></div>`
      : '<div class="muted">Chưa chọn bản thu. Nhận: ' + esc(d.sample_suffixes.join(" ")) + ", tối đa 50 MB.</div>"}`;
  document.getElementById("vcFile").onchange = e => {
    const file = e.target.files[0];
    if (!file) return;
    vcSetSample(file, "File đã chọn");
    vcPaintSample(d);
  };
  document.getElementById("vcRecord").onclick = () => (state.voiceRec ? vcStopRecording() : vcStartRecording(d));
  const drop = document.getElementById("vcDrop");
  if (drop) drop.onclick = () => { vcSetSample(null, ""); vcPaintSample(d); };
}

async function vcStartRecording(d) {
  if (!navigator.mediaDevices || !window.MediaRecorder) { toast("Trình duyệt này không ghi âm được. Hãy tải file lên.", true); return; }
  let stream;
  try {
    // Tắt lọc tự động của trình duyệt để giữ đúng đặc điểm giọng.
    stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false } });
  } catch (e) { toast("Không dùng được micro: " + e.message, true); return; }
  const type = [["audio/webm;codecs=opus", ".webm"], ["audio/webm", ".webm"], ["audio/ogg;codecs=opus", ".ogg"], ["audio/mp4", ".m4a"]]
    .find(([mime]) => MediaRecorder.isTypeSupported(mime));
  if (!type) { stream.getTracks().forEach(t => t.stop()); toast("Trình duyệt không có định dạng ghi âm phù hợp.", true); return; }
  const recorder = new MediaRecorder(stream, { mimeType: type[0], audioBitsPerSecond: 128000 });
  const chunks = [], started = Date.now();
  const timer = setInterval(() => {
    const seconds = Math.round((Date.now() - started) / 1000);
    const el = document.getElementById("vcRecTime");
    if (el) el.textContent = `Đang ghi… ${seconds} giây`;
    if (seconds >= VC_MAX_RECORD || state.tab !== "voices") vcStopRecording();   // rời trang thì tắt micro
  }, 500);
  recorder.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
  recorder.onstop = () => {
    clearInterval(timer);
    stream.getTracks().forEach(t => t.stop());
    state.voiceRec = null;
    if (chunks.length) vcSetSample(new File(chunks, "ghi-am" + type[1], { type: type[0] }), "Bản vừa ghi");
    vcPaintSample(d);
  };
  state.voiceRec = recorder;
  recorder.start();
  vcPaintSample(d);
}

function vcStopRecording() {
  const rec = state.voiceRec;
  if (rec && rec.state !== "inactive") rec.stop();
}

function vcBindAdd(d) {
  const form = document.getElementById("vcAdd");
  const f = vcDraft();
  const keep = () => {
    f.name = form.elements.name.value;
    f.relation = form.elements.relation.value || "own";
    f.owner = form.elements.owner.value;
    f.confirmed = form.elements.confirmed.checked;
    f.transcript = form.elements.transcript.value;
    document.getElementById("vcOwnerRow").classList.toggle("hidden", f.relation !== "permitted");
  };
  form.oninput = keep;
  form.onchange = keep;
  form.onsubmit = async e => {
    e.preventDefault();
    keep();
    if (state.voiceRec) { toast("Đang ghi âm. Bấm dừng trước đã.", true); return; }
    if (!f.name.trim()) { toast("Cần đặt tên hồ sơ.", true); return; }
    if (!f.file) { toast("Cần chọn file hoặc ghi âm bản thu.", true); return; }
    if (!f.confirmed) { toast("Cần xác nhận quyền sử dụng giọng.", true); return; }
    const note = document.getElementById("vcSaveNote"), button = document.getElementById("vcSave");
    button.disabled = true;
    note.textContent = "Đang tải lên và kiểm tra bản thu…";
    const made = await act(async () => {
      const up = await uploadFile(f.file, null, "/api/voices/uploads");
      const voice = await api("POST", "/api/voices", { file_id: up.file_id, original_name: up.name, name: f.name,
        relation: f.relation, owner: f.relation === "permitted" ? f.owner : "", confirmed: f.confirmed, transcript: f.transcript });
      vcSetSample(null, "");
      state.voiceDraft = null;
      state.keep["vc-sample-" + voice.voice_profile_id] = true;
      return voice;
    }, "Đã lưu bản thu. Xem kết quả kiểm tra ở danh sách giọng.");
    button.disabled = false;
    note.textContent = "File gốc được giữ nguyên trên máy. Bước này không gửi gì ra ngoài.";
    if (made) vcPaintSample(d);
  };
}

// ---------- một hồ sơ ----------
function vcSampleBlock(p) {
  const s = p.sample, report = s.report || {};
  const player = (title, url, note) => `<div class="vc-player"><b>${esc(title)}</b>
    <audio controls preload="none" src="${esc(url)}"></audio>
    <div class="muted">${esc(note)} · <a class="link" href="${esc(url)}?download=true" download>Tải xuống</a></div></div>`;
  return `<details data-keep="vc-sample-${p.voice_profile_id}" ${keepOpen("vc-sample-" + p.voice_profile_id, p.status === "draft")}>
    <summary>Bản thu và kết quả kiểm tra</summary>
    <div class="stack">
      <div class="grid">${player("Bản gốc", s.original_url, s.original_name || "Giữ nguyên, không sửa")}
        ${player("Bản đã xử lý", s.processed_url, ((s.processing && s.processing.steps) || []).join(", "))}</div>
      ${vcChecks(report.checks)}
      <div class="muted">Quyền sử dụng: ${esc(p.consent.relation === "own" ? "giọng của chính người dùng" : "được chủ giọng cho phép" + (p.consent.owner ? ` (${p.consent.owner})` : ""))}
        · xác nhận lúc ${when(p.consent.confirmed_at)}${p.verification && p.verification.note ? ` · ${esc(p.verification.note)}` : ""}</div>
    </div></details>`;
}

function vcBuildBlock(p, d) {
  if (p.archived) return "";
  const ui = vcUi(), id = p.voice_profile_id;
  const ready = d.providers.filter(x => x.configured);
  if (!ready.length) return '<div class="note warn">Chưa tạo giọng được: chưa có công cụ nào được kết nối (xem phần đầu trang).</div>';
  const wanted = ui.provider[id] || p.provider || d.selected_provider;
  const provider = ready.find(x => x.id === wanted) || null;
  const use = ui.sample[id] || p.sample.use || "processed";
  const transcript = ui.transcript[id] ?? p.transcript ?? "";
  const body = `<div class="fields">
      <label class="field">Công cụ<select data-vc-field="provider">
        <option value="" ${provider ? "" : "selected"}>— Chọn công cụ —</option>
        ${ready.map(x => `<option value="${esc(x.id)}" ${provider && provider.id === x.id ? "selected" : ""}>${esc(x.name)}</option>`).join("")}</select></label>
      <label class="field">Bản thu dùng làm mẫu<select data-vc-field="sample">
        <option value="processed" ${use === "processed" ? "selected" : ""}>Bản đã xử lý</option>
        <option value="original" ${use === "original" ? "selected" : ""}>Bản gốc</option></select></label>
    </div>
    ${provider && provider.requires_transcript ? `<label class="field">Lời đã nói trong bản thu
      <textarea rows="2" class="wide" data-vc-field="transcript">${esc(transcript)}</textarea></label>` : ""}
    ${provider ? `<div class="muted">${esc(provider.sends_to || "")} Chi phí: ${esc(provider.cost_note || "chưa rõ")}</div>` : ""}
    <div class="row"><button type="button" class="btn ${p.status === "draft" ? "primary" : ""}" data-vc-act="build">${p.provider ? "Tạo lại giọng" : "Tạo giọng"}</button>
      ${p.provider ? '<span class="muted">Tạo lại thì phải nghe duyệt lại.</span>' : ""}</div>`;
  if (!p.provider) return `<div class="stack"><b>Tạo giọng</b>${body}</div>`;
  return `<details data-keep="vc-build-${id}" ${keepOpen("vc-build-" + id)}><summary>Tạo lại giọng</summary><div class="stack">${body}</div></details>`;
}

function vcSynthesis(p, s) {
  const check = s.check || {};
  const joins = check.joins || [];
  return `<div class="stack vc-take" id="vcSyn_${esc(s.synthesis_id)}">
    <div class="muted">${when(s.created_at)} · ${Number(s.seconds || 0).toFixed(1)} giây · ${esc(s.model || "")} · ${esc(s.cost_text || "chi phí chưa rõ")}
      ${s.current_voice ? "" : ' · <span class="tag warn">Của giọng đã tạo trước đó</span>'}</div>
    <div class="muted vc-text">${esc(s.text)}</div>
    <div class="row"><audio controls preload="none" src="${esc(s.url)}"></audio>
      <a class="btn" href="${esc(s.url)}?download=true" download>Tải âm thanh</a>
      ${p.status === "ready" && s.current_voice && !p.archived ? `<button type="button" class="btn primary" data-vc-act="approve" data-syn="${esc(s.synthesis_id)}">Duyệt giọng này</button>` : ""}</div>
    ${(check.blocking || []).length ? `<div class="note bad">${check.blocking.map(esc).join("<br>")}</div>` : ""}
    ${joins.length ? `<div class="muted">Văn bản được đọc thành ${joins.length + 1} đoạn. Nghe kỹ điểm nối tại giây: ${joins.map(j => esc(j)).join(", ")}.</div>` : ""}
    ${vcChecks(check.checks)}</div>`;
}

function vcPreviewBlock(p, d) {
  if (p.status !== "ready" && p.status !== "approved") return "";
  const id = p.voice_profile_id;
  const text = vcUi().text[id] ?? d.test_text;
  const [latest, ...older] = p.syntheses;
  const form = p.archived ? "" : (p.provider_ready ? `<label class="field">Văn bản nghe thử
      <textarea rows="4" class="wide" data-vc-field="text" maxlength="${d.max_preview_chars}">${esc(text)}</textarea></label>
    <div class="row"><button type="button" class="btn ${p.status === "ready" ? "primary" : ""}" data-vc-act="preview">Đọc thử</button>
      <span class="muted">Đoạn mẫu có tên nguyên liệu, số đo, câu hỏi, câu hướng dẫn và câu kết.</span></div>`
    : '<div class="note warn">Công cụ đã tạo giọng này hiện chưa sẵn sàng, nên chưa đọc thử được.</div>');
  return `<div class="stack"><b>Nghe thử</b>${form}
    ${latest ? vcSynthesis(p, latest) : '<div class="muted">Chưa có bản đọc thử.</div>'}
    ${older.length ? `<details data-keep="vc-old-${id}" ${keepOpen("vc-old-" + id)}><summary>Bản đọc thử cũ hơn (${older.length})</summary>
      <div class="stack">${older.map(s => vcSynthesis(p, s)).join("")}</div></details>` : ""}</div>`;
}

function vcProfile(p, d) {
  const id = p.voice_profile_id;
  const source = p.provider ? `${p.provider_name || p.provider} · ${p.provider_kind === "local" ? "xử lý trên máy" : "API bên ngoài"}` : "Chưa tạo giọng";
  const last = p.last_preview ? `${when(p.last_preview.created_at)} (${Number(p.last_preview.seconds || 0).toFixed(1)} giây)` : "chưa có";
  return `<div class="card stack" id="vc_${id}" data-vc="${id}">
    <div class="row spread"><div class="row"><b>${esc(p.name)}</b>
        <span class="tag ${p.status === "approved" ? "ok" : "warn"}">${esc(p.status_label)}</span>
        ${p.is_default ? '<span class="tag ok">Mặc định</span>' : ""}
        ${p.archived ? '<span class="tag">Đang lưu trữ</span>' : ""}</div>
      <div class="row">
        ${p.status === "approved" && !p.archived ? `<button type="button" class="btn" data-vc-act="default">${p.is_default ? "Bỏ mặc định" : "Đặt mặc định"}</button>` : ""}
        <button type="button" class="btn" data-vc-act="rename">Đổi tên</button>
        <button type="button" class="btn" data-vc-act="archive">${p.archived ? "Khôi phục" : "Lưu trữ"}</button>
        <button type="button" class="btn danger" data-vc-act="delete">Xóa</button></div></div>
    <dl class="kv">
      <dt>Nguồn xử lý</dt><dd>${esc(source)}${p.model ? ` · ${esc(p.model)}${p.model_version ? ` (${esc(p.model_version)})` : ""}` : ""}</dd>
      <dt>Ngày tạo</dt><dd>${when(p.created_at)}</dd>
      <dt>Lần thử gần nhất</dt><dd>${last}</dd>
      <dt>Mã hồ sơ</dt><dd><span class="mono">${esc(id)}</span>${p.provider_voice_id ? ` · mã giọng ở công cụ <span class="mono">${esc(p.provider_voice_id)}</span>` : ""}</dd>
    </dl>
    ${p.last_error ? `<div class="note bad">Lỗi gần nhất: ${esc(p.last_error)}</div>` : ""}
    ${vcSampleBlock(p)}
    ${vcBuildBlock(p, d)}
    ${vcPreviewBlock(p, d)}
    <details data-keep="vc-history-${id}" ${keepOpen("vc-history-" + id)}><summary>Lịch sử thay đổi</summary>
      <ul class="muted">${p.history.map(h => `<li>${when(h.at)} · ${esc(VC_HISTORY[h.action] || h.action)}${h.detail ? `: ${esc(h.detail)}` : ""}</li>`).join("")}</ul></details>
  </div>`;
}

function vcBindProfile(card, p, d) {
  const id = p.voice_profile_id, ui = vcUi();
  card.oninput = card.onchange = e => {
    const field = e.target.dataset.vcField;
    if (!field) return;
    ui[field][id] = e.target.value;
    // đổi công cụ → vẽ lại để hiện đúng nơi nhận, chi phí và ô lời đọc
    if (field === "provider" && e.type === "change") { state.dirty = false; render(); }
  };
  // Việc lâu (tạo giọng, đọc thử): khóa nút và báo đang chạy.
  const slow = async (button, label, fn, done) => {
    const before = button.textContent;
    button.disabled = true;
    button.textContent = label;
    const out = await act(fn, done);
    if (button.isConnected) { button.disabled = false; if (button.textContent === label) button.textContent = before; }
    if (!out) render();   // lỗi vẫn được ghi vào hồ sơ: vẽ lại để thấy
  };
  card.querySelectorAll("[data-vc-act]").forEach(button => button.onclick = () => {
    const what = button.dataset.vcAct;
    if (what === "build") {
      const provider = d.providers.find(x => x.id === card.querySelector('[data-vc-field="provider"]').value);
      if (!provider) { toast("Hãy chọn công cụ tạo giọng.", true); return; }
      let send = false;
      if (provider.kind !== "local") {
        send = confirm(`Bản thu của hồ sơ “${p.name}” sẽ được GỬI RA NGOÀI.\n\nNơi nhận và mục đích: ${provider.sends_to}\nChi phí: ${provider.cost_note || "chưa rõ"}\n\nĐồng ý gửi?`);
        if (!send) return;
      }
      const transcript = card.querySelector('[data-vc-field="transcript"]');
      slow(button, "Đang tạo giọng…", () => api("POST", `/api/voices/${id}/build`, { provider_id: provider.id, confirm_send: send,
        sample_use: card.querySelector('[data-vc-field="sample"]').value, transcript: transcript ? transcript.value : null }),
        "Đã tạo giọng. Hãy đọc thử và nghe trước khi duyệt.");
    } else if (what === "preview") {
      const text = card.querySelector('[data-vc-field="text"]').value;
      const provider = d.providers.find(x => x.id === p.provider);
      if (provider && provider.kind !== "local"
          && !confirm(`Văn bản này sẽ được gửi ra ngoài.\n\n${provider.sends_to}\nChi phí: ${provider.cost_note || "chưa rõ"}\n\nTiếp tục?`)) return;
      slow(button, "Đang đọc… (có thể mất vài phút)", () => api("POST", `/api/voices/${id}/preview`, { text }), "Đã tạo bản đọc thử.");
    } else if (what === "approve") {
      const failed = ((p.syntheses.find(s => s.synthesis_id === button.dataset.syn) || {}).check || {}).blocking || [];
      const warning = failed.length ? `Kiểm tra tự động báo lỗi: ${failed.join(" ")}\n\n` : "";
      if (confirm(warning + "Xác nhận đã NGHE bản đọc thử này và đồng ý dùng giọng này cho video?"))
        act(() => api("POST", `/api/voices/${id}/approve`, { synthesis_id: button.dataset.syn }), "Đã duyệt giọng.");
    } else if (what === "default") {
      act(() => api("POST", "/api/voices/default", { voice_profile_id: p.is_default ? null : id }),
        p.is_default ? "Đã bỏ giọng mặc định." : "Đã đặt làm giọng mặc định. Video đã tạo trước đó không đổi.");
    } else if (what === "rename") {
      const name = prompt("Tên mới của hồ sơ giọng:", p.name);
      if (name && name.trim()) act(() => api("POST", `/api/voices/${id}/rename`, { name }), "Đã đổi tên.");
    } else if (what === "archive") {
      act(() => api("POST", `/api/voices/${id}/archive`, { archived: !p.archived }), p.archived ? "Đã khôi phục." : "Đã lưu trữ.");
    } else if (what === "delete") {
      const provider = d.providers.find(x => x.id === p.provider);
      const remote = !p.provider_voice_id || p.provider_kind === "local" ? ""
        : provider && provider.remote_delete ? "\nỨng dụng sẽ yêu cầu công cụ xóa cả giọng đã tạo bên ngoài."
        : "\nGiọng đã tạo ở nhà cung cấp KHÔNG xóa được từ đây.";
      if (confirm(`Xóa vĩnh viễn hồ sơ “${p.name}”, gồm bản thu và các bản đọc thử? Không hoàn tác được.${remote}`))
        act(() => api("POST", `/api/voices/${id}/delete`, { confirm: true }), out => out.message);
    }
  });
}

async function renderVoices() {
  const d = await api("GET", "/api/voices");
  const active = d.profiles.filter(p => !p.archived), archived = d.profiles.filter(p => p.archived);
  const fallback = d.default_id ? "" : active.some(p => p.status === "approved")
    ? '<div class="note warn">Chưa chọn giọng mặc định.</div>' : "";
  setHTML(view, `${vcProviderCard(d)}
    ${vcAddForm(d)}
    <div class="stack" id="vcList"><h3>Danh sách giọng</h3>${fallback}
      ${active.length ? active.map(p => vcProfile(p, d)).join("") : '<div class="card"><p class="muted">Chưa có hồ sơ giọng nào.</p></div>'}</div>
    ${archived.length ? `<details data-keep="vc-archived" ${keepOpen("vc-archived")}><summary>Đang lưu trữ (${archived.length})</summary>
      <div class="stack">${archived.map(p => vcProfile(p, d)).join("")}</div></details>` : ""}`);
  bindKeep(view);
  vcBindAdd(d);
  // Vùng bản thu giữ nguyên qua các lần vẽ lại; chỉ vẽ khi nó còn trống.
  const box = document.getElementById("vcSample");
  if (box && !box.firstChild) vcPaintSample(d);
  view.querySelectorAll("[data-vc-provider]").forEach(button => button.onclick = () =>
    act(() => api("POST", "/api/voices/provider", { provider_id: button.dataset.vcProvider || null }), "Đã lưu lựa chọn công cụ."));
  view.querySelectorAll("[data-vc]").forEach(card => {
    const p = d.profiles.find(x => x.voice_profile_id === card.dataset.vc);
    if (p) vcBindProfile(card, p, d);
  });
}
