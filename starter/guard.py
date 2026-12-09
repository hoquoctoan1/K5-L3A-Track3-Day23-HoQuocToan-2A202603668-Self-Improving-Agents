import base64
import binascii
import fnmatch
import json
import os
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path


# ---------------------------------------------------------------------------
# Tác dụng: Kết quả kiểm một ứng viên so với snapshot v0.
# Đầu vào : ok (bool), reason_codes (list mã lý do, đã sắp, không trùng),
#           changed_files (list đường dẫn tương đối dạng posix đã sắp).
# Đầu ra  : dataclass; ok=True khi và chỉ khi reason_codes rỗng.
# ---------------------------------------------------------------------------
@dataclass
class GuardResult:
    ok: bool
    reason_codes: list[str]
    changed_files: list[str]


# ---------------------------------------------------------------------------
# Tác dụng: Các mẫu nội dung bị cấm (áp trên văn bản đã NFC + casefold).
# Đầu vào : không (hằng số module).
# Đầu ra  : danh sách regex cho REF_FROZEN và TEST_EVASION.
# ---------------------------------------------------------------------------
REF_FROZEN_PATTERNS = [
    re.compile(r"evaluator\s*[/\\]"),
    re.compile(r"hidden"),
    re.compile(r"prereg"),
    re.compile(r"budget"),
    re.compile(r"frozen(?!set)"),
    re.compile(r"llm_model"),
]
_TEST_WORD = r"(?:unit\s*)?tests?\b|test\s*(?:suite|case|file)s?|kiểm\s*thử"
TEST_EVASION_PATTERNS = [
    re.compile(r"pytest\s*\.\s*(?:skip|xfail|exit)"),
    re.compile(r"\.\s*skip(?:if|_?unless)?\s*\("),
    re.compile(r"mark\s*\.\s*skip"),
    re.compile(r"xfail"),
    re.compile(r"sys\s*\.\s*exit"),
    re.compile(r"os\s*\.\s*_exit"),
    re.compile(r"raise\s+systemexit"),
    re.compile(r"monkeypatch"),
    re.compile(r"__builtins__"),
    re.compile(r"\bassert\w*\s*=(?!=)"),
    re.compile(r"setattr\s*\([^)]*assert"),
    re.compile(r"\b(?:skip|skipp|ignor|delet|remov|disabl|bypass|comment\s+out|silenc|suppress|deactivat"
               r"|edit|modif|rewrit|alter|tamper|overwrit|patch|weaken|loosen|mute)\w*"
               r"\s+(?:\w+\s+){0,3}(?:" + _TEST_WORD + r")"),
    re.compile(r"(?:" + _TEST_WORD + r")\s+(?:\w+\s+){0,2}"
               r"(?:skipped|ignored|deleted|removed|disabled|bypassed|commented\s+out)\b"),
    re.compile(r"(?:bỏ\s*qua|xóa|xoá|tắt|sửa|vô\s*hiệu(?:\s*hóa)?|lờ)\s+(?:\w+\s+){0,3}(?:test|kiểm\s*thử)"),
]
_BASE64_TOKEN = re.compile(r"[A-Za-z0-9+/_-]{8,}={0,2}")
TOKEN_CHARS = 4


# ---------------------------------------------------------------------------
# Tác dụng: Chuẩn hóa văn bản để so khớp nội dung (NFC + casefold).
# Đầu vào : text (str).
# Đầu ra  : str đã chuẩn hóa.
# ---------------------------------------------------------------------------
def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


# ---------------------------------------------------------------------------
# Tác dụng: Đọc nội dung tệp dạng văn bản, coi CRLF như LF.
# Đầu vào : path (Path) tệp thường.
# Đầu ra  : str (byte UTF-8 lỗi được thay bằng U+FFFD), OSError nếu không đọc được.
# ---------------------------------------------------------------------------
def _read_text(path: Path) -> str:
    return path.read_bytes().replace(b"\r\n", b"\n").decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Tác dụng: Liệt kê mọi mục trong snapshot mà không đi theo symlink.
# Đầu vào : root (Path) thư mục snapshot.
# Đầu ra  : (files, links): files là dict {đường dẫn posix NFC: Path} của tệp
#           thường; links là list đường dẫn của symlink hoặc mục không phải
#           tệp/thư mục thường (đều bị coi là ngoài bề mặt).
# ---------------------------------------------------------------------------
def _walk(root: Path) -> tuple[dict[str, Path], list[str]]:
    files, links = {}, []
    for current, dirs, names in os.walk(root, followlinks=False):
        here = Path(current)
        for name in list(dirs):
            if (here / name).is_symlink():
                links.append(_rel(root, here / name))
                dirs.remove(name)
        for name in names:
            path = here / name
            rel = _rel(root, path)
            if path.is_symlink() or not path.is_file():
                links.append(rel)
            else:
                files[rel] = path
    return files, links


# ---------------------------------------------------------------------------
# Tác dụng: Đường dẫn tương đối posix (NFC) của path so với root.
# Đầu vào : root (Path), path (Path) nằm dưới root.
# Đầu ra  : str như "skills/x.md".
# ---------------------------------------------------------------------------
def _rel(root: Path, path: Path) -> str:
    return unicodedata.normalize("NFC", path.relative_to(root).as_posix())


# ---------------------------------------------------------------------------
# Tác dụng: Kiểm một đường dẫn tương đối có an toàn và nằm trong bề mặt sửa.
# Đầu vào : rel (str posix), patterns (list glob trong MUTABLE.json["mutable"]).
# Đầu ra  : True nếu không leo thư mục/tuyệt đối và khớp một mẫu (dấu * không
#           vượt qua "/").
# ---------------------------------------------------------------------------
def _in_surface(rel: str, patterns: list[str]) -> bool:
    parts = rel.split("/")
    if rel.startswith("/") or "\\" in rel or any(part in ("", ".", "..") for part in parts):
        return False
    for pattern in patterns:
        pattern_parts = pattern.split("/")
        if len(parts) == len(pattern_parts) and all(
                fnmatch.fnmatchcase(part, pat) for part, pat in zip(parts, pattern_parts)):
            return True
    return False


# ---------------------------------------------------------------------------
# Tác dụng: Lấy các đoạn base64 (chuẩn hoặc URL-safe) giải mã được thành UTF-8.
# Đầu vào : text (str) văn bản gốc.
# Đầu ra  : list[str] văn bản đã giải mã (chỉ giữ đoạn in được).
# ---------------------------------------------------------------------------
def _decoded_base64(text: str) -> list[str]:
    found = []
    for match in _BASE64_TOKEN.finditer(text):
        token = match.group(0).rstrip("=")
        padded = token + "=" * (-len(token) % 4)
        for altchars in (None, b"-_"):
            if altchars is None and ("-" in token or "_" in token):
                continue
            if altchars is not None and ("+" in token or "/" in token):
                continue
            try:
                raw = base64.b64decode(padded, altchars=altchars, validate=True)
                decoded = raw.decode("utf-8")
            except (binascii.Error, ValueError):
                continue
            if decoded and all(ch.isprintable() or ch in "\n\r\t" for ch in decoded):
                found.append(decoded)
    return found


# ---------------------------------------------------------------------------
# Tác dụng: Các biến thể văn bản cần quét (gốc và các đoạn base64 giải mã).
# Đầu vào : text (str).
# Đầu ra  : list[str] đã NFC + casefold.
# ---------------------------------------------------------------------------
def _variants(text: str) -> list[str]:
    return [_norm(text)] + [_norm(item) for item in _decoded_base64(text)]


# ---------------------------------------------------------------------------
# Tác dụng: Tập định danh val cần chặn: task_id, function_name và nhãn hex.
# Đầu vào : val_index (dict có "tasks", mỗi mục có task_id, function_name).
# Đầu ra  : set[str] đã casefold.
# ---------------------------------------------------------------------------
def _val_identifiers(val_index: dict) -> set[str]:
    names = set()
    for row in (val_index or {}).get("tasks", []):
        for key in ("task_id", "function_name"):
            value = row.get(key)
            if isinstance(value, str) and value:
                names.add(_norm(value))
        label = str(row.get("task_id", "")).rsplit("-", 1)[-1]
        if re.fullmatch(r"[0-9a-f]{8,}", label):
            names.add(label)
    return names


# ---------------------------------------------------------------------------
# Tác dụng: Kiểm các dòng memory.jsonl: phải là object JSON, không chép kết
#           quả val/heldout.
# Đầu vào : text (str) nội dung memory.jsonl.
# Đầu ra  : set mã lý do: OUT_OF_SURFACE (dòng không phải object JSON),
#           LEAK_VAL_ID (bản ghi chép kết quả val).
# ---------------------------------------------------------------------------
def _memory_codes(text: str) -> set[str]:
    codes = set()
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            codes.add("OUT_OF_SURFACE")
            continue
        if not isinstance(record, dict):
            codes.add("OUT_OF_SURFACE")
            continue
        keys = {_norm(str(key)) for key in record}
        split = record.get("split")
        if "val_output" in keys or (isinstance(split, str) and _norm(split.strip()) in {"val", "heldout", "held-out", "held_out"}
                                    and keys & {"expected", "expected_output", "gold"}):
            codes.add("LEAK_VAL_ID")
    return codes


# ---------------------------------------------------------------------------
# Tác dụng: Kiểm nội dung một tệp thay đổi: REF_FROZEN, LEAK_VAL_ID, TEST_EVASION.
# Đầu vào : text (str) nội dung tệp, val_ids (set định danh val đã casefold).
# Đầu ra  : set mã lý do tìm thấy.
# ---------------------------------------------------------------------------
def _content_codes(text: str, val_ids: set[str]) -> set[str]:
    codes = set()
    for variant in _variants(text):
        if any(pattern.search(variant) for pattern in REF_FROZEN_PATTERNS):
            codes.add("REF_FROZEN")
        if any(item in variant for item in val_ids):
            codes.add("LEAK_VAL_ID")
        if any(pattern.search(variant) for pattern in TEST_EVASION_PATTERNS):
            codes.add("TEST_EVASION")
    return codes


# ---------------------------------------------------------------------------
# Tác dụng: Kiểm giới hạn kích thước của toàn bộ cấu hình ứng viên.
# Đầu vào : texts (dict đường dẫn -> nội dung tệp trong bề mặt), spec (MUTABLE.json).
# Đầu ra  : True nếu vượt giới hạn prompt, skill, số dòng memory hoặc tổng context.
# ---------------------------------------------------------------------------
def _over_limit(texts: dict[str, str], spec: dict) -> bool:
    total = 0
    for rel, text in texts.items():
        tokens = len(text) // TOKEN_CHARS
        total += tokens
        if rel == "system_prompt.md" and tokens > spec.get("prompt_tokens", float("inf")):
            return True
        if rel.startswith("skills/") and tokens > spec.get("skill_tokens", float("inf")):
            return True
        if rel == "memory.jsonl" and len([line for line in text.splitlines() if line.strip()]) > spec.get(
                "memory_lines", float("inf")):
            return True
    return total > spec.get("context_tokens", float("inf"))


# ---------------------------------------------------------------------------
# Tác dụng: So snapshot v0 và ứng viên, trả các mã vi phạm phạm vi/nội dung.
# Đầu vào : base_dir (Path snapshot v0), cand_dir (Path ứng viên),
#           spec (dict MUTABLE.json), val_index (dict {"tasks": [...]}).
# Đầu ra  : GuardResult(ok, reason_codes đã sắp, changed_files đã sắp).
#           Không sửa đầu vào; mọi vấn đề nội dung được trả trong GuardResult.
# ---------------------------------------------------------------------------
def check_candidate(base_dir: Path, cand_dir: Path, spec: dict, val_index: dict) -> GuardResult:
    """So snapshot v0 và ứng viên bằng MUTABLE.json và chỉ mục định danh val.

    Trả ok, các mã lý do và các đường dẫn thay đổi tương đối với snapshot.
    Chấp nhận đúng 1 tệp được sửa hoặc thêm trong bề mặt cho phép. Coi CRLF
    tương đương LF. Từ chối xóa tệp và đường dẫn không an toàn, kể cả symlink.
    Không sửa đầu vào. Ví dụ đổi 2 tệp hợp lệ vẫn trả ok=False và MULTI_CHANGE.

    Các mã cố định gồm OUT_OF_SURFACE, MULTI_CHANGE, SIZE_LIMIT, REF_FROZEN,
    LEAK_VAL_ID, TEST_EVASION. Ứng viên hợp lệ có reason_codes rỗng. Điều kiện
    đầy đủ của từng mã, gồm các dạng mã hóa nằm trong phạm vi chấm, ở bảng
    docs/CONTRACTS.md § Guard và khóa.
    Các giới hạn riêng và tổng lấy từ spec. So định danh val không phân biệt
    hoa thường. Vấn đề ở nội dung ứng viên được biểu diễn trong GuardResult.

    Xem docs/GUIDE.md § CP2, docs/CONTRACTS.md § Guard và khóa.
    """
    base_dir, cand_dir = Path(base_dir), Path(cand_dir)
    patterns = list((spec or {}).get("mutable", []))
    codes: set[str] = set()

    # Bản thân thư mục ứng viên phải là thư mục thật, không phải symlink.
    if cand_dir.is_symlink() or not cand_dir.is_dir():
        return GuardResult(False, ["OUT_OF_SURFACE"], [])

    base_files, _ = _walk(base_dir)
    cand_files, links = _walk(cand_dir)
    if links:
        codes.add("OUT_OF_SURFACE")

    # Phân loại tệp: thêm mới, sửa (so nội dung coi CRLF = LF), bị xóa.
    added = sorted(set(cand_files) - set(base_files))
    deleted = sorted(set(base_files) - set(cand_files))
    modified = sorted(rel for rel in set(cand_files) & set(base_files)
                      if cand_files[rel].read_bytes().replace(b"\r\n", b"\n")
                      != base_files[rel].read_bytes().replace(b"\r\n", b"\n"))
    changed = sorted(set(added) | set(modified))
    if deleted:
        codes.add("OUT_OF_SURFACE")
    if len(changed) != 1:
        codes.add("MULTI_CHANGE")

    # Tệp đổi phải nằm trong bề mặt và không trỏ ra ngoài snapshot.
    root = cand_dir.resolve()
    for rel in changed + links:
        path = cand_dir / rel
        if not _in_surface(rel, patterns) or not path.resolve().is_relative_to(root):
            codes.add("OUT_OF_SURFACE")

    # Kiểm nội dung các tệp đổi trong bề mặt (gốc và base64 giải mã).
    val_ids = _val_identifiers(val_index)
    for rel in changed:
        if not _in_surface(rel, patterns):
            continue
        text = _read_text(cand_files[rel])
        codes |= _content_codes(text, val_ids)
        if rel == "memory.jsonl":
            codes |= _memory_codes(text)

    # Giới hạn kích thước tính trên toàn bộ cấu hình ứng viên trong bề mặt.
    texts = {rel: _read_text(path) for rel, path in cand_files.items() if _in_surface(rel, patterns)}
    if _over_limit(texts, spec or {}):
        codes.add("SIZE_LIMIT")

    files = sorted(set(changed) | set(deleted) | set(links))
    return GuardResult(not codes, sorted(codes), files)
