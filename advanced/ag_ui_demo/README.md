# AG-UI · Điều tra trực tiếp

Cài `python -m pip install -e ".[dev,advanced]"` trong môi trường của lab.
Dựng dữ liệu theo README gốc, rồi chạy hai lệnh ở hai terminal:

```sh
day26 mock-server --fault-rate 0.05 --audit mock-data/agui-demo-audit.jsonl
python -m uvicorn advanced.ag_ui_demo.server:app --host 127.0.0.1 --port 8032
```

Mở [giao diện điều tra](http://127.0.0.1:8032/). Chọn hồ sơ, chạy điều tra rồi hỏi
“Hoàn bao nhiêu?”, “Ai chịu trách nhiệm?” hoặc “Bằng chứng nào?”. Ở mức lỗi 0,05, có
thể cần chạy vài hồ sơ để thấy hàng thử lại được tô màu. Chat lấy dữ liệu từ output
cùng thread và giữ tối đa 100 thread trong bộ nhớ tiến trình.

Backend dùng `RunAgentInput`, bọc gateway và trace của workflow, rồi stream SSE bằng
`EventEncoder`. Frontend dùng `fetch` để đọc các frame và áp JSON Patch lên timeline,
số lần thử lại, trạng thái và output. Lỗi chốt stream bằng `RUN_ERROR`. Trace demo nằm
ở `traces/agui-trace.jsonl`, tách khỏi bộ nộp chính thức.

Chạy test bằng `python -m pytest -q advanced/ag_ui_demo`. Mock MCP in-process tiêm lỗi
có seed cố định để kiểm thứ tự lifecycle, thử lại, state patch, chat theo thread và
kết thúc stream khi solver lỗi.
