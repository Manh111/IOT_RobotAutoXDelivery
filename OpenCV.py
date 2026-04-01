import cv2
from ultralytics import YOLO
import socket
import time

# ==========================================
# CẤU HÌNH (BẠN CẦN CHỈNH SỬA Ở ĐÂY)
# ==========================================

# 1. Địa chỉ IP của ESP32 Main (lấy từ Serial Monitor của ESP32 Main)
# Ví dụ: "192.168.1.101"
ESP32_MAIN_IP = "192.168.x.x" 
ESP32_MAIN_PORT = 8888

# 2. Chọn Webcam
# Thường là 0 cho webcam tích hợp sẵn, 1 nếu bạn cắm webcam USB ngoài
WEBCAM_INDEX = 0 

# 3. Cấu hình YOLO
# Dùng yolov8n.pt để chạy nhanh nhất trên CPU laptop
MODEL_NAME = "yolov8n.pt" 

# 4. Danh sách các lớp muốn phát hiện là "Vật cản" (theo COCO dataset)
# 0: person (người)
# 39: bottle (chai nước)
# 67: cell phone (điện thoại) - Dùng cái này để test cho dễ
TARGET_CLASSES = [0, 39, 67] 

# 5. Ngưỡng tin cậy (0.0 đến 1.0)
# Tăng lên nếu bị nhận diện sai, giảm xuống nếu khó nhận diện
CONFIRMATION_THRESHOLD = 0.5 

# 6. Chế độ gửi lệnh liên tục (mặc định False để tiết kiệm mạng)
# Nếu True, nó sẽ gửi lệnh RUN/STOP liên tục mỗi frame.
# Nếu False, chỉ gửi khi trạng thái thay đổi.
ALWAYS_SEND_COMMAND = False 

# ==========================================

print("--- ĐANG KHỞI TẠO HỆ THỐNG ---")

# --- KHỞI TẠO SOCKET ĐỂ GỬI LỆNH ---
try:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM) # UDP
    print(f"[OK] Đã tạo Socket để gửi đến ESP32 tại {ESP32_MAIN_IP}:{ESP32_MAIN_PORT}")
except Exception as e:
    print(f"[ERROR] Không thể tạo socket: {e}")
    exit()

# --- KHỞI TẠO YOLO ---
print(f"[...] Đang tải mô hình YOLO {MODEL_NAME}...")
try:
    model = YOLO(MODEL_NAME)
    print(f"[OK] Đã tải mô hình.")
except Exception as e:
    print(f"[ERROR] Không thể tải mô hình (kiểm tra internet để tải lần đầu): {e}")
    exit()

# --- KHỞI TẠO WEBCAM ---
print(f"[...] Đang mở Webcam {WEBCAM_INDEX}...")
cap = cv2.VideoCapture(WEBCAM_INDEX)

if not cap.isOpened():
    print(f"[ERROR] Không thể mở webcam index {WEBCAM_INDEX}.")
    exit()
print(f"[OK] Webcam đã sẵn sàng.")

# --- BIẾN TRẠNG THÁI ---
last_sent_command = None
frame_count = 0
start_time = time.time()

# Hàm gửi lệnh an toàn
def send_control_command(command):
    global last_sent_command
    
    # Kiểm tra xem có cần gửi không
    if not ALWAYS_SEND_COMMAND and command == last_sent_command:
        return # Không gửi nếu trạng thái không đổi

    try:
        sock.sendto(command.encode(), (ESP32_MAIN_IP, ESP32_MAIN_PORT))
        last_sent_command = command
        
        # In ra console để debug
        timestamp = time.strftime("%H:%M:%S", time.localtime())
        if command == "STOP":
            print(f"[{timestamp}] [!!!] VẬT CẢN -> Gửi lệnh: STOP")
        else:
            print(f"[{timestamp}] [---] Đường thoáng -> Gửi lệnh: RUN")
            
    except Exception as e:
        print(f"[ERROR] Lỗi gửi lệnh: {e}")

print("\n--- BẮT ĐẦU VÒNG LẶP XỬ LÝ (Nhấn 'q' để thoát) ---")

while True:
    ret, frame = cap.read()
    if not ret:
        print("[ERROR] Không thể đọc frame từ webcam.")
        break

    frame_count += 1
    
    # 1. Chạy YOLOv8 trực tiếp trên frame từ webcam
    #stream=True giúp tối ưu bộ nhớ
    results = model(frame, stream=True, verbose=False)

    obstacle_detected = False
    
    # Màu sắc cho box (BGR)
    color_safe = (0, 255, 0) # Xanh lá (Đường thoáng)
    color_stop = (0, 0, 255) # Đỏ (Vật cản)
    current_box_color = color_safe

    for r in results:
        boxes = r.boxes
        for box in boxes:
            cls = int(box.cls[0])
            conf = float(box.conf[0])
            
            # Kiểm tra nếu là vật cản quan tâm và đủ độ tin cậy
            if cls in TARGET_CLASSES and conf > CONFIRMATION_THRESHOLD:
                obstacle_detected = True
                current_box_color = color_stop # Đổi màu box sang đỏ
                
                # Lấy tọa độ
                b = box.xyxy[0].cpu().numpy() 
                x1, y1, x2, y2 = int(b[0]), int(b[1]), int(b[2]), int(b[3])
                
                # Vẽ box và label lên ảnh
                class_name = model.names[cls]
                cv2.rectangle(frame, (x1, y1), (x2, y2), color_stop, 2)
                label = f"{class_name} {conf:.2f}"
                cv2.putText(frame, label, (x1, y1 - 10), 
                            cv2.FONT_HERSHEY_SIMPLEX, 0.6, color_stop, 2)

    # 2. Ra quyết định điều khiển và gửi lệnh
    if obstacle_detected:
        send_control_command("STOP")
    else:
        # Nếu muốn test gửi RUN liên tục để xem xe có chạy không, bật ALWAYS_SEND_COMMAND
        send_control_command("RUN") 

    # 3. Hiển thị thông tin lên màn hình
    # Tính FPS
    end_time = time.time()
    fps = frame_count / (end_time - start_time)
    cv2.putText(frame, f"FPS: {fps:.1f}", (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 0, 0), 2)
    
    # Hiển thị trạng thái hiện tại
    status_text = "STATUS: STOP" if obstacle_detected else "STATUS: RUN"
    cv2.putText(frame, status_text, (10, 70), cv2.FONT_HERSHEY_SIMPLEX, 1, current_box_color, 2)

    # Hiện khung hình
    cv2.imshow("Laptop AI Server - Local Webcam Test", frame)

    # Nhấn 'q' để thoát
    if cv2.waitKey(1) & 0xFF == ord('q'):
        break

# --- DỌN DẸP ---
print("\n--- ĐANG ĐÓNG HỆ THỐNG ---")
cap.release()
cv2.destroyAllWindows()
sock.close()
print("[OK] Đã đóng Webcam và Socket.")