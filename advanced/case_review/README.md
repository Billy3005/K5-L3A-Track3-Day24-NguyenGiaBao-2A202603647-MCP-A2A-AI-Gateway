# MCP Apps · Duyệt hồ sơ

Cài `python -m pip install -e ".[dev,advanced]"` trong môi trường của lab. Sau khi
`day26 run --note "final"` đã tạo output, chạy từ gốc repo:

```sh
python -m uvicorn advanced.case_review.host:app --host 127.0.0.1 --port 8031
```

Mở [host cục bộ](http://127.0.0.1:8031/). Host dùng MCP Client in-process để khám phá
metadata, đọc resource và gọi các tool. Iframe sandbox trao đổi theo JSON-RPC
`ui/initialize`, `tool-input`, `tool-result`, `tools/call` và `size-changed`.
Chọn một case để đọc khoản hoàn, trách nhiệm, xung đột và timeline. Mỗi ref cho biết
agent đã tiêu thụ evidence, hoặc hiển thị “Không liên kết”. Đánh dấu ghi vào
`review/flags.jsonl` với khóa duy nhất là cặp case và mã lý do.

Với host MCP Apps hỗ trợ stdio, cấu hình command `python` của venv và args
`["-m", "advanced.case_review.server"]`, với working directory ở gốc repo.
`list_cases` và `list_flagged` dành cho model, còn `flag_case` khai báo visibility
`["app"]`. Các tool đều có kết quả văn bản cho client.

Chạy test bằng `python -m pytest -q advanced/case_review`. Test dùng MCP Client
in-process để kiểm metadata, MIME, ref chưa liên kết, ID ngoài định dạng, mã lý do
và tính idempotent của cờ. Demo chỉ đọc output và trace của lần chạy cuối.
