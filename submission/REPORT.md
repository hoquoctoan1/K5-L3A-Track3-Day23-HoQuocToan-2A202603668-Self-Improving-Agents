# Báo cáo quyết định

## Điều kiện đo

| Mục | Ghi nhận |
|---|---|
| Mode và model thực dùng | `mock` cho toàn bộ core (dev, propose, val theo cặp, smoke), nhãn model `qwen/qwen3-coder-30b-a3b-instruct`, seed 2311, 0 USD, không có API key. Máy Windows 11, Python 3.12.10. Ghi chú môi trường: trên Windows, `tools/gen_tasks.py` (frozen) sinh lại `test_hidden.py` với CRLF nên `preflight` báo `task_hashes_ok: false` dù dữ liệu trong repo đúng (`git ls-files --eol` là LF). Tôi chạy `preflight` qua một wrapper ngoài repo ép `Path.write_text` dùng LF, không sửa tệp frozen nào; `frozen_ok: true`. |
| Lý do chọn ngưỡng trước val | Chốt trước khi có ứng viên (commit CP2): `min_net_gain` = 4 (b − c ≥ 4, tức ≥ +10 pp trên 40 cặp, đủ lớn so với nhiễu của 40 mẫu); `max_broken` = 2 (chấp nhận tối đa 2 bài bị làm hỏng để mức tăng ròng không che hồi quy); `max_protected_broken` = 0 và `max_critical` = 0 (cố định); `max_token_increase_pct` = 20 (lesson chỉ nối 1–3 câu vào prompt ~185 token nên tăng hợp lý < 20 %, chặn kiểu nhồi context); `require_significance` = false, `alpha` = 0,10 (40 cặp cho lực kiểm định thấp nên chỉ báo p và CI 90 %, quyết định dựa trên b − c và c). |
| Có dùng ứng viên mẫu hoặc sửa tay không | Không. Ứng viên do `python run.py propose` sinh từ `submission/idea.json` (`used_example: false`, `edited_by_human: false`), khóa ở commit CP3 trước lượt val. Chỉ có đúng một ứng viên, không thử ứng viên nào khác trên val. |

## Bảng từ bằng chứng

Chạy `python run.py report-tables` để sinh bảng sau. Không sửa tay.

<!-- tables:auto -->
| Chỉ số | Kết quả |
|---|---|
| Ứng viên | v1 |
| Tệp thay đổi | system_prompt.md |
| SHA-256 cấu hình v0 | 964ede15b100d6215f1234a16d2165c93deacaf6119de153417ed8f2e63e973c |
| SHA-256 cấu hình ứng viên | 69bec8ce9a1667c3dfd5728b93c43609b13fd0e2a3aae0784abaf0a84c470f3d |
| Cụm dev | chunk:edge_empty (3), dedupe:edge_order (3), moving_average:edge_window (3) |
| Dự đoán Δpass | 20 pp |
| Dự đoán Δtoken | 12 % |
| Cùng đạt / cải thiện b / hồi quy c / cùng trượt | 16 / 13 / 4 / 7 |
| Hồi quy protected | 1 |
| Δpass | 22,50 pp |
| McNemar exact p | 0,0490 |
| Khoảng tin cậy 90 % | 7,50 đến 37,50 pp |
| Δtoken | 11,32 % |
| Quyết định | REJECT |
| Rollback | v0, smoke 3/3 |
<!-- /tables:auto -->

## Lập luận

| Mục | Phân tích |
|---|---|
| Mỗi câu thêm vào dựa trên bằng chứng dev nào (task_id, bạn thấy gì) | Prompt v0 được nối 1 dòng gồm 3 câu. (1) *Chunk: keep the final partial batch; reject empty input or nonpositive size.* — `dev-chunk-50ce085b3a`, `dev-chunk-5a0b7d48d0`, `dev-chunk-f227677edf`: qua test visible nhưng evaluator trượt tag `edge_empty`; issue ghi "keep the final partial batch. Reject empty input and nonpositive size", source gốc không có nhánh kiểm nào. (2) *Moving average: reject a nonpositive window or one longer than the input.* — `dev-moving-average-67f4d2b7bd`, `-e03ee8f35c`, `-fb26dc304b`: trượt `edge_window`; issue ghi "Reject a nonpositive window and a window longer than the input, including empty input". (3) *Dedupe: keep first occurrences in encounter order.* — `dev-dedupe-0ca8583033`, `-8b4a15e2ea`, `-d3da4beb4a`: trượt `edge_order`; source dùng `sorted(set(items))` làm mất thứ tự, issue yêu cầu "Keep the first occurrence of each item in encounter order". Cụm đích khai báo là `chunk:edge_empty`. |
| Quyết định là gì, mỗi lý do ứng với ngưỡng nào | **REJECT**, `gate` thoát mã 1, chạy lại hai lần ra cùng JSON. Hai ngưỡng bị vi phạm: c = 4 > `max_broken` = 2; c_protected = 1 > `max_protected_broken` = 0 (`val-merge-config-47b56aaf6e`). Các ngưỡng còn lại đạt: b − c = 9 ≥ `min_net_gain` = 4; Δtoken 11,32 % ≤ 20 %; critical = 0. `require_significance` = false nên p = 0,0490 chỉ để báo cáo. Vì REJECT nên không chạy `release`, `ACTIVE` giữ v0; diễn tập rollback vẫn chạy (smoke 3/3, state khôi phục, snapshot v2 không tương thích bị chặn). |
| Δpass và Δtoken: dự đoán so với đo thật | Δpass dự đoán +20 pp, đo được +22,50 pp (v0 20/40 → v1 29/40; CI 90 % [7,5; 37,5] pp), lệch +2,5 pp. Nhưng cơ cấu khác dự đoán: tôi kỳ vọng tăng ở cả chunk, moving_average và dedupe, thực tế chunk 0/5 → 5/5, dedupe 0/5 → 3/5, moving_average vẫn 0/5; phần tăng còn lại đến từ họ không nhắm tới. Δtoken dự đoán +12 %, đo được +11,32 % (466,55 → 519,375 token/tác vụ), lệch −0,68 điểm %, khớp vì phần thêm chỉ là ~50 token prompt. |
| Bài nào đổi đạt/trượt, thuộc nhóm lỗi nào. Nêu ít nhất một bài bị làm hỏng (c), nếu không có ghi c = 0 | 17 flip. **b = 13**: chunk `edge_empty` 5 bài (09ac7d7dec, 0cb759c88b, 3877a78313, 89d0ae5397 protected, aca6163b3d) — đúng cụm đích; dedupe `edge_order` 3 bài (461eceb584 protected, 74750e9483, 830cba7bf4); ngoài phạm vi lesson: merge_config `edge_none` (ab1d9cd77f), normalize_name `edge_unicode` (9e8f1ddaab), paginate `edge_bounds` (2f5a39369a), parse_ts `edge_tz` (8ddd7cdd5c), round_money `edge_rounding` (a9c0827bec). **c = 4**: `val-merge-config-42f448b180` và `val-merge-config-47b56aaf6e` (protected) trượt `edge_none`; `val-paginate-5fb5a41903` trượt `edge_bounds`; `val-round-money-8efec29567` trượt `edge_rounding`. Cả 4 bài c đều thuộc họ mà lesson không nhắc tới. Giả thuyết (chưa kiểm chứng): dòng chỉ dẫn mới cho chunk/dedupe/moving average làm loãng các quy tắc sẵn có của v0 (None khác key thiếu, phân trang rỗng sau trang cuối, ROUND_HALF_UP), nên vài bài thuộc các họ đó trượt. Flip ở các họ không nhắm tới (5 b, 4 c) gần như cân nhau, cho thấy đó là dao động chứ không phải tác dụng của lesson. |
| Val còn hạn chế gì (ít mẫu, thiên lệch khi chọn ứng viên) | Chỉ 40 cặp, 5 bài mỗi họ và 8 bài protected: một flip là 2,5 pp, CI 90 % rộng 30 pp, nên c = 4 hay c_protected = 1 có thể chỉ là nhiễu nhưng ngưỡng đã khóa phải áp đúng. Tôi chỉ chạy một ứng viên nên chưa có thiên lệch do chọn bản tốt nhất; nếu thử thêm ứng viên trên cùng val thì val không còn độc lập và cần held-out hoặc val_b để kiểm lại. Kết quả mock phản ứng theo từ khóa và dữ liệu tự sinh, nên không suy ra cho model live (BENCHMARK cho thấy b live dao động 2–4 với cùng ứng viên). |
| Held-out so với val, chưa có thì ghi CHƯA ĐO | **CHƯA ĐO**. Giảng viên đo held-out sau freeze (`results/FREEZE.json`, ACTIVE = v0) trên cả v0 và ứng viên đã khóa. |
| Bước tiếp theo và cách kiểm chứng | Vì REJECT: (1) giữ v0, không sửa ứng viên trên workspace này. (2) Ở vòng sau, làm ứng viên hẹp hơn: chỉ một chỉ dẫn cho cụm `chunk:edge_empty` (phần đã chứng minh hiệu quả 5/5) dưới dạng `add_skill` riêng cho chunk, để không làm loãng quy tắc của merge_config/paginate/round_money; bỏ câu moving average vì không cải thiện (0/5). (3) Trước khi chạy val, thêm kiểm tra trên dev/val_b xem các họ không nhắm tới có hồi quy không. (4) Khóa ứng viên mới, chạy val theo cặp với cùng PREREG, đối chiếu c và c_protected; sau đó so với held-out của giảng viên. |
