# Báo cáo Day 24 · Track 3 · Nguyen Van Cuong · 2A202603750

Fork: https://github.com/nvcuong96/K5-L3B-Track3-Day24-NguyenVanCuong-2A202603750-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `484b78f` — đã commit và push trước các lần chạy `fault=...`.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | retries ≈ 398 × (p + p²), fallback ≈ 398 × p³ |
| `fault=0.05` | 21 | 1 | retries ≈ 398 × (p + p²), fallback ≈ 398 × p³ |
| `fault=0.2` | 95 | 3 | retries ≈ 398 × (p + p²), fallback ≈ 398 × p³ |

Cơ sở dự đoán là lần chạy dev dùng 398 logical requests cho 100 case. Với xác suất lỗi độc lập p và tối đa 3 lần thử, kỳ vọng retry cho một request là p + p², xác suất thất bại cả 3 lần là p³. Công thức 398 × p³ ước lượng số request thất bại, chỉ xấp xỉ số case fallback vì một case dừng ngay khi có request thất bại. Ở p=0.05, kỳ vọng này là 0.04975; dự đoán 1 case ở bảng trên là một kết quả nguyên có thể xảy ra, không phải giá trị kỳ vọng làm tròn. Phần giải thích này được bổ sung sau commit dự đoán; các giá trị dự đoán trong bảng không đổi.

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

Ở `fault=0`, thực tế 0 retry và 0 fallback, đúng dự đoán. Ở `fault=0.05`, thực tế 19 retry thay vì 21 (ít hơn 2), và 0 fallback thay vì 1. Ở `fault=0.2`, thực tế 89 retry thay vì 95 (ít hơn 6), và 2 fallback thay vì 3. Fault được tiêm ngẫu nhiên nên một lần chạy không nhất thiết bằng kỳ vọng. Ngoài ra ở `fault=0.2`, case dừng sớm khi hết retry khiến requests còn 395 thay vì 398, làm số cơ hội phát sinh retry giảm. Không chạy lại để chọn kết quả gần dự đoán.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `2d61a6eb66de` | 398 | 398 | 0 | 0 | 0 |
| `fault=0.05` | `2d61a6eb66de` | 398 | 417 | 19 | 0 | 0 |
| `fault=0.2` | `2d61a6eb66de` | 395 | 484 | 89 | 2 | 2 |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Trong lần chạy `fault=0.05`, 19 retry đã khắc phục toàn bộ lỗi tạm thời gặp phải: failures=0 và fallback_cases=0. Ở `fault=0.2`, có 89 retry nhưng vẫn còn 2 failures transient và 2/100 case fallback. Đây là kết quả từng lần chạy, không phải ngưỡng đảm bảo hệ thống luôn chịu được.
- Ở `fault=0`, server_calls − requests = 398 − 398 = 0. Ở `fault=0.05`, chênh lệch là 417 − 398 = 19; ở `fault=0.2`, chênh lệch là 484 − 395 = 89. Cả hai chênh lệch bằng số retry vì cache_hits và inflight_joins đều bằng 0: mỗi lần retry tạo thêm một server call cho cùng logical request.
- Hai case fallback ở `fault=0.2` là `L3A_MOCK_063` (get_policy lỗi 503 cả 3 lần thử) và `L3A_MOCK_073` (get_order lỗi 503 cả 3 lần thử). CLI xuất `insufficient_evidence`, `needs_investigation`, confidence 0.2, refund 0 BRL, không tự đoán kết luận. Case 063 đã nhận một phần evidence nhưng fallback của CLI không giữ các ref trong output; vì vậy kết quả fallback có hạn chế về evidence và điểm chấm. Chi tiết lỗi được giữ trong `results/fault-0.2.log`.

Điều kiện chạy: cùng workflow `2d61a6eb66de`, cùng bộ 100 case, xử lý tuần tự, MCP local tại `127.0.0.1:8017/mcp`, latency_ms=0, mặc định 3 lần thử/request, call_timeout=60 giây, base_delay=0.5 giây, max_delay=8 giây và jitter=0.25. Server khởi động mới cho mỗi điều kiện, dùng cùng key và audit của repo. Seed không được cố định nên lỗi ngẫu nhiên có thể khác khi lặp lại. Mỗi điều kiện chạy đúng 1 lần sau commit dự đoán; `results/runs.csv` giữ cả các lần dev trước đó.

Sau thí nghiệm, đã chạy `--note "final"` trên server mới với fault-rate 0: 398 requests, 398 server_calls, 0 retry, 0 failure và 0 fallback. Lần này khôi phục output không lỗi để chuẩn bị cho bước đóng gói; không dùng nó thay số đo thí nghiệm. `day24 validate` xác nhận 100 outputs và 1691 trace events hợp schema. Log từng lần chạy nằm trong `results/fault-0.log`, `results/fault-0.05.log`, `results/fault-0.2.log` và `results/final.log`.

## 2. Naive so với resilient (`day24 simulate`)

Kết quả chạy `day24 simulate` (offline, các kịch bản được dựng sẵn):

| Kịch bản | Naive | Calls naive | Resilient | Calls resilient | Retry | Dedup | LLM |
|---|---|---:|---|---:|---:|---:|---|
| happy_path | OK | 4 | OK | 4 | 0 | 0 | — |
| transient_timeout | CRASH | 2 | OK | 3 | 1 | 0 | — |
| server_503_twice | CRASH | 1 | OK | 4 | 2 | 0 | — |
| hung_call | OK | 2 | OK | 3 | 1 | 0 | — |
| full_outage | CRASH | 2 | FALLBACK | 4 | 2 | 0 | — |
| not_found | CRASH | 1 | FALLBACK | 1 | 0 | 0 | — |
| bad_response | CRASH | 2 | FALLBACK | 2 | 0 | 0 | — |
| duplicate_calls | OK | 5 | OK | 2 | 0 | 3 | — |
| llm_primary_down | CRASH | 1 | OK | 1 | 0 | 0 | secondary |
| llm_bad_json | CRASH | 1 | OK | 1 | 0 | 0 | secondary |
| llm_all_down | CRASH | 1 | FALLBACK | 1 | 0 | 0 | rule_fallback |

Trong `server_503_twice`, naive crash sau 1 call; resilient dùng 2 retry và hoàn thành sau tổng cộng 4 calls (3 lần thử order, 1 payment). `classify()` nhận diện 503 là lỗi transient, `_call_with_retry()` giới hạn 3 lần thử và đặt timeout cho từng lần. Khi chạy MCP thật, retry có exponential backoff và jitter; mô phỏng dùng policy nhanh và bỏ thời gian chờ backoff.

Trong `duplicate_calls`, naive gọi server 5 lần; resilient chỉ gọi 2 lần và tránh 3 call trùng nhờ idempotency key `(case_id, tool, args)`, chia sẻ lời gọi đang chạy qua `_inflight` và cache kết quả trong `_results`. Các số đo này thuộc mô phỏng; workflow thật trong thí nghiệm không chủ động tạo call trùng.

Trong `full_outage`, resilient vẫn cần fallback sau 2 retry; cơ chế này giữ hệ thống tiếp tục xử lý thay vì suy đoán evidence. Các kịch bản LLM kiểm tra hạ tầng có sẵn, còn `solve_case()` của bài dùng luật và không gọi LLM.

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

Case `L3A_MOCK_007`: khách nói đã trả tiền cho đơn `17730abfa8d9d28e57620c6e99043790` nhưng không nhận được phản hồi. Coordinator giao `LOOKUP_ORDER`; order-agent gọi get_order và nhận found=false. Ref `ev_MOCK_28l-FHat6gWfn6MNgUAxxsoO1mJTFReH` xuất hiện trong output và tool_result_consumed của trace cuối.

Đây là evidence của việc không tìm thấy đơn trong nguồn được truy vấn, không chứng minh khách chưa thanh toán. Hệ thống dừng điều tra tự động, kết luận insufficient_evidence / needs_investigation, confidence 0.2, refund 0 BRL, trách nhiệm unknown và ESCALATE_TO_MANUAL_REVIEW. Verifier PASS vì output an toàn, không có nghĩa lời khiếu nại đã được xác minh. Không chọn unsupported_claim vì chưa có evidence bác bỏ lời khách.

### 3.2 Một case có `data_conflicts`

Case `L3A_MOCK_021`: khách nói giao trễ 22 ngày và yêu cầu bồi thường. Order-agent lấy order và item; shipment-agent lấy tracking; policy-agent lấy data_sources và late_delivery.

| Evidence của lần final | Tool và vai trò |
|---|---|
| `ev_MOCK_KIigvMcPakiqsNCioRNtqzKaipJLGQUj` | get_order, order-agent |
| `ev_MOCK_t_uQm9UE3lZkIaXG9Xjh-mDa-KRWMs3G` | get_order_items, order-agent |
| `ev_MOCK_iEac3lSEBn7D4cLiz6pspbQE0LTaB9gB` | get_shipment, shipment-agent |
| `ev_MOCK_UbVbX0e7BZZM3EkO-qg2l_VPiEOFU9MO` | get_policy(data_sources), policy-agent |
| `ev_MOCK_fvhnZjNhdorGZ2Tv8cqdDZQzGlKlNn7r` | get_policy(late_delivery), policy-agent |

Order ghi giao lúc 2018-01-08 17:35:24, shipment ghi 2018-01-09 19:35:24. Policy ưu tiên carrier tracking nên chọn shipment và ghi conflict field delivered_at, sources order/shipment, resolution_code PREFER_CARRIER_TRACKING. Ngày hẹn là 2017-12-18, nên tracking xác nhận trễ 22 ngày lịch. Bàn giao carrier lúc 2017-11-29 18:59:01, trước hạn item 2017-12-04 03:31:44: trách nhiệm thuộc logistics_provider `carrier_loggi`.

Kết quả late_delivery_logistics / action_required, confidence 0.95, REFUND_FREIGHT và hoàn 14.10 BRL theo tổng freight. Refund line gắn order_id, tổng line khớp tổng hoàn. Cả 5 ref đã có tool_result_consumed và verification_completed PASS trong trace.

### 3.3 Một case bạn làm sai hoặc không chắc

Case chưa chắc `L3A_MOCK_095`: khách nói không nhận được đơn `19a0bf5e25218efc09e3b4e6b9f55c0f`. Order-agent gọi get_order (`ev_MOCK_bWPGWUGCztpV9hYQ0n00-nDA1Pw5GTXX`) và get_order_items (`ev_MOCK_toxyYD8mqjWKNPsQJSFhXDKdIxPlH84e`); shipment-agent gọi get_shipment (`ev_MOCK_kxvYzEqetE8pV4HNCR4X6NIipwI0M12p`); policy-agent gọi get_policy(late_delivery) (`ev_MOCK_xEJIGNea_1LRDMNZUxhuMfdWblcKJola`).

Order và tracking cùng ghi giao 2017-05-18 10:27:42, trước ngày hẹn 2017-05-22. Workflow hiện kết luận unsupported_claim / no_action, confidence 0.95, refund 0 BRL, action EXPLAIN_DELIVERY_EVIDENCE. Đây là quyết định dựa vào trạng thái giao của nguồn trong lab; tôi chưa có scorer để xác nhận đáp án nghiệp vụ riêng cho case này.

Điểm chưa chắc là tracking delivered không tự chứng minh đúng khách đã nhận hàng: có thể giao nhầm hoặc mất sau khi giao, trong khi tool hiện tại không cung cấp chữ ký/ảnh xác nhận. Confidence 0.95 cũng là hằng số theo luật, chưa được hiệu chỉnh. Nếu mở rộng hệ thật, cần proof-of-delivery và bước khách xác nhận; khi thiếu các nguồn đó nên chuyển needs_investigation thay vì quy trách nhiệm cho customer. Đây là hướng cải tiến, chưa sửa logic sau thí nghiệm để giữ nguyên workflow đã đo.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu Olist 2016–2018, có refund và lỗi thanh toán được bổ sung | Phân loại theo schema chuẩn không chứng minh xử lý được dữ liệu thanh toán hiện tại hoặc thiếu/sai field ngoài bộ case. |
| Lời khiếu nại sinh từ mẫu câu tiếng Anh | Routing bằng từ khóa phù hợp bộ mẫu; chưa kiểm chứng tin nhắn tiếng Việt, nhiều ý, phủ định hoặc cách nói mới. |
| Gateway local, lỗi tiêm ngẫu nhiên theo --fault-rate | 0 fallback ở fault=0.05 chỉ là kết quả một lần local; không chứng minh SLA khi có lỗi tương quan, gián đoạn kéo dài hay network delay thực. |
| Scorer so với đáp án có sẵn | Đạt schema/provenance và verify không đồng nghĩa đúng nghiệp vụ hay được khách chấp nhận; chưa có điểm scorer nên không tuyên bố accuracy 100%. |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

OpenCode hỗ trợ triển khai `solve_case()`, giải thích fault-rate và công thức ước lượng retry, chạy thí nghiệm MCP và `day24 simulate`, tổng hợp số đo, soạn tài liệu kiến trúc, phân tích case từ output/trace và đóng gói kiểm tra. Tài liệu đã dùng: README.md, RULES.md, RUBRIC.md, docs/GUIDE.md, docs/mock-server.md, docs/resilience.md và source resilience.py, simulation.py. Bảng dự đoán ban đầu được giữ nguyên để đối chiếu sau thí nghiệm. Chủ bài cần tự đọc lại và giải thích được từng nhánh code trước khi nộp.

## 6. Bonus (nếu làm)

Không thực hiện bonus MCP Apps hoặc AG-UI trong bài nộp này.

## 7. Kiểm tra trước khi nộp

`pytest -q`: 65 passed. `day24 package` đã tạo `submission/submission.zip` từ output final không lỗi. `day24 verify --mssv 2A202603750`: cả 9 mục PASS, gồm 100 outputs, 1691 trace events và 398 evidence refs thuộc đúng key. Verify xác nhận artifact và điều kiện nộp, không thay thế điểm nghiệp vụ của scorer. Môi trường chạy cụ thể nằm trong `results/environment.txt`. Fork đã mở được công khai không cần đăng nhập; học viên tự nộp URL repo lên LMS.
