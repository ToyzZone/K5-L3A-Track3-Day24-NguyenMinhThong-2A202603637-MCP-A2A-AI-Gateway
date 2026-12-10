# Bài nâng cao 1: MCP Apps, server `case-review`

Spec: [docs/advanced/01-mcp-apps.md](../../docs/advanced/01-mcp-apps.md).

| File | Vai trò |
| --- | --- |
| `case_review.py` | MCP server `case-review` (dùng `mcp.server.apps.Apps`). Chỉ đọc `outputs/`, `traces/trace.jsonl`; chỉ ghi `review/flags.jsonl`. |
| `review.html` | UI `ui://case-review/review.html` (MIME `text/html;profile=mcp-app`). HTML/JS thuần, không CDN, chỉ dùng `textContent`. |
| `tests/test_case_review.py` | Test bằng `async with Client(server)` (in-process), dữ liệu giả trong `tmp_path`. |
| `demo_host/` | Host demo tự viết (`host.py` + `host.html`) và `basic_host_shots.mjs` (chụp ảnh trong ext-apps `basic-host`). |
| `screenshots/` | Ảnh chụp từ headless Edge. |

Tools:

- `review_case(case_id)`: gắn `_meta.ui.resourceUri`. Trả `content` dạng text (cho host không hỗ trợ Apps) và
  `structuredContent`: assessment, refund + `refund_lines`, `responsible_parties`, `data_conflicts`, timeline
  trace (`occurred_at, actor, event_type, decision_code, tool_name`; không đưa `attributes` ra ngoài) và
  `evidence_refs` kèm agent đã `tool_result_consumed` ref đó (`linked=false` nếu không có agent nào).
- `flag_case(case_id, reason_code)`: `_meta.ui.visibility = ["app"]`. Ghi thêm một dòng vào `review/flags.jsonl`.
  Gọi lại với cùng `(case_id, reason_code)` thì trả `already_flagged` và không ghi thêm.
- `list_cases()`, `list_flagged()`: cho model.
- `case_id` được kiểm tra bằng `CASE_ID_PATTERN.fullmatch` trước khi ghép đường dẫn, nên `../secrets` bị từ chối.
  `reason_code` phải khớp `^[A-Z][A-Z0-9_]{2,79}$`.

## Chạy

```bash
source .venv/bin/activate

# Server (stdio). Root mặc định là thư mục repo; đổi bằng --root hoặc CASE_REVIEW_ROOT.
python advanced/mcp_apps/case_review.py --root .

# Test (pyproject chỉ có testpaths = ["tests"] nên phải truyền đường dẫn)
pytest advanced/mcp_apps -q

# Demo host, mở http://127.0.0.1:8030/?case=L3A_MOCK_022
python advanced/mcp_apps/demo_host/host.py --port 8030
```

Chụp màn hình (headless Edge). Cần tắt cách ly tiến trình cho iframe sandbox: nếu không, `--virtual-time-budget`
không chờ iframe (chạy ở tiến trình khác) nên ảnh bị chụp trước khi UI nhận `tool-result`.

```bash
"/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge" --headless=new --disable-gpu \
  --user-data-dir=/tmp/edge-shot --no-first-run --hide-scrollbars \
  --disable-features=IsolateSandboxedIframes,site-per-process --disable-site-isolation-trials \
  --window-size=1280,1400 --virtual-time-budget=8000 \
  --screenshot="$PWD/advanced/mcp_apps/screenshots/01_review_L3A_MOCK_022.png" \
  "http://127.0.0.1:8030/?case=L3A_MOCK_022"
```

Thêm `&autoflag=NEEDS_HUMAN_REVIEW` vào URL thì host tự bấm nút "Flag case" trong iframe sau khi UI render.
Lệnh này ghi thật vào `review/flags.jsonl` của repo.

## Demo trong ext-apps `examples/basic-host`

`basic-host` gọi server thẳng từ trình duyệt qua Streamable HTTP. Vì vậy server có thêm cờ `--http PORT`, bật
CORS cho origin `localhost:8080`.

```bash
# Terminal 1: server case-review qua HTTP
python advanced/mcp_apps/case_review.py --root . --http 3001

# Terminal 2: basic-host (repo ext-apps; cần node và bun)
git clone --depth 1 https://github.com/modelcontextprotocol/ext-apps.git && cd ext-apps && npm ci
cd examples/basic-host && npm run build && SERVERS='["http://localhost:3001/mcp"]' bun serve.ts
# mở http://localhost:8080, chọn tool review_case, nhập {"case_id": "L3A_MOCK_022"}, bấm Call Tool

# Chụp ảnh tự động (Playwright có sẵn trong node_modules của ext-apps, chạy bằng Edge)
EXT_APPS=/path/to/ext-apps node advanced/mcp_apps/demo_host/basic_host_shots.mjs \
  advanced/mcp_apps/screenshots/basic-host L3A_MOCK_022 L3A_MOCK_094 L3A_MOCK_007 L3A_MOCK_022:NEEDS_HUMAN_REVIEW
```

Kết quả:

- `basic-host` dựng sandbox proxy hai lớp theo spec: host ở `:8080`, proxy ở `:8081`, view trong `srcdoc`.
  UI chạy được mà không phải sửa gì.
- Danh sách tool cho model chỉ có `review_case`, `list_cases`, `list_flagged`. Host đã ẩn `flag_case`
  (`visibility=["app"]`).
- Bấm *Flag case* trong view thì host chuyển `tools/call` tới server và ghi dòng `L3A_MOCK_022` vào
  `review/flags.jsonl`. Bấm lại thì UI hiện "Đã đánh dấu trước đó" và file không thêm dòng.

| Ảnh (`screenshots/basic-host/`) | Nội dung |
| --- | --- |
| `01_review_L3A_MOCK_022.png` | Giao trễ, 2 seller, data conflict `delivery_date`, timeline 19 event. |
| `02_review_L3A_MOCK_094.png` | Giao trễ có data conflict, hoàn 92.51 BRL. |
| `03_review_L3A_MOCK_007.png` | `insufficient_evidence`, confidence 0.3, hoàn 0 BRL. |
| `04_flagged_L3A_MOCK_022.png` | Sau khi bấm "Flag case": "Đã đánh dấu L3A_MOCK_022 · NEEDS_HUMAN_REVIEW". |

## Host tối giản tự viết (`demo_host/host.py`, ảnh trong `screenshots/`)

Host này được viết trước để thấy rõ từng message postMessage (khung log bên phải mỗi ảnh). Nó **không phải**
`basic-host`; phần demo chính là mục ở trên.

- `host.py` (Starlette + uvicorn) gọi server `case-review` in-process qua `mcp.Client`, trên `outputs/` và
  `traces/` thật của repo: `resources/read` lấy HTML, `tools/call` cho `review_case`, và proxy `tools/call` từ
  iframe. Host chặn tool nào không có `caller` trong `visibility` (model không gọi được `flag_case`).
- `host.html` nạp HTML vào `<iframe sandbox="allow-scripts" srcdoc=...>` và đóng vai host trong giao thức:
  trả lời `ui/initialize`, chờ `ui/notifications/initialized`, gửi `tool-input` rồi `tool-result`, đổi chiều cao
  iframe theo `size-changed`. Khung bên phải trong ảnh là log các message postMessage.
- Khác spec: không có sandbox proxy hai lớp (spec yêu cầu với host là trang web), không áp CSP. Ở chế độ
  `autoflag`, iframe được thêm `allow-same-origin` để trang host bấm được nút trong iframe; chỉ để chụp ảnh.
- Dữ liệu thật hiện **không có** evidence ref nào thiếu `tool_result_consumed`, nên dòng đỏ "KHÔNG LIÊN KẾT"
  không xuất hiện trong ảnh. Việc phát hiện ref không liên kết được kiểm bằng test
  (`test_review_case_flags_unlinked_ref`).

| Ảnh | Nội dung |
| --- | --- |
| `screenshots/01_review_L3A_MOCK_022.png` | Giao trễ, 2 seller chịu trách nhiệm, 1 data conflict, timeline 19 event. |
| `screenshots/02_review_L3A_MOCK_094.png` | Giao trễ có data conflict `delivery_date` (order vs shipment). |
| `screenshots/03_review_L3A_MOCK_007.png` | `insufficient_evidence`, confidence 0.3 (badge cam), hoàn 0 BRL. |
| `screenshots/04_flagged_L3A_MOCK_013.png` | Duplicate charge, sau khi bấm "Flag case": dòng xanh "Đã đánh dấu ... NEEDS_HUMAN_REVIEW", log có `tools/call`. |
| `screenshots/05_rejected_path_traversal.png` | `case=../secrets`: server từ chối `invalid case_id`, UI hiện lỗi. |

## Tiêu chí hoàn thành và test tương ứng

| Tiêu chí | Kiểm ở đâu |
| --- | --- |
| `review_case` có `_meta.ui.resourceUri`, `flag_case` có `visibility=["app"]` | `test_list_tools_metadata` |
| `read_resource` trả HTML với MIME đúng | `test_read_resource_is_mcp_app_html` |
| Phát hiện evidence ref không có `tool_result_consumed` | `test_review_case_flags_unlinked_ref` |
| `../secrets` bị từ chối | `test_path_traversal_rejected` |
| `flag_case` idempotent, `list_flagged`, không sửa `outputs/` | `test_flag_case_idempotent_and_listed` |
| Test bằng client in-process | cả 5 test dùng `async with Client(create_server(tmp_path))` |
| Demo: duyệt 3 case, đánh dấu 1 case | `screenshots/basic-host/` 01 đến 04 (ext-apps `basic-host`); thêm `screenshots/` 01 đến 05 (host tự viết) |

## Câu hỏi thảo luận

**1. Vì sao tách server duyệt khỏi Evidence Gateway?**
Evidence Gateway là nguồn bằng chứng cho agent: nó cấp `ev_...` và giữ quyền truy cập dữ liệu gốc. Server duyệt
chỉ cần đọc kết quả đã có và ghi flag, nên tách ra để giữ quyền tối thiểu: lỗi hay lỗ hổng ở UI duyệt không thể tạo
hoặc sửa evidence. Hai bên cũng phục vụ hai đối tượng khác nhau (agent và người vận hành) và có vòng đời triển khai riêng.

**2. Khi nào nên để con người duyệt trước khi hoàn tiền?**
Khi `confidence` thấp (ví dụ dưới 0,7, hoặc `case_status = needs_investigation`), khi số tiền hoàn lớn so với một
ngưỡng hay so với giá trị đơn, hoặc khi có `data_conflicts`, nhất là conflict `UNRESOLVED_NO_POLICY` mà quyết
định nguồn dữ liệu làm đổi số tiền. Thêm một tín hiệu nữa là evidence ref không liên kết với `tool_result_consumed`
nào. Case nhỏ, confidence cao, không conflict thì có thể cho tự động.

**3. Dữ liệu nào không được phép đi qua kênh `postMessage`?**
Bí mật: nội dung `.env`, API key, token, cookie hay header xác thực. Không gửi prompt, chain-of-thought, hay dữ
liệu thô không cần để hiển thị (ví dụ `attributes` của trace, PII đầy đủ của khách). Iframe là vùng không tin cậy,
nên chỉ gửi đúng `structuredContent` tối thiểu mà UI cần; mọi thao tác ghi đều phải quay lại server qua `tools/call`
để server kiểm tra lại.
