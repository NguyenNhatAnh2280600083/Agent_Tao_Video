"""Claude qua Anthropic API (tùy chọn). Chỉ dùng khi đã cài thư viện `anthropic` và đặt biến môi trường
ANTHROPIC_API_KEY. Khóa không bao giờ ghi vào mã nguồn hay nhật ký.
"""
from __future__ import annotations

import os

from .base import RETRY_JSON_MESSAGE, ConnectorError, ConnectorNotConfigured, parse_json_text

NOT_CONFIGURED = "chưa cấu hình (thiếu thư viện anthropic hoặc biến môi trường ANTHROPIC_API_KEY)"
FALLBACK_BETA = "server-side-fallback-2026-07-01"


def _sdk():
    try:
        import anthropic  # noqa: PLC0415 (tùy chọn, chỉ nạp khi dùng)
    except ImportError:
        return None
    return anthropic


class AnthropicModel:
    provider = "anthropic"

    def __init__(self, model: str = "claude-opus-5-5"):
        self.model = model
        self.name = f"Claude · {model}"
        self.sends_to = (f"Văn bản (thông tin video nguồn, yêu cầu, kịch bản) được gửi lên Internet tới "
                         f"Anthropic API (api.anthropic.com), mô hình {model}. Có tính phí theo tài khoản API.")

    def _ready(self):
        sdk = _sdk()
        if sdk is None or not (os.environ.get("ANTHROPIC_API_KEY") or "").strip():
            return None
        return sdk

    def status(self) -> dict:
        ok = self._ready() is not None
        return {"configured": ok, "provider": self.provider, "name": self.name, "model": self.model,
                "sends_to": self.sends_to,
                "message": "Đã có thư viện anthropic và ANTHROPIC_API_KEY." if ok else NOT_CONFIGURED}

    def _call(self, sdk, client, system: str, messages: list[dict]) -> str:
        try:
            with client.beta.messages.stream(
                model=self.model,
                max_tokens=64000,
                system=system,
                messages=messages,
                thinking={"type": "adaptive"},
                output_config={"effort": "high"},
                betas=[FALLBACK_BETA],
                fallbacks="default",
            ) as stream:
                message = stream.get_final_message()
        except sdk.AuthenticationError as exc:
            raise ConnectorNotConfigured("ANTHROPIC_API_KEY không hợp lệ (Anthropic từ chối xác thực).") from exc
        except sdk.PermissionDeniedError as exc:
            raise ConnectorNotConfigured("Khóa API không có quyền dùng mô hình này.") from exc
        except sdk.NotFoundError as exc:
            raise ConnectorError(f"Không tìm thấy mô hình {self.model} trên Anthropic API.") from exc
        except sdk.RateLimitError as exc:
            raise ConnectorError("Anthropic API đang giới hạn tốc độ (429). Thử lại sau.") from exc
        except sdk.APIStatusError as exc:
            raise ConnectorError(f"Anthropic API báo lỗi HTTP {exc.status_code}.") from exc
        except sdk.APIConnectionError as exc:
            raise ConnectorError("Không kết nối được tới Anthropic API (mạng hoặc quá thời gian chờ).") from exc
        if message.stop_reason == "refusal":
            raise ConnectorError("Claude từ chối yêu cầu này (stop_reason=refusal).")
        if message.stop_reason == "max_tokens":
            raise ConnectorError("Câu trả lời của Claude bị cắt vì vượt giới hạn độ dài.")
        return "".join(b.text for b in message.content if getattr(b, "type", None) == "text")

    def complete_json(self, system: str, user: str, *, timeout: float = 600) -> dict:
        sdk = self._ready()
        if sdk is None:
            raise ConnectorNotConfigured(f"Claude {NOT_CONFIGURED}.")
        client = sdk.Anthropic(timeout=timeout)  # khóa đọc tự động từ biến môi trường
        system = system + "\n\nChỉ trả về MỘT đối tượng JSON hợp lệ, không kèm giải thích."
        messages = [{"role": "user", "content": user}]
        text = self._call(sdk, client, system, messages)
        try:
            return parse_json_text(text)
        except ValueError:
            pass
        messages += [{"role": "assistant", "content": text}, {"role": "user", "content": RETRY_JSON_MESSAGE}]
        text = self._call(sdk, client, system, messages)
        try:
            return parse_json_text(text)
        except ValueError as exc:
            raise ConnectorError(f"Claude không trả về JSON hợp lệ sau khi thử lại: {exc}") from exc
