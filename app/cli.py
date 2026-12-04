"""Dòng lệnh. Chỉ liệt kê chức năng đã có."""
from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import platform
import shutil
import sys
from pathlib import Path

from . import attempts, db, genconfig, jobs, media, sheets
from .config import load_config
from .lock import LockBusy, controller_lock


def _open(cfg):
    return db.connect(cfg.db_path)


def _recover(conn):
    """Chỉ gọi khi đang giữ khóa."""
    for attempt_id, status in attempts.recover_interrupted(conn):
        print(f"Khôi phục: {attempt_id} -> {status}")
    for job_id in jobs.recover_running_jobs(conn):
        print(f"Khôi phục: {job_id} bị gián đoạn -> NEEDS_USER")


def cmd_doctor(cfg, args):
    print(f"Hệ điều hành: {platform.platform()}")
    print(f"Python: {platform.python_version()}")
    try:
        print(f"Playwright: {importlib.metadata.version('playwright')}")
    except importlib.metadata.PackageNotFoundError:
        print("Playwright: CHƯA CÀI (chạy setup.ps1)")
    for tool in ("ffmpeg", "ffprobe"):
        print(f"{tool}: {shutil.which(tool) or 'KHÔNG THẤY trong PATH'}")
    candidates = [Path(os.environ.get(v, "")) / "Google/Chrome/Application/chrome.exe"
                  for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA") if os.environ.get(v)]
    print(f"Google Chrome: {next((str(p) for p in candidates if p.exists()), 'KHÔNG THẤY')}")
    print(f"Profile Flow riêng: {cfg.profile_dir} ({'đã có' if cfg.profile_dir.exists() else 'chưa tạo'})")
    from . import voice_check
    st = voice_check.status(cfg)
    print("Nhận diện giọng (sherpa-onnx): " + ("sẵn sàng" if st["ready"] else
          ("CHƯA CÀI thư viện (pip install -r requirements.txt)" if not st["library"]
           else "CHƯA CÓ MÔ HÌNH (chạy: .\\chay.ps1 voice-model-install)")))
    print("Lưu ý: doctor không kiểm tra đăng nhập hay credit trên Flow.")


def cmd_sheet_sync(cfg, args):
    conn = _open(cfg)
    text = sheets.fetch_csv(cfg.sheet["spreadsheet_id"], cfg.sheet["gid"])
    records = sheets.parse_csv(text)
    sheets.store(conn, records)
    categories: dict[str, int] = {}
    for rec in records:
        categories[rec["category"]] = categories.get(rec["category"], 0) + 1
    print(f"Đã đọc {len(records)} dòng (chỉ đọc, qua xuất CSV; không ghi vào Sheet).")
    print("Theo nhóm: " + ", ".join(f"{k}: {v}" for k, v in categories.items()))
    print(f"Link trùng: {sum(1 for r in records if r['duplicate_of_row'])} | "
          f"Thiếu link: {sum(1 for r in records if not r['video_url'])}")
    if records and records[0]["views_label"]:
        print(f"Cột lượt xem là ảnh chụp tại thời điểm ghi, không phải số hiện tại: '{records[0]['views_label']}'")


def cmd_sheet_list(cfg, args):
    conn = _open(cfg)
    rows = conn.execute("SELECT * FROM source_videos ORDER BY row_number").fetchall()
    needle = (args.search or "").casefold()
    shown = 0
    for r in rows:
        if args.category and args.category.casefold() != r["category"].casefold():
            continue
        if needle and needle not in f"{r['recipe_name']} {r['channel']}".casefold():
            continue
        if args.stt and r["stt"] != args.stt:
            continue
        shown += 1
        print(f"STT {r['stt']} | {r['category']} | {r['recipe_name']} | {r['channel']} | {r['video_url']}")
    print(f"({shown}/{len(rows)} dòng)" if rows else "Kho nguồn trống. Chạy sheet-sync trước.")


def cmd_job_create(cfg, args):
    conn = _open(cfg)
    job_id = jobs.create_job_from_source(conn, cfg.limits, args.stt, args.request,
                                         gen_config=genconfig.get_default(conn, cfg)["values"])
    print(f"Đã tạo {job_id} (DRAFT). Lưu ý: bộ xử lý phân tích/kịch bản thuộc Mốc 2, chưa có.")


def cmd_job_list(cfg, args):
    for r in _open(cfg).execute("SELECT * FROM jobs ORDER BY created_at"):
        print(f"{r['job_id']} | {r['job_kind']} | {r['status']} | STT {r['source_stt'] or '-'} | "
              f"{r['recipe_name']} | {r['current_step'] or ''} {r['error_code'] or ''}")


def cmd_job_show(cfg, args):
    conn = _open(cfg)
    job = dict(jobs.get_job(conn, args.job_id))
    rows = conn.execute(
        "SELECT generation_attempt_id, scene_id, status, estimated_credits, credit_source, output_file, "
        "error_code, error_message FROM generation_attempts WHERE job_id=? ORDER BY created_at",
        (args.job_id,)).fetchall()
    print(json.dumps({"job": job, "attempts": [dict(r) for r in rows],
                      "credits_committed": attempts.credits_committed(conn, args.job_id)},
                     ensure_ascii=False, indent=2))


def cmd_flow_session(cfg, args):
    from .flow.browser import run_session
    from .flow.selectors import Selectors
    with controller_lock(cfg.data_dir):
        _recover(_open(cfg))
        run_session(cfg, Selectors(cfg.path(cfg.flow["selectors_file"])),
                    timeout_minutes=args.timeout_minutes)


def cmd_flow_login(cfg, args):
    from .flow.browser import run_plain_login
    from .flow.selectors import Selectors
    with controller_lock(cfg.data_dir):
        _recover(_open(cfg))
        state = run_plain_login(cfg, Selectors(cfg.path(cfg.flow["selectors_file"])),
                                timeout_minutes=args.timeout_minutes)
        return 0 if state == "LOGGED_IN" else 2


def cmd_flow_verify(cfg, args):
    from .flow.browser import run_verify_only
    from .flow.selectors import Selectors
    with controller_lock(cfg.data_dir):
        _recover(_open(cfg))
        state = run_verify_only(cfg, Selectors(cfg.path(cfg.flow["selectors_file"])), capture=args.capture)
        return 0 if state == "LOGGED_IN" else 2


def cmd_flow_capture(cfg, args):
    status = cfg.data_dir / "flow_inspect" / "session_status.json"
    if not status.exists() or "CLOSED" in status.read_text(encoding="utf-8"):
        print("Không có phiên flow-session đang mở.")
        return 1
    (cfg.data_dir / "flow_inspect" / "capture.request").write_text("1", encoding="utf-8")
    print("Đã yêu cầu chụp. Kết quả nằm trong data/flow_inspect/ (chỉ chụp trang Flow).")


def _with_browser(cfg, action):
    from .flow import window
    from .flow.browser import first_page, flow_context
    with controller_lock(cfg.data_dir):
        conn = _open(cfg)
        _recover(conn)
        with flow_context(cfg.profile_dir, cfg.flow["browser_channel"], downloads_path=cfg.downloads_tmp,
                          hidden=window.get_mode(conn) == "hidden") as context:
            return 0 if action(conn, first_page(context)) is not None else 2


def cmd_flow_check(cfg, args):
    from .flow import runner
    return _with_browser(cfg, lambda conn, page: runner.flow_check(cfg, conn, page))


def cmd_flow_test(cfg, args):
    from .flow import runner
    return _with_browser(cfg, lambda conn, page: runner.flow_test(
        cfg, conn, page, allow_credits=args.allow_credits, assume_cost=args.assume_cost))


def cmd_flow_resume(cfg, args):
    from .flow import runner
    return _with_browser(cfg, lambda conn, page: runner.flow_resume(cfg, conn, page, args.attempt_id))


def cmd_attempt_resolve(cfg, args):
    with controller_lock(cfg.data_dir):
        conn = _open(cfg)
        _recover(conn)
        attempts.resolve_unknown(conn, args.attempt_id, args.outcome)
        print(f"{args.attempt_id}: đã ghi nhận '{args.outcome}'.")


def cmd_import_clip(cfg, args):
    from .flow import runner
    with controller_lock(cfg.data_dir):
        conn = _open(cfg)
        _recover(conn)
        report = runner.import_clip(cfg, conn, Path(args.file), attempt_id=args.attempt, credits=args.credits)
        return 0 if report and report["passed_automatic_checks"] else 2


def cmd_qc(cfg, args):
    report = media.qc_video(Path(args.file), expect_audio=args.expect_audio,
                            expected_duration=args.duration, aspect_ratio=args.aspect)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed_automatic_checks"] else 2


def cmd_voice_model_install(cfg, args):
    from . import voice_check
    try:
        digests = voice_check.install_models(cfg)
    except Exception as exc:  # noqa: BLE001
        print(f"Không tải được mô hình: {exc}")
        return 2
    for name, digest in digests.items():
        print(f"{name}: {digest}")
    print(f"Đã lưu ở {voice_check.model_dir(cfg)}")
    return 0


def _print_voice(report: dict):
    print(report["message"])
    print(f"Ngưỡng {report['threshold']} · VAD: {report.get('vad')} · mô hình: {report.get('model')}")
    names = {"same": "cùng giọng", "different": "KHÁC GIỌNG", "no_speech": "không có lời", "too_short": "lời quá ngắn",
             "no_audio": "không có tiếng", "error": "lỗi đọc tiếng"}
    for c in report["clips"]:
        score = f"{c['score']:.3f}" if c.get("score") is not None else "  —  "
        print(f"  {c['scene_id']:<12} {score}  {names.get(c['status'], c['status'])}  ({c.get('speech_seconds')} giây lời)")


def cmd_voice_compare(cfg, args):
    """So giọng giữa các file bất kỳ (dùng để hiệu chỉnh ngưỡng trên clip thật)."""
    from . import voice_check
    files = {Path(f).stem: Path(f) for f in args.files}
    try:
        report = voice_check.check_files(files, cfg, threshold=args.threshold or cfg.voice["threshold"])
    except voice_check.VoiceUnavailable as exc:
        print(f"Không so được giọng: {exc}")
        return 2
    _print_voice(report)
    if args.matrix:
        embedder = voice_check.VoiceEmbedder(voice_check.model_path(cfg), voice_check.vad_path(cfg))
        embs = {k: embedder.embed_file(p) for k, p in files.items()}
        ok = [k for k, v in embs.items() if v["embedding"] is not None]
        print("Ma trận cosine:")
        for a in ok:
            print("  " + a[:12].ljust(12) + " " + " ".join(f"{voice_check.cosine(embs[a]['embedding'], embs[b]['embedding']):6.3f}" for b in ok))
    return 0 if report["verdict"] != "mixed" else 3


def cmd_voice_check(cfg, args):
    """So giọng các clip đã đạt của một công việc (chỉ đọc, không đổi trạng thái công việc)."""
    from . import production, voice_check
    conn = _open(cfg)
    job = jobs.get_job(conn, args.job_id)
    state = production.load_state(job)
    files = production.voice_files(conn, args.job_id, state.get("scene_ids") or [])
    if len(files) < 2:
        print("Công việc này chưa có từ 2 clip đạt kiểm tra để so giọng.")
        return 2
    try:
        report = voice_check.check_files(files, cfg, threshold=args.threshold or cfg.voice["threshold"])
    except voice_check.VoiceUnavailable as exc:
        print(f"Không so được giọng: {exc}")
        return 2
    _print_voice(report)
    return 0 if report["verdict"] != "mixed" else 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="Sản xuất video AI (Mốc 1)")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, func, help_text):
        p = sub.add_parser(name, help=help_text)
        p.set_defaults(func=func)
        return p

    add("doctor", cmd_doctor, "Kiểm tra công cụ trên máy")
    add("sheet-sync", cmd_sheet_sync, "Đọc Google Sheet vào kho cục bộ (chỉ đọc)")
    p = add("sheet-list", cmd_sheet_list, "Liệt kê/lọc video mẫu")
    p.add_argument("--category")
    p.add_argument("--search")
    p.add_argument("--stt")
    p = add("job-create", cmd_job_create, "Tạo bản ghi công việc từ một STT")
    p.add_argument("--stt", required=True)
    p.add_argument("--request", default="")
    add("job-list", cmd_job_list, "Danh sách công việc")
    p = add("job-show", cmd_job_show, "Chi tiết công việc và các lần tạo")
    p.add_argument("job_id")
    p = add("flow-login", cmd_flow_login, "Mở Chrome THƯỜNG (không tự động) với profile riêng để bạn đăng nhập")
    p.add_argument("--timeout-minutes", type=int, default=30)
    p = add("flow-verify", cmd_flow_verify, "Chỉ đọc trạng thái đăng nhập của profile (chụp trang Flow nếu không nhận ra)")
    p.add_argument("--capture", action="store_true", help="Luôn chụp trang Flow để đối chiếu nhãn")
    p = add("flow-session", cmd_flow_session, "Mở cửa sổ tự động với profile riêng (xem/chụp Flow)")
    p.add_argument("--timeout-minutes", type=int, default=30)
    add("flow-capture", cmd_flow_capture, "Chụp trang Flow của phiên đang mở để chỉnh selector")
    add("flow-check", cmd_flow_check, "Đi tới trước nút tạo (không tốn credit)")
    p = add("flow-test", cmd_flow_test, "Tạo THẬT 1 cảnh thử (TỐN CREDIT)")
    p.add_argument("--allow-credits", type=int, required=True, help="Mức credit tối đa bạn cho phép")
    p.add_argument("--assume-cost", type=int, help="Chỉ dùng khi giao diện không đọc được chi phí")
    p = add("flow-resume", cmd_flow_resume, "Theo dõi/tải lần tạo đã gửi, không gửi lại")
    p.add_argument("attempt_id")
    p = add("attempt-resolve", cmd_attempt_resolve, "Xác nhận thủ công lần tạo 'chưa rõ kết quả'")
    p.add_argument("attempt_id")
    p.add_argument("--outcome", required=True, choices=sorted(attempts.RESOLUTIONS))
    p = add("import-clip", cmd_import_clip, "Gắn clip bạn tự tải về vào cảnh rồi kiểm tra")
    p.add_argument("file")
    p.add_argument("--attempt")
    p.add_argument("--credits", type=int, default=0, help="Credit bạn đã dùng khi tạo tay")
    p = add("qc", cmd_qc, "Kiểm tra một file video")
    p.add_argument("file")
    p.add_argument("--aspect")
    p.add_argument("--duration", type=float)
    p.add_argument("--expect-audio", action="store_true")
    add("voice-model-install", cmd_voice_model_install, "Tải mô hình nhận diện giọng (CAM++ ~28 MB + VAD ~0,6 MB)")
    p = add("voice-compare", cmd_voice_compare, "So giọng giữa các file video/âm thanh (hiệu chỉnh ngưỡng)")
    p.add_argument("files", nargs="+")
    p.add_argument("--threshold", type=float)
    p.add_argument("--matrix", action="store_true", help="In thêm ma trận cosine từng cặp")
    p = add("voice-check", cmd_voice_check, "So giọng các clip đã đạt của một công việc")
    p.add_argument("job_id")
    p.add_argument("--threshold", type=float)
    return parser


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    args = build_parser().parse_args(argv)
    try:
        return args.func(load_config(), args) or 0
    except (sheets.SheetError, jobs.JobError, attempts.AttemptError, media.MediaToolError, LockBusy) as exc:
        print(f"LỖI: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
