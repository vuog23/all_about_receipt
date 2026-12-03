# Sổ hóa đơn

Ứng dụng web tiếng Việt để quét, lưu và theo dõi hóa đơn. Bạn có thể sửa thông tin trước khi lưu, xem chi tiêu theo kỳ, chia một hóa đơn với bạn bè và gửi yêu cầu chuyển tiền bằng VietQR.

- **Quét hóa đơn** từ ảnh chụp hoặc tệp JPEG, PNG, WebP và AVIF.
- **Xem chi tiêu** theo tháng hoặc toàn thời gian. Chân dung chi tiêu được làm mới sau 24 giờ cho từng tài khoản và kỳ đã chọn khi người dùng mở lại.
- **Chia hóa đơn** từ bản xem trước hoặc hóa đơn đã lưu. Người nhận mở yêu cầu trong mục **Thông báo** và xác nhận chuyển khoản trong ứng dụng ngân hàng.

## Cách chạy tại máy

### 1. Cài môi trường Python

Dùng Python 3.11 hoặc 3.12. Chạy các lệnh PowerShell sau từ thư mục gốc của dự án.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements/ocr.txt
```

### 2. Chọn chạy OCR hoặc ứng dụng web

**Chỉ nhận dạng chữ** thì có thể chạy ngay trên CPU, không cần tài khoản Supabase hay khóa API. Thay `example.jpg` bằng đường dẫn ảnh của bạn.

```powershell
.\.venv\Scripts\python.exe -m ai.ocr.receipt_scanner .\example.jpg --rows-only
```

Lần quét đầu tiên có thể tải trọng số mô hình. Bỏ `--rows-only` để xem kết quả JSON gồm các dòng chữ, độ tin cậy và khung tọa độ. Bộ quét chấp nhận ảnh tối đa 20 MiB và 32 megapixel.

**Chạy ứng dụng web** thì sao chép [.env.example](.env.example) thành `.env` nếu chưa có tệp này.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

| Biến môi trường | Cách dùng |
| --- | --- |
| `DATABASE_URL` | Chuỗi kết nối PostgreSQL qua **Session pooler** của dự án Supabase. |
| `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY` | URL và khóa công khai của cùng dự án Supabase dùng để đăng nhập. |
| `APP_ORIGIN` | Địa chỉ truy cập chính xác, ví dụ `http://localhost:8000`. |
| `OPENAI_API_KEY` | Dùng để trích xuất dữ liệu hóa đơn, đề xuất cách chia và viết chân dung chi tiêu. Khi thiếu khóa, chức năng quét vẫn có thể hiển thị phần chữ. |
| `TYPESAFE_API_KEY` | Dùng để gán danh mục chi tiêu. Khi thiếu khóa, hóa đơn có thể chưa được phân loại. |
| `RECEIPT_DRAFT_SECRET` | Khóa ký bản xem trước. Dùng cùng một giá trị ngẫu nhiên đủ mạnh cho mọi tiến trình web của một môi trường. Bản xem trước có hiệu lực 30 phút. |

Trong **SQL Editor** của Supabase, áp dụng các tệp trong [supabase/migrations](supabase/migrations) theo thứ tự tên tệp. Các migration lần lượt tạo bảng hóa đơn, cập nhật danh mục, lưu chữ trên hóa đơn, thêm tài khoản, yêu cầu chuyển tiền, bản chia và chân dung chi tiêu.

Bật đăng nhập email và mật khẩu trong Supabase Auth. Thêm `<APP_ORIGIN>/api/v1/auth/callback` vào danh sách URL chuyển hướng được phép. Nếu muốn đăng nhập Google, bật thêm nhà cung cấp Google và khai báo callback Supabase trong Google Cloud. [Cấu hình URL chuyển hướng](https://supabase.com/docs/guides/auth/redirect-urls) · [Đăng nhập Google](https://supabase.com/docs/guides/auth/social-sign-in/auth-google)

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Mở [http://localhost:8000/account](http://localhost:8000/account) và đăng nhập. Vào **Quét hóa đơn**, chọn ảnh rồi xem lại kết quả trước khi bấm **Lưu hóa đơn**. Bạn cũng có thể mở hóa đơn cũ từ **Hóa đơn gần đây** để chỉnh sửa hoặc chia tiền. Trình duyệt yêu cầu localhost hoặc HTTPS khi dùng camera.

Để gửi yêu cầu chuyển tiền, hai người cần chấp nhận kết bạn trong ứng dụng. Người gửi yêu cầu điền mã BIN ngân hàng và số tài khoản nhận tiền trong **Tài khoản**.

### Notebook và kiểm thử

Có thể mở [notebooks/ocr.ipynb](notebooks/ocr.ipynb) để xem ảnh sau tiền xử lý, khung chữ, dữ liệu đầu vào và kết quả quét. Điền `IMAGE_PATH` rồi chạy các ô theo thứ tự.

```powershell
.\.venv\Scripts\python.exe -m pip install 'notebook>=7,<8'
.\.venv\Scripts\jupyter.exe notebook notebooks\ocr.ipynb
```

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements/dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s test
.\.venv\Scripts\python.exe -m test.browser_receipt
.\.venv\Scripts\python.exe -m test.browser_bill_shares
.\.venv\Scripts\python.exe -m test.browser_accounts
```

Kiểm thử trình duyệt sử dụng Chrome đã cài, ảnh mẫu và dịch vụ mô phỏng cho AI, tài khoản và cơ sở dữ liệu. Ảnh chụp mới được lưu trong `.artifacts/browser/` và được Git bỏ qua.

## Công nghệ sử dụng

| Thành phần | Công nghệ và vai trò |
| --- | --- |
| Giao diện | HTML, CSS và JavaScript thuần. Giao diện đọc camera, hiển thị kết quả và vẽ biểu đồ chi tiêu. |
| Backend | Python, FastAPI và Uvicorn. Mã Python kiểm tra dữ liệu trả về từ AI và dùng `Decimal` để tính tiền. |
| Tài khoản và dữ liệu | Supabase Auth, PostgreSQL và Psycopg. Dữ liệu hóa đơn và bản chia được lưu theo tài khoản trong lược đồ `receipt_app`. |
| Nhận dạng ảnh | Pillow và OpenCV xử lý ảnh. PaddleOCR và PaddlePaddle chạy PP-OCRv6 trên CPU. |
| Tỷ giá và thanh toán | Frankfurter cung cấp tỷ giá tham chiếu để quy đổi sang VND. OpenCV tạo ảnh VietQR theo thông tin người nhận và số tiền. |
| Triển khai | FastAPI chạy trên Vercel. Phần nhận dạng và phân tích ảnh chạy trên một dịch vụ CPU riêng được đóng gói bằng Docker. |

Hóa đơn ngoại tệ giữ nguyên số tiền gốc và lưu thêm số tiền quy đổi nếu có đủ thông tin tiền tệ và tỷ giá. Khi chia, ứng dụng tính số tiền từng người từ các món đã được gán và phân bổ chênh lệch với tổng hóa đơn. [Frankfurter](https://frankfurter.dev/) · [Đặc tả VietQR của NAPAS](https://www.kiemtrabank.com/documents/QR_Format_T%26C_v1.5.2_EN_102022.pdf)

### Các nhóm phụ thuộc

| Tệp | Môi trường sử dụng |
| --- | --- |
| [requirements.txt](requirements.txt) | Web trên Vercel hoặc web kết nối dịch vụ OCR từ xa. Dùng OpenCV bản headless. |
| [requirements/base.txt](requirements/base.txt) | Phụ thuộc nền cho bản OCR. Giữ phiên bản dùng chung đồng bộ với `requirements.txt`, vì Vercel đọc danh sách trực tiếp từ tệp ở thư mục gốc. |
| [requirements/ocr.txt](requirements/ocr.txt) | OCR tại máy, notebook và dịch vụ CPU. |
| [requirements/dev.txt](requirements/dev.txt) | OCR cùng công cụ đo độ bao phủ và kiểm thử trình duyệt. |

Dùng môi trường ảo riêng nếu cần cài cả bản web và bản OCR, vì hai bản cài các gói OpenCV khác nhau.

## Tài sản có sẵn

| Tài sản | Vị trí và mục đích |
| --- | --- |
| Bộ biểu tượng SVG | [frontend/assets/workspace-icons.svg](frontend/assets/workspace-icons.svg) chứa biểu tượng điều hướng, hóa đơn, thông báo, mã QR và các thao tác. |
| Minh họa và kiểu giao diện | [frontend/assets](frontend/assets/) chứa CSS và mã giao diện, gồm minh họa vùng quét và biểu đồ chi tiêu. Giao diện dùng phông hệ thống như Segoe UI và emoji của thiết bị. |
| Ảnh chụp giao diện | [docs/ui-evidence](docs/ui-evidence/) lưu ảnh chụp màn hình dùng trong tài liệu kiểm thử trên máy tính và thiết bị di động. |
| Notebook và ảnh kiểm thử | [notebooks/ocr.ipynb](notebooks/ocr.ipynb) minh họa các bước đọc ảnh. [Bài kiểm thử trình duyệt](test/browser_receipt.py) tạo ảnh hóa đơn mẫu bằng Pillow. |
| Cấu hình mẫu và lược đồ dữ liệu | [.env.example](.env.example) liệt kê cấu hình cần điền. [supabase/migrations](supabase/migrations/) chứa các thay đổi lược đồ PostgreSQL. |

## Thư viện mã nguồn mở

Danh sách dưới đây gồm các phụ thuộc chính được khai báo hoặc được ứng dụng dùng trực tiếp. Giấy phép liệt kê thuộc về từng thư viện. Kho mã nguồn này chưa có tệp `LICENSE` riêng.

| Thư viện | Công dụng | Giấy phép |
| --- | --- | --- |
| FastAPI, Pydantic | Xây dựng API và kiểm tra dữ liệu | MIT |
| Starlette, Uvicorn, HTTPX, python-dotenv | ASGI, máy chủ web, yêu cầu HTTP và cấu hình môi trường | BSD-3-Clause |
| Psycopg | Kết nối PostgreSQL | LGPL-3.0-only |
| NumPy | Xử lý mảng ảnh | BSD-3-Clause |
| Pillow | Đọc ảnh và tạo ảnh kiểm thử | MIT-CMU |
| OpenCV Contrib | Tiền xử lý ảnh và tạo mã QR | Apache-2.0 cho OpenCV; xem thông báo giấy phép đi kèm gói wheel |
| PaddleOCR, PaddlePaddle | Nhận dạng chữ trên CPU | Apache-2.0 |
| Jupyter Notebook | Chạy notebook minh họa | BSD-3-Clause |
| coverage.py, Playwright | Đo độ bao phủ và kiểm thử giao diện | Apache-2.0 |

## Công cụ AI đã dùng

| Công cụ | Cách sử dụng |
| --- | --- |
| **PP-OCRv6 Medium** | Mô hình nhận dạng chữ chạy cục bộ trên CPU. Kết quả gồm các khung chữ và thứ tự đọc trên ảnh. |
| **OpenAI GPT-6 Luna** | Dùng qua Responses API để chọn thông tin từ ảnh và chữ đã đọc, gán các món cho người tham gia khi chia hóa đơn, và viết chân dung chi tiêu. Mã Python kiểm tra dữ liệu và tính số tiền phải trả. [Tài liệu mô hình](https://developers.openai.com/api/docs/models/gpt-6-luna) |
| **TypeSafe Jev** | Gán danh mục chi tiêu từ thông tin cửa hàng và món hàng. Chế độ dự phòng `legacy_jev` cũng dùng Jev để chọn trường và nhận diện tiền tệ. |
| **OpenAI Codex** | Hỗ trợ đọc mã, sửa tính năng, viết tài liệu và chạy kiểm thử trong quá trình phát triển. |
| **Groq** | Đã dùng trong thử nghiệm trích xuất trước đây. Luồng hiện tại không yêu cầu khóa Groq. [Ghi chú thử nghiệm](docs/groq-extraction-testing.md) |

Chức năng trích xuất đầy đủ có thể gửi ảnh hóa đơn và phần chữ đã đọc tới dịch vụ GPT. Khi chia tiền, dịch vụ nhận tên hiển thị của người đã chọn, danh sách món, mô tả cách chia và phần chữ trên hóa đơn đã lọc một số dòng thông tin thanh toán. Chân dung chi tiêu chỉ gửi tên các danh mục dẫn đầu và tỷ trọng của chúng. Giữ khóa API trong `.env` hoặc cấu hình máy chủ; khôi phục `IMAGE_PATH` về chuỗi rỗng và xóa kết quả chạy notebook trước khi đưa tệp lên GitHub.

## Triển khai web trên Vercel

Vercel dùng [Container Runtime](https://vercel.com/docs/functions/runtimes/container) để chạy FastAPI và PaddleOCR trong cùng một container. [Dockerfile.vercel](Dockerfile.vercel) tải mô hình khi build và chứa các thư viện hệ thống cần thiết. Tiến trình nạp mô hình khi quét lần đầu.

1. Trong Vercel, chọn framework **Container** và bật **Fluid Compute**. Đặt `PORT=8000`, `APP_ORIGIN` theo tên miền HTTPS của ứng dụng, `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `RECEIPT_DRAFT_SECRET`, `OPENAI_API_KEY` và `TYPESAFE_API_KEY`. Thêm URL callback tương ứng trong Supabase. Dùng cùng một giá trị `RECEIPT_DRAFT_SECRET` cho mọi phiên bản chạy trong cùng môi trường.
   Nếu Vercel yêu cầu bật Large Functions cho dự án hiện có, đặt `VERCEL_SUPPORT_LARGE_FUNCTIONS=1` cho môi trường đang triển khai. [Large Functions](https://vercel.com/changelog/vercel-functions-can-now-be-up-to-5-gb-in-package-size)
2. Triển khai bản Preview và thử đăng nhập, quét một hóa đơn và chia tiền trước khi triển khai Production. Bản Vercel giới hạn ảnh tải lên ở mức 4.000.000 byte. Trình duyệt thử nén ảnh JPEG khi ảnh vượt ngưỡng. Mỗi tiến trình xử lý một yêu cầu quét tại một thời điểm. [Giới hạn Vercel Functions](https://vercel.com/docs/functions/limitations)
3. Kiểm thử bản container trên Docker nếu cần. Dùng một tệp cấu hình môi trường thử nghiệm chứa các biến ở trên.

   ```powershell
   docker build --platform linux/amd64 -f Dockerfile.vercel -t receipt-vercel .
   docker run --rm -p 8000:8000 --env-file .env receipt-vercel
   ```

Nếu triển khai dịch vụ OCR riêng cho môi trường khác, dùng [Dockerfile.ocr](Dockerfile.ocr) trên cổng `8001` và đường dẫn kiểm tra `/health`. Đặt `RECEIPT_WORKER_URL` trên bản web, dùng cùng `RECEIPT_WORKER_TOKEN` ở hai phía và cấu hình các khóa API trên dịch vụ OCR.

## Cấu trúc thư mục

| Thư mục | Nội dung |
| --- | --- |
| [ai/](ai/) | OCR, trích xuất trường, phân loại, gán món khi chia và viết chân dung chi tiêu |
| [backend/](backend/) | API, đăng nhập, truy cập dữ liệu và dịch vụ OCR |
| [frontend/](frontend/) | Các trang web, JavaScript, CSS và biểu tượng |
| [supabase/](supabase/) | Migration PostgreSQL |
| [notebooks/](notebooks/) | Notebook minh họa |
| [test/](test/) và [docs/](docs/) | Kiểm thử và tài liệu xác minh |
