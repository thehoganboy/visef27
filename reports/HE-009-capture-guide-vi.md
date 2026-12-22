# HE-009 — Hướng dẫn thu pilot cho CTO

Chỉ chụp vật tĩnh trên tripod, có người sáng mắt vận hành. Chưa có dữ liệu/độ chính xác trên điện thoại thực. Không thử đi bộ hoặc hướng dẫn người khiếm thị. B0 và projection PCHIP vẫn UNVERIFIED; bộ công cụ không phê duyệt model/calibration hay đường đi an toàn.

## Chuẩn bị một lần

1. Lấy Debug APK từ artifact Android CI được liên kết trong [báo cáo](HE-009.md); giải nén để lấy `app-debug.apk`. Cài Android SDK platform-tools, bật USB debugging trên điện thoại của CTO và xác nhận quyền trên máy.
2. `adb devices` phải thấy thiết bị đã được cho phép; kiểm tra đúng điện thoại, không nhầm emulator. Không dùng emulator để công bố số liệu vật lý.
3. Cài APK và mở chế độ **opt-in**:

```powershell
adb install -r app-debug.apk
adb shell am start -S -n com.horuseyes.app/.MainActivity --ez physical_benchmark true
```

Không truyền `physical_benchmark` thì giao diện và hành vi production giữ nguyên. Release build bỏ qua flag. Debug capture không đưa disparity chưa hiệu chuẩn vào audio/guidance production. Cho phép camera bằng hộp thoại hệ điều hành; không có ảnh nào được ghi chỉ vì cấp quyền hay mở ứng dụng.

4. iOS cần Mac + Xcode để ký/cài trên iPhone. Mở project được sinh bằng `cd ios; xcodegen generate`, chọn target HorusEyes, chọn Team trong Signing & Capabilities và chọn iPhone của CTO. Dùng cấu hình **Debug**; trong Scheme → Run → Arguments thêm `--physical-benchmark`, sau đó Run. Release bỏ qua argument. Artifact `he009-ios-debug-unsigned` trên CI chỉ chứng minh build; **không cài trực tiếp unsigned app lên iPhone**. Ký bằng Team của CTO trong Xcode. Không cần thêm `--capture-inertial-once`.
5. Core ML không có/không hợp lệ: vẫn chụp RGB/IMU; trường native inference sẽ UNAVAILABLE. Đây là kết quả hợp lệ của kit, không được đổi tên thành native inference PASS. Android tái sử dụng ORT research đã có và giữ checksum/input-signature checks.

## Đo và chụp

Tuân thủ [HE-005](HE-005-near-capture-protocol.md) và [HE-006](HE-006-capture-protocol.md).

- Kiểm tra thước/laser với chuẩn đã biết; ghi dụng cụ, ngày kiểm tra và sai số. Nhiều laser không đo được 15 cm: dùng thước phù hợp đã kiểm tra.
- Cố định camera trên tripod, đối tượng và mặt phẳng đo đứng yên. Tránh zoom/đổi lens; ghi nếu phải thay đổi. Camera reference phải mô tả mốc cơ khí tới tâm quang học và sai số offset; không mặc định mặt lưng máy là tâm camera.
- Dùng các mốc **15, 25, 40, 60, 80, 100, 150, 250 cm**. Đo Z theo trục quang học tới mặt phẳng mục tiêu vuông góc trục đó. Ray/slant distance hay khoảng cách ngang sàn không phải Z; không nhập chúng dưới nhãn Z. Nếu không chứng minh được phép đo, giữ mẫu với lý do UNMEASURABLE.
- Nhập Scene ID cho nhóm phòng/bố trí độc lập, Geometry/setup ID cho cùng cấu hình tripod/mục tiêu, và khoảng cách tham chiếu. Giá trị trên điện thoại là **hint chưa được annotation xác nhận**, không phải GT toàn ảnh.
- Bấm **CHỤP** ít nhất 3 lần sau khi setup ổn định, không cần khởi động lại app. Chờ trạng thái READY/count tăng trước khi chuyển khoảng cách. Nếu chụp nhanh hơn inference, RGB có thể hoàn tất nhưng native depth là UNAVAILABLE/INFERENCE_BUSY; giữ trường hợp đó. Hàng đợi ghi có giới hạn, không thu video.
- Giữ Geometry ID cho mọi lần lặp/cùng setup; đổi ID không làm scene mới trở thành độc lập về vật lý. Thay phòng, nền, bố trí/vật liệu, điều kiện ánh sáng để tạo nhóm độc lập sau pilot. Không gạt bỏ ảnh khó hoặc đo thất bại.
- Nếu không có frame sau 2 s: INCOMPLETE với lý do timeout. Pause/background hủy yêu cầu chưa có frame; gói đã snapshot có thể hoàn tất dưới epoch cũ. Resume rồi bấm CHỤP mới. Restart tạo session UUID mới, không ghi đè thư mục trước.
- Không dùng dòng telemetry khoảng cách hay IMU của chính estimator làm ground truth. IMU native vẫn OS_FUSED_UNVALIDATED, không có bound thực nghiệm; missing/UNSYNCED không phải SAFE.

## Xuất dữ liệu cục bộ

Android: bấm **XUẤT** khi writer rảnh, chọn đích local trong share sheet của máy. Mỗi ZIP là snapshot session, tên UUID mới; không upload tự động. Nếu share sheet không có đích lưu file phù hợp, lấy trực tiếp bằng USB:

```powershell
adb shell run-as com.horuseyes.app ls no_backup/physical-benchmark
python pull_android_physical.py --session UUID_HIEN_TREN_APP --output C:/HE009/session-moi
```

Script chỉ đọc session Debug đã chọn, ghi bytes trực tiếp và kiểm tra SHA-256. Không dùng chuyển hướng binary `adb exec-out ... > file` trong Windows PowerShell cũ.

iOS: bấm **XUẤT**, chọn thư mục local qua document picker. Dữ liệu gốc ở `Documents/physical-benchmark/<UUID>`, loại khỏi backup tự động. Nếu cần, dùng Xcode Devices and Simulators → app HorusEyes → Download Container; mở `.xcappdata/AppData/Documents/physical-benchmark/<UUID>`. Giữ cả session cũ sau restart. Nếu export báo BUSY, chờ writer; nếu storage/permission failure, giữ manifest/error và báo CTO, không coi đó là mẫu thành công.

Android ZIP có `manifest.json` ngay root. Import ZIP bằng lệnh annotation dưới đây; iOS dùng trực tiếp thư mục xuất có manifest ở root. Không sửa ảnh/evidence/manifest gốc để thay hash hay làm đẹp dữ liệu.

## Annotation ROI trên Python

Cài môi trường theo requirements repository, có OpenCV GUI cho chế độ tương tác. CI/headless dùng sidecar JSON như fixture. Với ZIP Android:

```powershell
python annotate_physical_capture.py --import-zip C:/HE009/session.zip --session C:/HE009/import-moi --output C:/HE009/index-moi.json --instrument "Thuoc da kiem tra, serial..., ngay..., phuong phap..." --camera-reference "Moc co khi..., offset...cm +/-...cm" --uncertainty-cm 1
```

Với thư mục đã xuất/lấy từ USB:

```powershell
python annotate_physical_capture.py --session C:/HE009/session-moi --output C:/HE009/index-moi.json --instrument "Mo ta dung cu da kiem tra" --camera-reference "Mo ta moc tam quang hoc" --uncertainty-cm 1
```

Giá trị `1` cm chỉ là **ví dụ cú pháp**, CTO phải thay bằng bound đo có cơ sở. Cùng dụng cụ/setup có thể dùng các tùy chọn chung để không nhập lại cho mỗi ảnh.

1. Xem RGB gốc. Xác nhận `y` chỉ khi phép đo optical-axis Z đúng. Enter mặc định lưu UNMEASURABLE và lý do.
2. Kéo một ROI nhỏ chỉ chứa cùng bề mặt được đo, Enter xác nhận. Không chọn cả ảnh/cả nhiều mặt phẳng.
3. Click đúng measured reference pixel trong ROI, Enter. Không lấy bounding-box bottom làm ground contact.
4. Xác nhận/điều chỉnh Z, uncertainty, loại vật cản và ánh sáng. Không bịa lux/intrinsics; UNMEASURED/null được giữ rõ.
5. Tool xuất index `near-capture.schema.json`. Một Z được so với median prediction trong ROI, **không broadcast thành dense GT**. Các mẫu lỗi hoặc chưa annotation vẫn xuất trong unavailable_records, không biến thành model-prediction miss.

Headless/kiểm thử: `--annotations sidecar.json` với danh sách `{sample_id, roi:[x0,y0,x1,y1], measured_pixel:[x,y], reference_cm, uncertainty_cm, instrument, camera_reference, measurement_basis:"OPTICAL_AXIS_Z_ROI_REFERENCE"}`; mẫu không đo được dùng `{sample_id,status:"UNMEASURABLE",reason:"..."}`. Fixture minh họa: `tests/fixtures/he009/annotations.json`, được ghi **SYNTHETIC**, không phải số liệu thực.

## Validator, B0 và profiling

```powershell
python validate_near_capture.py --index C:/HE009/index-moi.json --root C:/HE009/session-moi
python benchmark_physical_roi.py --index C:/HE009/index-moi.json --root C:/HE009/session-moi --output C:/HE009/B0-ketqua-moi.json
python profile_physical_session.py --session C:/HE009/session-moi --output C:/HE009/profile-moi.json
```

Với ZIP import, thay root bằng `C:/HE009/import-moi`. Output phải là file/thư mục mới. Validator từ chối sai hash/size, artifact khác frame/epoch, ROI/pixel ngoài ảnh và GT không hữu hạn/không dương/sai basis. Nó không chứng nhận độ chính xác của dụng cụ.

B0 dùng đúng adapter/checksum/input preprocessing và M0 PCHIP đã có; không fit calibration mới. Output iPhone xử lý offline được ghi **DESKTOP_PYTHON_B0**, không phải native iOS. Report tách prediction error khỏi uncertainty của phép đo, thống kê scene/object/light/device/range, giữ invalid/failed/unannotated coverage. Split dùng liên thông theo scene **hoặc** geometry **hoặc** content hash; một setup/ảnh lặp không lọt qua calibration và held-out. Dưới hai nhóm độc lập: split UNVERIFIED, không công bố đã loại hết leakage.

Profiling chỉ xuất timing đã có: arrival FPS theo khoảng first/last callback của session (bao gồm khoảng pause), các stage đã instrument và writer. CameraX driver drops không quan sát được được ghi NOT_OBSERVABLE; không đoán số frame cảm biến bị bỏ. Vision pre/inference/post có thể gộp trong latency native; stage không tách được ghi NOT_RUN. Không đồng nhất desktop/emulator/phone.

Để kiểm tra availability IMU bằng tool HE-006 hiện có (không tạo bound hay ground-contact label):

```powershell
python export_capture_imu.py --session C:/HE009/session-moi --sample SAMPLE_UUID --output C:/HE009/imu-packet-moi.json
python replay_imu_geometry.py --capture C:/HE009/imu-packet-moi.json --output C:/HE009/imu-availability-moi.json
```

SAMPLE_UUID nằm trong manifest. UNSYNCED/UNAVAILABLE và coverage hình học bằng 0 là kết quả đúng khi chưa có kiểm chứng thời gian/ngoại tại; không sửa trạng thái để ép ra khoảng cách.

Thu pilot xong chuyển nguyên session, index và report cho CTO/PM. **Dừng tại đây**; chưa fitting calibration, thay model hay bật bất kỳ research safety behavior nào trong production.
