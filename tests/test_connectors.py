"""Kiểm thử kết nối mô hình viết kịch bản. Phần lớn dùng HTTP giả lập (MockTransport), không cần mạng."""
from __future__ import annotations

import json
import threading

import httpx
import pytest

from app import connectors
from app.connectors import (ConnectorError, ConnectorNotConfigured, NotConfigured, get_script_model,
                            parse_json_text, set_script_model)
from app.connectors import anthropic_model
from app.connectors.ollama import OllamaModel, context_size, ollama_base_url

from .conftest import make_config


def _transport(handler):
    return httpx.MockTransport(handler)


def _chat_reply(content: str) -> httpx.Response:
    return httpx.Response(200, json={"message": {"role": "assistant", "content": content}, "done": True})


# ---------- chọn mô hình ----------
def test_default_is_ollama_and_callable_without_conn(tmp_path):
    cfg = make_config(tmp_path / "data")
    model = get_script_model(cfg)
    assert model.provider == "ollama" and model.model == "qwen3:4b-instruct"
    assert (tmp_path / "data" / "app.db").exists()


def test_set_and_get_script_model(conn, tmp_path):
    cfg = make_config(tmp_path / "data")
    set_script_model(conn, "anthropic")
    assert json.loads(conn.execute("SELECT value FROM app_state WHERE key=?",
                                   (connectors.STATE_KEY,)).fetchone()["value"]) == {
        "provider": "anthropic", "model": "claude-opus-5-5"}
    m = get_script_model(cfg, conn)
    assert m.provider == "anthropic" and m.model == "claude-opus-5-5"
    set_script_model(conn, "ollama", "llama3:8b")
    assert get_script_model(cfg, conn).model == "llama3:8b"
    with pytest.raises(ValueError):
        set_script_model(conn, "openai")


def test_think_and_analyze_model_options(conn, tmp_path):
    cfg = make_config(tmp_path / "data")
    set_script_model(conn, "ollama", "qwen3:8b", think=True, analyze_model="qwen3:4b-instruct")
    writer, analyst = get_script_model(cfg, conn), get_script_model(cfg, conn, purpose="analyze")
    assert (writer.model, writer.think) == ("qwen3:8b", True)
    assert (analyst.model, analyst.think) == ("qwen3:4b-instruct", None)
    set_script_model(conn, "ollama", "qwen3:8b")          # chọn lại đúng mô hình trên giao diện: giữ tùy chọn
    assert get_script_model(cfg, conn).think is True
    set_script_model(conn, "ollama", "qwen3:4b-instruct")  # đổi mô hình: bỏ think (mô hình này không hỗ trợ)
    m = get_script_model(cfg, conn, purpose="analyze")
    assert (m.model, m.think) == ("qwen3:4b-instruct", None)
    sent = []

    def handler(req):
        sent.append(json.loads(req.content))
        return _chat_reply('{"ok": true}')
    OllamaModel("a", transport=_transport(handler)).complete_json("s", "u")
    OllamaModel("b", think=False, transport=_transport(handler)).complete_json("s", "u")
    assert "think" not in sent[0] and sent[1]["think"] is False


def test_broken_state_falls_back_to_default(conn, tmp_path):
    from app.db import set_state
    set_state(conn, connectors.STATE_KEY, "{hỏng")
    assert get_script_model(make_config(tmp_path / "data"), conn).provider == "ollama"


def test_not_configured_raises():
    nc = NotConfigured()
    assert nc.status()["configured"] is False
    with pytest.raises(ConnectorNotConfigured):
        nc.complete_json("s", "u")


# ---------- đọc JSON ----------
def test_parse_json_strips_think_and_fences():
    assert parse_json_text('<think>nghĩ...</think>\n```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_text('Đây: {"b": [1, 2]} xong') == {"b": [1, 2]}
    with pytest.raises(ValueError):
        parse_json_text("không có json")
    with pytest.raises(ValueError):
        parse_json_text("[1, 2]")


def test_ollama_host_env(monkeypatch):
    monkeypatch.setenv("OLLAMA_HOST", "0.0.0.0:11500")
    assert ollama_base_url() == "http://127.0.0.1:11500"
    monkeypatch.delenv("OLLAMA_HOST")
    assert ollama_base_url() == "http://127.0.0.1:11434"


# ---------- Ollama (giả lập) ----------
def test_ollama_status_configured_only_with_model():
    def handler(req):
        assert req.url.path == "/api/tags"
        return httpx.Response(200, json={"models": [{"name": "qwen3:4b-instruct"}]})
    ok = OllamaModel("qwen3:4b-instruct", transport=_transport(handler)).status()
    assert ok["configured"] is True and "máy này" in ok["sends_to"]
    missing = OllamaModel("llama3", transport=_transport(handler)).status()
    assert missing["configured"] is False and "chưa có mô hình" in missing["message"]


def test_ollama_status_unreachable():
    def handler(req):
        raise httpx.ConnectError("từ chối", request=req)
    s = OllamaModel("qwen3:4b-instruct", transport=_transport(handler)).status()
    assert s["configured"] is False and "Ollama chưa chạy" in s["message"]


def test_ollama_complete_json_request_shape():
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        return _chat_reply('<think>x</think>{"ok": true}')
    out = OllamaModel("qwen3:4b-instruct", transport=_transport(handler)).complete_json("hệ thống", "người dùng")
    assert out == {"ok": True}
    body = seen[0]
    assert body["model"] == "qwen3:4b-instruct" and body["stream"] is True and body["format"] == "json"
    assert body["options"] == {"temperature": 0.4, "num_ctx": 16384}
    assert [m["role"] for m in body["messages"]] == ["system", "user"]


def test_ollama_retries_once_on_invalid_json():
    replies = iter(["không phải json", '{"lan": 2}'])
    bodies = []

    def handler(req):
        bodies.append(json.loads(req.content))
        return _chat_reply(next(replies))
    out = OllamaModel("m", transport=_transport(handler)).complete_json("s", "u")
    assert out == {"lan": 2} and len(bodies) == 2
    assert bodies[1]["messages"][-1]["role"] == "user" and "JSON" in bodies[1]["messages"][-1]["content"]


def test_ollama_invalid_json_twice_raises_connector_error():
    calls = []

    def handler(req):
        calls.append(1)
        return _chat_reply("vẫn sai")
    with pytest.raises(ConnectorError):
        OllamaModel("m", transport=_transport(handler)).complete_json("s", "u")
    assert len(calls) == 2


def test_ollama_connect_error_is_not_configured():
    def handler(req):
        raise httpx.ConnectError("từ chối", request=req)
    with pytest.raises(ConnectorNotConfigured, match="Ollama chưa chạy"):
        OllamaModel("m", transport=_transport(handler)).complete_json("s", "u")


def test_ollama_http_error_is_connector_error():
    def handler(req):
        return httpx.Response(500, text="lỗi máy chủ")
    with pytest.raises(ConnectorError):
        OllamaModel("m", transport=_transport(handler)).complete_json("s", "u")


def _stream_reply(*chunks: dict) -> httpx.Response:
    return httpx.Response(200, content="".join(json.dumps(c) + "\n" for c in chunks).encode("utf-8"))


def _piece(content: str, done: bool = False) -> dict:
    return {"message": {"role": "assistant", "content": content}, "done": done}


def test_ollama_joins_streamed_pieces():
    thinking = {"message": {"role": "assistant", "content": "", "thinking": "nghĩ"}, "done": False}

    def handler(req):
        return _stream_reply(thinking, _piece('{"so":'), _piece(" 4}"), _piece("", done=True))
    assert OllamaModel("m", transport=_transport(handler)).complete_json("s", "u") == {"so": 4}


def test_ollama_cut_off_or_error_mid_stream_is_connector_error():
    def cut(req):
        return _stream_reply(_piece('{"so": 4}'))                # không có dòng done
    with pytest.raises(ConnectorError, match="ngắt giữa chừng"):
        OllamaModel("m", transport=_transport(cut)).complete_json("s", "u")

    def broken(req):
        return _stream_reply(_piece("{"), {"error": "hết bộ nhớ"})
    with pytest.raises(ConnectorError, match="hết bộ nhớ"):
        OllamaModel("m", transport=_transport(broken)).complete_json("s", "u")


def test_ollama_overall_cap_stops_an_endlessly_slow_reply(monkeypatch):
    from app.connectors import ollama
    monkeypatch.setattr(ollama, "MAX_REPLY_SECONDS", -1)

    def handler(req):
        return _stream_reply(_piece("{"), _piece("}", done=True))
    with pytest.raises(ConnectorError, match="quá chậm"):
        OllamaModel("m", transport=_transport(handler)).complete_json("s", "u")


def test_ollama_and_voice_tool_take_turns_on_the_gpu():
    """Công cụ giọng đang giữ card thì lời gọi Ollama phải đợi, xong mới gửi."""
    from app import gpu_lock
    sent, result = threading.Event(), []

    def handler(req):
        sent.set()
        assert gpu_lock.holder() == "mô hình viết (Ollama)"
        return _chat_reply('{"ok": true}')
    model = OllamaModel("m", transport=_transport(handler))
    writer = threading.Thread(target=lambda: result.append(model.complete_json("s", "u")), daemon=True)
    with gpu_lock.heavy_gpu("công cụ giọng (VoxCPM2)"):
        writer.start()
        assert not sent.wait(0.3)
    writer.join(5)
    assert result == [{"ok": True}] and gpu_lock.holder() is None


def test_voice_tool_holds_the_gpu_while_its_process_runs(tmp_path, monkeypatch):
    from pathlib import Path

    from app import gpu_lock
    from app.connectors import voxcpm_local
    held, steps = [], []

    def fake_run(cmd, **kwargs):
        steps.append("chạy giọng")
        held.append(gpu_lock.holder())
        Path(cmd[-1]).write_text('{"ok": true}', encoding="utf-8")
    monkeypatch.setattr(voxcpm_local.subprocess, "run", fake_run)
    monkeypatch.setattr(voxcpm_local.ollama, "unload_models", lambda: steps.append("nhả Ollama"))
    provider = voxcpm_local.VoxCPMProvider(make_config(tmp_path / "data"))
    monkeypatch.setattr(provider, "_installed", lambda: {"ok": True})
    assert provider._run({"op": "synthesize"}, 5) == {"ok": True}
    assert held == ["công cụ giọng (VoxCPM2)"] and gpu_lock.holder() is None
    assert steps == ["nhả Ollama", "chạy giọng"]


def test_unload_models_asks_ollama_to_free_each_loaded_model():
    from app.connectors.ollama import unload_models
    loaded, asked = ["qwen3:8b", "qwen2.5vl:3b"], []

    def handler(req):
        if req.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": n} for n in loaded]})
        body = json.loads(req.content)
        assert req.url.path == "/api/generate" and body["keep_alive"] == 0
        asked.append(body["model"])
        loaded.remove(body["model"])
        return httpx.Response(200, json={"done": True})
    local = "http://127.0.0.1:11434"
    assert unload_models(base_url=local, transport=_transport(handler)) == ["qwen3:8b", "qwen2.5vl:3b"]
    assert asked == ["qwen3:8b", "qwen2.5vl:3b"] and loaded == []


def test_unload_models_never_raises_and_leaves_remote_ollama_alone():
    from app.connectors.ollama import unload_models
    calls = []

    def down(req):
        calls.append(1)
        raise httpx.ConnectError("tắt", request=req)
    assert unload_models(base_url="http://127.0.0.1:11434", transport=_transport(down)) == []
    assert unload_models(base_url="http://192.168.1.5:11434", transport=_transport(down)) == []
    assert len(calls) == 1


# ---------- Anthropic (không cài / không có khóa) ----------
def test_anthropic_not_configured_without_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    m = anthropic_model.AnthropicModel()
    s = m.status()
    assert s["configured"] is False and "chưa cấu hình" in s["message"] and s["model"] == "claude-opus-5-5"
    assert "Anthropic" in s["sends_to"]
    with pytest.raises(ConnectorNotConfigured):
        m.complete_json("s", "u")


def test_anthropic_not_configured_without_sdk(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "khoa-gia-cho-kiem-thu")
    monkeypatch.setattr(anthropic_model, "_sdk", lambda: None)
    m = anthropic_model.AnthropicModel()
    assert m.status()["configured"] is False
    assert "khoa-gia" not in json.dumps(m.status(), ensure_ascii=False)
    with pytest.raises(ConnectorNotConfigured):
        m.complete_json("s", "u")


# ---------- Ollama thật (chỉ khi đang chạy) ----------
def _ollama_ready() -> bool:
    try:
        return OllamaModel("qwen3:4b-instruct").status()["configured"]
    except Exception:
        return False


@pytest.mark.skipif(not _ollama_ready(), reason="Ollama không chạy hoặc chưa có qwen3:4b-instruct")
def test_real_ollama_tiny_round_trip():
    out = OllamaModel("qwen3:4b-instruct").complete_json(
        'Trả về JSON dạng {"so": <số nguyên>}.', "Hai cộng hai bằng mấy?", timeout=120)
    assert isinstance(out, dict) and "so" in out


# ---------- nhớ trạng thái Ollama (để các trang không chờ ~2 s mỗi lần khi Ollama tắt) ----------
def test_ollama_status_is_cached_briefly_and_can_be_cleared(monkeypatch):
    from app.connectors import ollama
    calls = []

    def probe(self):
        calls.append(self.model)
        return {"configured": False, "provider": "ollama", "name": self.name, "model": self.model,
                "sends_to": self.sends_to, "message": "tắt", "models": ["x"]}
    monkeypatch.setattr(ollama.OllamaModel, "_probe", probe)
    ollama.clear_status_cache()
    a = OllamaModel("m1", base_url="http://127.0.0.1:9")
    first = a.status()
    first["models"].append("sửa bản sao")                       # sửa kết quả trả về không làm hỏng bộ nhớ
    assert OllamaModel("m1", base_url="http://127.0.0.1:9").status()["models"] == ["x"]
    assert calls == ["m1"]
    OllamaModel("m2", base_url="http://127.0.0.1:9").status()  # mô hình khác → kiểm tra riêng
    assert calls == ["m1", "m2"]
    monkeypatch.setattr(ollama, "STATUS_TTL", 0.0)               # hết hạn → kiểm tra lại
    a.status()
    assert calls == ["m1", "m2", "m1"]
    monkeypatch.setattr(ollama, "STATUS_TTL", 60.0)
    ollama.clear_status_cache()
    a.status()
    assert calls == ["m1", "m2", "m1", "m1"]
    ollama.clear_status_cache()


def test_ollama_status_with_test_transport_is_never_cached():
    seen = []

    def handler(req):
        seen.append(1)
        return httpx.Response(200, json={"models": []})
    m = OllamaModel("m", transport=_transport(handler))
    m.status()
    m.status()
    assert len(seen) == 2


def test_local_ollama_uses_short_connect_timeout():
    from app.connectors import ollama
    assert ollama._is_local("http://127.0.0.1:11434") and ollama._is_local("http://localhost:11434")
    assert ollama._is_local("http://[::1]:11434") and not ollama._is_local("http://192.168.1.5:11434")


def test_context_grows_with_prompt_length_so_nothing_is_truncated():
    sizes = [context_size([{"role": "user", "content": "x" * n}]) for n in (100, 35_000, 70_000, 500_000)]
    assert sizes == [16384, 24576, 32768, 40960]
