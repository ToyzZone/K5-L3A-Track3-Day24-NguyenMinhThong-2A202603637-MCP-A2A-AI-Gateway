# Báo cáo Day 24 · Track 3 · Nguyen Minh Thong · 2A202603637

Fork: https://github.com/ToyzZone/K5-L3A-Track3-Day24-NguyenMinhThong-2A202603637-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `7b657e1` ("Du doan thi nghiem", 2026-12-10T11:50:58+07:00 = 04:50:58Z). Lần chạy
thí nghiệm đầu tiên (`fault=0`) có `at` = 2026-12-10T04:51:13Z trong `results/runs.csv`, tức sau
commit 15 giây. Bảng dự đoán dưới đây giữ nguyên như trong commit đó.

Cơ sở cho dự đoán: lần chạy `dev` cuối (workflow_sha `6fdecce059f7`, `fault=0`) cho `requests` = 461
lời gọi logic, `server_calls` = 407, `cache_hits` = 54. Số lời gọi logic không phụ thuộc lỗi (luồng
điều phối là tất định), nên ở mọi điều kiện server phải trả lời đúng 407 lời gọi khác nhau. Với
`RetryPolicy` mặc định (tối đa 3 lần thử) và xác suất lỗi `F` độc lập cho mỗi lần thử:

- một lời gọi cần retry lần 1 với xác suất `F`, retry lần 2 với xác suất `F²` → kỳ vọng
  `retries ≈ 407 × (F + F²)`;
- một lời gọi thất bại hẳn (hết 3 lần) với xác suất `F³` → `GatewayError`, và vì mọi agent dùng
  `gateway.call(...)` nên cả case rơi về fallback `insufficient_evidence` của CLI;
- `server_calls = 407 + retries` (trừ đi phần lời gọi không còn được gửi vì case đã fallback giữa
  chừng); `server_calls` chỉ vượt `requests` (461) khi `retries` > `cache_hits` (54), tức khi
  `F + F²` > 54/407 ≈ 0,13, nghĩa là `F` ≳ 0,12.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm; `server_calls` = 407 < `requests` = 461 vì 54 lời gọi `get_order_items` lặp lại (payment/shipment agent) được cache idempotency trả lời |
| `fault=0.05` | ≈ 21 (407 × 0,0525; khoảng 12–31) | 0 (kỳ vọng 407 × 0,05³ ≈ 0,05 lời gọi thất bại; xác suất có ≥ 1 fallback ≈ 5 %) | Retry 3 lần che gần hết lỗi 503; `server_calls` ≈ 428 vẫn < `requests` 461 vì retry (≈ 21) < cache hit (54) |
| `fault=0.2` | ≈ 98 (407 × 0,24; khoảng 80–115) | ≈ 3 (407 × 0,2³ ≈ 3,3; khoảng 0–7) | Mỗi lời gọi còn 0,8 % khả năng hỏng cả 3 lần; mỗi lần hỏng làm cả case fallback. `server_calls` ≈ 500 > `requests` 461 vì retry (≈ 98) > cache hit (54). Thời gian chạy dài hơn rõ rệt vì backoff 0,5 s → 1 s |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- `fault=0`: đúng hoàn toàn (`retries` 0, `fallback_cases` 0, `server_calls` 407, `cache_hits` 54).
- `fault=0.05`: `retries` = 14, thấp hơn kỳ vọng 21 nhưng nằm trong khoảng 12–31 đã dự đoán. Độ
  lệch chuẩn của số retry với 407 lời gọi và `F` = 0,05 là khoảng √(407 × 0,05 × 0,95) ≈ 4,4, nên
  14 thấp hơn kỳ vọng khoảng 1,6 độ lệch chuẩn: sai số ngẫu nhiên của lỗi tiêm, không phải sai cơ
  chế. `fallback_cases` = 0 và `server_calls` 421 < `requests` 461 đúng như dự đoán.
- `fault=0.2`: `retries` = 110 (dự đoán ≈ 98, trong khoảng 80–115), `fallback_cases` = 5 (dự đoán
  ≈ 3, trong khoảng 0–7), `server_calls` 508 > `requests` 448 đúng chiều. **Sai một chỗ**: tôi giả
  định `requests` luôn là 461, nhưng thực tế là 448. Cơ chế: khi một lời gọi hỏng cả 3 lần,
  `GatewayError` kết thúc case ngay, nên các lời gọi phía sau của case đó không bao giờ được tạo.
  5 case fallback lẽ ra cần 25 lời gọi logic nhưng chỉ kịp tạo 12, nên mất 13 (461 − 13 = 448).
  Cũng vì vậy `cache_hits` giảm từ 54 xuống 50: 4 trong 5 case dừng trước khi agent thứ hai gọi lại
  `get_order_items`; case 097 dừng sau bước đó nên vẫn có cache hit.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`). Cả ba lần chạy cùng `workflow_sha` với lần `final`.

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `6fdecce059f7` | 461 | 407 | 0 | 0 | 0 |
| `fault=0.05` | `6fdecce059f7` | 461 | 421 | 14 | 0 | 0 |
| `fault=0.2` | `6fdecce059f7` | 448 | 508 | 110 | 5 | 5 |

`cache_hits` lần lượt là 54, 54 và 50. Lần chạy cuối (`note=final`, khởi động lại server không lỗi)
cho 461 / 407 / 0 / 0 / 0, giống `fault=0`. Thời gian chạy 100 case: khoảng 3 s ở `fault=0`, 12 s ở
`fault=0.05` và 67 s ở `fault=0.2`, chủ yếu do backoff.

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Ở `fault=0.05`, 14 lần thử bị lỗi 503 đều được retry
  cứu: `failures` = 0 và `fallback_cases` = 0, nên 100 output có cùng kết luận với `fault=0`. Ở
  `fault=0.2` có 115 lần thử lỗi (110 retry + 5 lần thử cuối thất bại) trên 508 lần thử, tức 22,6 %,
  sát mức 20 % đã cấu hình. Retry cứu 100 trong 115 lần lỗi; 5 lời gọi (5 × 3 = 15 lần thử lỗi)
  trên 398 lời gọi thật vẫn hỏng, tức 1,3 % lời gọi và 5 % case. Vậy với 3 lần thử, retry che gần
  trọn ở `fault=0.05` và bắt đầu để lọt ở `fault=0.2`: kỳ vọng 407 × 0,2³ ≈ 3,3 lời gọi hỏng, thực
  tế 5.
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** `requests` đếm lời
  gọi logic của agent; `server_calls` đếm mọi lần thử thật sự tới server, kể cả retry, và không
  đếm lời gọi được cache trả lời. Vì vậy `server_calls = requests − cache_hits + retries`. Kiểm
  với số đo: `fault=0.05`: 461 − 54 + 14 = 421; `fault=0.2`: 448 − 50 + 110 = 508. Ở `fault=0.2`,
  `server_calls` vượt `requests` 60 lần gọi (110 retry − 50 cache hit). Ở `fault=0.05` thì ngược
  lại, thấp hơn 40 (14 − 54): idempotency tiết kiệm nhiều lời gọi hơn số retry phát sinh.
- **Case nào bị fallback ở `fault=0.2`, và ảnh hưởng gì?** Theo trace, đối chiếu thủ công với audit log của server (`verification_completed
  FALLBACK_TOOL_TRANSIENT`) và tool cuối cùng được giao việc:

  | Case | Lời gọi hỏng 3 lần | Kết luận đúng (ở `fault=0`) | Hệ quả |
  |---|---|---|---|
  | 008 | `get_order` | `payment_mismatch`, hoàn 19,06 | mất khoản hoàn 19,06 BRL |
  | 071 | `get_order` | `late_delivery_seller`, hoàn 8,32 | mất khoản hoàn phí ship 8,32 BRL |
  | 017 | `get_order_items` (sau khi `get_order` thành công) | `valid_split_payment`, không hoàn | sai loại vấn đề, chuyển người duyệt |
  | 026 | `get_payments` (`get_order_items` lỗi 1 lần trước đó nhưng retry cứu được) | `valid_split_payment` | sai loại vấn đề |
  | 097 | `get_policy(payments)` (order, items, payments đều đã nhận) | `duplicate_charge`, hoàn 57,68 | mất khoản hoàn 57,68 BRL dù đã có đủ dữ liệu thanh toán |

  Cả 5 output fallback là `insufficient_evidence` / `needs_investigation`, confidence 0,2, hoàn 0,
  và **không trích ref nào** (CLI không biết các ref agent đã nhận). Không có kết luận nào bị đoán
  sai thành một vấn đề khác: hệ hạ cấp chứ không bịa. Đổi lại, các case này thiếu evidence bắt
  buộc nên gần như mất điểm. Case 097 cho thấy giới hạn của việc dùng `gateway.call` cho mọi tool:
  nếu policy-agent dùng `try_call` và verifier hạ cấp với các ref đã có, case vẫn trích được 3 ref
  thật. Bài nộp chấm theo lần `final` (`fault=0`, 0 fallback).

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Tổng: naive crash 8/11 kịch bản; resilient không crash kịch bản nào (7 OK, 4 FALLBACK có kiểm soát).

Hai kịch bản và cơ chế sửa trong `resilience.py`:

- **`server_503_twice` (naive crash):** `get_order` trả 503 hai lần. Naive dừng ngay ở lần gọi đầu
  (1 lời gọi, `RuntimeError`), làm mất cả lần chạy. Resilient: `classify()` thấy chuỗi
  `503`/`unavailable` trong `TRANSIENT_MARKERS` nên xếp lỗi là `ErrorKind.TRANSIENT`;
  `_call_with_retry()` chờ `RetryPolicy.delay()` (exponential backoff + jitter) rồi thử lại, thành
  công ở lần thử 3: 4 lời gọi tới server (3 cho `get_order` + 1 cho `get_payments`), 2 retry, kết
  quả OK. Đây cũng là cơ chế đã cứu 100 lần lỗi ở `fault=0.2` trong mục 1.
- **`duplicate_calls` (naive gọi trùng):** 3 agent cùng gọi `get_order` (song song) rồi gọi lại tuần
  tự. Naive gửi 5 lời gọi; mỗi lời gọi bị audit và nhận một `evidence_ref` mới. Resilient chỉ gửi
  2: `idempotency_key(case_id, tool, args)` cho cùng khoá, lời gọi song song thứ 2 và 3 chờ chung
  future trong `_inflight` (`inflight_joins`), lời gọi tuần tự sau đó lấy từ `_results`
  (`cache_hits`), tổng 3 lần dedup. Đây là cơ chế cho 54 `cache_hits` ở mục 1, khi payment-agent
  hoặc shipment-agent gọi lại `get_order_items` mà order-agent đã gọi.

## 3. Phân tích 3 case

Số liệu và ref lấy từ lần chạy `final`.

### 3.1 Một case `insufficient_evidence`: `L3A_MOCK_007`

- **Lời khách:** "I paid for order 17730abf... and never heard back. What happened?" Câu này chỉ
  khẳng định đã trả tiền, không có số tiền.
- **Agent và evidence:** order-agent gọi `get_order` và nhận `found=false`
  (`ev_MOCK_mUKnBBIXGLZmspRbDBhihKKQcZ-kkZTD`), handoff `ORDER_NOT_FOUND`. Coordinator giao
  payment-agent kiểm `get_payments`, cũng nhận `found=false`
  (`ev_MOCK_ZHFlXan9kDDk3oqOtLNkbIZzx72hT3rd`). Verifier trả `PASS` với cả 2 ref.
- **Kết luận:** `insufficient_evidence`, `needs_investigation`, confidence 0,3, hoàn 0, bên chịu
  trách nhiệm `unknown`, hành động `REQUEST_ORDER_DETAILS_FROM_CUSTOMER` và
  `ESCALATE_TO_MANUAL_REVIEW`.
- **Vì sao không phải `unsupported_claim`:** `unsupported_claim` cần evidence nói **ngược** lời khách
  (ví dụ có bản ghi thanh toán nhưng số tiền khác). Ở đây hệ thống không có bất kỳ bản ghi nào về
  đơn này, kể cả thanh toán, nên không thể khẳng định khách sai. Hai kết quả `found=false` là bằng
  chứng của sự **vắng mặt**, đủ để nói "chưa kết luận được", không đủ để bác bỏ. Confidence để thấp
  theo invariant của verifier (≤ 0,5).

### 3.2 Một case có `data_conflicts`: `L3A_MOCK_094`

- **Lời khách:** "Order 3ad043d1... arrived 18 days late. I want compensation."
- **Agent và evidence:**
  - order-agent: `get_order` (`ev_MOCK_iie0_naFpR8YM9x0ZJNdVBPCIvsdW4jl`) cho ngày hẹn 2017-12-13 và
    `order_delivered_customer_date` 2017-12-28 17:19:19; `get_order_items`
    (`ev_MOCK_6WCWeF_XgSH1kCNLbbCGW0q70Albzpbc`) cho 1 item, `shipping_limit_date` 2017-11-30
    13:16:46, `freight_value` 92,51.
  - shipment-agent: `get_shipment` (`ev_MOCK_i5EPmE0nwUCmFpp3HwpW9ZacZHtinCpa`) cho `delivered_at`
    2017-12-29 20:19:19 và `handed_to_carrier_at` 2017-11-30 21:52:37. Ngày giao lệch 1 ngày so
    với bản ghi order, nên handoff `SOURCE_CONFLICT_DETECTED`.
  - policy-agent: `get_policy("data_sources")` (`ev_MOCK__6IYhgU-VQtvboF6j9z9ObhhKGNSalbQ`):
    "Carrier tracking (shipment) is authoritative", sau đó `policy_decided
    SELECT_SHIPMENT_DELIVERY_DATE`. Tiếp theo `get_policy("late_delivery")`
    (`ev_MOCK_wbnImdYUJ5e-KgAGZygY4_rCcGmAscsB`) và `policy_decided SELLER_LATE_HANDOVER`.
- **Suy luận:** theo ngày lịch, ngày giao 2017-12-29 (nguồn shipment) sau ngày hẹn 2017-12-13, tức
  trễ 16 ngày; theo bản ghi order là 15 ngày. Khách nói 18 ngày, nhưng con số trong lời khách không
  được dùng. Thời điểm bàn giao 21:52:37 muộn hơn hạn 13:16:46 **cùng ngày** 8 giờ 36 phút, nên
  lỗi thuộc seller. Nếu chỉ so ngày thì sẽ kết luận nhầm là lỗi hãng vận chuyển.
- **Kết luận:** `late_delivery_seller`, `action_required`, confidence 0,85 (hạ từ 0,95 vì có xung
  đột, dù cả hai nguồn đều cho kết quả "trễ"). Hoàn phí ship 92,51 BRL trên `order_id` theo policy
  `late_delivery`; seller `7c67e144...` chịu trách nhiệm. Mục `data_conflicts` ghi
  `{field: delivery_date, sources: [order, shipment], selected_source: shipment, resolution_code:
  POLICY_CARRIER_TRACKING_AUTHORITATIVE}`.

### 3.3 Một case không chắc: `L3A_MOCK_022`

- **Lời khách:** "Order e6b23db7... arrived 11 days late. I want compensation."
- **Evidence:** `get_order` (`ev_MOCK_bhAP4UHJeKQxEeD36SscV5tWW7Tl-39t`), `get_order_items`
  (`ev_MOCK_94Spyb_ARmmEHJDjqFCXtZ00O-i1GR6_`): **2 item của 2 seller khác nhau** (`c1d1ebb4...`
  phí ship 19,21; `cac4c8e7...` phí ship 13,44), cùng `shipping_limit_date` 2017-04-26 21:01:54.
  `get_shipment` (`ev_MOCK_arriXuG8bK6yTcMI0Tm9UW8kyKsDPxKz`) cho bàn giao 2017-05-04 11:36:47 và
  giao 2017-05-18 (bản ghi order ghi 2017-05-17, nên có xung đột, đã giải bằng policy
  `data_sources`, ref `ev_MOCK_vCDeNDYkc2Rxa0JzjhHNutRtnQpkSe-W`). Policy `late_delivery`:
  `ev_MOCK_wdmwL5SHmoJH1ATTcZuT0LlAyzZ0zdfJ`.
- **Kết luận đã nộp:** `late_delivery_seller`, confidence 0,85; **cả hai seller** trong
  `responsible_parties`; một dòng hoàn 32,65 BRL (tổng phí ship) trên `order_id`.
- **Vì sao không chắc:**
  1. Policy nói "refund the total freight_value of the order", và policy `refund` nói
     `refund_line_entity: order_id`, nên tôi gộp làm một dòng. Đáp án có thể muốn tách theo item
     hoặc seller (19,21 + 13,44); tổng tiền vẫn như nhau nhưng tập `refund_lines` sẽ khác.
  2. Một lần bàn giao chung cho cả đơn trễ 7,6 ngày so với hạn của **cả hai** item, nên tôi quy
     trách nhiệm cho cả hai seller. Nhưng có thể chỉ một seller giao hàng chậm làm cả gói chậm;
     evidence hiện có (một `handed_to_carrier_at` cho cả đơn) không phân biệt được.
  3. Một chỗ không chắc khác cùng loại: với các vấn đề mà policy không nói ai chịu trách nhiệm, tôi
     tự chọn `platform` cho `canceled_order_paid`, `unavailable_order_paid`, `payment_mismatch` và
     `payment_provider` cho `duplicate_charge`; scorer có thể kỳ vọng khác.
- **Sẽ sửa thế nào:** nếu có policy về chia trách nhiệm hoặc bồi thường theo seller, tách
  `refund_lines` theo item (`entity_id` = `item_id`) và chỉ quy trách nhiệm cho seller có
  `shipping_limit_date` bị vượt. Nếu có thêm tracking theo từng kiện, so từng kiện với hạn của item
  tương ứng.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Mỗi loại vấn đề có đúng 9–10 case với hình dạng rất gọn: mọi `duplicate_charge` là đúng 2 capture cùng `authorization_id` và cùng số tiền; mọi xung đột nguồn chỉ nằm ở ngày giao, lệch 1–2 ngày, và không làm đổi kết luận "trễ / không trễ". Vì vậy luật trùng (cùng auth + cùng tiền) và nhánh xung đột `handed_to_carrier_date` / `estimated_delivery_date` (`UNRESOLVED_NO_POLICY`) chưa được thử trên dữ liệu khó hơn. Phân bố 9–10 case mỗi loại tôi đo được chỉ chứng minh luật khớp với bộ case này, không chứng minh luật đúng trên dữ liệu vận hành thật |
| Lời khiếu nại sinh từ mẫu câu | 8 regex trong `CLAIM_PATTERNS` phủ hết 100 câu tiếng Anh theo mẫu. Lời khách chỉ dùng để định tuyến khi đơn đã giao; với tin nhắn thật (tiếng Việt/Bồ Đào Nha, nhiều ý, sai chính tả) regex sẽ rơi vào nhánh mặc định payment-agent, nên một khiếu nại giao hàng có thể bị kết luận nhầm là `unsupported_claim` về thanh toán. Khi đó cần LLM qua `llm_gateway.py` kèm rule fallback |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi là 503 độc lập, đồng đều, cùng xác suất cho mọi tool, nên mô hình `F³` dự đoán khá sát (kỳ vọng 3,3 lời gọi hỏng ở `fault=0.2`, đo được 5). Sự cố thật thường kéo dài theo đợt: 3 lần thử với backoff 0,5 s + 1 s (tổng chờ ≈ 1,5 s) không che được một sự cố dài 30 s, nên tỷ lệ fallback thật sẽ cao hơn nhiều so với 0 % ở `fault=0.05`. Server local cũng không có độ trễ mạng: 3 s cho 100 case không phản ánh thời gian thật |
| Chấm bằng scorer so với đáp án có sẵn | Verifier của tôi chỉ kiểm tính nhất quán nội tại (100/100 `PASS`), không kiểm đúng sai so với đáp án. Các lựa chọn policy không quy định (bên chịu trách nhiệm cho `canceled_order_paid` và `payment_mismatch`, mã `resolution_actions`, gộp hay tách `refund_lines`) có thể lệch đáp án mà không có cách nào phát hiện trước khi nộp. Điểm scorer cũng không đo được chất lượng giao tiếp với khách |

## 5. Ghi nhận hỗ trợ

- **AI:** Claude Code (Anthropic, model Claude Opus 5.5), dùng trong phiên làm bài ngày
  2026-12-10, theo yêu cầu của tôi. AI đã: dựng môi trường và tải dữ liệu; viết script thăm dò dữ
  liệu qua MCP (chỉ gọi tool của gateway, không đọc `world.json`; script không nằm trong repo); viết
  `src/student_agent/workflow.py`; chạy các thí nghiệm `fault=0/0.05/0.2`, `day24 simulate`; viết
  `ARCHITECTURE.md`, bản nháp báo cáo này và code bonus trong `advanced/`. Mọi con số trong báo cáo
  lấy từ `results/runs.csv`, `outputs/` và `traces/` của các lần chạy thật. Tôi đã đọc lại code để
  có thể giải thích từng nhánh của `solve_case`.
- **Tài liệu:** README, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`,
  `docs/advanced/01-mcp-apps.md`, `docs/advanced/02-ag-ui.md`, RUBRIC, RULES, mã nguồn
  `resilience.py`, `simulation.py`, `cli.py`, `verify.py`.
- **Người đã trao đổi:** (học viên tự bổ sung nếu có).

## 6. Bonus (nếu làm)

Đang làm: MCP Apps (`advanced/mcp_apps/`) và AG-UI (`advanced/ag_ui/`). Mục này sẽ được cập nhật
cách chạy, test và ảnh chụp khi hoàn thành.
