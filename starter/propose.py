import json
import shutil
from pathlib import Path

# Cho sẵn trong harness/proposals.py: schema Proposal, bộ đọc JSON nghiêm ngặt và
# hàm ghi diff cùng metadata. Nên đọc trước khi viết hai hàm bên dưới.
from harness.contracts import atomic_text
from harness.proposals import Proposal, parse_proposal, write_candidate_record

# ---------------------------------------------------------------------------
# Tác dụng: Chỉ dẫn hệ thống gửi cho proposer (không chứa val, evaluator, ngưỡng).
# Đầu vào : không (hằng số module).
# Đầu ra  : str nội dung message role="system".
# ---------------------------------------------------------------------------
SYSTEM_MESSAGE = (
    "You improve a bugfix agent by changing exactly one configuration file. "
    "You receive summaries of repeated failures from the dev split and the current "
    "configuration (system prompt, skills, memory). Propose one small, general change "
    "that addresses the root cause of a failure cluster. Reply with exactly one JSON object "
    "with the keys change_type (edit_prompt, add_skill or add_memory), target_file, content, "
    "target_cluster, hypothesis, predicted_delta_pp and predicted_token_change_pct. "
    "For edit_prompt, content is the complete new system prompt."
)
EVENT_FIELDS = ("suite", "passed", "attempt", "failed_tags")


# ---------------------------------------------------------------------------
# Tác dụng: Bảo đảm cụm lỗi và mọi bằng chứng của nó đều thuộc split dev.
# Đầu vào : cluster (dict một phần tử của failure_clusters.json).
# Đầu ra  : None; ValueError nếu cụm/evidence không phải dev hoặc sai kiểu.
# ---------------------------------------------------------------------------
def _require_dev_cluster(cluster) -> None:
    if not isinstance(cluster, dict) or cluster.get("split") != "dev":
        raise ValueError("Proposer chỉ nhận cụm lỗi của split dev")
    for item in cluster.get("evidence") or []:
        if not isinstance(item, dict) or item.get("split", "dev") != "dev":
            raise ValueError("Bằng chứng của cụm phải thuộc split dev")


# ---------------------------------------------------------------------------
# Tác dụng: Rút gọn một cụm dev thành card gửi proposer.
# Đầu vào : cluster (dict có key, task_ids, evidence).
# Đầu ra  : dict {key, count, events}; events chỉ giữ suite, passed, attempt,
#           failed_tags của từng event test (bỏ mọi trường khác).
# ---------------------------------------------------------------------------
def _card(cluster: dict) -> dict:
    events = []
    for item in cluster.get("evidence") or []:
        event = item.get("event") if isinstance(item, dict) else None
        if isinstance(event, dict):
            events.append({field: event[field] for field in EVENT_FIELDS if field in event})
    return {"key": cluster.get("key"), "count": len(cluster.get("task_ids") or []), "events": events}


# ---------------------------------------------------------------------------
# Tác dụng: Đọc phần cấu hình được phép sửa của snapshot.
# Đầu vào : config_dir (Path snapshot, vd versions/v0).
# Đầu ra  : dict {đường dẫn tương đối: nội dung} cho system_prompt.md,
#           skills/*.md và memory.jsonl (tệp nào thiếu thì bỏ qua).
# ---------------------------------------------------------------------------
def _config(config_dir: Path) -> dict:
    config_dir = Path(config_dir)
    paths = [config_dir / "system_prompt.md", *sorted((config_dir / "skills").glob("*.md")),
             config_dir / "memory.jsonl"]
    return {path.relative_to(config_dir).as_posix(): path.read_text(encoding="utf-8")
            for path in paths if path.is_file() and not path.is_symlink()}


# ---------------------------------------------------------------------------
# Tác dụng: Dựng messages cho proposer từ các cụm dev và cấu hình v0.
# Đầu vào : clusters (list dict cụm dev), config_dir (Path snapshot v0),
#           max_cards (int, số card tối đa, bị chặn trong [0, 3]).
# Đầu ra  : list[dict] gồm message system và message user; content message cuối
#           là JSON {split: "dev", cards, config}. ValueError nếu có cụm ngoài dev.
# ---------------------------------------------------------------------------
def build_reflection_prompt(clusters: list[dict], config_dir: Path, max_cards: int = 3) -> list[dict]:
    """Nhận các cụm dev và snapshot v0, trả messages chứa role và content.

    Message cuối có content là chuỗi JSON với 3 khóa split ("dev"), cards và
    config. Card lấy từ các cụm đầu danh sách theo đúng thứ tự nhận vào, tối
    đa min(3, max_cards) và không âm. Mỗi card có key, count (len task_ids) và
    events tóm tắt từ dev (chỉ giữ suite, passed, attempt, failed_tags).
    config ánh xạ đường dẫn tương đối (system_prompt.md, skills/*.md,
    memory.jsonl) sang nội dung của snapshot. Không gửi nội dung test hoặc
    metadata riêng của evaluator. Từ chối cụm ngoài dev
    bằng ValueError. Ví dụ 5 cụm dev với max_cards=9 cho tối đa 3 card.

    Xem docs/GUIDE.md § CP3, docs/CONTRACTS.md § Proposer.
    """
    for cluster in clusters:
        _require_dev_cluster(cluster)
    limit = max(0, min(3, int(max_cards)))
    payload = {"split": "dev", "cards": [_card(cluster) for cluster in clusters[:limit]],
               "config": _config(config_dir)}
    return [{"role": "system", "content": SYSTEM_MESSAGE},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False, sort_keys=True)}]


# ---------------------------------------------------------------------------
# Tác dụng: Tính nội dung mới của target_file theo change_type.
# Đầu vào : proposal (Proposal), before (str nội dung cũ, "" nếu tệp chưa có),
#           exists (bool tệp đích đã tồn tại).
# Đầu ra  : str nội dung sau thay đổi; ValueError nếu skill trùng, loại
#           thay đổi lạ hoặc thay đổi rỗng.
# ---------------------------------------------------------------------------
def _apply(proposal: Proposal, before: str, exists: bool) -> str:
    content = proposal.content.replace("\r\n", "\n")
    if proposal.change_type == "edit_prompt":
        after = content
    elif proposal.change_type == "add_skill":
        if exists:
            raise ValueError("Skill đã tồn tại")
        after = content if content.endswith("\n") else content + "\n"
    elif proposal.change_type == "add_memory":
        lines = [line for line in content.splitlines() if line.strip()]
        if not lines:
            raise ValueError("Memory mới rỗng")
        prefix = before if not before or before.endswith("\n") else before + "\n"
        after = prefix + "\n".join(lines) + "\n"
    else:
        raise ValueError("change_type không hợp lệ")
    if not after.strip() or after == before:
        raise ValueError("Thay đổi rỗng")
    return after


# ---------------------------------------------------------------------------
# Tác dụng: Tạo ứng viên = bản sao snapshot base_dir với đúng 1 tệp đổi, ghi
#           diff cạnh out_dir và results/candidate.json.
# Đầu vào : proposal (Proposal đã qua parse_proposal), base_dir (Path v0),
#           out_dir (Path candidates/v1, chưa tồn tại).
# Đầu ra  : Path out_dir. ValueError khi out_dir đã có, skill trùng, thay đổi
#           rỗng hoặc đường dẫn đích không an toàn; OSError khi đọc/ghi lỗi.
# ---------------------------------------------------------------------------
def make_candidate(proposal: Proposal, base_dir: Path, out_dir: Path) -> Path:
    """Áp Proposal lên bản sao snapshot base_dir và trả đường dẫn out_dir.

    Tạo đúng 1 thay đổi cấu hình, rồi gọi write_candidate_record(out_dir,
    proposal, before, after) với nội dung trước và sau của target_file để ghi
    diff cạnh out_dir và results/candidate.json. edit_prompt và add_skill thay
    hoặc tạo cả tệp, add_memory nối vào cuối memory.jsonl. Không sửa
    state.json: checksum memory do bước release tính lại, sửa ở đây sẽ thành
    tệp đổi thứ hai và bị guard từ chối. Giữ nguyên các tệp khác. Từ chối ghi đè thư mục
    ứng viên, skill trùng và thay đổi rỗng bằng ValueError. Lỗi đọc hoặc ghi
    có thể gây OSError. Ví dụ nối 3 dòng memory chỉ đổi 1 tệp và sinh 1 diff.

    Xem docs/GUIDE.md § CP3, docs/CONTRACTS.md § Proposer.
    """
    base_dir, out_dir = Path(base_dir), Path(out_dir)
    if out_dir.exists() or out_dir.is_symlink():
        raise ValueError("Thư mục ứng viên đã tồn tại")

    # Đường dẫn đích phải nằm trong snapshot (chặn leo thư mục).
    parts = proposal.target_file.split("/")
    if proposal.target_file.startswith("/") or any(part in ("", ".", "..") for part in parts):
        raise ValueError("target_file không an toàn")
    source = base_dir / proposal.target_file
    exists = source.is_file()
    before = source.read_text(encoding="utf-8").replace("\r\n", "\n") if exists else ""
    after = _apply(proposal, before, exists)

    # Chép snapshot rồi ghi đúng một tệp (LF, ghi nguyên tử).
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(base_dir, out_dir, symlinks=True)
    try:
        target = out_dir / proposal.target_file
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_text(target, after)
        write_candidate_record(out_dir, proposal, before, after)
    except BaseException:
        shutil.rmtree(out_dir, ignore_errors=True)
        raise
    return out_dir
