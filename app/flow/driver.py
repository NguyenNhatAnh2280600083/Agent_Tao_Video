"""Các bước thao tác trên Flow. Mọi lỗi đều dừng bằng FlowPause.

Cấu trúc giao diện đối chiếu với Flow thật (flow.google.com, giao diện tiếng Việt, 30/11/2026):
- Bảng cài đặt mở bằng nút 'Điều kiện kích hoạt cài đặt': radio Hình ảnh/Video, radio tỉ lệ, nút
  'Chọn nhóm mô hình' (mở menu model), radio độ phân giải, thanh trượt 'Độ dài' kèm chữ 'Độ dài N giây',
  radio x1..x4 và dòng 'Quá trình tạo sẽ tốn' + liên kết 'N tín dụng'.
- Ô kết quả là phần tử <flow-grid-tile-container>; mã ổn định là đường dẫn ảnh thu nhỏ (không đổi khi tải lại).
- Tải xuống: chuột phải vào ô -> 'Tải xuống' -> '720p Kích thước gốc'. Các bản 'Đã tăng độ phân giải' bị bỏ qua.
CHƯA THẤY trên giao diện thật: ô lúc đang tạo và lúc thất bại.
"""
from __future__ import annotations

import json
import re
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from .. import attempts, genconfig, jobs
from ..db import now
from ..media import qc_video, write_report
from . import blockers, window
from .errors import FlowPause, MonitorPaused
from .selectors import Selectors

UNIT = r"(?:(?:ai\s+)?credits?|tín dụng)"
CREDIT_MENTION = re.compile(rf"(\d+)\s*{UNIT}(?!\w)", re.I)
NOT_A_COST_AFTER = re.compile(r"^\s*(left|remaining|available|balance|per\b|/|a (day|month)|monthly|daily|"
                              r"còn lại|khả dụng|mỗi)", re.I)
NOT_A_COST_BEFORE = re.compile(r"(remaining|available|balance|you have|còn|số dư)\W*$", re.I)
PAID_OPTION = re.compile(rf"\b[1-9]\d*\s*{UNIT}(?!\w)", re.I)
UPSCALED_OPTION = re.compile(r"tăng độ phân giải|upscal|\bgif\b|ảnh gif", re.I)
NATIVE_OPTION = r"kích thước gốc|original"
VIDEO_SUFFIXES = {".mp4", ".webm", ".mov"}
MAX_SLIDER_STEPS = 30
# Mã ổn định của một ô: đường dẫn (bỏ tham số) của ảnh thu nhỏ hoặc video bên trong ô.
TILE_KEY_JS = ("el => { const m = el.querySelector('img[src], video[src]');"
               " return m ? m.getAttribute('src').split('?')[0] : null; }")


def parse_credit_cost(text: str) -> tuple[int | None, list[str]]:
    """Chỉ trả về con số khi trang cho đúng MỘT giá trị chi phí; ngược lại là không đọc được."""
    values, snippets = set(), []
    for match in CREDIT_MENTION.finditer(text):
        if NOT_A_COST_AFTER.search(text[match.end():match.end() + 20]):
            continue
        if NOT_A_COST_BEFORE.search(text[max(0, match.start() - 20):match.start()]):
            continue
        values.add(int(match.group(1)))
        line_start = text.rfind("\n", 0, match.start()) + 1
        line_end = text.find("\n", match.end())
        snippets.append(text[line_start:line_end if line_end >= 0 else None].strip()[:160])
    return (values.pop() if len(values) == 1 else None), snippets


def _norm(text: str) -> str:
    return " ".join(str(text or "").split()).lower()


DEPRECATION = re.compile(r"\s*(sẽ ngừng|ngừng hoạt động|will be (retired|discontinued)|deprecated).*$", re.I)
COMPOSE_WORDS = {key: re.compile(rf"^({pattern})$", re.I) for key, pattern in genconfig.COMPOSE_PATTERN.items()}
SNAP_NAME = re.compile(r'^\s*-\s*(?:radio|menuitem|menuitemradio)\s+"((?:[^"\\]|\\.)*)"')


def clean_model_label(label: str) -> tuple[str, str | None]:
    """'Omni 1.1 Flash Sẽ ngừng hoạt động vào ngày 5/12' -> ('Omni 1.1 Flash', 'Sẽ ngừng hoạt động ...')."""
    text = " ".join(unicodedata.normalize("NFC", label or "").split())
    match = DEPRECATION.search(text)
    if match and match.start() > 0:
        return text[:match.start()].strip(), text[match.start():].strip()
    return text, None


def classify_radio(name: str) -> tuple[str | None, str | None]:
    """Xếp một radio trong bảng cài đặt vào trường cấu hình theo tên hiển thị."""
    text = " ".join(unicodedata.normalize("NFC", name or "").split())
    if re.fullmatch(r"\d{1,2}:\d{1,2}", text):
        return "aspect_ratio", text
    match = re.match(r"^(\d{3,4}p)\b", text, re.I)
    if match:
        return "resolution", match.group(1).lower()
    match = re.fullmatch(r"x([1-4])", text, re.I)
    if match:
        return "outputs", match.group(1)
    match = re.fullmatch(r"(\d{1,2})\s*(giây|s)", text, re.I)
    if match:   # Flow thật: Omni 1.1 Flash chọn thời lượng bằng nút "4 giây", "6 giây"...
        return "duration_seconds", match.group(1)
    for key, pattern in COMPOSE_WORDS.items():
        if pattern.match(text):
            return "compose", key
    if re.fullmatch(r"video|hình ảnh|image", text, re.I):
        return "mode", text.lower()
    return None, text


def config_mismatches(requested: dict, actual: dict) -> list[str]:
    """So cấu hình yêu cầu với cấu hình ĐỌC LẠI từ Flow. Trả về danh sách khác biệt dễ đọc."""
    wrong = []
    if actual.get("mode") not in (None, "video"):
        wrong.append("chưa ở chế độ Video")
    if requested.get("model") and _norm(requested["model"]) not in _norm(actual.get("model_text")):
        wrong.append(f"model đang là '{actual.get('model_text')}', cần '{requested['model']}'")
    for key, name in (("aspect_ratio", "tỉ lệ"), ("resolution", "độ phân giải"), ("compose", "chế độ tạo")):
        if requested.get(key) and actual.get(key) != requested[key]:
            wrong.append(f"{name} đang là {actual.get(key)}, cần {requested[key]}")
    if requested.get("outputs") and actual.get("outputs") != int(requested["outputs"]):
        wrong.append(f"số kết quả đang là {actual.get('outputs')}, cần {requested['outputs']}")
    if requested.get("duration_seconds") and actual.get("duration_seconds") != int(requested["duration_seconds"]):
        wrong.append(f"thời lượng đang là {actual.get('duration_seconds')} giây, cần {requested['duration_seconds']}")
    return wrong


def _snap_name(element) -> str:
    try:
        match = SNAP_NAME.match(element.aria_snapshot() or "")
    except Exception:
        match = None
    if match:
        return match.group(1).replace('\\"', '"')
    return " ".join(element.inner_text().split())


def summary_problems(summary: str, settings: dict) -> list[str]:
    """Đối chiếu dòng tóm tắt trên nút cài đặt (vd. 'Video · 720p · 8 giây x2') với thiết lập yêu cầu.

    Chỉ kiểm khi dòng này có dạng đã biết ('N giây', hoặc 'Ns' khi Flow hiện tiếng Anh); dạng lạ thì không kết luận.
    """
    text = _norm(summary)
    if not re.search(r"(?<![\w])\d{1,2}\s*(giây|s)\b", text):
        return []
    problems = []
    if not re.search(r"(^|\W)video(\W|$)", text):
        problems.append("chưa ở chế độ Video")
    if not re.search(rf"(^|\D){int(settings['duration_seconds'])}\s*(giây|s)\b", text):
        problems.append(f"thời lượng khác {settings['duration_seconds']} giây")
    if not re.search(rf"x{int(settings['outputs'])}(\D|$)", text):
        problems.append(f"số kết quả khác x{settings['outputs']}")
    if settings.get("resolution") and _norm(settings["resolution"]) not in text:
        problems.append(f"độ phân giải khác {settings['resolution']}")
    # Flow thật ghi tỉ lệ bằng tên biểu tượng, vd. 'crop_9_16'. Chỉ kiểm khi thấy dạng này.
    crop = re.search(r"crop_(\d+)_(\d+)", text)
    if crop and settings.get("aspect_ratio") and f"{crop.group(1)}:{crop.group(2)}" != settings["aspect_ratio"]:
        problems.append(f"tỉ lệ khác {settings['aspect_ratio']}")
    return problems


class FlowDriver:
    def __init__(self, page, selectors: Selectors, conn, flow_cfg: dict, *, log=print, poll_ms: int = 1000):
        self.page = page
        self.selectors = selectors
        self.conn = conn
        self.cfg = flow_cfg
        self.log = log
        self.poll_ms = poll_ms
        self.passed: list[str] = []
        self.current_step = "start"
        self._prompt = ""
        self.settings_summary = ""

    # ---------- tiện ích ----------
    def _step(self, name: str):
        self.current_step = name
        self.log(f"[Flow] Bước: {name}")

    def _done(self):
        self.passed.append(self.current_step)

    def _guard(self):
        window.apply_pending(self.page)   # nút "Hiện/Ẩn cửa sổ Flow" trên giao diện web
        blockers.check(self.page, self.current_step, self._prompt)
        self.dismiss_intro()

    def dismiss_intro(self):
        """Flow đôi khi hiện hộp thoại giới thiệu tính năng mới ("What's new") che cả trang dự án.

        Chỉ nhấn Escape để đóng — không bấm nút nào trong hộp thoại. Không đóng được thì dừng và nhờ anh đóng."""
        try:
            dialog, _ = self.selectors.find(self.page, "intro_dialog")
        except Exception:   # trang đang chuyển hướng
            return
        if dialog is None:
            return
        self.log("[Flow] Flow đang hiện hộp thoại giới thiệu tính năng mới — nhấn Escape để đóng.")
        self.page.keyboard.press("Escape")
        deadline = time.monotonic() + 5
        while self.selectors.find(self.page, "intro_dialog")[0] is not None:
            if time.monotonic() >= deadline:
                raise FlowPause("UI_ERROR", "Flow đang hiện hộp thoại giới thiệu tính năng mới (What's new) và không "
                                "đóng được bằng phím Escape. Bấm 'Hiện cửa sổ để xem', tự đóng hộp thoại đó rồi bấm "
                                "'Kiểm tra lại (không tốn credit)'.", step=self.current_step)
            self.page.wait_for_timeout(250)

    def project_missing(self) -> bool:
        """Flow chuyển sang trang /404 khi dự án đã lưu không còn (bị xoá hoặc Flow đổi phiên bản)."""
        return urlsplit(self.page.url).path.rstrip("/") == "/404"

    def wait_project(self) -> bool:
        """Chờ trang dự án sẵn sàng. False nếu dự án không còn (trang /404)."""
        deadline = time.monotonic() + self.cfg["step_timeout_seconds"]
        while True:
            self._guard()
            if self.project_missing():
                return False
            element, ambiguous = self.selectors.find(self.page, "project_ready")
            if element is not None:
                return True
            if time.monotonic() >= deadline:
                code = "SELECTOR_AMBIGUOUS" if ambiguous else "SELECTOR_NOT_FOUND"
                raise FlowPause(code, f"{code}: 'project_ready'")
            self.page.wait_for_timeout(250)

    def new_project(self) -> str:
        """Bấm 'Dự án mới' trên trang chủ Flow; trả về địa chỉ dự án mới."""
        before = self.page.url
        self._click(self._resolve("new_project"))
        if not self._wait_until(lambda: self.page.url != before, self.cfg["step_timeout_seconds"]):
            raise FlowPause("UI_ERROR", "Bấm 'Dự án mới' nhưng không thấy chuyển sang dự án mới.")
        return self.page.url

    def home_url(self, project_url: str) -> str:
        """Trang chủ Flow (địa chỉ trong cấu hình; không có thì gốc của địa chỉ dự án)."""
        return self.cfg.get("url") or urlunsplit(urlsplit(project_url)._replace(path="/", query="", fragment=""))

    def _resolve(self, key: str, **kwargs):
        kwargs.setdefault("timeout", self.cfg["step_timeout_seconds"])
        return self.selectors.resolve(self.page, key, guard=self._guard, **kwargs)

    def _click(self, element):
        element.click(timeout=self.cfg["step_timeout_seconds"] * 1000)

    def _wait_until(self, condition, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while True:
            self._guard()
            if condition():
                return True
            if time.monotonic() >= deadline:
                return False
            self.page.wait_for_timeout(200)

    @staticmethod
    def _checked(element) -> bool:
        try:
            return element.get_attribute("aria-checked") == "true" or element.is_checked()
        except Exception:
            return False

    # ---------- các bước không tốn credit ----------
    def open_flow(self, url: str):
        self._step("mở Flow và kiểm tra đăng nhập")
        self.page.goto(url, wait_until="domcontentloaded")
        deadline = time.monotonic() + self.cfg["step_timeout_seconds"]
        while True:
            self._guard()
            if self.selectors.all_visible(self.page, "logged_in_marker") \
                    or self.selectors.all_visible(self.page, "prompt_box"):
                break
            if time.monotonic() >= deadline:
                if self.selectors.all_visible(self.page, "signed_out_marker"):
                    raise FlowPause("LOGIN_REQUIRED")
                raise FlowPause("SELECTOR_NOT_FOUND",
                                "SELECTOR_NOT_FOUND: không nhận ra trạng thái đăng nhập trên trang Flow")
            self.page.wait_for_timeout(500)
        self._done()

    def open_project(self, job_id: str):
        self._step("tạo hoặc mở dự án")
        saved = jobs.get_job(self.conn, job_id)["flow_project_url"]
        if saved:
            self.page.goto(saved, wait_until="domcontentloaded")
            if self.wait_project():
                self._done()
                return
            if attempts.open_attempts_for_job(self.conn, job_id):
                raise FlowPause("UI_ERROR", "Dự án Flow đã lưu của công việc này không còn (Flow báo trang 404) trong "
                                "khi còn lần tạo đang chờ kết quả trên dự án đó. Ứng dụng không tự tạo lại. Bấm 'Hiện "
                                "cửa sổ để xem' để tự tìm kết quả trên Flow, rồi xác nhận trong mục 'Các lần tạo'.",
                                step=self.current_step)
            self.log(f"[Flow] Dự án đã lưu không còn trên Flow (trang 404): {saved} — tạo dự án mới.")
            self.page.goto(self.home_url(saved), wait_until="domcontentloaded")
        jobs.set_project_url(self.conn, job_id, self.new_project())
        if not self.wait_project():
            raise FlowPause("UI_ERROR", "Dự án Flow vừa tạo không mở được (Flow báo trang 404).", step=self.current_step)
        self._done()

    # ----- bảng cài đặt -----
    def _settings_open(self) -> bool:
        return self.selectors.find(self.page, "mode_video")[0] is not None

    def _open_settings(self):
        if self._settings_open():
            return
        self._click(self._resolve("settings_opener"))
        self._resolve("mode_video")

    def _choose_radio(self, key: str, value: str | None, label: str):
        self._step(f"chọn {label}")
        self._open_settings()
        option = self._resolve(key, value=value)
        if not self._checked(option):
            self._click(option)
            self._open_settings()   # một số lựa chọn có thể làm bảng đóng lại
            option = self._resolve(key, value=value)
            if not self._wait_until(lambda: self._checked(option), 5):
                raise FlowPause("SETTING_NOT_APPLIED", f"Không chọn được {label}.")
        self._done()

    def _model_shown(self, model: str) -> bool:
        opener, _ = self.selectors.find(self.page, "model_opener")
        return opener is not None and _norm(model) in _norm(opener.inner_text())

    def _choose_model(self, model: str):
        self._step(f"chọn model {model}")
        self._open_settings()
        if not self._model_shown(model):
            self._click(self._resolve("model_opener"))
            try:
                option = self._resolve("model_option", value=re.escape(model),
                                       timeout=min(10, self.cfg["step_timeout_seconds"]))
            except FlowPause as pause:
                if pause.code != "SELECTOR_NOT_FOUND":
                    raise
                self.page.keyboard.press("Escape")
                raise FlowPause("MODEL_UNAVAILABLE", f"Không thấy model '{model}' trong menu 'Chọn nhóm mô hình' "
                                "của Flow. Model có thể đã đổi tên hoặc ngừng hoạt động.") from pause
            label = " ".join(option.inner_text().split())
            if re.search(r"ngừng hoạt động|will be (retired|discontinued)", label, re.I):
                self.log(f"[Flow] Lưu ý: model sắp ngừng hoạt động: {label}")
            self._click(option)
            self._open_settings()
            if not self._wait_until(lambda: self._model_shown(model), 5):
                raise FlowPause("SETTING_NOT_APPLIED", f"Không chọn được model '{model}'.")
        self._done()

    def _summary_value(self, pattern: str) -> str | None:
        """Đọc một giá trị từ dòng tóm tắt trên nút mở cài đặt của Flow (vd. 'Video · 720p · 8 giây crop_9_16 x1').

        Chỉ nhận khi thấy đúng MỘT giá trị khớp; dùng khi Flow không có nút chọn cho trường đó."""
        opener, _ = self.selectors.find(self.page, "settings_opener")
        if opener is None:
            return None
        found = re.findall(pattern, normalize_label(opener.inner_text()), re.I)
        return found[0] if len(found) == 1 else None

    def _duration_now(self) -> int | None:
        """Thời lượng đang chọn: chữ 'Độ dài N giây' (thanh trượt), nút thời lượng đang chọn, hoặc dòng tóm tắt."""
        label, _ = self.selectors.find(self.page, "duration_label")
        if label is not None:
            match = re.search(r"(\d+)", label.inner_text())
            return int(match.group(1)) if match else None
        options = [r for r in self._radios() if r["field"] == "duration_seconds"]
        if options:
            checked = [r["value"] for r in options if r["checked"]]
            return int(checked[0]) if len(checked) == 1 else None
        value = self._summary_value(r"(?<![\d_])(\d{1,2})\s*(?:giây|s)\b")
        return int(value) if value else None

    def _resolution_now(self) -> str | None:
        """Độ phân giải đang chọn: nút đang chọn, hoặc dòng tóm tắt khi Flow không có nút chọn độ phân giải."""
        options = [r for r in self._radios() if r["field"] == "resolution"]
        if options:
            checked = [r["value"] for r in options if r["checked"]]
            return checked[0] if len(checked) == 1 else None
        value = self._summary_value(r"(?<![\w])(\d{3,4}p)\b")
        return value.lower() if value else None

    def _choose_duration(self, seconds: int):
        """Kéo thanh trượt bằng phím mũi tên, đọc lại chữ 'Độ dài N giây' sau mỗi lần; có giới hạn số bước."""
        self._step("chọn thời lượng")
        self._open_settings()
        options = [r for r in self._radios() if r["field"] == "duration_seconds"]
        if options:
            if not any(int(r["value"]) == seconds and not r["disabled"] for r in options):
                raise FlowPause("SETTING_NOT_APPLIED",
                                f"Flow không có lựa chọn {seconds} giây cho thiết lập này "
                                f"(có: {', '.join(r['name'] for r in options if not r['disabled'])}).")
            self._choose_radio("duration_option", str(seconds), f"thời lượng {seconds} giây")
            return
        slider = self._slider()
        if slider is None:
            # Flow không có thanh trượt cho model/độ phân giải này: chỉ chấp nhận khi giá trị đang hiện đúng bằng yêu cầu.
            current = self._duration_now()
            if current == seconds:
                self._done()
                return
            shown = f"đang hiện {current} giây" if current is not None else "không đọc được thời lượng đang chọn"
            raise FlowPause("SETTING_NOT_APPLIED",
                            f"Flow không có lựa chọn thời lượng cho thiết lập này ({shown}), "
                            f"không đặt được {seconds} giây.")
        last_key = None
        for _ in range(MAX_SLIDER_STEPS):
            current = self._duration_now()
            if current is None:
                raise FlowPause("SELECTOR_NOT_FOUND", "SELECTOR_NOT_FOUND: không đọc được chữ 'Độ dài N giây'")
            if current == seconds:
                self._done()
                return
            key = "ArrowRight" if current < seconds else "ArrowLeft"
            if last_key and key != last_key:
                break   # vượt qua giá trị cần: model không có đúng thời lượng này
            slider.focus()
            slider.press(key)
            last_key = key
            if not self._wait_until(lambda: self._duration_now() != current, 3):
                break   # chạm giới hạn của thanh trượt
        raise FlowPause("SETTING_NOT_APPLIED",
                        f"Không đặt được thời lượng {seconds} giây (đang {self._duration_now()} giây).")

    def apply_settings(self, settings: dict):
        """Chọn Video, model, chế độ tạo, tỉ lệ, độ phân giải, thời lượng, số kết quả; rồi kiểm lại tất cả."""
        res = settings.get("resolution")
        outputs = f"x{int(settings['outputs'])}"
        compose = settings.get("compose")
        self._choose_radio("mode_video", None, "chế độ Video")
        self._choose_model(settings["model"])        # đổi model có thể đổi các lựa chọn khác, nên làm trước
        if compose:
            self._choose_radio("compose_option", genconfig.COMPOSE_PATTERN[compose],
                               f"chế độ tạo {genconfig.COMPOSE[compose]}")
        self._choose_radio("aspect_option", re.escape(settings["aspect_ratio"]), f"tỉ lệ {settings['aspect_ratio']}")
        if res:
            self._open_settings()
            if any(r["field"] == "resolution" for r in self._radios()):
                self._choose_radio("resolution_option", re.escape(res), f"độ phân giải {res}")
            else:
                self._step(f"đọc độ phân giải {res}")
                shown = self._resolution_now()
                if shown != res:
                    raise FlowPause("SETTING_NOT_APPLIED",
                                    f"Flow không có lựa chọn độ phân giải cho thiết lập này "
                                    f"(đang hiện {shown or 'không rõ'}), không đặt được {res}.")
                self._done()
        self._choose_duration(int(settings["duration_seconds"]))
        self._choose_radio("outputs_option", re.escape(outputs), f"số kết quả {outputs}")

        self._step("kiểm lại toàn bộ thiết lập")
        self._open_settings()
        wrong = []
        if not self._model_shown(settings["model"]):
            wrong.append("model")
        if res and self._resolution_now() != res:
            wrong.append("độ phân giải")
        for key, value, name in (("aspect_option", settings["aspect_ratio"], "tỉ lệ"),
                                 ("outputs_option", outputs, "số kết quả")):
            if value:
                option, _ = self.selectors.find(self.page, key, re.escape(value))
                if option is None or not self._checked(option):
                    wrong.append(name)
        if self._duration_now() != int(settings["duration_seconds"]):
            wrong.append("thời lượng")
        if wrong:
            raise FlowPause("SETTING_NOT_APPLIED", f"Thiết lập bị đổi lại sau khi chọn: {', '.join(wrong)}.")
        self._done()

    # ----- đọc lại cấu hình và danh sách lựa chọn (chỉ đọc/đặt giao diện, KHÔNG bấm tạo) -----
    def _radios(self) -> list[dict]:
        out = []
        for element in self.selectors.all_visible(self.page, "settings_radio"):
            name = _snap_name(element)
            try:
                disabled = element.get_attribute("aria-disabled") == "true" or element.is_disabled()
            except Exception:
                disabled = False
            field, value = classify_radio(name)
            out.append({"name": name, "field": field, "value": value, "checked": self._checked(element),
                        "disabled": bool(disabled)})
        return out

    def read_actual(self) -> dict:
        """Đọc lại cấu hình ĐANG CHỌN trên Flow (không suy ra từ giá trị yêu cầu)."""
        self._step("đọc lại cấu hình đang chọn trên Flow")
        self._open_settings()
        actual = {"mode": None, "compose": None, "aspect_ratio": None, "resolution": None, "outputs": None}
        for radio in self._radios():
            if radio["checked"] and radio["field"] in actual:
                value = radio["value"]
                actual[radio["field"]] = int(value) if radio["field"] == "outputs" else value
        if actual["resolution"] is None:
            actual["resolution"] = self._resolution_now()
        opener, _ = self.selectors.find(self.page, "model_opener")
        actual["model_text"] = normalize_label(opener.inner_text()) if opener is not None else None
        actual["duration_seconds"] = self._duration_now()
        summary, _ = self.selectors.find(self.page, "settings_opener")
        actual["summary_text"] = normalize_label(summary.inner_text()) if summary is not None else None
        actual["read_at"] = now()
        self._done()
        return actual

    def _slider(self, wait: float = 3):
        """Thanh trượt thời lượng, hoặc None khi Flow không hiện thanh này (vd. một số model chỉ có một thời lượng)."""
        found = {}

        def seen():
            found["el"], _ = self.selectors.find(self.page, "duration_slider")
            return found["el"] is not None
        self._wait_until(seen, wait)
        return found.get("el")

    def _sweep_durations(self) -> tuple[list[int], str]:
        """Kéo thanh trượt về đầu rồi tới cuối, ghi mọi giá trị 'Độ dài N giây' thấy được.

        Trả về (các giá trị, cách đọc): 'slider' khi quét bằng thanh trượt; 'no_slider' khi không có thanh trượt
        (chỉ ghi giá trị đang hiện, nếu có) — khi đó KHÔNG coi danh sách là đầy đủ."""
        options = [r for r in self._radios() if r["field"] == "duration_seconds"]
        if options:
            return [int(r["value"]) for r in options if not r["disabled"]], "radio"
        slider = self._slider()
        if slider is None:
            current = self._duration_now()
            return ([current] if current is not None else []), "no_slider"
        for _ in range(MAX_SLIDER_STEPS * 2):
            current = self._duration_now()
            slider.focus()
            slider.press("ArrowLeft")
            if not self._wait_until(lambda: self._duration_now() != current, 1.5):
                break
        seen = [self._duration_now()]
        for _ in range(MAX_SLIDER_STEPS * 2):
            current = self._duration_now()
            slider.focus()
            slider.press("ArrowRight")
            if not self._wait_until(lambda: self._duration_now() != current, 1.5):
                break
            seen.append(self._duration_now())
        return [value for value in dict.fromkeys(seen) if value is not None], "slider"

    def _capabilities(self) -> dict:
        """Lựa chọn của model đang chọn: radio bị vô hiệu = không hỗ trợ; thời lượng đọc theo từng độ phân giải."""
        caps: dict = {}
        other = []
        radios = self._radios()
        for radio in radios:
            if radio["field"] in genconfig.CAP_FIELDS:
                group = caps.setdefault(radio["field"], {"values": {}, "complete": True})
                group["values"][radio["value"]] = "unsupported" if radio["disabled"] else "supported"
            elif radio["field"] is None:
                other.append(radio["name"])
        by_res, shown_only = {}, {}
        resolutions = [r["value"] for r in radios if r["field"] == "resolution" and not r["disabled"]]
        if not any(r["field"] == "resolution" for r in radios):
            shown_res = self._resolution_now()
            if shown_res:   # Flow không có nút chọn, chỉ hiện giá trị cố định trên dòng tóm tắt
                caps["resolution"] = {"values": {shown_res: "supported"}, "complete": False,
                                      "note": "Đọc từ dòng tóm tắt cài đặt; Flow không có nút chọn độ phân giải."}
        for res in resolutions or [None]:
            if res:
                self._choose_radio("resolution_option", re.escape(res), f"độ phân giải {res}")
                self._open_settings()
            values, how = self._sweep_durations()
            if how in ("slider", "radio"):
                by_res[res or "*"] = values
            else:
                shown_only[res or "*"] = values
                self.log(f"[Flow] Không có nút/thanh chọn thời lượng ở {res or 'model này'}; "
                         f"giá trị Flow đang hiện: {values or 'không đọc được'}.")
        all_durations = sorted({v for values in list(by_res.values()) + list(shown_only.values()) for v in values})
        caps["duration_seconds"] = {"values": {str(v): "supported" for v in all_durations},
                                    "complete": not shown_only, "by_resolution": by_res}
        if shown_only:
            caps["duration_seconds"]["shown_without_slider"] = shown_only
            where = ("model này" if list(shown_only) == ["*"]
                     else "độ phân giải " + ", ".join(shown_only))
            shown = sorted({v for values in shown_only.values() for v in values})
            caps["duration_seconds"]["note"] = (
                f"Flow không có lựa chọn thời lượng cho {where}"
                + (f"; Flow hiển thị {', '.join(map(str, shown))} giây" if shown else "; không đọc được thời lượng")
                + ". Chỉ dùng được đúng giá trị Flow hiển thị; giá trị khác chưa kiểm chứng.")
        audio = self.selectors.all_visible(self.page, "audio_control")
        caps["audio_control"] = ({"toggle": "supported", "note": "Có công tắc âm thanh trong bảng cài đặt."} if audio
                                 else {"toggle": "unsupported",
                                       "note": "Không thấy công tắc âm thanh trong bảng cài đặt của Flow."})
        if other:
            caps["other_controls"] = other
        cost, snippets = self.read_credit_cost()
        caps["cost_sample"] = {"credits": cost, "text": " | ".join(snippets)[:200], "settings": self.read_actual()}
        return caps

    def read_model_labels(self) -> list[str]:
        self._step("đọc danh sách model")
        self._open_settings()
        self._click(self._resolve("model_opener"))
        self._wait_until(lambda: bool(self.selectors.all_visible(self.page, "model_any_option")), 5)
        labels = [_snap_name(el) for el in self.selectors.all_visible(self.page, "model_any_option")]
        self.page.keyboard.press("Escape")
        self._wait_until(lambda: not self.selectors.all_visible(self.page, "model_any_option"), 3)
        labels = [label for label in labels if label]
        if not labels:
            raise FlowPause("SELECTOR_NOT_FOUND", "SELECTOR_NOT_FOUND: menu 'Chọn nhóm mô hình' không có mục nào.")
        self._done()
        return labels

    def read_options(self) -> list[dict]:
        """Đọc danh sách model và lựa chọn của từng model từ bảng cài đặt. KHÔNG bấm tạo, không điền prompt."""
        self._choose_radio("mode_video", None, "chế độ Video")
        models = []
        for label in self.read_model_labels():
            name, note = clean_model_label(label)
            self._choose_model(name)
            caps = self._capabilities()
            models.append({"display_name": name, "label_text": label, "note": note, "capabilities": caps,
                           "verified_at": now()})
            self.log(f"[Flow] {name}: " + "; ".join(
                f"{genconfig.LABELS.get(field, field)} "
                f"{[v for v, st in caps[field]['values'].items() if st == 'supported']}"
                for field in genconfig.CAP_FIELDS if field in caps))
        return models

    def read_credit_cost(self) -> tuple[int | None, list[str]]:
        """Đọc chi phí trong bảng cài đặt. Chỉ nhận khi thấy đúng MỘT giá trị."""
        self._step("đọc chi phí credit")
        self._guard()
        self._open_settings()
        self.page.wait_for_timeout(500)   # chờ chi phí cập nhật theo thiết lập vừa chọn
        texts = [" ".join(el.inner_text().split()) for el in self.selectors.all_visible(self.page, "credit_cost")]
        value, snippets = parse_credit_cost("\n".join(texts)) if texts else (None, [])
        if len(texts) != 1:
            value = None
        if value is None:
            # Dự phòng: đọc cả trang (vẫn yêu cầu đúng một giá trị).
            value, snippets = parse_credit_cost(blockers.page_text(self.page).replace(self._prompt, ""))
        if value is not None:
            self._done()
        return value, snippets

    def close_settings(self, settings: dict):
        self._step("đóng bảng cài đặt và đối chiếu tóm tắt")
        if self._settings_open():
            self.page.keyboard.press("Escape")
            if not self._wait_until(lambda: not self._settings_open(), 5):
                raise FlowPause("UI_ERROR", "Không đóng được bảng cài đặt.")
        opener = self._resolve("settings_opener")
        self.settings_summary = " ".join(opener.inner_text().split())
        problems = summary_problems(self.settings_summary, settings)
        if problems:
            raise FlowPause("SETTING_NOT_APPLIED",
                            f"Tóm tắt trên Flow '{self.settings_summary}': {', '.join(problems)}.")
        self.log(f"[Flow] Tóm tắt thiết lập trên Flow: {self.settings_summary}")
        self._done()

    # ----- thành phần (ảnh tham chiếu) -----
    def _chips(self) -> list:
        return self.selectors.all_visible(self.page, "ingredient_chip")

    def attach_reference(self, image: Path):
        """Gắn đúng 1 ảnh vào ô prompt làm thành phần. Không bấm tạo, không tốn credit.

        Ảnh đã tải lên dự án từ trước thì chọn lại (không tải trùng); chưa có thì tải lên qua nút tải nội dung của
        bộ chọn thành phần. Không chấp nhận điều khoản hay hộp thoại nào thay người dùng."""
        self._step("gắn ảnh tham chiếu")
        if self._chips():
            raise FlowPause("REFERENCE_ATTACH_FAILED", "Ô prompt đã có sẵn thành phần khác; ứng dụng không tự gỡ.")
        name = re.escape(image.name)
        self._click(self._resolve("ingredient_add"))
        option = None
        if self._wait_until(lambda: bool(self.selectors.all_visible(self.page, "ingredient_option", name)), 3):
            option = self._resolve("ingredient_option", value=name)
            self.log(f"[Flow] Ảnh {image.name} đã có trong dự án: chọn lại, không tải trùng.")
        else:
            before = len(self.selectors.all_visible(self.page, "result_tile"))
            with self.page.expect_file_chooser(timeout=self.cfg["step_timeout_seconds"] * 1000) as chooser:
                self._click(self._resolve("ingredient_upload"))
            chooser.value.set_files(str(image))
            self.log(f"[Flow] Đã gửi ảnh {image.name} lên dự án (không tốn credit).")
            if not self._wait_until(lambda: bool(self.selectors.all_visible(self.page, "ingredient_option", name)),
                                    self.cfg["step_timeout_seconds"] * 2):
                raise FlowPause("REFERENCE_ATTACH_FAILED", f"Đã tải ảnh lên nhưng không thấy '{image.name}' trong bộ "
                                "chọn thành phần (Flow có thể đã từ chối ảnh).")
            # ô ảnh vừa tải hiện trong lưới dự án: chờ ổn định để không lẫn với ô kết quả lúc bấm tạo
            self._wait_until(lambda: len(self.selectors.all_visible(self.page, "result_tile")) > before, 10)
            option = self._resolve("ingredient_option", value=name)
        self._click(option)
        # Giao diện Flow mới (30/11/2026): bấm ảnh chỉ mở bản xem trước, phải bấm thêm 'Add to prompt' mới gắn vào ô.
        # Giao diện cũ gắn ngay khi bấm ảnh, nên chỉ bấm khi nút này hiện ra.
        self._wait_until(lambda: bool(self._chips() or self.selectors.all_visible(self.page, "ingredient_confirm")), 5)
        if not self._chips() and self.selectors.all_visible(self.page, "ingredient_confirm"):
            self._click(self._resolve("ingredient_confirm"))
            self.log(f"[Flow] Đã bấm 'Thêm vào câu lệnh' cho ảnh {image.name}.")
        if not self._wait_until(lambda: len(self._chips()) == 1, self.cfg["step_timeout_seconds"]):
            raise FlowPause("REFERENCE_ATTACH_FAILED",
                            f"Đã chọn ảnh nhưng ô prompt có {len(self._chips())} thành phần, cần đúng 1.")
        self._done()

    def fill_prompt(self, prompt: str):
        self._step("điền prompt và đọc lại")
        box = self._resolve("prompt_box")
        self._prompt = prompt.strip()
        box.fill(self._prompt)
        self._check_prompt(box)
        self._done()

    def _check_prompt(self, box=None):
        box = box or self._resolve("prompt_box")
        actual = box.evaluate("el => ('value' in el && el.value !== undefined) ? el.value : el.innerText")
        if " ".join(str(actual).split()) != " ".join(self._prompt.split()):
            raise FlowPause("PROMPT_MISMATCH")

    def locate_generate(self):
        self._step("tìm nút tạo")
        if self._settings_open():
            raise FlowPause("UI_ERROR", "Bảng cài đặt vẫn mở; không bấm tạo khi bảng đang che giao diện.")
        self._check_prompt()
        button = self._resolve("generate_button")
        if not button.is_enabled():
            raise FlowPause("UI_ERROR", "Nút tạo đang bị vô hiệu hóa.")
        self._done()
        return button

    # ---------- kết quả ----------
    def _tiles(self) -> list[tuple[str | None, object]]:
        return [(tile.evaluate(TILE_KEY_JS), tile) for tile in self.selectors.all_visible(self.page, "result_tile")]

    def _snapshot(self) -> dict:
        """Mã của các ô có mã duy nhất, số ô chưa có mã (đang tạo?) và số ô báo lỗi."""
        tiles = self._tiles()
        counts: dict[str, int] = {}
        for key, _ in tiles:
            if key:
                counts[key] = counts.get(key, 0) + 1
        keys = sorted(k for k, n in counts.items() if n == 1)
        failed = sum(1 for _, tile in tiles if self.selectors.all_visible(tile, "tile_failed"))
        return {"keys": keys, "pending": len(tiles) - len(keys), "failed": failed}

    @staticmethod
    def _baseline(raw: str | None) -> dict | None:
        if raw is None:
            return None
        data = json.loads(raw)
        if isinstance(data, list):   # định dạng cũ: chỉ có danh sách mã
            return {"keys": data, "pending": 0, "failed": 0}
        return data

    def _tile(self, key: str):
        matches = [tile for k, tile in self._tiles() if k == key]
        return matches[0] if len(matches) == 1 else None

    def _fresh(self, baseline: dict) -> tuple[str | None, dict]:
        """Ô mới so với mốc: (mã nếu có đúng một ô mới có mã, ảnh chụp hiện tại)."""
        snap = self._snapshot()
        fresh = [k for k in snap["keys"] if k not in set(baseline["keys"])]
        if len(fresh) > 1:
            raise FlowPause("MATCH_AMBIGUOUS", f"Xuất hiện {len(fresh)} kết quả mới, chỉ yêu cầu 1.")
        return (fresh[0] if fresh else None), snap

    # ---------- bước TỐN CREDIT ----------
    def submit(self, attempt_id: str, button) -> str | None:
        """Bấm tạo đúng MỘT lần. Bất kỳ trục trặc nào sau khi bấm -> UNKNOWN.

        Trả về mã ô kết quả, hoặc None khi đã thấy ô mới nhưng ô chưa có mã (đang tạo)."""
        self._step("gửi yêu cầu tạo")
        try:
            self._guard()
            baseline = self._snapshot()
        except BaseException as exc:
            attempts.transition(self.conn, attempt_id, "ABORTED_BEFORE_SUBMIT",
                                error_code=getattr(exc, "code", "UI_ERROR"), error_message=str(exc)[:300])
            raise
        # Ghi xuống đĩa TRƯỚC khi bấm.
        attempts.transition(self.conn, attempt_id, "SUBMITTING", submitted_at=now(),
                            baseline_refs_json=json.dumps(baseline), flow_project_url=self.page.url)
        try:
            self._click(button)
            deadline = time.monotonic() + self.cfg["submit_confirm_timeout_seconds"]
            while True:
                self._guard()
                ref, snap = self._fresh(baseline)
                if ref or snap["pending"] > baseline["pending"] or snap["failed"] > baseline["failed"]:
                    break
                if time.monotonic() >= deadline:
                    raise FlowPause("SUBMIT_UNKNOWN", "Không thấy ô kết quả mới sau khi bấm tạo.")
                self.page.wait_for_timeout(self.poll_ms)
        except BaseException as exc:
            code = getattr(exc, "code", "SUBMIT_UNKNOWN")
            attempts.transition(self.conn, attempt_id, "UNKNOWN", error_code=code, error_message=str(exc)[:300])
            if isinstance(exc, Exception):
                raise FlowPause("SUBMIT_UNKNOWN", f"Chưa rõ kết quả sau khi bấm tạo ({code}): {exc}"[:500],
                                step=self.current_step) from exc
            raise
        attempts.transition(self.conn, attempt_id, "SUBMITTED", flow_result_ref=ref)
        self._done()
        return ref

    def reconcile(self, attempt_id: str) -> str | None:
        """Tìm lại kết quả của một lần tạo đã gửi, KHÔNG bấm tạo."""
        row = attempts.get_attempt(self.conn, attempt_id)
        if row["flow_result_ref"]:
            return row["flow_result_ref"]
        self._step("đối chiếu kết quả đã gửi")
        baseline = self._baseline(row["baseline_refs_json"])
        if baseline is None:
            raise FlowPause("MATCH_AMBIGUOUS", "Không có mốc so sánh trước khi gửi.")
        self.selectors.resolve(self.page, "project_ready", timeout=self.cfg["step_timeout_seconds"],
                               guard=self._guard)
        self.page.wait_for_timeout(2000)
        ref, snap = self._fresh(baseline)
        if ref is None and snap["pending"] <= baseline["pending"] and snap["failed"] <= baseline["failed"]:
            raise FlowPause("MATCH_AMBIGUOUS", "Chưa thấy ô kết quả mới nào so với lúc trước khi bấm tạo.")
        if row["status"] == "UNKNOWN":
            attempts.transition(self.conn, attempt_id, "SUBMITTED", flow_result_ref=ref)
        elif ref:
            attempts.update_fields(self.conn, attempt_id, flow_result_ref=ref)
        self._done()
        return ref

    def monitor(self, attempt_id: str, ref: str | None) -> str:
        """Chờ ô kết quả xong. Trả về mã ô (tìm ra khi ô mới có mã nếu lúc gửi chưa có)."""
        self._step("theo dõi tiến trình tạo")
        baseline = self._baseline(attempts.get_attempt(self.conn, attempt_id)["baseline_refs_json"])
        deadline = time.monotonic() + self.cfg["generation_timeout_seconds"]
        while True:
            self._guard()
            row = attempts.get_attempt(self.conn, attempt_id)
            status = row["status"]
            if status in ("READY", "DOWNLOADED") and ref:
                break
            if self._pause_requested(row["job_id"]):
                self.log("[Flow] Anh đã bấm Tạm dừng: ngừng theo dõi. Lần tạo đã gửi vẫn được giữ, không gửi lại.")
                raise MonitorPaused()
            snap = None
            if ref is None and baseline is not None:
                ref, snap = self._fresh(baseline)
                if ref:
                    attempts.update_fields(self.conn, attempt_id, flow_result_ref=ref)
            if ref is None and snap is not None and snap["failed"] > baseline["failed"]:
                self._fail(attempt_id, "Ô kết quả mới báo lỗi.")
            tile = self._tile(ref) if ref else None
            if tile is not None:
                if self.selectors.all_visible(tile, "tile_failed"):
                    self._fail(attempt_id, tile.inner_text())
                if self.selectors.all_visible(tile, "tile_ready"):
                    if status != "READY":
                        attempts.transition(self.conn, attempt_id, "READY")
                    break
            if status == "SUBMITTED":
                attempts.transition(self.conn, attempt_id, "GENERATING")
            if time.monotonic() >= deadline:
                raise FlowPause("GENERATION_TIMEOUT")
            self.page.wait_for_timeout(self.poll_ms)
        self._done()
        return ref

    def _pause_requested(self, job_id: str | None) -> bool:
        if not job_id:
            return False
        row = self.conn.execute("SELECT pause_requested FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        return bool(row and row[0])

    def _fail(self, attempt_id: str, detail: str):
        attempts.transition(self.conn, attempt_id, "FAILED_REMOTE", error_code="FLOW_FAILED",
                            error_message=" ".join(str(detail).split())[:300])
        raise FlowPause("UI_ERROR", "Flow báo tạo cảnh thất bại. Kiểm tra lý do và credit trên Flow.")

    def download(self, attempt_id: str, ref: str, target_stem: Path, resolution: str | None = None) -> Path:
        self._step("tải clip")
        tile = self._tile(ref)
        if tile is None:
            raise FlowPause("MATCH_AMBIGUOUS", "Không tìm thấy đúng ô kết quả của cảnh.")
        try:
            tile.scroll_into_view_if_needed()
            tile.click(button="right")
            menu, _ = self.selectors.find(self.page, "download_menu")
            if menu is None:   # dự phòng: nút 'Tuỳ chọn khác' khi rê chuột lên ô
                self.page.keyboard.press("Escape")
                tile.hover()
                self._click(self._resolve("tile_more", scope=tile))
                menu = self._resolve("download_menu")
            menu.hover()
            self.page.wait_for_timeout(800)
            option = self._download_option(resolution)
            if option is None:
                self._click(menu)
                self.page.wait_for_timeout(800)
                option = self._download_option(resolution)
            if option is None:
                raise FlowPause("DOWNLOAD_FAILED", "Không thấy lựa chọn tải bản gốc (không tốn credit).")
            with self.page.expect_download(timeout=180_000) as pending:
                self._click(option)
            download = pending.value
            suffix = Path(download.suggested_filename).suffix.lower()
            if suffix not in VIDEO_SUFFIXES:
                raise FlowPause("DOWNLOAD_FAILED", f"File tải về không phải video: {suffix or 'không đuôi'}")
            target = target_stem.with_suffix(suffix)
            target.parent.mkdir(parents=True, exist_ok=True)
            partial = target.with_name(target.name + ".part")
            download.save_as(partial)
            partial.replace(target)
        except FlowPause:
            raise
        except Exception as exc:
            raise FlowPause("DOWNLOAD_FAILED", f"Tải thất bại: {exc}"[:500]) from exc
        attempts.transition(self.conn, attempt_id, "DOWNLOADED", output_file=str(target))
        self._done()
        return target

    def _download_option(self, resolution: str | None):
        """Chỉ chọn bản 'Kích thước gốc'. Bỏ qua bản tăng độ phân giải, GIF và mọi lựa chọn ghi giá credit."""
        # Trên Flow thật (30/11/2026), so khớp theo tên trợ năng không ra mục "360p Kích thước gốc"
        # dù mục đang hiện. Vì vậy duyệt các menuitem đang hiện và so chữ hiển thị sau khi chuẩn hóa
        # Unicode (NFC) và gộp khoảng trắng/xuống dòng.
        patterns = [re.compile(rf"^{re.escape(resolution)}\b.*({NATIVE_OPTION})", re.I)] if resolution else []
        patterns.append(re.compile(rf"({NATIVE_OPTION})", re.I))
        items = []
        for item in self.page.get_by_role("menuitem").all():
            try:
                if item.is_visible():
                    items.append((item, normalize_label(item.inner_text())))
            except Exception:  # noqa: BLE001 - menu có thể đóng giữa chừng
                continue
        for pattern in patterns:
            matches = [item for item, label in items if pattern.search(label)
                       and not PAID_OPTION.search(label) and not UPSCALED_OPTION.search(label)]
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                self.log(f"[Flow] Có {len(matches)} lựa chọn tải bản gốc, không chọn đại.")
                return None
        return None


def normalize_label(text: str) -> str:
    """Chuẩn hóa nhãn giao diện: Unicode NFC, gộp mọi khoảng trắng/xuống dòng thành một dấu cách."""
    return " ".join(unicodedata.normalize("NFC", text or "").split())


def verify_attempt(conn, attempt_id: str, report_dir: Path) -> dict:
    """Kiểm tra file đã tải bằng ffprobe/FFmpeg rồi mới đánh dấu đạt."""
    row = attempts.get_attempt(conn, attempt_id)
    settings = json.loads(row["settings_json"])
    report = qc_video(Path(row["output_file"]),
                      expect_audio=bool(settings.get("expect_audio")),
                      expected_duration=settings.get("duration_seconds"),
                      aspect_ratio=settings.get("aspect_ratio"))
    report_path = write_report(report, report_dir / f"qc_{row['scene_id']}_{attempt_id}.json")
    if report["passed_automatic_checks"]:
        attempts.transition(conn, attempt_id, "VERIFIED", qc_report_path=str(report_path))
    else:
        attempts.transition(conn, attempt_id, "QC_FAILED", qc_report_path=str(report_path),
                            error_code="QC_FAILED", error_message="; ".join(report["errors"])[:300])
    return report
