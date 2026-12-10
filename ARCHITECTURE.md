# Architecture Record · Day 26 · Track 3

## 1. Tổng quan

```mermaid
flowchart LR
    CLI["day26 run"] --> C["Coordinator"]
    C --> S["Order · Payment · Shipment · Refund · Policy"]
    S --> G["ResilientGateway"]
    G --> M["MCP Evidence Gateway"]
    M --> G --> S
    S --> V["Verifier"]
    V --> O["Output JSON"]
    C & S & V --> T["Trace JSONL"]
    O & T --> P["day26 package / verify"]
```

CLI duyệt lần lượt 100 case. Mỗi lần gọi `solve_case` tạo một phiên điều tra riêng, dùng
`referenced_order_ids` làm phạm vi và đọc lời khiếu nại để chọn hướng tra cứu. Kết luận do
dữ liệu MCP và luật nghiệp vụ quyết định. Trace và output được đối chiếu với audit khi đóng gói.

## 2. Quyền và trách nhiệm của agent

| Actor | Dữ liệu đầu vào | Tool được gọi | Điều kiện handoff |
| --- | --- | --- | --- |
| Coordinator | Case và trạng thái đơn MCP | Không | Giao nhiệm vụ theo tình trạng đơn và chủ đề lời khai |
| Order agent | ID đơn trong case, seller ID lấy từ item | `get_order`, `get_order_items`, `get_seller` | Có bản ghi, xác nhận vắng mặt hoặc lỗi |
| Payment agent | ID đơn đã xác nhận, tiền hàng và phí vận chuyển khi cần | `get_payments` | Lấy capture để kiểm authorization, số thực thu và khoản chênh |
| Shipment agent | ID đơn, ngày hẹn và hạn bàn giao | `get_shipment` | Có tracking, xác nhận vắng mặt hoặc lỗi |
| Refund agent | ID đơn và thời điểm tiếp nhận case | `get_refunds` | Có trạng thái refund, trả danh sách rỗng hoặc báo lỗi |
| Policy agent | Topic suy ra từ nhánh nghiệp vụ | `get_policy` | Trả quy tắc áp dụng và ghi `policy_decided` khi có quyết định |
| Verifier | Output nháp và danh mục evidence theo case | Không | Ghi `PASS` hoặc mã lý do hạ cấp |

## 3. Giao tiếp giữa các agent

Mỗi tác vụ mang `case_id`, actor nhận, mã nhiệm vụ và đúng một ID hoặc topic theo chữ ký MCP.
Handoff mang ref của phản hồi đã nhận và mã kết quả. Coordinator xác minh đơn trước, sau đó
chuyển sang refund đối với đơn đóng, shipment với khiếu nại giao hàng, hoặc payment với khiếu
nại thanh toán. Order agent có thể bổ sung item để kiểm tổng tiền, xác định phí vận chuyển hoặc
gắn seller với đơn. Các bước đi một chiều. Timeout và retry thuộc gateway.

## 4. Vòng đời evidence

`EvidenceGateway` kiểm JSON Schema của phản hồi MCP. Workflow kiểm domain và ID/topic trả về
khớp yêu cầu, rồi ghi `tool_result_consumed` bởi đúng agent. Mỗi nhánh chọn refs hỗ trợ kết luận
và phương án hoàn tiền. Các bước kiểm tra bổ sung như xác nhận chưa có refund cũng xuất hiện
trong trace. `found=false` là kết quả MCP hợp lệ và được trích dẫn khi bản ghi vắng mặt. ID order,
item, seller, shipment, payment và refund được lấy từ evidence đã nhận trong case. CLI giải phóng
cache sau mỗi case.

Workflow mã hóa các luật nghiệp vụ của bộ Olist v2. Policy agent truy xuất và kiểm các trường
cần thiết của chính sách tương ứng trước khi áp dụng luật. Output và trace của tập lab ghi
nhận luật được sử dụng cho các case hoàn tiền, SLA và xung đột nguồn.

## 5. Xử lý lỗi và xung đột

| Tình huống | Xử lý | Dấu vết |
| --- | --- | --- |
| Timeout, lỗi kết nối, 503 hoặc 429 | Gateway thử tối đa 3 lần tổng cộng, exponential backoff có jitter. Hết lượt, CLI trả `insufficient_evidence` | `TOOL_UNAVAILABLE` rồi `FALLBACK_TOOL_TRANSIENT` |
| Entity vắng mặt | Nếu MCP trả `found=false`, trích ref xác nhận vắng mặt ở bước hạ cấp. Gateway không thử lại lỗi not found | `ENTITY_NOT_FOUND` hoặc `FALLBACK_TOOL_NOT_FOUND` |
| Phản hồi sai contract hoặc sai scope | Gateway từ chối envelope sai. Workflow hạ cấp khi nội dung sai domain/ID hoặc thiếu dữ kiện bắt buộc | `FALLBACK_TOOL_INVALID_RESPONSE` hoặc mã lỗi dữ liệu |
| Ngày giao của order khác shipment | Tra `data_sources`, dùng tracking của carrier và ghi hai nguồn, trường xung đột, nguồn được chọn cùng mã xử lý | `get_policy` và `data_conflicts` |
| Thiếu seller ở đơn hết hàng | Đơn có trạng thái unavailable và tiền đã capture vẫn đủ để áp dụng luật hoàn tiền đầy đủ. Nền tảng phụ trách xử lý hoàn tiền nếu danh sách item rỗng | Ref order, item, payment và policy |
| Kiểm tra output nháp thất bại | Chuyển sang `needs_investigation`, confidence 0,2 và hoàn 0 BRL | `VERIFICATION_REJECTED` |

## 6. Bất biến trước finalize

- Mỗi ref phải thuộc phản hồi MCP do phiên điều tra hiện tại đã nhận. Mỗi entity và mỗi đích
  hoàn tiền phải xuất hiện trong evidence cùng case. Seller chịu trách nhiệm phải có trong
  tập seller của output.
- Mọi phép cộng/trừ dùng centavo nguyên, làm tròn `ROUND_HALF_UP` khi đưa số vào phép tính.
  Tổng các dòng bằng `recommended_refund_brl`. Hoàn tiền chỉ xuất hiện khi cần xử lý và có hành động.
- Chỉ kết luận trùng thu khi có cùng authorization và số tiền. Thanh toán nhiều phần hợp lệ
  khi tổng capture bằng tổng giá item và phí. Đơn hủy/hết hàng có refund sẵn được xử lý theo
  trạng thái refund trước khi cân nhắc tạo lần hoàn tiền mới.
- Ngày giao so theo ngày lịch. Nếu khách vừa báo chưa nhận vừa nêu giao trễ, ngày tracking
  đáng tin cậy vẫn được đối chiếu với ngày hẹn để quyết định bồi hoàn phí. Nếu giao trễ, thời
  điểm bàn giao được so với hạn muộn nhất của các item. Khi có xung đột nguồn đã giải quyết,
  confidence dùng 0,95. Thiếu evidence trả confidence 0,2 và 0 BRL.
- CLI kiểm JSON Schema và case ID trước khi ghi output. `day26 verify` kiểm nguồn ref và sự
  khớp của ZIP với lần chạy cuối.

## 7. Tái lập

Số đo và ZIP được tạo trên Windows với Python 3.13, MCP SDK 2.3.0, HTTPX2 2.18.1
và jsonschema 4.26.0 trong `.venv`. Suite starter và bonus chạy trên Ubuntu WSL với Python
3.12 và `PYTHONUTF8=1`. Cả hai môi trường cài theo extras khai báo trong `pyproject.toml`.
Workflow dùng luật nghiệp vụ xác định, không cần LLM. CLI xử lý tuần tự và giới hạn mỗi lần
chờ tool ở 60 giây. Mock server qua CLI sinh seed ngẫu nhiên cho mỗi tiến trình.
`day26 simulate` dùng kịch bản lỗi cố định.

Dựng dữ liệu bằng `day26 build-world --olist data/olist` sau khi tải bộ case v2 và Olist.
Dùng `day26 validate-inputs`, `day26 mcp-tools` và ba lần khởi động lại `day26 mock-server
--fault-rate F` với các giá trị 0, 0,05 và 0,2. Chạy `day26 run --note "fault=F"` cho từng mức,
rồi chạy `day26 simulate`. Lần cuối dùng server không tiêm lỗi và
`day26 run --note "final"`, sau đó `day26 validate`, `day26 package` và `day26 verify --mssv 2A202603647`.
