# Báo cáo Day 26 · Track 3 · Nguyễn Gia Bảo · 2A202603647

Tên fork theo mẫu nộp bài là `K5-L3-Track3-DAY26-NguyenGiaBao-2A202603647`.

## 0. Dự đoán trước thí nghiệm

Giữ `RetryPolicy` mặc định với tối đa 3 lần thử cho mỗi truy vấn logic. Ước lượng khoảng 450 truy vấn cho 100 case, với ít truy vấn cho hồ sơ vắng mặt và nhiều truy vấn hơn khi cần đối chiếu nguồn hoặc tra chính sách. Với xác suất tiêm lỗi độc lập `p`, số lần thử lại kỳ vọng trên một truy vấn là `p + p²`, còn xác suất hết lượt là `p³`. Các số bên dưới là dự đoán trên một lần chạy, với `fallback_cases` là số case CLI bắt được `GatewayError`.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Cơ chế |
| --- | ---: | ---: | --- |
| `fault=0` | 0 | 0 | Gateway chạy cục bộ và server không tiêm lỗi 503. |
| `fault=0.05` | 24 | 0 | Với 450 truy vấn, kỳ vọng 23,6 lần thử lại và 0,06 truy vấn hết lượt. |
| `fault=0.2` | 108 | 3–4 | Với 450 truy vấn, kỳ vọng 108 lần thử lại và 3,6 truy vấn hết lượt. Khi một case hết lượt, các truy vấn sau bước lỗi có thể không được chạy. |

Giả định endpoint cục bộ hoạt động, bộ case và phiên bản workflow giữ nguyên giữa ba điều kiện, mỗi điều kiện khởi động lại server và không thêm độ trễ. Một kết luận nghiệp vụ `insufficient_evidence` vì đơn vắng mặt vẫn là kết quả hợp lệ của workflow và nằm ngoài `fallback_cases` của CLI.


Commit dự đoán là `9585a9a`, ngày 10/12/2026 lúc 19:01:57 (UTC+7). Lượt preflight bắt đầu
sau đó và được ghi lúc 19:05:26. Trong đợt đo ban đầu, tại `fault=0` và `fault=0.05`, dự đoán số case fallback
khớp kết quả (0 case). Tại `fault=0.05`, đo được 28 lần thử lại so với dự đoán 24. Tại
`fault=0.2`, đo được 79 lần thử lại và 1 fallback so với dự đoán 108 lần và 3–4 fallback.
Số truy vấn thực tế ở ba điều kiện là 352 so với 450 giả định. Với 352 truy vấn ở
`fault=0.2`, mô hình dự đoán 84,48 lần thử lại và 2,82 truy vấn hết lượt. Sai lệch còn
lại phù hợp với việc mỗi mức chỉ chạy một lần trên mẫu lỗi ngẫu nhiên.

## 1. Thí nghiệm độ bền

Bảng lấy từ [`results/runs.csv`](../../results/runs.csv). Mỗi đợt dùng cùng mã workflow,
100 case, MCP chạy loopback và không tiêm thêm độ trễ. Server được khởi động lại giữa
các mức lỗi. Hash phân biệt đợt gốc và đợt rà soát.

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `fault=0` | `e02c9251bd96` | 352 | 352 | 0 | 0 | 0 |
| `fault=0.05` | `e02c9251bd96` | 352 | 380 | 28 | 0 | 0 |
| `fault=0.2` | `e02c9251bd96` | 352 | 431 | 79 | 1 | 1 |
| `final` | `e02c9251bd96` | 352 | 352 | 0 | 0 | 0 |
| `review fault=0` | `c6c82f293462` | 352 | 352 | 0 | 0 | 0 |
| `review fault=0.05` | `c6c82f293462` | 352 | 367 | 15 | 0 | 0 |
| `review fault=0.2` | `c6c82f293462` | 345 | 436 | 91 | 4 | 4 |
| `final` | `c6c82f293462` | 352 | 352 | 0 | 0 | 0 |

- Ở đợt gốc với `fault=0.05`, retry xử lý được toàn bộ lỗi tiêm quan sát được. 28 lần thử lại
  đưa `server_calls` lên 380 trên 352 truy vấn logic, không có truy vấn hết lượt.
- Ở đợt gốc với `fault=0.2`, có 431 lần gọi server trên 352 truy vấn logic. Chênh 79 lần đúng
  bằng số retry, vì luồng này có 0 cache hit và 0 in-flight join. Một truy vấn hết cả
  3 lần thử.
- Ở đợt gốc với `fault=0.2`, `get_order_items` của `L3A_MOCK_026` nhận 503 ở cả 3 lần
  thử. CLI trả `insufficient_evidence`, confidence 0,2 và 0 BRL. Lượt `final` có đủ
  dữ liệu đối soát nên trả `valid_split_payment`, confidence 0,98 và 0 BRL.
- `preflight fault=0` là lượt kiểm tra schema và phân bố kết luận trước khi đo đủ ba
  mức, có 352 truy vấn và 0 fallback.
- Đo lại sau khi bổ sung test tái hiện tình huống khách vừa báo chưa nhận hàng vừa
  nêu giao trễ. Ở `review fault=0.05`, 15 lần thử lại giúp 100 case hoàn tất
  với 0 fallback. Ở `review fault=0.2`, chênh lệch 91 giữa 436 lần gọi server và
  345 truy vấn logic đúng bằng số retry. Bốn case hết lượt và chuyển
  `insufficient_evidence` là `L3A_MOCK_049` (`get_order`), `L3A_MOCK_053`
  (`get_policy`), `L3A_MOCK_069` (`get_payments`) và `L3A_MOCK_076` (`get_policy`).
  Việc dừng bốn case bỏ qua 7 truy vấn so với 352 truy vấn ở `review fault=0`.
- Lượt `final` của hash `c6c82f293462` chạy với fault 0 và có 0 fallback.
  Đối chiếu hai lượt `final` cho thấy 100/100 output trùng khớp về kết luận,
  entity, confidence và phương án xử lý. Evidence ref được cấp mới cho lần chạy
  này và nằm trong [ZIP nộp bài](../../submission/submission.zip).

## 2. Naive và resilient trong `day26 simulate`

| Kịch bản | Naive | Calls | Resilient | Calls | Retry | Dedup | LLM |
| --- | --- | ---: | --- | ---: | ---: | ---: | --- |
| `happy_path` | OK | 4 | OK | 4 | 0 | 0 | — |
| `transient_timeout` | CRASH | 2 | OK | 3 | 1 | 0 | — |
| `server_503_twice` | CRASH | 1 | OK | 4 | 2 | 0 | — |
| `hung_call` | OK | 2 | OK | 3 | 1 | 0 | — |
| `full_outage` | CRASH | 2 | FALLBACK | 4 | 2 | 0 | — |
| `not_found` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | — |
| `bad_response` | CRASH | 2 | FALLBACK | 2 | 0 | 0 | — |
| `duplicate_calls` | OK | 5 | OK | 2 | 0 | 3 | — |
| `llm_primary_down` | CRASH | 1 | OK | 1 | 0 | 0 | secondary |
| `llm_bad_json` | CRASH | 1 | OK | 1 | 0 | 0 | secondary |
| `llm_all_down` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | rule_fallback |

Trong `server_503_twice`, naive dừng ở lần gọi đầu tiên. Resilient phân loại 503 là
`transient` và thử lại có backoff 2 lần, rồi hoàn tất sau 4 lần gọi. Trong
`duplicate_calls`, khóa dựa vào case, tool và arguments giúp resilient giảm từ 5
lần gọi của naive xuống 2 lần, với 3 lượt được khử trùng. Các hàng LLM là kịch bản
offline của `simulate`, còn workflow chính dùng luật nghiệp vụ.

## 3. Phân tích ba case từ lượt `final`

### 3.1. `L3A_MOCK_007` · Thiếu hồ sơ đơn

Khách nói đã thanh toán nhưng không nhận được phản hồi. Order agent gọi `get_order`
và nhận `found=false` từ `ev_MOCK_n618LsyWvT43LJMKq7jRmhpL14IPZN-j`. Phản hồi
xác nhận rằng gateway chưa có hồ sơ cho ID trong case, nên không thể đối chiếu
khoản thu. Verifier ghi `ORDER_NOT_FOUND`. Output là `insufficient_evidence`,
`needs_investigation`, confidence 0,20 và 0 BRL.

### 3.2. `L3A_MOCK_021` · Ngày giao lệch giữa order và tracking

Khách nói hàng đến trễ 22 ngày. Order agent ghi nhận ngày hẹn 18/12/2017 và
ngày giao 08/01/2018 qua `ev_MOCK_bxn8ETM5hhFuRU6XNypPMtovnd6b-Xci`. Shipment
agent đọc tracking ngày giao 09/01/2018 qua `ev_MOCK_UHO1Srd7z3eS1ttZfzZBeOhKpRF5WGB8`.
Policy agent tra `data_sources` qua `ev_MOCK_JZzoyleQ6rNOkBJPjyN7WLlcDEm2tf4n`,
chọn shipment và lưu hai nguồn ở `data_conflicts`.

Seller bàn giao cho Loggi lúc 18:59:01 ngày 29/11/2017, trước hạn item 03:31:44 ngày
04/12/2017. Item evidence `ev_MOCK_UqhPVp15OItXvD6vqVZWWiMkjh59J6ZP` xác nhận hạn
bàn giao và phí 14,10 BRL. Chính sách giao trễ
`ev_MOCK_Qhf5n6VnxxDUwdep7l-yX4OP9ju812xK` quy trách nhiệm cho logistics khi seller
bàn giao đúng hạn và bồi hoàn phí vận chuyển. Output là `late_delivery_logistics`,
confidence 0,95, hoàn 14,10 BRL.

### 3.3. `L3A_MOCK_005` · Xác định được khoản hoàn, còn thiếu bằng chứng về seller

Khách nói đã bị thu tiền cho mặt hàng hết tồn kho. Order agent lấy trạng thái
`unavailable` qua `ev_MOCK_dq0DK9GuClezhVxqDSGk2dnX3STq1mAM`. Payment agent
xác nhận đã capture 245,66 BRL qua `ev_MOCK_0T6y7q-n1uNMul6r04w0ktroQwNm6LIi`.
Policy agent áp dụng luật hoàn toàn bộ tiền đã thu cho đơn không khả dụng qua
`ev_MOCK_aVe4yeWB_yTB8Q6thnnZYRp1FFwZMpW9`. Workflow trả `unavailable_order_paid`,
confidence 0,98 cho kết luận chính, với một dòng hoàn 245,66 BRL.

Điểm chưa chắc chắn là bên gây ra tình trạng hết hàng. Order agent gọi
`get_order_items` và nhận danh sách rỗng qua `ev_MOCK_TgIhhTds-bY3ATqKzNox-bE9p5x1cVul`.
Chưa có item gắn với seller nên workflow gán nền tảng phụ trách xử lý khoản hoàn.
Để xác định bên chịu trách nhiệm cho tình trạng hết hàng, cần lấy bản ghi item và
seller thuộc phạm vi đơn qua MCP rồi đối chiếu với lý do đơn không khả dụng.

## 4. Giới hạn của mô phỏng

| Phần mô phỏng | Hệ quả đối với kết luận |
| --- | --- |
| Olist 2016–2018, có thêm tình huống hoàn tiền, thu trùng, thu thừa và xung đột nguồn | Tần suất các loại vấn đề trong 100 case do bài lab chọn, nên không dùng để ước lượng tần suất lỗi thanh toán trên sàn đang vận hành. |
| Lời khiếu nại sinh từ mẫu câu tiếng Anh | Hiệu quả định tuyến theo từ khóa chỉ được đo với văn bản có mẫu. Lời khách thật có thể đổi ngôn ngữ, bỏ ID hoặc gộp nhiều đơn. |
| Gateway loopback, lỗi 503 tiêm ngẫu nhiên | Số retry và fallback phản ánh 3 điều kiện thử trên một máy. Mất kết nối kéo dài hoặc lỗi tương quan giữa dịch vụ có thể làm nhiều case hết lượt cùng lúc. |
| Scorer so với đáp án được giữ riêng | Schema và provenance kiểm được tại chỗ. Các số đo trong bài không xác nhận điểm semantic và không thay cho đánh giá của nhân viên xử lý khiếu nại. |

## 5. Ghi nhận hỗ trợ

Dùng OpenAI Codex để đọc đề và rubric, triển khai workflow và hai bonus, kiểm thử
100 case qua MCP, đọc số đo, soạn báo cáo và chụp demo local. Subagent GPT-6.1 Sol
rà soát độc lập theo rubric công khai, chỉ ra trường hợp lời khiếu nại gộp và góp ý
cách trình bày giới hạn của evidence. Tài liệu đã dùng gồm
[đề](../../README.md), [hướng dẫn nghiệp vụ](../../docs/GUIDE.md),
[MCP Apps](https://github.com/modelcontextprotocol/ext-apps) và
[AG-UI](https://docs.ag-ui.com/). Không có trao đổi với học viên khác trong quá trình làm bài.

Commit bản nộp là commit chứa báo cáo, ZIP và các mô-đun bonus. Có thể lấy mã bằng
`git log -1 --format=%h -- submission/submission.zip` sau khi tạo commit nộp.


## 6. Bonus

### MCP Apps

Server `case-review` cung cấp timeline và liên kết evidence theo agent. Trong host
cục bộ, đã duyệt `L3A_MOCK_007`, `L3A_MOCK_026` và `L3A_MOCK_021`, rồi đánh dấu case
021 với mã `CHECK_SOURCE_CONFLICT`. Lượt demo sau rà soát mở lại các case và xác nhận
cờ 021 đã tồn tại. Test in-process kiểm metadata, MIME, ref chưa
liên kết, ID sai định dạng, mã lý do và thao tác đánh dấu lặp. [Cách chạy](../../advanced/case_review/README.md).

![MCP Apps hiển thị khoản hoàn 14,10 BRL, hai nguồn ngày giao và cờ duyệt của case 021](../../advanced/case_review/demo.png)

### AG-UI

Với gateway ở `fault=0.05`, demo case `L3A_MOCK_022` hoàn tất với 21 sự kiện trên
timeline, gồm 1 lần thử lại `get_order`. Chat trả lời “Hoàn bao nhiêu?” bằng khoản
32,65 BRL từ output cùng thread. Test kiểm thứ tự stream, áp JSON Patch, hỏi tiếp từ
output và kết thúc bằng `RUN_ERROR` khi solver lỗi. [Cách chạy](../../advanced/ag_ui_demo/README.md).

![AG-UI ghi một lần thử lại get_order, hoàn tất điều tra và trả lời 32,65 BRL trong chat](../../advanced/ag_ui_demo/demo.png)

## 7. Kiểm tra trước khi nộp

`day26 verify --mssv 2A202603647` đạt 9/9 mục, với 100 output, 1.538 sự kiện trace
và 352 ref khớp audit của key cá nhân. Suite starter và bonus đạt 69/69 trên
Python 3.12, Ubuntu WSL, với UTF-8 bật. Trên Windows, một test starter so khớp
chuỗi đường dẫn POSIX với đường dẫn dùng dấu gạch chéo ngược, nên dùng kết quả
suite WSL để xác minh toàn bộ test theo cùng tệp nguồn.
