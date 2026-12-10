# Báo cáo Day 24 · Track 3 · Nguyen Minh Thong · 2A202603637

Fork: https://github.com/ToyzZone/K5-L3A-Track3-Day24-NguyenMinhThong-2A202603637-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit>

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

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

<điền>

## 4. Giới hạn

<điền>

## 5. Ghi nhận hỗ trợ

<điền>

## 6. Bonus (nếu làm)

<điền>
