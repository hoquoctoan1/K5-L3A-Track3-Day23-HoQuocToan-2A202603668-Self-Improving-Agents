import json
from dataclasses import dataclass
from pathlib import Path


# ---------------------------------------------------------------------------
# Tác dụng: Lỗi riêng báo trace có dòng không thuộc split dev (vd: val, heldout).
# Đầu vào : thông báo lỗi (str).
# Đầu ra  : ngoại lệ kế thừa ValueError, để nơi gọi bắt chung với lỗi dữ liệu.
# ---------------------------------------------------------------------------
class SplitError(ValueError):
    pass


# ---------------------------------------------------------------------------
# Tác dụng: Cấu trúc một cụm lỗi lặp của v0 trên tập dev.
# Đầu vào : key ("family:tag"), task_ids (task trượt, duy nhất, đã sắp),
#           evidence (list {task_id, split, event}), hypothesis, split.
# Đầu ra  : dataclass, run.py chuyển sang dict bằng asdict để ghi JSON.
# ---------------------------------------------------------------------------
@dataclass
class Cluster:
    key: str
    task_ids: list[str]
    evidence: list[dict]
    hypothesis: str = ""
    split: str = "dev"


# ---------------------------------------------------------------------------
# Tác dụng: Đảm bảo một dòng trace là object JSON thuộc split dev.
# Đầu vào : row (giá trị đã parse từ một dòng JSONL), lineno (số dòng, để báo lỗi).
# Đầu ra  : None nếu hợp lệ; ValueError nếu không phải object,
#           SplitError nếu thiếu split hoặc split khác "dev".
# ---------------------------------------------------------------------------
def _require_dev(row, lineno: int) -> None:
    if not isinstance(row, dict):
        raise ValueError(f"Dòng {lineno}: trace phải là object JSON")
    if row.get("split") != "dev":
        raise SplitError(f"Dòng {lineno}: split phải là dev, nhận {row.get('split')!r}")


# ---------------------------------------------------------------------------
# Tác dụng: Đọc trace dev dạng JSONL theo đúng thứ tự tệp.
# Đầu vào : path (str) – đường dẫn tệp UTF-8 JSONL.
# Đầu ra  : list[dict] các dòng trace (bỏ dòng trắng; tệp rỗng -> []).
#           OSError nếu thiếu tệp, ValueError nếu JSON lỗi,
#           SplitError nếu có dòng thiếu split hoặc split khác dev.
# ---------------------------------------------------------------------------
def load_dev_trace(path: str) -> list[dict]:
    """Đọc tệp UTF-8 JSONL tại path, trả danh sách object theo thứ tự tệp.

    Bỏ dòng trắng, tệp rỗng cho danh sách rỗng. Một dòng thiếu split hoặc
    có split khác dev làm hỏng cả lượt đọc và gây SplitError. Tệp thiếu gây
    OSError, JSON lỗi gây ValueError. Ví dụ 2 dòng dev và 1 dòng trắng cho 2 row.

    Xem docs/GUIDE.md § CP1, docs/CONTRACTS.md § Tác vụ và trace.
    """
    rows = []
    text = Path(path).read_text(encoding="utf-8")
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        row = json.loads(line)  # json.JSONDecodeError là lớp con của ValueError
        _require_dev(row, lineno)
        rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# Tác dụng: Lấy các event test_result bị trượt của một dòng trace (bằng chứng thật).
# Đầu vào : row (dict) – một dòng trace.
# Đầu ra  : list[dict] event gốc có type == "test_result" và passed == False.
# ---------------------------------------------------------------------------
def _failed_test_events(row: dict) -> list[dict]:
    return [event for event in row.get("events") or []
            if isinstance(event, dict) and event.get("type") == "test_result" and event.get("passed") is False]


# ---------------------------------------------------------------------------
# Tác dụng: Chọn tag lỗi đầu tiên để làm khóa cụm cho một tác vụ trượt.
# Đầu vào : row (dict) – một dòng trace đã trượt.
# Đầu ra  : str tag đầu tiên trong row["failed_tags"]; nếu rỗng thì lấy tag đầu
#           tiên của event trượt; không có tag nào thì trả None (bỏ qua tác vụ).
# ---------------------------------------------------------------------------
def _first_tag(row: dict) -> str | None:
    for tag in row.get("failed_tags") or []:
        return tag
    for event in _failed_test_events(row):
        for tag in event.get("failed_tags") or []:
            return tag
    return None


# ---------------------------------------------------------------------------
# Tác dụng: Gom các tác vụ trượt trên dev thành cụm lỗi lặp, kết quả tất định.
# Đầu vào : rows (list[dict]) – trace dev; min_size (int) – số task_id tối thiểu/cụm.
# Đầu ra  : list[Cluster] sắp theo key; mỗi cụm có ≥ min_size tác vụ duy nhất và
#           ≥ 2 event test_result thật. ValueError nếu min_size < 1,
#           SplitError nếu có dòng không thuộc dev.
# ---------------------------------------------------------------------------
def cluster_failures(rows: list[dict], min_size: int = 3) -> list[Cluster]:
    """Nhận trace dev và kích thước cụm tối thiểu, trả các Cluster tất định.

    Cụm dùng khóa family:tag đầu tiên, chỉ gồm tác vụ trượt, tính task_id
    duy nhất. Evidence lưu tối thiểu 2 event test_result thật dưới dạng
    {task_id, split, event}. hypothesis ban đầu rỗng. Loại cụm nhỏ hoặc
    thiếu evidence. Từ chối split khác dev bằng SplitError và min_size < 1
    bằng ValueError. Ví dụ 3 tác vụ cùng họ và tag đủ evidence tạo 1 cụm
    với min_size=3, còn 2 tác vụ tạo 0 cụm.

    Xem docs/GUIDE.md § CP1, docs/CONTRACTS.md § Hàm học viên.
    """
    # Kiểm tham số và split trước khi gom, để lỗi đầu vào không bị bỏ sót.
    if isinstance(min_size, bool) or not isinstance(min_size, int) or min_size < 1:
        raise ValueError("min_size phải là số nguyên ≥ 1")
    for lineno, row in enumerate(rows, start=1):
        _require_dev(row, lineno)

    # Gom tác vụ trượt theo khóa family:tag; mỗi task_id chỉ tính một lần,
    # event của các lần xuất hiện trùng vẫn được giữ làm bằng chứng.
    groups: dict[str, dict[str, list[dict]]] = {}
    for row in rows:
        if row.get("passed") is not False:
            continue
        tag = _first_tag(row)
        if tag is None or not row.get("family") or not row.get("task_id"):
            continue
        tasks = groups.setdefault(f"{row['family']}:{tag}", {})
        tasks.setdefault(row["task_id"], []).extend(_failed_test_events(row))

    # Dựng Cluster theo thứ tự key và task_id để chạy lại luôn ra cùng JSON;
    # loại cụm thiếu tác vụ hoặc có ít hơn 2 event bằng chứng.
    clusters = []
    for key in sorted(groups):
        tasks = groups[key]
        task_ids = sorted(tasks)
        evidence = [{"task_id": task_id, "split": "dev", "event": event}
                    for task_id in task_ids for event in tasks[task_id]]
        if len(task_ids) >= min_size and len(evidence) >= 2:
            clusters.append(Cluster(key=key, task_ids=task_ids, evidence=evidence))
    return clusters
