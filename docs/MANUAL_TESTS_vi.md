# Kịch bản test tay — Local Portrait Studio

Tài liệu để tự kiểm tra app trên Mac. Mỗi kịch bản gồm: các bước, prompt để copy, và những gì cần
quan sát. Mục cuối liệt kê các giới hạn đã biết, để không ghi nhầm thành lỗi.

## 0. Chuẩn bị

**App và model**
- Chạy bản DMG, hoặc `./run.sh` nếu chạy từ mã nguồn.
- Trong Setup Assistant, cài **Stable Diffusion 1.5 Inpainting** (mặc định) và **portrait analysis** (0,34 GB).
- Settings → **Offline self-check** phải báo đạt hết.

**Cài đặt nên dùng khi test**
- Quality: **Balanced** (25 bước).
- Results per run: **1** (nhanh hơn).
- Model safety filter: **bật** (mặc định).
- Muốn so sánh hai lần chạy với cùng điều kiện: mở **Advanced** (cuối mục tùy chọn), tick **Fixed seed** và
  nhập `1234`. Đây cũng là seed tôi dùng khi test trên máy chủ.

**Bộ ảnh test**
- 4 ảnh thẻ đã gửi:
  - ảnh 1: tóc đen thưa ở chân tóc;
  - ảnh 2: tóc mái dày, phông trắng;
  - ảnh 3: vest + cà vạt, ảnh nhỏ 276 px;
  - ảnh 4: tóc rối, nhiều sợi bay.
- Ảnh bổ sung, càng khác nhau càng tốt:
  - một ảnh nữ tóc dài;
  - một ảnh người đeo kính;
  - một ảnh da tối màu;
  - một ảnh chụp ngoài trời (phông phức tạp);
  - một ảnh điện thoại lớn (≥ 3000 px, thử cả HEIC);
  - một ảnh không có mặt người (phong cảnh).

**Mẹo khi xem kết quả**
- **C**: chế độ so sánh trước/sau, kéo thanh chia (← →).
- **Giữ O**: xem nhanh ảnh gốc.
- **⌘+**: phóng to để soi mép tóc, tai, cổ.

---

## A. Khởi động và quyền riêng tư

1. Ngắt mạng (tắt Wi-Fi), mở app, nhập một ảnh và tạo một kết quả.
   - **Mong đợi:** mọi thứ chạy bình thường. Badge "OFFLINE GUARD · 0 BLOCKED" không tăng số.
2. Mở trang **Privacy**, đọc thông tin dữ liệu được lưu ở đâu.

## B. Nhập ảnh, khung, bảo vệ mặt

Làm với mỗi ảnh trong bộ test.

1. Nhập ảnh (⌘O hoặc kéo thả).
2. **Mong đợi về khung:** khung vuông tự canh theo mặt.
   - Ảnh phông trắng (ảnh 2) phải nhận được mặt. Trước đây app không nhận ra mặt trên ảnh này.
3. Chờ vài giây cho phần phân tích chân dung chạy xong.
   - **Mong đợi:** ô **Keep the face unchanged** được tick sẵn.
   - **Lỗi cần báo:** ô này không tick trên một ảnh có mặt người.
4. Bấm **Frame** (F), kéo và đổi cỡ khung, rồi bấm **Auto-frame** và **Max square**.
   - **Mong đợi:** ⌘Z hoàn tác được thao tác khung.
5. Với ảnh không có mặt người:
   - **Mong đợi:** app báo không thấy mặt và khung đặt giữa ảnh. Smart select → Hair/Face báo
     "No hair/face found" thay vì chọn bừa.

## C. Đổi phông nền (AI)

Smart select → **Background**, viết prompt rồi Generate (⌘↩).

Prompt (gợi ý có sẵn và tự viết):
```
a plain smooth light grey studio background, evenly lit
a softly blurred modern office interior background, warm natural light, bokeh, shallow depth of field
a softly blurred green park background in daylight, shallow depth of field
a clean plain white background, evenly lit
a plain dark blue background, evenly lit
a softly blurred city street at dusk, bokeh, shallow depth of field
```

**Kiểm tra:**
- **Mặt không đổi:** dùng Compare, giữ O. Mắt, môi, da phải giống hệt bản gốc.
- **Không có vòng sáng hay vòng mịn ôm sát đầu.** Vân của phông mới phải chạy sát tới tóc. Một vùng
  sáng rộng sau đầu (kiểu đèn studio) là lựa chọn của model, không phải lỗi.
- **Không có viền trắng** quanh tóc, vai hoặc tai. Mép tai không có viền đỏ sẫm.
- **Ảnh tóc rối (ảnh 4):** đỉnh đầu không còn mảng trắng lớn.
- **Nếu model vẽ thêm lọn "tóc ma"** ra phông: đây là giới hạn đã biết, bấm **New variation** và ghi lại
  tần suất gặp.

## D. Đổi quần áo (AI)

Smart select → **Clothing**.

Prompt:
```
a plain dark navy blue suit jacket over a plain white shirt, professional
a light blue collared dress shirt, professional, natural fabric folds
a charcoal grey business suit jacket with a light blue shirt, professional
a smart dark green merino crew-neck sweater, business casual
a black turtleneck sweater
a beige knit cardigan over a white t-shirt
```
Kiểm tra thêm giới hạn đã biết (để xác nhận):
```
a plain white dress shirt
```

**Kiểm tra:**
- **Mép áo cũ:** không còn đường viền xám của áo cũ ở vai khi áo mới hẹp hơn.
- **Cổ:** không có đường sáng mảnh ở cổ, chỗ trước đây là cổ áo sơ mi trắng (ảnh 3).
- **Mặt không đổi.**
- **Nếu bị bộ lọc an toàn chặn nhầm:** có thể hiện thông báo **"Trying another seed"**. App tự tạo lại
  tối đa 2 lần. Ghi lại số lần gặp và thời gian chờ.
- **Phần ngoài khung vuông** vẫn là áo cũ trên màn hình. Ảnh xuất chỉ lấy phần trong khung nên không sao.
  Ảnh cao (như ảnh 4) chỉ có ít vùng áo trong khung, muốn đổi áo nên nới khung (**Max square**).

## E. Đổi kiểu tóc (AI)

Smart select → **Hair**.

**Mong đợi khi chọn:** mặt vẫn được bảo vệ (vùng xanh nhạt). Ô **Keep hair unchanged** tự bỏ tick.

Prompt:
```
a neat short haircut, tidy, natural hair texture
a short textured crop haircut, natural hair texture
a classic side-parted hairstyle, neat, natural hair texture
the same hairstyle, neat and tidy, no flyaway hairs, natural hair texture
soft wavy shoulder-length hair, natural hair texture
short curly hair, natural hair texture
```

**Kiểm tra:**
- Mắt, lông mày, trán không bị vẽ lại.
- Chân tóc trông tự nhiên.
- Mép tóc giáp phông không có viền trắng.
- **Giới hạn đã biết:** nếu ảnh có tóc mái, kiểu tóc mới hầu như luôn giữ tóc mái, vì trán bên dưới được
  bảo vệ. Kiểu vuốt ngược không làm được.

## F. Chỉnh mặt mức Light (AI)

Smart select → **Face**.

**Mong đợi khi chọn:** Amount of change tự chuyển sang **Light**, và ô bảo vệ mặt tự bỏ tick.

Prompt:
```
subtle natural makeup, soft even skin
a fresh, well-rested look, soft even skin
a healthy natural glow, soft even skin, natural skin texture
```

**Kiểm tra:**
- **Vẫn là cùng một người:** dáng mắt, lông mày, mũi, môi giữ nguyên. Chỉ da/tông màu thay đổi nhẹ.
- Da không bị lấm tấm chấm như tàn nhang.

**Test cảnh báo:**
1. Đổi Amount of change sang **Strong** rồi Generate.
   - **Mong đợi:** hộp thoại "The selection covers your face" với các lựa chọn Cancel / Protect my face /
     Keep Strong / **Use a Light change**.
2. Chọn **Use a Light change**: app chạy ở mức Light.

**Giới hạn đã biết (để xác nhận):**
```
wearing thin black rectangular glasses
a soft natural smile
```
- Ở mức Light: không ra kính, miệng không cười.
- Ở mức Subtle: có kính nhưng khuôn mặt đổi rõ. Đây là lý do app không gợi ý hai prompt này.

## G. Touch-up (không dùng AI, xem trước tức thì)

Chuyển sang tab **Touch-up**.

1. Kéo từng thanh từ Off lên 100%:
   - Smooth skin;
   - Remove blemishes;
   - Even skin tone;
   - Brighten face;
   - Brighten eyes & teeth.

   **Mong đợi:**
   - Ảnh thay đổi gần như tức thì.
   - Mắt, lông mày, môi giữ độ nét.
   - Không có quầng sáng tràn ra phông.
   - "Remove blemishes" ở mức cao có thể làm mờ nốt ruồi (giới hạn đã biết).
2. Thử lần lượt 7 màu tóc, mỗi màu ở **70%** (mặc định) và **100%**:
   - Natural black, Dark brown, Chestnut, Auburn, Honey blonde, Ash grey, Burgundy.

   **Kiểm tra:**
   - Màu chỉ phủ lên tóc: da, tai, lông mày, phông không bị nhuộm.
   - Vệt bóng trong tóc mái cũng đổi màu theo (ảnh 2).
   - Mép tóc giáp phông trắng không có đường đen mảnh (ảnh 2, ảnh 4).
   - Sợi tóc bay quanh đầu được nhuộm theo (ảnh 4).

   **Giới hạn đã biết:** tóc đen → Honey/Ash ở chỗ tóc thưa lộ da (chân tóc ảnh 1, mép tóc mái) có thể
   có vệt mảnh hoặc mảng hơi hồng/cam. Các màu vừa phải (Dark brown, Chestnut, Auburn) phải sạch.
3. **Giữ O:** thấy ảnh gốc.
4. Bấm **Apply touch-up.**
   - **Mong đợi:** có phiên bản mới ghi "Instant · no AI", tiêu đề kiểu "Skin + honey blonde hair".
5. **Reset:** các thanh trở về Off.
6. Chỉnh thanh nhưng chưa Apply, rồi Export (⇧⌘E).
   - **Mong đợi:** app hỏi "Apply the touch-up first?".

## H. Phiên bản, so sánh, hoàn tác, xuất ảnh

1. Tạo 2–3 phiên bản. Bấm qua lại trong dải "Session versions". Bấm **New variation**.
   - **Mong đợi:** canvas luôn khớp với phiên bản đang chọn. New variation chạy lại từ cùng ảnh gốc.
2. Undo/Redo (⌘Z, ⇧⌘Z) sau khi tô cọ, đổi khung và Smart select.
3. Export:
   - 512 và 1024 px, cả PNG và JPEG, có tick **Remove photo metadata**.
   - Mở file đã xuất: chỉ chứa phần trong khung vuông.
   - Không cho phép ghi đè ảnh gốc.
4. Đóng app rồi mở lại: phiên làm việc (chế độ private session folder) còn đủ các phiên bản.

## I. Trường hợp biên

| Ảnh / tình huống | Cần quan sát |
|---|---|
| Ảnh nhỏ (< 300 px) | Không lỗi; kết quả hơi mềm là bình thường |
| Ảnh điện thoại lớn, HEIC | Nhập được (dùng bản sao làm việc nhỏ hơn); Touch-up vẫn mượt |
| Tóc dài, tóc sáng màu, tóc nhuộm | Smart select → Hair bao đủ tóc; đổi màu tóc không lem ra vai |
| Đeo kính | Kính được bảo vệ cùng mặt khi đổi phông/áo |
| Da tối màu | Touch-up da, Brighten không làm bệt màu; mép tóc không có viền lạ |
| Phông ngoài trời phức tạp | Đổi phông và đổi màu tóc không để lại viền phông cũ |
| Không có mặt người | Thông báo rõ ràng, không treo app |
| Không có portrait analysis (cài model mà bỏ portrait analysis, hoặc tạm đổi tên thư mục `face-parsing` trong thư mục model) | App vẫn chạy với nhận diện mặt cơ bản; Hair/Face báo "Portrait analysis needed" |
| Cancel giữa chừng (⌘.) | Dừng ở bước kế tiếp; app vẫn dùng tiếp được |

## J. Mẫu ghi kết quả

| Ảnh | Kịch bản | Prompt / thanh trượt | Seed | Thời gian | Kết quả (OK / lỗi) | Ghi chú + ảnh chụp |
|---|---|---|---|---|---|---|
| | | | | | | |

**Khi báo lỗi, gửi kèm:**
- ảnh chụp màn hình (có cả trước/sau);
- prompt;
- seed và Amount of change (xem trong phần Details của phiên bản);
- cài đặt Quality;
- chip của Mac, nếu thời gian chạy bất thường.

## Giới hạn đã biết (không phải lỗi)

- **Sơ mi trắng:** SD 1.5 không vẽ được sơ mi trắng trơn trên các ảnh test. Ra áo sọc xanh, hoặc ca rô /
  chấm bi khi loại trừ "stripes".
- **Bộ lọc an toàn chặn nhầm:** đôi khi chặn kết quả bình thường. App tự thử lại 2 lần; nếu vẫn bị chặn
  thì đổi prompt hoặc vùng chọn một chút.
- **Tóc ma:** với tóc rối, model có thể vẽ lọn tóc thừa ra phông. Dùng New variation.
- **Mức Light:** chỉ đổi chi tiết da/tông màu. Không thêm được kính, không đổi được biểu cảm.
- **Tóc mái:** kiểu tóc AI giữ lại tóc mái khi ảnh gốc có tóc mái.
- **Nhuộm màu rất sáng trên tóc đen:** chỗ tóc thưa lộ da có thể có vệt hoặc mảng hồng/cam.
- **"Plain smooth" phông:** thường ra phông xám có vân nhẹ.
- **Phần ngoài khung vuông** không được sửa (ảnh xuất chỉ lấy phần trong khung).
