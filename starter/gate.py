# Cho sẵn: TraceRow.from_dict (harness/contracts.py) kiểm schema, kiểu và token
# của một dòng trace. paired_bootstrap_ci (harness/stats.py) cố định cách lấy mẫu.
import math
from collections import Counter

from harness.contracts import TraceRow
from harness.stats import paired_bootstrap_ci


# ---------------------------------------------------------------------------
# Tác dụng: Lỗi báo bằng chứng val hỏng (gate phải trả ERROR, mã thoát 2).
# Đầu vào : thông báo lỗi (str, tiếng Việt).
# Đầu ra  : ngoại lệ kế thừa ValueError.
# ---------------------------------------------------------------------------
class EvidenceError(ValueError):
    pass


# ---------------------------------------------------------------------------
# Tác dụng: Kiểm schema từng dòng trace bằng TraceRow.from_dict.
# Đầu vào : rows (list), label (str tên nhánh để báo lỗi).
# Đầu ra  : None; EvidenceError nếu nhánh không phải list hoặc có dòng sai schema.
# ---------------------------------------------------------------------------
def _check_schema(rows, label: str) -> None:
    if not isinstance(rows, list) or not rows:
        raise EvidenceError(f"Nhánh {label} rỗng hoặc không phải danh sách")
    for row in rows:
        if not isinstance(row, dict):
            raise EvidenceError(f"Nhánh {label} có dòng không phải object")
        try:
            TraceRow.from_dict(row)
        except (TypeError, ValueError, KeyError) as exc:
            raise EvidenceError(f"Nhánh {label} có dòng sai hợp đồng trace: {exc}") from exc


# ---------------------------------------------------------------------------
# Tác dụng: Kiểm tập task_id của một nhánh khớp đúng tập trong lock.
# Đầu vào : rows (list dict), expected (set task_id của lock), label (str).
# Đầu ra  : None; EvidenceError nếu thiếu, trùng hoặc thừa task_id.
# ---------------------------------------------------------------------------
def _check_ids(rows: list[dict], expected: set[str], label: str) -> None:
    counts = Counter(row["task_id"] for row in rows)
    duplicated = sorted(task_id for task_id, count in counts.items() if count > 1)
    missing = sorted(expected - set(counts))
    extra = sorted(set(counts) - expected)
    if duplicated:
        raise EvidenceError(f"Nhánh {label} trùng task_id: {', '.join(duplicated[:3])}")
    if missing:
        raise EvidenceError(f"Nhánh {label} thiếu {len(missing)} task_id: {', '.join(missing[:3])}")
    if extra:
        raise EvidenceError(f"Nhánh {label} thừa task_id ngoài lock: {', '.join(extra[:3])}")


# ---------------------------------------------------------------------------
# Tác dụng: Kiểm metadata một dòng trace khớp lock và nhánh đo.
# Đầu vào : row (dict), lock (dict), label ("v0"/"v1"), config_hash (str mong đợi).
# Đầu ra  : None; EvidenceError khi split, version, hash, family, protected
#           hoặc usage.call_ids không hợp lệ.
# ---------------------------------------------------------------------------
def _check_row(row: dict, lock: dict, label: str, config_hash: str) -> None:
    task_id = row["task_id"]
    task = lock["tasks"][task_id]
    if row["split"] != "val":
        raise EvidenceError(f"{task_id}: split phải là val")
    if row["version"] != label:
        raise EvidenceError(f"{task_id}: version phải là {label}")
    if row["config_hash"] != config_hash:
        raise EvidenceError(f"{task_id}: config_hash của {label} khác lock")
    if row["task_hash"] != task.get("sha256"):
        raise EvidenceError(f"{task_id}: task_hash khác lock")
    if row["family"] != task.get("family") or row["protected"] != task.get("protected"):
        raise EvidenceError(f"{task_id}: family hoặc protected khác lock")
    for key in ("evaluator_hash", "budget_hash", "lock_hash"):
        if key not in lock or row[key] != lock[key]:
            raise EvidenceError(f"{task_id}: {key} của {label} khác lock")
    call_ids = row["usage"].get("call_ids")
    if (not isinstance(call_ids, list) or not 1 <= len(call_ids) <= 3
            or not all(isinstance(item, str) and item for item in call_ids)
            or len(set(call_ids)) != len(call_ids)):
        raise EvidenceError(f"{task_id}: usage.call_ids phải gồm 1–3 mã khác nhau")


# ---------------------------------------------------------------------------
# Tác dụng: Kiểm thứ tự chạy xen kẽ theo cặp (pair_order).
# Đầu vào : base, cand (list dict đã kiểm tập ID), task_ids (list task_id đã sắp).
# Đầu ra  : None; EvidenceError nếu pair_order của một cặp sai quy tắc 2i/2i+1.
# ---------------------------------------------------------------------------
def _check_pair_order(base: list[dict], cand: list[dict], task_ids: list[str]) -> None:
    order0 = {row["task_id"]: row["pair_order"] for row in base}
    order1 = {row["task_id"]: row["pair_order"] for row in cand}
    for i, task_id in enumerate(task_ids):
        first, second = 2 * i, 2 * i + 1
        expected = (first, second) if i % 2 == 0 else (second, first)
        actual = (order0[task_id], order1[task_id])
        if any(type(value) is not int for value in actual) or actual != expected:
            raise EvidenceError(f"{task_id}: pair_order sai thứ tự xen kẽ")


# ---------------------------------------------------------------------------
# Tác dụng: Kiểm toàn bộ bằng chứng val hai nhánh trước khi tính thống kê.
# Đầu vào : base (trace v0-val), cand (trace v1-val), lock (dict khóa có
#           tasks, base_hash, cand_hash, evaluator_hash, budget_hash, lock_hash).
# Đầu ra  : None khi hợp lệ; EvidenceError ở vi phạm đầu tiên.
# ---------------------------------------------------------------------------
def check_integrity(base: list[dict], cand: list[dict], lock: dict) -> None:
    """Nhận hai trace val và khóa tương ứng, trả None khi bằng chứng hợp lệ.

    lock có tasks (map task_id sang sha256, protected, family), lock_hash,
    base_hash, cand_hash, evaluator_hash, budget_hash. Mọi vi phạm sau, và mọi
    dòng làm TraceRow.from_dict ném lỗi, đều gây EvidenceError:

    1. Mỗi nhánh có đúng tập task_id của lock, không thiếu, trùng hoặc thừa.
    2. split là "val", version là "v0" ở base và "v1" ở cand.
    3. config_hash bằng base_hash hoặc cand_hash theo nhánh; task_hash, family,
       protected khớp mục tác vụ; evaluator_hash, budget_hash, lock_hash khớp.
    4. usage.call_ids là list gồm 1 đến 3 phần tử khác nhau.
    5. Cả hai nhánh cùng một bộ (mode, model, seed, run_id).
    6. pair_order: sắp task_id, cặp thứ i (từ 0) dùng hai số 2i và 2i+1. i chẵn
       thì v0 nhận 2i, i lẻ thì v1 nhận 2i. Ví dụ task a: v0=0, v1=1; task b:
       v1=2, v0=3.

    Ví dụ 39 trong 40 task_id là lỗi, CLI ghi ERROR và thoát 2.

    Xem docs/GUIDE.md § CP4, docs/CONTRACTS.md § Bằng chứng gate.
    """
    # Khóa phải có đủ thông tin đối chiếu.
    if not isinstance(lock, dict) or not isinstance(lock.get("tasks"), dict) or not lock["tasks"]:
        raise EvidenceError("Lock thiếu danh sách tác vụ")
    for key in ("base_hash", "cand_hash", "evaluator_hash", "budget_hash", "lock_hash"):
        if not isinstance(lock.get(key), str) or not lock[key]:
            raise EvidenceError(f"Lock thiếu {key}")

    # 1. Schema và tập task_id của từng nhánh.
    _check_schema(base, "v0")
    _check_schema(cand, "v1")
    expected = set(lock["tasks"])
    _check_ids(base, expected, "v0")
    _check_ids(cand, expected, "v1")

    # 2–4. Metadata từng dòng khớp nhánh và lock.
    for row in base:
        _check_row(row, lock, "v0", lock["base_hash"])
    for row in cand:
        _check_row(row, lock, "v1", lock["cand_hash"])

    # 5. Cùng điều kiện đo trên mọi dòng của cả hai nhánh.
    conditions = {(row["mode"], row["model"], row["seed"], row["run_id"]) for row in base + cand}
    if len(conditions) != 1:
        raise EvidenceError("Hai nhánh khác mode, model, seed hoặc run_id")

    # 6. Thứ tự chạy xen kẽ theo cặp.
    _check_pair_order(base, cand, sorted(expected))


# ---------------------------------------------------------------------------
# Tác dụng: Lập bảng ghép cặp 2×2 theo task_id và danh sách bài đổi kết quả.
# Đầu vào : base, cand (trace đã qua check_integrity), protected (set task_id).
# Đầu ra  : dict {n11, b, c, n00, c_protected, flips}; flips sắp theo task_id,
#           mỗi mục {task_id, family, direction ("b"/"c"), protected}.
# ---------------------------------------------------------------------------
def paired_table(base, cand, protected: set[str]) -> dict:
    """Nhận hai trace đã kiểm và tập ID protected, trả bảng kết quả ghép cặp.

    Khóa kết quả gồm n11, b, c, n00, c_protected và flips. Ghép theo task_id
    dù thứ tự list khác nhau. Không có cặp đổi kết quả thì flips rỗng.
    Ví dụ 2 cặp từ trượt thành đạt và 1 cặp protected từ đạt thành trượt
    cho b=2, c=1, c_protected=1. Bằng chứng lỗi thuộc check_integrity.

    Xem docs/STATS.md § Bảng ghép cặp.
    """
    after = {row["task_id"]: row for row in cand}
    table = {"n11": 0, "b": 0, "c": 0, "n00": 0, "c_protected": 0, "flips": []}
    for row in sorted(base, key=lambda item: item["task_id"]):
        task_id = row["task_id"]
        before_ok, after_ok = bool(row["passed"]), bool(after[task_id]["passed"])
        is_protected = task_id in protected
        if before_ok and after_ok:
            table["n11"] += 1
        elif not before_ok and not after_ok:
            table["n00"] += 1
        else:
            direction = "b" if after_ok else "c"
            table[direction] += 1
            if direction == "c" and is_protected:
                table["c_protected"] += 1
            table["flips"].append({"task_id": task_id, "family": row.get("family"),
                                   "direction": direction, "protected": is_protected})
    return table


# ---------------------------------------------------------------------------
# Tác dụng: Tính p hai phía của kiểm định McNemar exact (nhị thức p=0,5).
# Đầu vào : b, c (int không âm, không phải bool).
# Đầu ra  : float trong [0, 1]; 1.0 khi b + c = 0; ValueError nếu sai miền.
# ---------------------------------------------------------------------------
def mcnemar_exact(b: int, c: int) -> float:
    """Nhận số nguyên không âm b, c và trả xác suất McNemar exact hai phía.

    Giá trị nằm trong [0, 1]. Không có cặp bất đồng thì p=1. Đầu vào ngoài
    miền gây ValueError. Ví dụ b=10, c=4 cho p xấp xỉ 0,1796.

    Xem docs/STATS.md § McNemar exact.
    """
    for value in (b, c):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("b và c phải là số nguyên không âm")
    m = b + c
    if m == 0:
        return 1.0
    tail = sum(math.comb(m, i) for i in range(min(b, c) + 1)) / 2 ** m
    return min(1.0, 2 * tail)


# ---------------------------------------------------------------------------
# Tác dụng: So thống kê val với ngưỡng đã khóa trong PREREG.
# Đầu vào : stats (dict có b, c, c_protected, critical, p_value,
#           token_increase_pct), prereg (dict ngưỡng đã validate).
# Đầu ra  : ("ACCEPT", []) khi đạt mọi ngưỡng (bằng ngưỡng vẫn đạt);
#           ("REJECT", [một lý do cho mỗi ngưỡng bị vi phạm]).
# ---------------------------------------------------------------------------
def decide(stats: dict, prereg: dict) -> tuple[str, list[str]]:
    """Nhận thống kê val hợp lệ và ngưỡng khóa, trả quyết định cùng lý do.

    ACCEPT khi thỏa mọi ngưỡng gate, danh sách lý do khi đó rỗng hoặc chứa
    ghi chú. REJECT trả đúng một chuỗi tiếng Việt cho mỗi ngưỡng bị vi phạm,
    chỉ áp alpha nếu require_significance bật. Giá trị bằng
    ngưỡng được chấp nhận. Ví dụ gain=3 với min_net_gain=4 cho REJECT,
    CLI thoát 1. EvidenceError và ERROR thuộc bước kiểm bằng chứng.

    Xem docs/BENCHMARK.md § Ngưỡng, docs/CONTRACTS.md § Bằng chứng gate.
    """
    reasons = []
    gain = stats["b"] - stats["c"]
    if gain < prereg["min_net_gain"]:
        reasons.append(f"Tăng ròng b − c = {gain} < min_net_gain = {prereg['min_net_gain']}")
    if stats["c"] > prereg["max_broken"]:
        reasons.append(f"Số bài bị làm hỏng c = {stats['c']} > max_broken = {prereg['max_broken']}")
    if stats["c_protected"] > prereg["max_protected_broken"]:
        reasons.append(f"Hồi quy protected c_protected = {stats['c_protected']} > "
                       f"max_protected_broken = {prereg['max_protected_broken']}")
    if stats["critical"] > prereg["max_critical"]:
        reasons.append(f"Lỗi nghiêm trọng critical = {stats['critical']} > max_critical = {prereg['max_critical']}")
    if stats["token_increase_pct"] > prereg["max_token_increase_pct"]:
        reasons.append(f"Tăng token {stats['token_increase_pct']:.2f} % > "
                       f"max_token_increase_pct = {prereg['max_token_increase_pct']} %")
    if prereg.get("require_significance") and stats["p_value"] > prereg["alpha"]:
        reasons.append(f"p = {stats['p_value']:.4f} > alpha = {prereg['alpha']} (require_significance bật)")
    return ("REJECT", reasons) if reasons else ("ACCEPT", [])
