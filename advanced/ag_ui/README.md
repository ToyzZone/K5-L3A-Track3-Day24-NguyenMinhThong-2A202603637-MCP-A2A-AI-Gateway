# Bài nâng cao 2: AG-UI

Web app hai khung: **timeline điều tra** (tool call, step, trace, output) và **chat**, nhận event
AG-UI qua SSE từ backend chạy `solve_case` thật. `solve_case` không bị sửa.

| File | Vai trò |
|---|---|
| `server.py` | Backend Starlette: `POST /agent` (RunAgentInput → SSE), `GET /`, `GET /cases` |
| `index.html` | Frontend tự chứa: tự parse SSE từ `fetch`, tự áp JSON Patch, render bằng `textContent` |
| `tests/test_agui.py` | 12 test, không cần mạng (gateway giả + `solve_case` thật) |
| `screenshot.py` | Chụp màn hình headless Edge, chờ đến khi run xong |
| `screenshots/` | Ảnh demo |

## Cách hoạt động

```
ObservingGateway        mỗi lời gọi logic -> TOOL_CALL_START / ARGS / END / RESULT
  ResilientGateway      retry + cache (giữ nguyên)
    AttemptWatcher      mỗi lần thử lỗi -> STATE_DELTA add /failed_attempts/-  (UI: "retry ×1")
      MCP gateway thật
ObservingTrace          ghi traces/agui-trace.jsonl, rồi mỗi event -> STATE_DELTA add /timeline/-
                        task_assigned / handoff -> STEP_STARTED / STEP_FINISHED (stepName = tên agent)
```

Một investigation gồm: `RUN_STARTED` → `STATE_SNAPSHOT` → (tool call, step, delta) →
`replace /output` → `replace /status = "done"` → tin nhắn tóm tắt → `RUN_FINISHED`. Backend
cũng emit `case_received` / `case_finalized` như CLI. `solve_case` chạy trong một
`asyncio.Task` đẩy event vào queue. Mọi exception, kể cả `NotImplementedError`, `GatewayError`
hay `case_id` sai, đều thành `RUN_ERROR`, và sau đó không gửi gì nữa.

Chat: POST cùng `threadId`, không có `forwardedProps.case_id`. Backend trả lời bằng rule
(tiếng Việt hoặc câu hỏi tiếng Anh) **chỉ từ output đã lưu của thread đó**, không dùng LLM.
Tool result chỉ gồm `{evidence_ref, domain, found}`. API key, `.env` và prompt không bao giờ ra
frontend.

## Chạy

```bash
source .venv/bin/activate

# Test (không cần mạng)
pytest advanced/ag_ui -q

# Demo: evidence server THỨ HAI có lỗi 5%. Dùng audit riêng để không ghi vào mock-data/audit.jsonl
day24 mock-server --port 8011 --fault-rate 0.05 --audit /tmp/agui-audit.jsonl

# Terminal khác: backend trỏ vào 8011 (biến môi trường thắng .env)
MCP_ENDPOINT=http://127.0.0.1:8011/mcp python advanced/ag_ui/server.py --port 8020
# Mở http://127.0.0.1:8020/  hoặc  http://127.0.0.1:8020/?case=L3A_MOCK_022&autorun=1&ask=hoàn%20bao%20nhiêu%3F
```

Chụp màn hình (`ask=` có thể lặp lại nhiều lần):

```bash
python advanced/ag_ui/screenshot.py \
  "http://127.0.0.1:8020/?case=L3A_MOCK_035&autorun=1&ask=ai%20ch%E1%BB%8Bu%20tr%C3%A1ch%20nhi%E1%BB%87m%3F" \
  advanced/ag_ui/screenshots/out.png
```

`Edge --headless=new --screenshot --virtual-time-budget=15000` chạy được với run không có
retry. Nó không chờ một response đang stream, nên run có retry (backoff 0.5 s) bị chụp giữa
chừng. `screenshot.py` điều khiển Edge qua CDP (`--remote-debugging-pipe`, chỉ dùng stdlib) và
chờ `window.autorunDone` rồi mới chụp.

## Ảnh demo (mock server `--fault-rate 0.05`)

- `screenshots/01-done-chat-L3A_MOCK_022.png`: case trễ giao hàng (late_delivery_seller), 6 tool
  call, `get_policy` lỗi 503 một lần và được retry (badge "retry ×1"), có 4 step, timeline đủ
  `case_received` → `case_finalized`, output hoàn 32.65 BRL. Chat trả lời "hoàn bao nhiêu?" và
  "who is responsible?".
- `screenshots/02-retry-fault-0.05-L3A_MOCK_035.png`: case đơn bị huỷ nhưng đã thu tiền
  (canceled_order_paid). `get_refunds` lỗi 503 một lần, được retry rồi vẫn hoàn tất (`done`),
  hoàn 41.14 BRL. Chat trả lời "ai chịu trách nhiệm?" và "bằng chứng nào?".

Trace của demo nằm ở `traces/agui-trace.jsonl`, không trộn vào `traces/trace.jsonl`.

## Câu hỏi thảo luận

**1. Vì sao `TOOL_CALL_RESULT` chỉ mang tóm tắt?** Frontend là vùng không tin cậy: event có thể
bị log, cache hay xem bằng devtools. Dữ liệu gốc lại chứa thông tin khách hàng và thanh toán,
nên không được gửi ra. UI chỉ cần biết đã lấy được bằng chứng nào (`evidence_ref`, `domain`,
`found`). Ref vẫn tra ngược được trong audit log phía server, nên không mất khả năng kiểm
chứng, còn payload thì nhỏ và ổn định.

**2. `STATE_SNAPSHOT` hay `STATE_DELTA`?** Delta dùng cho thay đổi nhỏ, theo thứ tự, trong
một stream đang chạy (thêm một dòng timeline, thay output). Snapshot gửi lại khi client chưa có
state hoặc state có thể đã lệch: đầu mỗi run (ở đây), khi client reconnect hoặc reload tab giữa
chừng, khi một patch áp lỗi hay mất event, hoặc khi chuỗi delta đã dài tới mức gửi nguyên state
rẻ hơn.

**3. Người dùng đóng tab giữa chừng?** Backend nên huỷ lần điều tra để không tốn thêm lời gọi
MCP, vì mỗi lời gọi đều bị audit, và để không để task treo. Ở đây `stream()` kiểm tra
`request.is_disconnected()`, rồi đóng `agent.run()` qua `aclosing`. Khối `finally` của nó gọi
`task.cancel()`, và `async with` đóng phiên MCP (test `test_closing_the_stream_cancels_the_solver`).
Nếu run dài và kết quả có giá trị, có thể chọn cách khác: chạy tiếp, lưu kết quả theo
`threadId` để người dùng quay lại thì gửi snapshot.

## Giới hạn

- Output theo thread chỉ lưu trong RAM, mất khi restart.
- Câu trả lời chat luôn bằng tiếng Việt, kể cả khi câu hỏi bằng tiếng Anh.
- Nguồn dữ liệu sập hẳn (`GatewayError` sau 3 lần thử) thì trả `RUN_ERROR`, không tạo output
  fallback như CLI.
