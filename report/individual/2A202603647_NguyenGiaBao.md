# Báo cáo Day 26 · Track 3 · Nguyễn Gia Bảo · 2A202603647

## 0. Dự đoán trước thí nghiệm

Giữ `RetryPolicy` mặc định với tối đa 3 lần thử cho mỗi truy vấn logic. Ước lượng khoảng 450 truy vấn cho 100 case, với ít truy vấn cho hồ sơ vắng mặt và nhiều truy vấn hơn khi cần đối chiếu nguồn hoặc tra chính sách. Với xác suất tiêm lỗi độc lập `p`, số lần thử lại kỳ vọng trên một truy vấn là `p + p²`, còn xác suất hết lượt là `p³`. Các số bên dưới là dự đoán trên một lần chạy, với `fallback_cases` là số case CLI bắt được `GatewayError`.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Cơ chế |
| --- | ---: | ---: | --- |
| `fault=0` | 0 | 0 | Gateway chạy cục bộ và server không tiêm lỗi 503. |
| `fault=0.05` | 24 | 0 | Với 450 truy vấn, kỳ vọng 23,6 lần thử lại và 0,06 truy vấn hết lượt. |
| `fault=0.2` | 108 | 3–4 | Với 450 truy vấn, kỳ vọng 108 lần thử lại và 3,6 truy vấn hết lượt. Khi một case hết lượt, các truy vấn sau bước lỗi có thể không được chạy. |

Giả định endpoint cục bộ hoạt động, bộ case và phiên bản workflow giữ nguyên giữa ba điều kiện, mỗi điều kiện khởi động lại server và không thêm độ trễ. Một kết luận nghiệp vụ `insufficient_evidence` vì đơn vắng mặt vẫn là kết quả hợp lệ của workflow và nằm ngoài `fallback_cases` của CLI.
