# Bài nâng cao (bonus)

| Thư mục | Bài | Test | Chi tiết |
| --- | --- | --- | --- |
| [`mcp_apps/`](mcp_apps/) | 1. MCP Apps: server `case-review` + UI duyệt case | `pytest advanced/mcp_apps -q` (5 test) | [mcp_apps/README.md](mcp_apps/README.md) |
| [`ag_ui/`](ag_ui/) | 2. AG-UI: timeline điều tra + chat qua SSE | `pytest advanced/ag_ui -q` (12 test) | [ag_ui/README.md](ag_ui/README.md) |

```bash
source .venv/bin/activate
pytest advanced -q        # 17 passed; `pytest -q` mặc định chỉ chạy tests/ (65 passed)
```

Cả hai bài dùng lại `solve_case` / `outputs/` / `traces/` của bài chính và không sửa chúng. Cách chạy demo,
cách chụp màn hình và trả lời câu hỏi thảo luận nằm trong README của từng thư mục.
