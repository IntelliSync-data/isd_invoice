# isd_invoice: Hóa đơn điện tử Hoadon30s

Module này gửi **hóa đơn bán hàng** của Odoo 18 (Kế toán / Hóa đơn) lên **Hoadon30s** của PA Việt Nam và ký hóa đơn ngay trong Odoo. Nó **không tạo menu mới**: mọi thứ nằm trên form hóa đơn có sẵn và trong Cài đặt của Hóa đơn.

API dùng theo tài liệu chính thức của PA: https://cpanel.hoadon30s.vn/paapi_document/invoice30s/

## 1. Chuẩn bị bên Hoadon30s

1. Đăng nhập trang quản trị Hoadon30s, mở menu **API Key** và lấy **Client ID** và **Client Secret**. Nếu chưa có menu này thì nhờ PA Việt Nam bật API cho tài khoản.
2. Phải có ít nhất một **ký hiệu hóa đơn GTGT** đang sử dụng, ví dụ `1C25TAA`.
3. Muốn bấm **Ký hóa đơn** trong Odoo thì tài khoản Hoadon30s phải đang dùng **ký số từ xa (HSM / chữ ký số cloud)**.
   - Nếu chỉ dùng **USB token** thì Odoo vẫn gửi hóa đơn lên được, nhưng bước ký phải làm trên web Hoadon30s.
   - Ký xong trên web thì quay lại Odoo bấm **Cập nhật trạng thái**.

## 2. Cấu hình trong Odoo

Vào **Kế toán (hoặc Hóa đơn) → Cấu hình → Cài đặt**, kéo xuống mục **Hóa đơn điện tử Hoadon30s**:

| Ô | Điền gì |
|---|---|
| Hóa đơn điện tử Hoadon30s | Tick để bật |
| Client ID / Client Secret | Lấy từ menu API Key của Hoadon30s |
| Ký hiệu hóa đơn | Ví dụ `1C25TAA`. Để trống nếu chỉ có một mẫu GTGT đang kích hoạt |
| Hình thức thanh toán | Giá trị mặc định cho mỗi hóa đơn; sửa được trên từng hóa đơn |
| URL | Để nguyên `https://cpanel.hoadon30s.vn` |
| Scope | Để nguyên `create-invoice cancel-invoice invoice-lookup` |
| Nhiều dòng thuế trên một hóa đơn | Chỉ tick khi ký hiệu là mẫu **nhiều dòng thuế** |
| Gửi khi xác nhận | Tự gửi lên Hoadon30s lúc bấm Xác nhận hóa đơn |
| Ký luôn khi gửi | Gửi xong thì ký luôn (cần ký số từ xa) |

Điền xong thì bấm **Kiểm tra kết nối**:
- Đúng thì Odoo hiện danh sách ký hiệu bên Hoadon30s, kèm loại một dòng thuế hay nhiều dòng thuế, đang dùng hay chưa.
- Đúng rồi thì bấm **Lưu**.

### Thuế suất
Mỗi thuế bán hàng (**Kế toán → Cấu hình → Thuế**) có thêm ô **Thuế suất Hoadon30s**:
- **Theo % thuế** (mặc định): thuế 0%, 5%, 8% hoặc 10% gửi đúng mức đó. Các % khác gửi thành "Thuế suất khác".
- Thuế dùng cho hàng **không chịu thuế** thì chọn **KCT**. Thuế dùng cho hàng **không kê khai nộp thuế** thì chọn **KKKNT**.
- Dòng hàng **không có thuế** sẽ gửi thành **KCT**.

## 3. Dùng hằng ngày

1. Tạo hóa đơn bán hàng như bình thường và bấm **Xác nhận**.
2. Trên đầu form có các nút:
   - **Gửi lên Hoadon30s**: đẩy hóa đơn lên nhưng chưa ký. Lên web Hoadon30s xem trước được.
   - **Ký hóa đơn**: ký và gửi cơ quan thuế. Nếu hóa đơn chưa gửi thì nút này gửi và ký một lần luôn.
   - **Cập nhật lên Hoadon30s**: hiện khi hóa đơn đã gửi mà chưa ký. Muốn sửa thì bấm **Đặt lại về nháp**, sửa, **Xác nhận** lại, rồi bấm nút này.
   - **Hủy trên Hoadon30s**: hiện khi hóa đơn đã ký. Nhập lý do, ngày hủy, và chọn có gửi email báo khách hay không.
3. Tab **Hóa đơn điện tử** trên form hóa đơn cho biết:
   - trạng thái, số hóa đơn, ký hiệu, mã CQT, mã tra cứu, trang tra cứu
   - nút **Cập nhật trạng thái**, **Xem hóa đơn**, **Tải PDF**, **Xóa trên Hoadon30s** (chỉ khi chưa ký)
   - nếu Hoadon30s báo lỗi thì lỗi hiện ở đầu tab này, kèm tên trường bị sai
4. Danh sách hóa đơn có thêm cột **Hóa đơn điện tử**. Ô tìm kiếm có bộ lọc **Hóa đơn điện tử chưa ký**.

### Trạng thái
| Trạng thái | Nghĩa |
|---|---|
| Chưa gửi | Chưa có trên Hoadon30s |
| Đã gửi, chưa ký | Đã có trên Hoadon30s, còn sửa hoặc xóa được |
| Đã ký | Đã ký số |
| Đã gửi CQT | Đã gửi cơ quan thuế, đang chờ |
| Đã cấp mã | Cơ quan thuế đã cấp mã. Xong |
| Không đủ điều kiện cấp mã | Cơ quan thuế từ chối; xem lý do trên Hoadon30s |
| Bị thay thế / Bị điều chỉnh / Đã hủy | Đã xử lý trên Hoadon30s |

**Khóa sửa:** khi hóa đơn đã ký thì Odoo **không cho Đặt lại về nháp hay Hủy** nữa. Muốn sửa phải hủy trên Hoadon30s trước, hoặc lập hóa đơn thay thế hay điều chỉnh trên web Hoadon30s.

## 4. Giới hạn của bản này

- Chỉ gửi **hóa đơn bán hàng** (out_invoice), loại **hóa đơn GTGT**, tiền **VND hoặc USD**.
- **Credit note** (hóa đơn hoàn tiền), hóa đơn **thay thế** và hóa đơn **điều chỉnh** thì làm trên web Hoadon30s.
- Dòng tiêu đề (section) và dòng ghi chú không được gửi.
- Dòng có giá âm được gửi thành dòng **chiết khấu**. Chiết khấu % trên từng dòng được gửi kèm dòng đó.
- Mỗi dòng hàng chỉ được có **một thuế**.
- Hóa đơn có nhiều mức thuế cần ký hiệu loại **nhiều dòng thuế**.
- Nên thử trước với vài hóa đơn nháp: gửi lên, xem trên web Hoadon30s, rồi xóa. Sau đó mới bật **Gửi khi xác nhận** và **Ký luôn khi gửi**.
