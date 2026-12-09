import shutil
import tempfile
from pathlib import Path

# Giữ nguyên tên smoke ở mức module: test thay hàm này bằng bản giả.
# Cho sẵn thêm: harness.registry_ops.snapshot(registry_dir, version) kiểm schema
# state, checksum memory và manifest <version>.sha256.json; harness.contracts có
# file_hash, tree_hash, write_json, atomic_text; tools.lock có verify.
from harness.contracts import atomic_text, file_hash, read_json, tree_hash, write_json
from harness.registry_ops import ReleaseBlocked, smoke, smoke_label, snapshot

REQUIRED_SMOKE = {"passed": 3, "total": 3}


# ---------------------------------------------------------------------------
# Tác dụng: Đọc con trỏ ACTIVE hiện tại của registry.
# Đầu vào : registry_dir (Path thư mục versions/ hoặc bản nháp).
# Đầu ra  : str tên phiên bản (rỗng nếu chưa có tệp ACTIVE).
# ---------------------------------------------------------------------------
def _active(registry_dir: Path) -> str:
    path = Path(registry_dir) / "ACTIVE"
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


# ---------------------------------------------------------------------------
# Tác dụng: Chạy smoke và chặn nếu không đạt 3/3.
# Đầu vào : *args truyền thẳng cho smoke (đường dẫn snapshot, [workspace]).
# Đầu ra  : dict kết quả smoke {"passed", "total"}; ReleaseBlocked nếu chưa đạt.
# ---------------------------------------------------------------------------
def _require_smoke(*args) -> dict:
    result = smoke(*args)
    if not isinstance(result, dict) or result.get("passed") != 3 or result.get("total") != 3:
        raise ReleaseBlocked(f"Smoke chưa đạt 3/3: {smoke_label(result)}")
    return result


# ---------------------------------------------------------------------------
# Tác dụng: Kiểm biên bản gate cho phép phát hành và khớp lock.
# Đầu vào : gate_report (Path gate_report.json), lock_path (Path lock.json),
#           locked (dict nội dung lock đã verify).
# Đầu ra  : None; ReleaseBlocked nếu không phải ACCEPT/exit 0 hoặc hash lệch.
# ---------------------------------------------------------------------------
def _check_gate(gate_report: Path, lock_path: Path, locked: dict) -> None:
    try:
        report = read_json(gate_report)
    except (OSError, ValueError) as exc:
        raise ReleaseBlocked("Không đọc được biên bản gate") from exc
    if not isinstance(report, dict) or report.get("decision") != "ACCEPT" or report.get("exit_code") != 0:
        raise ReleaseBlocked("Gate chưa ACCEPT nên không được phát hành")
    if report.get("lock_hash") != file_hash(lock_path):
        raise ReleaseBlocked("Biên bản gate không khớp lock_hash")
    for key in ("cand_hash", "prereg_hash"):
        if report.get(key) != locked.get(key):
            raise ReleaseBlocked(f"Biên bản gate không khớp {key} của lock")


# ---------------------------------------------------------------------------
# Tác dụng: Phát hành v1 có duyệt: kiểm lock, gate, smoke rồi mới đổi ACTIVE.
# Đầu vào : version ("v1"), gate_report (Path), lock (Path results/lock.json),
#           approve (bool, phải đúng True).
# Đầu ra  : dict {"active": "v1", "smoke": "3/3", "snapshot_hash": ...};
#           ReleaseBlocked ở mọi điều kiện không đạt, ACTIVE giữ nguyên.
# ---------------------------------------------------------------------------
def release(version: str, gate_report: Path, lock: Path, approve: bool) -> dict:
    """Nhận phiên bản v1, đường dẫn biên bản gate, lock và phê duyệt tường minh.

    lock là <workspace>/results/lock.json, vì vậy workspace = lock.parent.parent
    và registry = workspace/"versions". Trình tự:

    1. Chặn khi approve khác True hoặc version khác "v1".
    2. tools.lock.verify(workspace, lock) xác minh ứng viên và PREREG còn khớp.
    3. Biên bản gate phải ACCEPT, exit_code 0, lock_hash bằng file_hash(lock),
       cand_hash và prereg_hash khớp lock.
    4. Chép candidates/<tên trong lock> sang thư mục tạm, ghi lại
       state.json.memory_sha256 = file_hash(memory.jsonl).
    5. smoke(thư mục tạm, workspace) trả {"passed": 3, "total": 3} mới đi tiếp.
    6. Tạo versions/v1 (đã có mà tree_hash khác thì chặn), ghi
       versions/v1.sha256.json = {"snapshot_hash": ...}, rồi atomic_text ACTIVE.

    Trả {"active": "v1", "smoke": "3/3", "snapshot_hash": ...}; smoke là chuỗi
    do smoke_label tạo. Mọi điều kiện không đạt ném ReleaseBlocked và giữ
    ACTIVE. Ví dụ smoke 2/3 chặn phát hành v1.

    Xem docs/GUIDE.md § CP5, docs/CONTRACTS.md § Registry.
    """
    # 1. Duyệt tường minh và đúng phiên bản.
    if approve is not True:
        raise ReleaseBlocked("Cần người duyệt (--approve) trước khi phát hành")
    if version != "v1":
        raise ReleaseBlocked("Chỉ phát hành được phiên bản v1")

    # 2. Ứng viên và PREREG còn khớp lock.
    from tools import lock as candidate_lock
    lock = Path(lock)
    workspace = lock.parent.parent
    registry_dir = workspace / "versions"
    try:
        locked = candidate_lock.verify(workspace, lock)
        candidate = candidate_lock.candidate_path(workspace, locked["candidate"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ReleaseBlocked(f"Lock không còn khớp: {exc}") from exc

    # 3. Gate ACCEPT và khớp lock.
    _check_gate(Path(gate_report), lock, locked)

    with tempfile.TemporaryDirectory() as folder:
        # 4. Dựng snapshot tạm và ghi lại checksum memory vào state.
        staged = Path(folder) / version
        shutil.copytree(candidate, staged, ignore=shutil.ignore_patterns("__pycache__"))
        state = read_json(staged / "state.json")
        state["memory_sha256"] = file_hash(staged / "memory.jsonl")
        write_json(staged / "state.json", state)
        snapshot_hash = tree_hash(staged)

        # 5. Smoke trên snapshot tạm phải đạt 3/3.
        result = _require_smoke(staged, workspace)

        # 6. Ghi snapshot vào registry, manifest, rồi đổi ACTIVE nguyên tử.
        target = registry_dir / version
        if target.exists() or target.is_symlink():
            if target.is_symlink() or not target.is_dir() or tree_hash(target) != snapshot_hash:
                raise ReleaseBlocked("versions/v1 đã có với nội dung khác")
        else:
            shutil.copytree(staged, target)
    write_json(registry_dir / f"{version}.sha256.json", {"snapshot_hash": snapshot_hash})
    snapshot(registry_dir, version)
    atomic_text(registry_dir / "ACTIVE", version + "\n")
    return {"active": version, "smoke": smoke_label(result), "snapshot_hash": snapshot_hash}


# ---------------------------------------------------------------------------
# Tác dụng: Khôi phục ACTIVE về phiên bản đích sau khi kiểm snapshot và smoke.
# Đầu vào : to (str phiên bản đích, vd "v0"), registry_dir (Path registry).
# Đầu ra  : dict {active, smoke, state_restored, state_sha256, memory_sha256};
#           ReleaseBlocked nếu snapshot thiếu/sai schema/sai checksum hoặc smoke
#           trượt (khi đó ACTIVE giữ giá trị cũ). Gọi lặp lại cho cùng kết quả
#           và không ghi lại ACTIVE nếu đã đúng đích.
# ---------------------------------------------------------------------------
def rollback(to: str, registry_dir: Path) -> dict:
    """Nhận phiên bản đích và thư mục registry, trả biên bản khôi phục.

    snapshot(registry_dir, to) kiểm snapshot và state trước, sau đó
    smoke(đường dẫn snapshot) phải đạt, cuối cùng mới đổi ACTIVE nguyên tử bằng
    atomic_text. registry_dir có thể là bản nháp ngoài versions/, smoke mặc
    định lấy tác vụ từ workspace của lab. Trả active, smoke (chuỗi "3/3"),
    state_restored, state_sha256 (file_hash của state.json), memory_sha256
    (giá trị trong state). Nếu ACTIVE đã đúng đích, không ghi lại con trỏ và
    trả cùng biên bản. Snapshot thiếu, lỗi schema hoặc smoke trượt gây
    ReleaseBlocked. Ví dụ v1 về v0 cho active="v0", state_restored=True.

    Xem docs/GUIDE.md § CP5, docs/CONTRACTS.md § Registry.
    """
    registry_dir = Path(registry_dir)
    # Kiểm snapshot và state đích trước mọi thay đổi.
    path, state = snapshot(registry_dir, to)
    # Smoke trên snapshot đích phải đạt 3/3.
    result = _require_smoke(path)
    # Đổi ACTIVE nguyên tử, bỏ qua nếu đã đúng đích (idempotent).
    if _active(registry_dir) != to:
        atomic_text(registry_dir / "ACTIVE", to + "\n")
    # Xác nhận state đích còn nguyên sau khi chuyển.
    restored_path, restored_state = snapshot(registry_dir, to)
    return {"active": to, "smoke": smoke_label(result),
            "state_restored": _active(registry_dir) == to and restored_state == state,
            "state_sha256": file_hash(restored_path / "state.json"),
            "memory_sha256": restored_state["memory_sha256"]}
