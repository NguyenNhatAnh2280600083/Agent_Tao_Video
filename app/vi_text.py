"""Chuẩn hóa văn bản tiếng Việt cho việc đọc lời: đọc số/đơn vị thành chữ, chia đoạn, so lời đã đọc.

normalize() chỉ xử lý các dạng thường gặp trong công thức (số, số thập phân, phân số, khoảng, đơn vị đo).
"""
from __future__ import annotations

import difflib
import re
import unicodedata

DIGITS = ["không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín"]
UNITS = {"kg": "ki lô gam", "mg": "mi li gam", "g": "gam", "gr": "gam", "ml": "mi li lít", "l": "lít",
         "cm": "xen ti mét", "mm": "mi li mét", "%": "phần trăm", "°c": "độ xê", "°": "độ"}


def _two(n: int, *, full: bool) -> list[str]:
    tens, unit = divmod(n, 10)
    if tens == 0:
        if not unit:
            return []
        return (["linh"] if full else []) + [DIGITS[unit]]
    words = ["mười"] if tens == 1 else [DIGITS[tens], "mươi"]
    if unit == 1 and tens > 1:
        words.append("mốt")
    elif unit == 5:
        words.append("lăm")
    elif unit:
        words.append(DIGITS[unit])
    return words


def _three(n: int, *, full: bool) -> list[str]:
    hundreds, rest = divmod(n, 100)
    words: list[str] = []
    if hundreds or full:
        words += [DIGITS[hundreds], "trăm"]
    return words + _two(rest, full=bool(words))


def number_words(n: int) -> str:
    if n == 0:
        return DIGITS[0]
    if n >= 10 ** 12:
        return " ".join(DIGITS[int(d)] for d in str(n))
    words: list[str] = []
    for value, label in ((10 ** 9, "tỷ"), (10 ** 6, "triệu"), (1000, "nghìn"), (1, "")):
        group = n // value % 1000
        if group:
            words += _three(group, full=bool(words))
            if label:
                words.append(label)
    return " ".join(words)


_NUM = r"\d{1,3}(?:\.\d{3})+|\d+(?:[.,]\d+)?"
_UNIT = "|".join(sorted((re.escape(u) for u in UNITS), key=len, reverse=True))


def _read(token: str) -> str:
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", token):
        return number_words(int(token.replace(".", "")))
    if re.search(r"[.,]", token):
        whole, frac = re.split(r"[.,]", token, maxsplit=1)
        tail = " ".join(DIGITS[int(d)] for d in frac) if frac.startswith("0") or len(frac) > 2 \
            else number_words(int(frac))
        return f"{number_words(int(whole))} phẩy {tail}"
    if len(token) > 1 and token.startswith("0"):
        return " ".join(DIGITS[int(d)] for d in token)
    return number_words(int(token))


def normalize(text: str) -> str:
    """Văn bản để đọc thành tiếng: số và đơn vị viết ra chữ, giữ nguyên dấu câu."""
    text = unicodedata.normalize("NFC", text or "")
    text = re.sub(rf"(?<![\w,.])(\d+)\s*/\s*(\d+)(?![\w/])",
                  lambda m: f"{_read(m[1])} phần {_read(m[2])}", text)
    text = re.sub(rf"({_NUM})\s*[-–~]\s*(?=\d)", lambda m: f"{m[1]} đến ", text)
    text = re.sub(rf"({_NUM})\s*({_UNIT})(?![^\W\d_])",
                  lambda m: f"{m[1]} {UNITS[m[2].lower()]}", text, flags=re.IGNORECASE)
    text = re.sub(_NUM, lambda m: f" {_read(m[0])} ", text)
    text = text.replace("%", " phần trăm ").replace("&", " và ").replace("+", " cộng ")
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r" +([,.;:!?…])", r"\1", text).strip()


_SAME = {"ngàn": "nghìn", "lẻ": "linh", "tỉ": "tỷ", "gram": "gam", "gờ ram": "gam"}


def words(text: str) -> list[str]:
    """Danh sách từ để so khớp: chữ thường, bỏ dấu câu, thống nhất vài cách viết."""
    cleaned = re.sub(r"[^\w\s]", " ", normalize(text).lower()).replace("_", " ")
    out = [_SAME.get(w, w) for w in cleaned.split()]
    for i in range(1, len(out)):
        if out[i] == "tư" and out[i - 1] == "mươi":
            out[i] = "bốn"
    return out


def compare(expected: str, heard: str) -> dict:
    """So lời cần đọc với lời máy nghe lại được. Chỉ là dấu hiệu: máy nghe cũng có thể nghe sai."""
    a, b = words(expected), words(heard)
    missing, extra, changed, matched = [], [], [], 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            matched += i2 - i1
        elif tag == "delete":
            missing.append(" ".join(a[i1:i2]))
        elif tag == "insert":
            extra.append(" ".join(b[j1:j2]))
        else:
            changed.append({"expected": " ".join(a[i1:i2]), "heard": " ".join(b[j1:j2])})
    return {"expected_words": len(a), "heard_words": len(b),
            "match": round(matched / len(a), 3) if a else 0.0,
            "missing": missing, "extra": extra, "changed": changed}


def split_chunks(text: str, max_chars: int | None) -> list[str]:
    """Chia văn bản dài tại ranh giới đoạn/câu (sau đó mới tới dấu phẩy, cuối cùng là khoảng trắng).
    Ghép các phần lại cho đủ gần max_chars. Không bỏ chữ nào."""
    text = (text or "").strip()
    if not text:
        return []
    if not max_chars or len(text) <= max_chars:
        return [text]
    chunks: list[str] = []
    for paragraph in re.split(r"\n\s*\n", text):
        current = ""
        for sentence in re.split(r"(?<=[.!?…])\s+|\n", paragraph.strip()):
            pieces = [sentence] if len(sentence) <= max_chars else re.split(r"(?<=[,;:])\s+", sentence)
            for piece in pieces:
                while len(piece) > max_chars:   # không còn dấu câu: cắt ở khoảng trắng
                    cut = piece.rfind(" ", 0, max_chars + 1)
                    cut = cut if cut > 0 else max_chars
                    if current:
                        chunks.append(current)
                        current = ""
                    chunks.append(piece[:cut].strip())
                    piece = piece[cut:].strip()
                if current and len(current) + 1 + len(piece) > max_chars:
                    chunks.append(current)
                    current = piece
                else:
                    current = f"{current} {piece}".strip()
        if current:
            chunks.append(current)
    return chunks
