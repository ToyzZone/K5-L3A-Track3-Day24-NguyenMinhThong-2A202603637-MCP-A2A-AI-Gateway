# Architecture Record · Day 24 · Track 3

Mô tả thiết kế của `src/student_agent/workflow.py` (hàm `solve_case`). Tài liệu chỉ ghi quyết định
kiểm chứng được (tool, decision code, invariant); không ghi prompt hay chain-of-thought.

## 1. System overview

```text
inputs/<case_id>.json
      │  (CLI ghi case_received)
      ▼
Coordinator ── classify_claim(message) ─ chỉ dùng để chọn nhánh khi đơn đã giao
      │
      ├─► order-agent    get_order, get_order_items ──────────────┐
      │        handoff ORDER_FOUND_<STATUS> / ORDER_NOT_FOUND       │
      │                                                             │
      │   order_status ∈ {canceled, unavailable}                    │
      ├─► refund-agent   get_refunds ── có refund ─► refund_status  │   ResilientGateway
      │        └─ không có refund ─► payment-agent get_payments     ├─► (idempotency, retry,
      │   delivered + claim giao hàng                               │    timeout) ─► MCP
      ├─► shipment-agent get_shipment, get_order_items (cache hit)  │    Evidence Gateway
      │   delivered + claim thanh toán                              │
      ├─► payment-agent  get_payments, get_order_items (cache hit)  │
      │                                                             │
      └─► policy-agent   get_policy(topic) ─ policy_decided ────────┘
                │
                ▼
      Finding (bản nháp)  ─►  Verifier (không gọi tool)  ─►  output + verification_completed
                                                           (CLI ghi case_finalized)
```

Không dùng LLM: lời khiếu nại là câu mẫu tiếng Anh, bộ regex `CLAIM_PATTERNS` (8 mẫu, khớp mẫu
đầu tiên) đủ để định tuyến và cho kết quả tất định, giải thích được từng dòng.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | `case` (case_id, referenced_order_ids, customer_message, received_at) | Phân loại lời khách bằng regex, chọn agent theo **trạng thái đơn** trước rồi mới theo lời khách, ghép `Finding` | `task_assigned` (`LOOKUP_ORDER`, `CHECK_REFUNDS`, `CHECK_PAYMENTS`, `CHECK_SHIPMENT`, `LOOKUP_POLICY_<TOPIC>`) |
| Order/item | `order_id` | Đơn có tồn tại không, trạng thái, danh sách item | `get_order`, `get_order_items`; handoff `ORDER_FOUND_<STATUS>` hoặc `ORDER_NOT_FOUND` |
| Payment | `order_id` | Các lần capture; so tổng capture với giá + phí ship; tìm capture trùng (cùng `authorization_id` và cùng số tiền) | `get_payments`, `get_order_items`; handoff `DUPLICATE_CAPTURE_FOUND`, `OVERCHARGE_FOUND`, `VALID_SPLIT_PAYMENT`, `CHARGE_MATCHES_ORDER_TOTAL`, `CAPTURED_FUNDS`, `PAYMENTS_NOT_FOUND` |
| Shipment | `order_id` | Ngày giao (nguồn hãng vận chuyển), ngày hẹn, thời điểm bàn giao so với `shipping_limit_date`, phát hiện lệch nguồn | `get_shipment`, `get_order_items`; handoff `DELIVERED_LATE`, `DELIVERED_ON_TIME`, `SOURCE_CONFLICT_DETECTED`, `NO_DELIVERY_RECORD` |
| Refund | `order_id` | Trạng thái refund (pending / failed / completed) | `get_refunds`; handoff `REFUND_<STATUS>` hoặc `NO_REFUND_ISSUED` |
| Policy | `topic` | Lấy luật nghiệp vụ, áp luật | `get_policy`; `policy_decided` (`DUPLICATE_CAPTURE`, `OVERCHARGE`, `SPLIT_PAYMENT_VALID`, `SELLER_LATE_HANDOVER`, `LOGISTICS_DELAY`, `PENDING_WITHIN_SLA`, `FAILED_REFUND_REISSUE`, `REFUND_FULL_CAPTURED_AMOUNT`, `SELECT_SHIPMENT_DELIVERY_DATE`...) |
| Verifier | `Finding` + các ref đã nhận trong case | Kiểm invariant (mục 6); không qua thì hạ cấp | `verification_completed` (`PASS` hoặc `DOWNGRADED_<LÝ_DO>`) |

Quyền gọi tool: mỗi agent chỉ gọi tool của miền mình (bảng trên). Không agent nào gọi
`get_customer`, `get_product`, `get_seller`: kết luận không cần chúng (seller_id đã có trong item),
và gọi thêm chỉ làm giảm precision của evidence. Coordinator và verifier không gọi tool.

## 3. Giao tiếp giữa các agent

- **Envelope**: mỗi agent là một hàm async nhận `CaseRun` (case_id, gateway, trace, `refs` đã nhận
  trong case, `received_at`) và dữ liệu đã có (order, items). Agent trả dữ liệu cho coordinator;
  kết luận cuối là một `Finding` (primary_issue, case_status, confidence, causes, parties,
  refund_lines tính bằng **cent**, actions, danh sách tool được trích dẫn, entities, conflicts).
- **Correlation**: mọi lời gọi và mọi event mang `case_id` của case đang xử lý; `CaseRun.refs` chỉ
  chứa ref nhận trong case này; CLI gọi `gateway.forget_case(case_id)` sau mỗi case.
- **Điều kiện handoff / định tuyến** (theo evidence, không theo lời khách khi hai bên mâu thuẫn):
  1. `get_order` trả `found=false` → payment-agent kiểm `get_payments` (cũng `found=false`) →
     `insufficient_evidence`.
  2. `order_status` ∈ {canceled, unavailable} → refund-agent trước; có refund → nhánh refund
     (pending/failed/completed); không có → payment-agent: có capture → `canceled_order_paid` /
     `unavailable_order_paid`, không có capture → `unsupported_claim`.
  3. Đơn đã giao + lời khách về giao hàng (`late_delivery`, `not_received`) → shipment-agent.
  4. Đơn đã giao + lời khách hỏi refund → refund-agent; còn lại → payment-agent.
- **Không vòng lặp, không timeout riêng**: luồng là DAG cố định, mỗi agent được giao việc tối đa một
  lần cho mỗi topic; timeout và retry nằm ở `ResilientGateway` (`call_timeout` 60 s, 3 lần thử).
- **Trace**: chỉ ghi event quan sát được (`task_assigned`, `tool_result_consumed`, `handoff`,
  `policy_decided`, `verification_completed`) với decision code; attributes chỉ có `found`,
  `primary_issue`, `refund_brl`. Không ghi lời khách, dữ liệu cá nhân hay suy luận.

## 4. Evidence lifecycle

1. `CaseRun.fetch(agent, tool, **args)` gọi `gateway.call(tool, case_id=..., **args)`.
   `EvidenceGateway` (có sẵn) đã validate envelope `day24-mcp-evidence-v1`; response sai contract
   thành `GatewayError(invalid_response)`.
2. Ref được lưu vào `CaseRun.refs` theo khoá `tool:args`, và agent emit đúng một
   `tool_result_consumed` cho ref đó (lời gọi lặp lại trả về cùng ref từ cache, không emit lại).
3. Mỗi nhánh kết luận khai báo `cite` = danh sách tool có evidence **hỗ trợ kết luận** (ví dụ
   `duplicate_charge`: order, payments, policy `payments`; trễ giao: order, shipment, items, policy
   `late_delivery`, thêm policy `data_sources` khi có xung đột). `get_order_items` gọi cho tính
   toán nhưng không trích nếu kết luận không dựa vào nó.
4. `found=false` vẫn là evidence: case đơn không tồn tại trích `get_order` và `get_payments` cùng
   `found=false`.
5. Verifier đảm bảo mọi ref trích dẫn đã nằm trong `CaseRun.consumed` của chính case đó. Không có
   chỗ nào tạo hay sửa chuỗi `ev_...`; evidence không dùng lại giữa các case.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Hết lần retry thì `GatewayError(transient)`, case ra `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found | Không: cache âm theo idempotency key | `try_call` để agent hạ cấp kết luận, hoặc fallback của CLI | `FALLBACK_TOOL_NOT_FOUND` |
| Response sai evidence contract | Không | Fallback, không dùng dữ liệu đó | `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Rule fallback bắt buộc | Không trace prompt; ghi `provider` vào attributes nếu cần |
| Source conflict | Không (dữ liệu đã nhận đủ) | Shipment-agent phát hiện lệch giữa `get_order` và `get_shipment` (ngày giao, ngày bàn giao, ngày hẹn) → policy-agent lấy `get_policy("data_sources")`; field có luật thì chọn nguồn theo luật (hãng vận chuyển), ghi `data_conflicts` với `POLICY_CARRIER_TRACKING_AUTHORITATIVE`, confidence 0,85; field không có luật thì `selected_source=null`, `UNRESOLVED_NO_POLICY`, confidence 0,6 | `handoff SOURCE_CONFLICT_DETECTED`, `policy_decided SELECT_SHIPMENT_DELIVERY_DATE` |
| Invalid specialist result | Không | Verifier hạ cấp về `insufficient_evidence` / `needs_investigation`, hoàn 0 BRL, confidence 0,3, vẫn trích các ref thật đã nhận | `verification_completed DOWNGRADED_<LÝ_DO>` |

Mọi agent dùng `gateway.call(...)` (không dùng `try_call`): thiếu bất kỳ evidence bắt buộc nào thì
không thể kết luận đúng, nên để `GatewayError` lên CLI và case rơi về fallback; nhờ vậy số case
fallback được đếm trong `results/runs.csv`. Kiểm thử offline: `day24 simulate` và `pytest` (xem
`docs/resilience.md`). Retry có giới hạn và idempotent; evidence thiếu không bao giờ thành dữ liệu
đoán.

## 6. Verification invariants

Verifier (`verify()` trong `workflow.py`) kiểm trước khi chốt:

1. **Evidence ownership / claim linkage**: có ít nhất một ref trích dẫn; mọi ref trích dẫn đã nhận
   từ gateway trong case này và đã có `tool_result_consumed`.
2. **Money totals**: tiền tính bằng cent nguyên; `recommended_refund_brl` = tổng `refund_lines`
   (cùng một phép cộng cent); mọi dòng > 0.
3. **Status / refund / action**: `no_action` thì không có tiền hoàn; `action_required` thì có ít
   nhất một hành động.
4. **Insufficient evidence**: không hoàn tiền, confidence ≤ 0,5 (thực tế 0,3),
   `responsible_parties = unknown`.
5. **Responsibility**: bên `seller` phải có `party_id` nằm trong `affected_entities.seller_ids`; bên
   `logistics_provider` phải có `shipment_ids`.
6. **Confidence bounds**: confidence trong [0, 1]; 0,95 khi evidence rõ, 0,9 cho
   `unsupported_claim`, 0,85 khi có xung đột nguồn đã giải theo policy, 0,3 khi thiếu evidence.
7. **Schema và entity scope**: output dựng từ một khuôn duy nhất theo `l3a-output-v2`; entity lấy
   từ evidence của đúng order trong case; CLI validate schema lần nữa trước khi ghi.

Vi phạm bất kỳ mục nào thì hạ cấp (mục 5, dòng "Invalid specialist result"), không sửa cho đẹp.
Lần chạy cuối: 100/100 case `PASS`.

## 7. Reproducibility

- Python 3.11.15, `pip install -e ".[dev]"` theo `pyproject.toml` (mcp 2.3.0, httpx2 2.18.1,
  jsonschema 4.x). Bonus dùng thêm `.[advanced]` (ag-ui-protocol 1.0.0, uvicorn 0.56.0).
- Không dùng LLM (`LLM_PROVIDER` để trống), không random trong `solve_case`: cùng dữ liệu cho cùng
  kết luận. Ref `ev_...` khác nhau giữa các lần chạy vì server sinh ref mới.
- Chạy tuần tự từng case (CLI), không song song; 100 case mất khoảng 3–4 s với `fault=0` và khoảng
  67 s với `fault=0.2` (do backoff).
- Lệnh: `day24 mock-server` (terminal riêng) → `day24 run --note "final"` → `day24 validate` →
  `day24 package` → `day24 verify --mssv 2A202603637`.
- Dữ liệu: `day26-cases-v2.zip` (SHA-256 kiểm trong script) + Olist từ Kaggle; `day24 build-world`
  kiểm mã băm của `world.json`.
