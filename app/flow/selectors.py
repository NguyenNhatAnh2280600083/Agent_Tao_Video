"""Tìm phần tử theo định nghĩa trong config/flow_selectors.json. Không dùng tọa độ chuột."""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

from .errors import FlowPause


class Selectors:
    def __init__(self, path: Path):
        raw = Path(path).read_bytes()
        self.data = json.loads(raw.decode("utf-8"))
        self.digest = hashlib.sha256(raw).hexdigest()[:16]

    def _build(self, scope, spec: dict, value: str | None):
        def pattern(text: str):
            if value is not None:
                text = text.replace("{value}", f"(?:{value})")
            return re.compile(text, re.IGNORECASE)

        if "role" in spec:
            if spec.get("name"):
                return scope.get_by_role(spec["role"], name=pattern(spec["name"]))
            return scope.get_by_role(spec["role"])
        if "text" in spec:
            return scope.get_by_text(pattern(spec["text"]))
        if "css" in spec:
            return scope.locator(spec["css"])
        if "placeholder" in spec:
            return scope.get_by_placeholder(pattern(spec["placeholder"]))
        if "testid" in spec:
            return scope.get_by_test_id(spec["testid"])
        raise ValueError(f"Selector không hợp lệ: {spec}")

    def all_visible(self, scope, key: str, value: str | None = None) -> list:
        """Mọi phần tử hiển thị của ứng viên đầu tiên có kết quả."""
        for spec in self.data[key]:
            locator = self._build(scope, spec, value)
            found = [item for item in locator.all() if item.is_visible()]
            if found:
                return found
        return []

    def find(self, scope, key: str, value: str | None = None):
        """Trả về (phần tử duy nhất hoặc None, có bị mơ hồ không). Không chờ."""
        ambiguous = False
        for spec in self.data[key]:
            locator = self._build(scope, spec, value)
            found = [item for item in locator.all() if item.is_visible()]
            if len(found) == 1:
                return found[0], False
            if len(found) > 1:
                ambiguous = True
        return None, ambiguous

    def resolve(self, page, key: str, *, value: str | None = None, scope=None, timeout: float = 30, guard=None):
        """Chờ tới khi có ĐÚNG MỘT phần tử. Không bao giờ chọn đại phần tử đầu tiên."""
        deadline = time.monotonic() + timeout
        while True:
            if guard:
                guard()
            element, ambiguous = self.find(scope if scope is not None else page, key, value)
            if element is not None:
                return element
            if time.monotonic() >= deadline:
                code = "SELECTOR_AMBIGUOUS" if ambiguous else "SELECTOR_NOT_FOUND"
                detail = f" (giá trị: {value})" if value else ""
                raise FlowPause(code, f"{code}: '{key}'{detail}")
            page.wait_for_timeout(250)
