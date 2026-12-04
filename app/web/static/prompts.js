"use strict";
// Tab "Prompt mẫu": thư viện quy tắc + prompt mẫu để AI học theo khi viết kịch bản.
// AI không được huấn luyện lại: mỗi lần viết kịch bản, ứng dụng đưa các mục đang bật vào lời nhắc.
// Dùng chung các hàm/biến của app.js (state, api, act, setHTML, esc, toast, render, view).

const PL_KIND = { rule: "Quy tắc", example: "Prompt mẫu" };

function plItem(it, d) {
  const used = d.used_ids.includes(it.id), skipped = d.skipped_ids.includes(it.id);
  const note = !it.enabled ? '<span class="tag">Đang tắt</span>'
    : skipped ? '<span class="tag warn" title="Tổng độ dài các mục đang bật vượt sức chứa của AI; tắt bớt mục khác hoặc rút gọn.">Chưa được dùng (quá dài)</span>'
    : used ? '<span class="tag ok">AI đang dùng</span>' : "";
  const text = it.content.length > 320 ? it.content.slice(0, 320) + "…" : it.content;
  const open = (state.plOpen || []).includes(it.id);
  return `<div class="card stack${open ? " pl-open" : ""}" data-pl="${esc(it.id)}">
    <div class="row spread"><div class="row"><b>${esc(it.title)}</b> <span class="tag ${it.kind === "rule" ? "warn" : ""}">${esc(PL_KIND[it.kind] || it.kind)}</span> ${note}</div>
      <div class="row"><button class="btn" data-pl-act="view" aria-expanded="${open}">${open ? "Thu gọn" : "Xem"}</button>
        <button class="btn" data-pl-act="toggle">${it.enabled ? "Tắt" : "Bật"}</button>
        <button class="btn" data-pl-act="edit">Sửa</button><button class="btn" data-pl-act="delete">Xóa</button></div></div>
    <div class="muted pl-preview">${esc(text)}</div>
    <div class="pl-full stack">
      <div class="row spread"><span class="muted">Toàn bộ nội dung · ${it.content.length.toLocaleString("vi-VN")} ký tự</span>
        <button class="btn" data-pl-act="copy">Chép nội dung</button></div>
      <pre class="log pl-text">${esc(it.content)}</pre></div></div>`;
}

async function renderPrompts() {
  const d = await api("GET", "/api/prompt-library");
  const items = d.items, on = items.filter(i => i.enabled).length;
  const draft = state.plDraft || { id: "", title: "", kind: "example", content: "" };
  setHTML(view, `<div class="card stack"><h2>AI học theo prompt của anh như thế nào?</h2>
    <div class="note">Anh nạp vào đây <b>quy tắc</b> (giọng văn, cách tả hình, điều cấm...) và <b>prompt mẫu</b> (prompt anh thấy tốt). Mỗi lần AI viết kịch bản, các mục đang <b>bật</b> được đưa cho AI đọc trước,
      nên prompt từng cảnh và lời thoại sẽ bám theo phong cách đó. AI <b>không bị huấn luyện lại</b>: sửa hoặc tắt mục ở đây là lần viết sau đổi ngay.
      AI vẫn phải giữ đúng bản phân tích video gốc, không bịa nguyên liệu từ prompt mẫu.</div>
    <div class="muted">${items.length} mục · ${on} đang bật · ${d.used_ids.length} mục được gửi cho AI${d.skipped_ids.length ? ` · <b>${d.skipped_ids.length} mục bị bỏ vì quá dài</b>` : ""}.
      Mô hình viết kịch bản chọn ở tab Cài đặt (Ollama chạy trên máy hoặc Claude).</div></div>
  <form id="plForm" class="card stack" novalidate>
    <h3>${draft.id ? "Sửa mục" : "Nạp mục mới"}</h3>
    <div class="fields">
      <label class="field">Tên gợi nhớ<input name="title" maxlength="120" placeholder="vd. Cách tả cảnh bàn tay làm sinh tố" value="${esc(draft.title)}"></label>
      <label class="field">Loại<select name="kind">
        <option value="example" ${draft.kind === "example" ? "selected" : ""}>Prompt mẫu (AI bắt chước cách viết)</option>
        <option value="rule" ${draft.kind === "rule" ? "selected" : ""}>Quy tắc (AI luôn phải tuân theo)</option></select></label>
    </div>
    <label class="field">Nội dung
      <textarea name="content" rows="8" class="wide" placeholder="Dán prompt mẫu hoặc quy tắc vào đây…">${esc(draft.content)}</textarea></label>
    <div class="row"><button class="btn primary" type="submit">${draft.id ? "Lưu thay đổi" : "Thêm vào thư viện"}</button>
      <label class="btn">Nạp từ file .txt / .md<input type="file" name="file" accept=".txt,.md,text/plain,text/markdown" hidden></label>
      ${draft.id ? '<button class="btn" type="button" id="plCancel">Hủy sửa</button>' : ""}</div>
  </form>
  <div class="stack" id="plList">${items.length ? items.map(i => plItem(i, d)).join("") : '<div class="card"><p class="muted">Chưa có mục nào. Thêm quy tắc hoặc prompt mẫu ở trên.</p></div>'}</div>
  <div class="card stack"><h3>Thử: nhờ AI chỉnh một prompt theo thư viện</h3>
    <div class="muted">Dán prompt của anh, AI sẽ viết lại theo các mục đang bật. Kết quả chỉ hiện ở đây để anh xem và chép, không tự lưu vào đâu.</div>
    <label class="field">Prompt cần chỉnh<textarea id="plText" rows="5" class="wide"></textarea></label>
    <label class="field">Yêu cầu thêm (không bắt buộc)<input id="plInstr" class="wide" placeholder="vd. rút gọn, thêm góc máy cận cảnh"></label>
    <div class="row"><button class="btn primary" id="plRewrite" ${on ? "" : "disabled"}>Chỉnh theo thư viện</button>${on ? "" : '<span class="muted">Cần bật ít nhất một mục.</span>'}</div>
    <div id="plOut"></div></div>`);

  const form = document.getElementById("plForm");
  const keepDraft = () => { state.plDraft = { id: draft.id, title: form.title.value, kind: form.kind.value, content: form.content.value }; };
  form.addEventListener("input", keepDraft);
  form.file.onchange = async () => {
    const f = form.file.files[0];
    if (!f) return;
    if (f.size > 1000000) { toast("File quá lớn (hơn 1 MB). Hãy tách thành nhiều file.", true); return; }
    form.content.value = await f.text();
    if (!form.title.value) form.title.value = f.name.replace(/\.[^.]+$/, "");
    keepDraft(); state.dirty = true;
  };
  const cancel = document.getElementById("plCancel");
  if (cancel) cancel.onclick = () => { state.plDraft = null; state.dirty = false; render(); };
  form.onsubmit = async e => {
    e.preventDefault();
    const was = items.find(i => i.id === draft.id);
    const body = { id: draft.id || null, title: form.title.value, kind: form.kind.value, content: form.content.value,
      enabled: was ? was.enabled : true };
    // Xóa bản nháp trước khi vẽ lại, để form trống sau khi lưu thành công.
    const saved = await act(async () => { const r = await api("POST", "/api/prompt-library", body); state.plDraft = null; return r; },
      draft.id ? "Đã lưu thay đổi." : "Đã thêm vào thư viện.");
    if (!saved) keepDraft();
  };
  view.querySelectorAll("[data-pl]").forEach(card => {
    const id = card.dataset.pl, it = items.find(i => i.id === id);
    card.querySelectorAll("[data-pl-act]").forEach(b => b.onclick = () => {
      const what = b.dataset.plAct;
      if (what === "view") {   // mở/thu gọn tại chỗ, không tải lại trang; nhớ mục đang mở khi trang vẽ lại
        const open = card.classList.toggle("pl-open");
        state.plOpen = (state.plOpen || []).filter(x => x !== id).concat(open ? [id] : []);
        b.textContent = open ? "Thu gọn" : "Xem";
        b.setAttribute("aria-expanded", String(open));
      } else if (what === "copy") {
        navigator.clipboard.writeText(it.content).then(() => toast("Đã chép nội dung."), () => toast("Không chép được; hãy bôi đen rồi Ctrl+C."));
      } else if (what === "toggle") act(() => api("POST", `/api/prompt-library/${id}/enabled`, { enabled: !it.enabled }), it.enabled ? "Đã tắt." : "Đã bật.");
      else if (what === "delete") { if (confirm(`Xóa mục “${it.title}”? Không hoàn tác được.`)) act(() => api("POST", `/api/prompt-library/${id}/delete`), "Đã xóa."); }
      else { state.plDraft = { id, title: it.title, kind: it.kind, content: it.content }; state.dirty = false; render().then(() => window.scrollTo({ top: 0, behavior: "smooth" })); }
    });
  });
  const out = document.getElementById("plOut"), btn = document.getElementById("plRewrite");
  btn.onclick = async () => {
    btn.disabled = true;
    out.innerHTML = '<p class="muted">AI đang chỉnh… (mô hình chạy trên máy có thể mất vài chục giây)</p>';
    try {
      const r = await api("POST", "/api/prompt-library/rewrite",
        { text: document.getElementById("plText").value, instruction: document.getElementById("plInstr").value });
      out.innerHTML = `<label class="field">Kết quả<textarea rows="6" class="wide" readonly id="plResult">${esc(r.prompt)}</textarea></label>
        ${r.changes.length ? `<ul class="muted">${r.changes.map(c => `<li>${esc(c)}</li>`).join("")}</ul>` : ""}
        <div class="row"><button class="btn" id="plCopy">Chép kết quả</button></div>`;
      document.getElementById("plCopy").onclick = async () => {
        try { await navigator.clipboard.writeText(r.prompt); toast("Đã chép."); }
        catch (_) { document.getElementById("plResult").select(); toast("Hãy bấm Ctrl+C để chép.", true); }
      };
    } catch (e) { out.innerHTML = `<div class="note bad">${esc(e.message)}</div>`; }
    finally { btn.disabled = false; }
  };
}
