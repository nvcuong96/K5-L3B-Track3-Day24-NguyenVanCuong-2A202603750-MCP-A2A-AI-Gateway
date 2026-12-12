# Architecture Record · Day 24 · Track 3

## 1. System overview

`solve_case(case, gateway, trace)` tạo một `Investigation` riêng cho mỗi case. Các agent là vai trò trong cùng tiến trình Python, dùng luật xác định; không dùng LLM hay dịch vụ A2A riêng. CLI chạy tuần tự 100 case và quản lý việc ghi output.

```mermaid
flowchart LR
    Input[Input case] --> C[Coordinator]
    C --> S[Order / Payment / Shipment / Refund / Policy]
    S --> G[ResilientGateway]
    G --> M[MCP Evidence Gateway]
    M --> G
    G --> S
    S --> C
    C --> V[Verifier]
    V --> O[Output JSON]
    C --> T[Trace]
    S --> T
    V --> T
```

Coordinator chọn nhánh từ trạng thái đơn và lời khiếu nại. Refund đã tồn tại được kiểm tra trước khi đề xuất hoàn mới. Payment phân biệt trừ trùng theo authorization và số tiền, thu thừa theo tổng tiền hàng + freight, thanh toán nhiều phần hợp lệ theo tổng capture. Shipment xác định trễ theo ngày lịch, rồi xác định trách nhiệm theo timestamp bàn giao và hạn item muộn nhất. Mọi số tiền dùng `Decimal`, làm tròn 2 chữ số.

## 2. Agent ownership

| Actor | Input | Tool được gọi | Trách nhiệm và output/handoff |
|---|---|---|---|
| Coordinator | Case, kết quả specialists | Không gọi evidence tool trực tiếp | Giao việc, chọn nhánh, ghép draft, chuyển verifier |
| Order/item | case_id, order_id từ input | get_order, get_order_items; get_seller khi unavailable có seller_id thật | Kiểm đơn tồn tại, items, seller và tiền hàng; LOOKUP_ORDER_COMPLETED, CHECK_ITEMS_COMPLETED |
| Payment | case_id, order_id, items | get_payments | Capture, payment_reference, duplicate/split/overcharge; CHECK_PAYMENTS_COMPLETED |
| Shipment | case_id, order_id, order/items | get_shipment | Delivery, carrier, handover; CHECK_DELIVERY_COMPLETED |
| Refund | case_id, order_id | get_refunds | Refund đã yêu cầu, trạng thái và hạn SLA; CHECK_REFUNDS_COMPLETED |
| Policy | case_id, topic được chọn | get_policy | Refund, payments, late_delivery, refund_sla, data_sources; policy_decided |
| Verifier | Draft và ledger evidence của case | Không gọi tool | Kiểm invariant; PASS hoặc hạ cấp |

Quyền này được thể hiện bằng các call site và actor trong trace, không phải sandbox bảo mật riêng cho từng vai trò. `get_customer` và `get_product` không cần cho các nhánh hiện tại. Tên tool được đối chiếu với `gateway.list_tools()` trước khi gọi.

## 3. Giao tiếp giữa các agent

Message giao việc gồm case_id, actor/target, decision_code và arguments cho tool. `specialist()` emit `task_assigned`, gọi tool, lưu evidence và emit `tool_result_consumed`, sau đó `handoff` về coordinator với evidence_refs. Kết quả data được trả bằng list dict nội bộ; đây là bàn giao trong tiến trình, không phải message broker.

Handoff chỉ phát sau khi tất cả call của nhiệm vụ thành công. Evidence found=false vẫn được bàn giao. Case phải có đúng một referenced_order_id; nhiều đơn hoặc không có đơn chuyển điều tra thủ công để tránh phân bổ tiền tùy tiện. Không có vòng lặp gọi agent; số lời gọi hữu hạn theo nhánh. Gateway giới hạn 3 lần thử mỗi request và timeout 60 giây/lần; workflow không có timeout tổng riêng cho case.

## 4. Evidence lifecycle

MCP client kiểm schema evidence trước khi trả về. Specialist lưu nguyên envelope trong ledger riêng của `Investigation`, khóa bằng evidence_ref do server cấp, và emit `tool_result_consumed` trước khi dùng data. Output trích các ref đã thu thập trong nhánh; verifier đối chiếu với ledger và entity thực sự có trong evidence.

Không chia sẻ ledger giữa case. Idempotency key gồm case_id, tên tool và arguments; CLI gọi `forget_case()` sau mỗi case. Server audit giữ provenance; `day24 package` lấy audit tương ứng với các ref đã trích. Workflow chỉ dùng input, gateway và trace, không mở file dữ liệu server.

## 5. Failure policy

| Failure | Retry? | Xử lý | Trace event/code |
|---|---|---|---|
| MCP timeout / 5xx / 429 | Tối đa 3 lần thử tổng cộng, backoff + jitter | GatewayError đến CLI; insufficient_evidence, confidence 0.2, refund 0 | verification_completed / FALLBACK_TOOL_TRANSIENT |
| Entity found=false | Không cần retry vì response hợp lệ | Giữ evidence vắng mặt, chuyển needs_investigation | tool_result_consumed; verifier PASS cho output an toàn |
| Tool error not_found | Không; cache âm | CLI fallback khi GatewayError | FALLBACK_TOOL_NOT_FOUND |
| Response sai evidence contract | Không | CLI fallback, không dùng response | FALLBACK_TOOL_INVALID_RESPONSE |
| Source conflict | Không retry dữ liệu hợp lệ | Hỏi data_sources, ưu tiên shipment theo policy; lưu data_conflicts; nếu không xác định được thì hạ cấp | CHECK_DATA_SOURCES, APPLY_DATA_SOURCES, verification_completed |
| Field nghiệp vụ thiếu/sai hoặc policy không được hỗ trợ | Không | insufficient_evidence với evidence đã nhận | verification_completed; ranked cause INCOMPLETE_BUSINESS_EVIDENCE hoặc lý do cụ thể |
| Verifier phát hiện invariant sai | Không | Thay draft bằng insufficient_evidence, giữ ref thật | verification_completed với mã lỗi và downgraded=true |
| LLM lỗi | Workflow không dùng LLM | Hạ tầng tùy chọn có failover/rule fallback; được kiểm qua simulate | Kết quả mô phỏng trong báo cáo |

Fallback của CLI không giữ evidence đã nhận trước lỗi và có thể thiếu handoff đang chạy; đây là giới hạn được quan sát ở fault=0.2. Không tự thêm retry trong agent và không thay missing evidence bằng suy đoán.

## 6. Verification invariants

- Tổng refund_lines bằng recommended_refund_brl theo Decimal; mọi amount hữu hạn và không âm.
- no_action không có tiền hoàn; action_required phải có resolution_actions.
- Case ID khớp input; mọi ref trong output thuộc ledger của case và đã được specialist ghi consumed.
- Entity trong affected_entities và entity của refund_lines phải có bằng chứng; field found=false không chứng minh entity tồn tại.
- insufficient_evidence đi với needs_investigation, confidence không quá 0.4 và refund 0; mọi confidence thuộc [0,1].
- Conflict chưa chọn nguồn chỉ được giữ khi needs_investigation. Schema output/trace được CLI và TraceWriter kiểm bằng contracts.

Trách nhiệm và action được chọn trong nhánh nghiệp vụ theo policy; verifier hiện không có ma trận độc lập kiểm mọi tổ hợp issue/party/action. Confidence 0.95 là mức đặt theo luật khi đủ evidence, 0.2 khi thiếu; chưa được hiệu chỉnh thống kê. PASS nghĩa là đạt các invariant đã cài, không chứng minh đúng toàn bộ nghiệp vụ hoặc lời khách sai trong thực tế.

## 7. Reproducibility

Python 3.11+, CPU, không cần GPU; rules-only, không model/prompt. Chạy 1 case tại một thời điểm, mỗi specialist gọi tuần tự. Dependencies được giới hạn phiên bản trong pyproject.toml (mcp 2.x, httpx2 2.x, jsonschema 4.x); repo chưa pin chính xác bằng lockfile nên môi trường mới có thể khác bản vá. Môi trường đã đo được lưu trong `results/environment.txt`.

Workflow hash dùng cho thí nghiệm: `2d61a6eb66de`. Ba điều kiện fault=0, fault=0.05, fault=0.2 chạy sau commit dự đoán `484b78f`, cùng bộ 100 case, server local cổng 8017, latency_ms=0. Không cố định seed; không bảo đảm cùng số retry khi chạy lại. Log và toàn bộ lịch sử số đo giữ trong results/; lần cuối note=final dùng fault-rate 0, không sửa code sau lần chạy.

Lệnh PowerShell từ gốc repo (server ở terminal riêng, endpoint trong .env trùng cổng):

```powershell
.\.venv\Scripts\pytest.exe -q
.\.venv\Scripts\day24.exe mock-server
.\.venv\Scripts\day24.exe run --note "dev"
# Sau commit dự đoán: khởi động lại server cho mỗi fault-rate rồi run với note tương ứng.
.\.venv\Scripts\day24.exe simulate
# Sau thí nghiệm: khởi động server mới không lỗi trước lần final.
.\.venv\Scripts\day24.exe run --note "final"
.\.venv\Scripts\day24.exe package
.\.venv\Scripts\day24.exe verify --mssv 2A202603750
```

Dữ liệu Olist và bổ sung khóa học, lời khiếu nại mẫu, lỗi tiêm local và scorer đều thuộc phạm vi mô phỏng. Không suy rộng kết quả này thành độ tin cậy của hệ thống chăm sóc khách hàng thực tế.
