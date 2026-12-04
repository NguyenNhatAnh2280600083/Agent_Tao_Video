"""Lập kế hoạch thời lượng: từ thời lượng video tham chiếu → số cảnh, độ dài tạo và đoạn dùng của từng cảnh.

Hàm thuần (không đọc DB, không gọi Flow) để kiểm thử được.

- Thời lượng tham chiếu chỉ lấy từ đo thật (ffprobe) hoặc metadata có ghi nguồn. Không đoán từ tên/chú thích.
  Không biết thời lượng → PlanError("NEED_REFERENCE_DURATION"), không mặc định số cảnh.
- Một độ dài tạo d: số cảnh = ceil(mục tiêu / d).
- Nhiều độ dài: chọn tổ hợp có tổng thời lượng tạo nhỏ nhất mà vẫn đủ mục tiêu (ít phần thừa phải cắt), rồi ít
  cảnh hơn, rồi dùng nhiều độ dài đã cấu hình hơn.
- Phần thừa được chia cho các cảnh theo khoảng còn cắt được (không dồn hết vào cảnh cuối), có tính chỗ cho lời
  thuyết minh/phụ đề của từng cảnh. Không cắt được mà vẫn giữ đủ lời → báo rõ để sửa kịch bản, không cắt âm thầm.
- Mỗi cảnh cắt ở phần cuối (điểm vào = 0) vì prompt yêu cầu hoàn tất hành động chính trong phần được dùng.
"""
from __future__ import annotations

import math
import re

READ_RATE = 3.0      # âm tiết tiếng Việt đọc được mỗi giây trên phụ đề
READ_PAD = 0.5       # giây đệm để người xem kịp đọc hết câu
SPEAK_RATE = 4.0     # âm tiết mỗi giây khi NÓI thành tiếng (lời thoại Flow đọc): tốc độ trò chuyện tự nhiên
MIN_USE_RATIO = 0.5  # mỗi cảnh (khi có từ 2 cảnh) dùng ít nhất một nửa độ dài đã tạo
MAX_SCENES = 30


class PlanError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def reference_from_probe(probe: dict | None) -> dict | None:
    """Thời lượng đo bằng ffprobe trên file gốc. None nếu không có file/không đo được."""
    seconds = (probe or {}).get("duration_seconds")
    try:
        seconds = float(seconds)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(seconds) or seconds <= 0:
        return None
    return {"seconds": round(seconds, 3), "source": "ffprobe", "confidence": "high"}


def syllables(text: str) -> int:
    return len(re.findall(r"\w+", text or ""))


def narration_need(text: str, rate: float = READ_RATE) -> float:
    """Số giây tối thiểu để đọc kịp (phụ đề: READ_RATE; nói thành tiếng: SPEAK_RATE) lời của cảnh (0 nếu không có)."""
    n = syllables(text)
    return round(n / rate + READ_PAD, 2) if n else 0.0


def max_syllables(use_seconds: float, rate: float = READ_RATE) -> int:
    return max(0, int((use_seconds - READ_PAD) * rate))


def _exact(n: int, target: float, durations: list[int], preferred: int | None):
    """Tổ hợp đúng n cảnh: tổng >= mục tiêu và nhỏ nhất; hoà thì nhiều độ dài ưu tiên hơn. None nếu không đủ."""
    # reach[s] = tổ hợp tốt nhất (nhiều độ dài ưu tiên nhất) gồm đúng n cảnh có tổng s
    reach = {0: ()}
    for _ in range(n):
        nxt = {}
        for total, combo in reach.items():
            for d in durations:
                cand = tuple(sorted(combo + (d,), reverse=True))
                s = total + d
                old = nxt.get(s)
                if old is None or cand.count(preferred) > old.count(preferred):
                    nxt[s] = cand
        reach = nxt
    best = None
    for total, combo in reach.items():
        if total + 1e-9 < target:
            continue
        key = (total, -combo.count(preferred), combo)
        if best is None or key[:2] < best[:2]:
            best = key
    return best


def _combo(target: float, durations: list[int], preferred: int | None, max_scenes: int) -> list[int]:
    """Tổ hợp độ dài: tổng >= mục tiêu, tổng nhỏ nhất; hoà thì ít cảnh hơn; hoà nữa thì nhiều độ dài ưu tiên."""
    best = None   # (tổng, số cảnh, -số cảnh dùng độ dài ưu tiên, tổ hợp)
    dmax, dmin = max(durations), min(durations)
    lo = max(1, math.ceil(target / dmax))
    hi = min(max_scenes, max(lo, math.ceil(target / dmin)))
    for n in range(lo, hi + 1):
        found = _exact(n, target, durations, preferred)
        if found is None:
            continue
        key = (found[0], n, found[1], found[2])
        if best is None or key[:3] < best[:3]:
            best = key
    if best is None:
        raise PlanError("DURATION_INFEASIBLE",
                        f"Không ghép được {target:g} giây từ tối đa {max_scenes} cảnh dài {durations} giây.")
    return list(best[3])


def distribute(gens: list[float], target: float, needs: list[float] | None = None) -> list[float]:
    """Chia phần thừa (tổng tạo - mục tiêu) cho các cảnh theo khoảng còn cắt được; trả về số giây dùng mỗi cảnh."""
    n = len(gens)
    needs = list(needs or [0.0] * n)
    if n == 1:
        use = min(gens[0], target)
        if needs[0] > use + 1e-6:
            raise PlanError("SCRIPT_DURATION_INFEASIBLE",
                            f"Lời của cảnh cần khoảng {needs[0]:.1f} giây để đọc kịp, nhưng cả video chỉ "
                            f"{use:.1f} giây. Cần rút ngắn lời.")
        return [round(use, 2)]
    excess = sum(gens) - target
    floors = [max(min(g, g * MIN_USE_RATIO), min(g, need)) for g, need in zip(gens, needs)]
    caps = [g - f for g, f in zip(gens, floors)]
    if sum(caps) + 1e-6 < excess:
        tight = [i + 1 for i, (g, need) in enumerate(zip(gens, needs)) if need > g * MIN_USE_RATIO]
        raise PlanError("SCRIPT_DURATION_INFEASIBLE",
                        f"Phải cắt {excess:.1f} giây nhưng lời thuyết minh"
                        f"{' ở cảnh ' + ', '.join(map(str, tight)) if tight else ''} quá dài, không cắt được mà "
                        "vẫn đọc kịp. Cần rút ngắn lời trước khi tạo.")
    total_cap = sum(caps)
    cuts = [excess * c / total_cap if total_cap > 0 else 0.0 for c in caps]
    uses = [round(g - c, 2) for g, c in zip(gens, cuts)]
    # làm tròn 0,01 giây: dồn sai số vào cảnh còn nhiều khoảng cắt nhất, để tổng đúng bằng mục tiêu
    diff = round(target - sum(uses), 2)
    if diff:
        i = max(range(n), key=lambda k: uses[k] - floors[k])
        uses[i] = round(min(gens[i], uses[i] + diff), 2)
    return uses


def scene_range(n: int, durations: list[int]) -> tuple[float, float]:
    """Khoảng thời lượng video làm được với đúng n cảnh: mỗi cảnh (khi có từ 2 cảnh) dùng ít nhất một nửa clip."""
    lo = 1.0 if n == 1 else n * min(durations) * MIN_USE_RATIO
    return round(lo, 2), float(n * max(durations))


def _fixed_count(n: int, target: float, durations: list[int], preferred: int | None) -> list[int]:
    """Đúng n cảnh do người dùng chọn. Không làm được thì báo rõ, không tự đổi số cảnh."""
    lo, hi = scene_range(n, durations)
    clips = "/".join(f"{d}" for d in durations)
    if target > hi + 1e-9:
        raise PlanError("SCENE_COUNT_INFEASIBLE",
                        f"{n} cảnh × tối đa {max(durations)} giây chỉ được {hi:g} giây, không đủ {target:g} giây. "
                        f"Cần ít nhất {math.ceil(target / max(durations) - 1e-9)} cảnh, hoặc giảm thời lượng video.")
    if target < lo - 1e-9:
        raise PlanError("SCENE_COUNT_INFEASIBLE",
                        f"{n} cảnh (clip {clips} giây) cho video {target:g} giây thì mỗi cảnh chỉ dùng chưa tới một nửa "
                        f"clip. Với {target:g} giây nên dùng tối đa {max(1, int(target // (min(durations) * MIN_USE_RATIO)))}"
                        " cảnh, hoặc tăng thời lượng video.")
    found = _exact(n, target, durations, preferred)
    if found is None:   # không xảy ra khi target <= hi; giữ để an toàn
        raise PlanError("SCENE_COUNT_INFEASIBLE", f"Không ghép được {target:g} giây từ đúng {n} cảnh dài {clips} giây.")
    gens = list(found[2])
    if n > 1 and sum(gens) - target > sum(g - g * MIN_USE_RATIO for g in gens) + 1e-6:
        raise PlanError("SCENE_COUNT_INFEASIBLE",
                        f"{n} cảnh quá nhiều cho {target:g} giây: phải cắt quá một nửa mỗi clip. Giảm số cảnh "
                        "hoặc tăng thời lượng video.")
    return gens


def plan(reference: dict | None, gen_durations, *, target_seconds: float | None = None, tolerance: float = 1.0,
         preferred: int | None = None, max_scenes: int = MAX_SCENES, scene_count: int | None = None) -> dict:
    """Kế hoạch đầy đủ. reference: {"seconds", "source", "confidence"} hoặc None.

    scene_count: số cảnh người dùng chọn (None = tự tính). Có số cảnh mà để trống thời lượng: mục tiêu = thời lượng
    gốc, nhưng đưa vào khoảng làm được với đúng số cảnh đó (ghi rõ trong kế hoạch, target_source="scene_count")."""
    if not reference or not reference.get("seconds") or float(reference["seconds"]) <= 0:
        raise PlanError("NEED_REFERENCE_DURATION",
                        "Chưa biết thời lượng video tham chiếu. Cần file video gốc để đo bằng ffprobe; ứng dụng "
                        "không đoán từ tên hay chú thích và không mặc định số cảnh.")
    durations = sorted({int(d) for d in (gen_durations or []) if int(d) > 0})
    if not durations:
        raise PlanError("NO_GEN_DURATION", "Model đang chọn không có độ dài clip hợp lệ.")
    ref = round(float(reference["seconds"]), 2)
    target = round(float(target_seconds), 2) if target_seconds else ref
    source = "user" if target_seconds else "reference"
    if scene_count is not None:
        scene_count = int(scene_count)
        if not 1 <= scene_count <= max_scenes:
            raise PlanError("SCENE_COUNT_INFEASIBLE", f"Số cảnh phải từ 1 đến {max_scenes}.")
        if not target_seconds:
            lo, hi = scene_range(scene_count, durations)
            fitted = round(min(max(ref, lo), hi), 2)
            if fitted != target:
                target, source = fitted, "scene_count"
    if target < 1:
        raise PlanError("DURATION_INFEASIBLE", f"Thời lượng mục tiêu {target} giây quá ngắn.")
    tolerance = max(0.0, float(tolerance))
    if preferred not in durations:
        preferred = durations[-1] if len(durations) == 1 else None
    if scene_count is not None:
        gens = _fixed_count(scene_count, target, durations, preferred)
    elif len(durations) == 1:
        n = math.ceil(target / durations[0] - 1e-9)
        if n > max_scenes:
            raise PlanError("DURATION_INFEASIBLE", f"{target:g} giây cần {n} cảnh, vượt giới hạn {max_scenes} cảnh.")
        gens = [durations[0]] * n
    else:
        gens = _combo(target, durations, preferred, max_scenes)
    uses = distribute(gens, target)
    return {"reference": dict(reference, seconds=ref), "target_seconds": target, "tolerance_seconds": tolerance,
            "target_source": source, "scene_count_requested": scene_count,
            "gen_durations": durations, "scenes": timeline(gens, uses),
            "total_generated_seconds": sum(gens), "trim_seconds": round(sum(gens) - target, 2)}


def timeline(gens: list[float], uses: list[float]) -> list[dict]:
    out, start = [], 0.0
    for i, (g, u) in enumerate(zip(gens, uses), start=1):
        out.append({"index": i, "gen_seconds": g, "use_seconds": u, "in_point": 0.0,
                    "start": round(start, 2), "end": round(start + u, 2)})
        start += u
    return out


def refit(plan_data: dict, narrations: list[str], rate: float = READ_RATE) -> dict:
    """Chia lại phần cắt theo lời thực tế của kịch bản. Lỗi PlanError nếu lời quá dài so với thời lượng."""
    gens = [s["gen_seconds"] for s in plan_data["scenes"]]
    if len(narrations) != len(gens):
        raise PlanError("SCRIPT_SCENE_COUNT", f"Kịch bản có {len(narrations)} cảnh, kế hoạch cần {len(gens)}.")
    uses = distribute(gens, plan_data["target_seconds"], [narration_need(t, rate) for t in narrations])
    return dict(plan_data, scenes=timeline(gens, uses))
