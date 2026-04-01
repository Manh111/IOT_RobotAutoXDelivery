from flask import Flask, render_template, request, jsonify, Response
import cv2
from datetime import datetime
import collections
import requests
import json
import google.generativeai as genai 
from groq import Groq
import numpy as np
from PIL import Image
import io
import os
import urllib.parse
import threading
import time

app = Flask(__name__)

# Tạo thư mục static để lưu file âm thanh tạm thời
if not os.path.exists('static'):
    os.makedirs('static')

# ==========================================
# 1. CẤU HÌNH CƠ BẢN VÀ BIẾN TOÀN CỤC MỚI
# ==========================================
IP_CAMERA = "192.168.100.21"
IP_ROBOT = "172.20.10.4"
SERVER_IP = "192.168.100.71" 

ROBOT_STATE = {
    "status": "IDLE",
    "mode": "LINE",
    "current_node": "KITCHEN",
    "current_order": None,
    "destination": None,
    "path": [],
    "turn_queue": [],
    "last_update": datetime.now().strftime("%H:%M:%S")
}

# --- CÁC BIẾN ĐIỀU KHIỂN LUỒNG VIDEO (VISION PAUSE) ---
IS_VISION_PAUSED = False
PAUSED_FRAME_BYTES = None

# ==========================================
# CẤU HÌNH AI (GROQ VÀ GOOGLE AI)
# ==========================================
GOOGLE_AI_API_KEY = "AIzaSyDPJM-IOjUF4n5B66NoMncSOA5pYAJS7SQ" 
GOOGLE_AI_MODEL = "gemini-flash-latest"

genai.configure(api_key=GOOGLE_AI_API_KEY)

try:
    google_model = genai.GenerativeModel(GOOGLE_AI_MODEL)
    print(f"✅ Đã khởi tạo Google AI Model ({GOOGLE_AI_MODEL}) cho Vision thành công.")
except Exception as e:
    print(f"⚠️ Lỗi khởi tạo Google AI: {e}")
    google_model = None

GROQ_API_KEY = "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" 
groq_client = None
if GROQ_API_KEY.startswith("gsk_"): 
    try:
        groq_client = Groq(api_key=GROQ_API_KEY)
        print("✅ Đã khởi tạo Groq AI Model cho Text thành công.")
    except Exception as e:
        print(f"⚠️ Lỗi khởi tạo Groq: {e}")

# ==========================================
# 2. GRAPH & ALGORITHM
# ==========================================
GRAPH = {
    "KITCHEN": [("J4", "STRAIGHT", 1)],
    
    # Trục dọc chính (3 nấc ngã tư)
    "J4": [("KITCHEN", "STRAIGHT", 1), ("J5", "STRAIGHT", 1)],
    "J5": [("J4", "STRAIGHT", 1), ("J6", "STRAIGHT", 1), ("B1", "LEFT", 1), ("B2", "RIGHT", 1)], 
    "J6": [("J5", "STRAIGHT", 1), ("J3", "STRAIGHT", 1)], 
    
    # Ngã tư phân nhánh cuối cùng
    "J3": [
        ("J6", "STRAIGHT", 1), 
        ("B3", "RIGHT", 1), # Bàn 3 bên phải
        ("B4", "LEFT", 1)   # Bàn 4 bên trái
    ],
    
    # Các điểm dừng (Bàn ăn)
    "B1": [("J5", "STRAIGHT", 1)],
    "B2": [("J5", "STRAIGHT", 1)],
    "B3": [("J3", "STRAIGHT", 1)],
    "B4": [("J3", "STRAIGHT", 1)],
}

TABLE_NODES = {
    "ban_1": "B1",
    "ban_2": "B2",
    "ban_3": "B3",
    "ban_4": "B4",
}

def find_path_and_commands(start, end):
    if start not in GRAPH or end not in GRAPH:
        return [], []
    if start == end:
        return [start], ["STOP"]

    queue = collections.deque([[start]])
    visited = {start}
    path_nodes = None

    while queue:
        path = queue.popleft()
        u = path[-1]
        
        if u == end:
            path_nodes = path
            break
            
        for (v, direction, weight) in GRAPH.get(u, []):
            if v not in visited:
                visited.add(v)
                queue.append(path + [v])

    if not path_nodes:
        return [], []

    turns = []
    start_idx = 1 if start == "KITCHEN" else 0

    for i in range(start_idx, len(path_nodes) - 1):
        curr, nxt = path_nodes[i], path_nodes[i+1]
        for neighbor, direction, weight in GRAPH.get(curr, []):
            if neighbor == nxt:
                turns.append(direction)
                break
    
    turns.append("STOP")
    return path_nodes, turns

# ==========================================
# 3. API TẠO ĐƠN & ĐIỀU HƯỚNG & VẬT CẢN
# ==========================================
@app.route('/api/new_order', methods=['POST'])
def new_order():
    data = request.json or {}
    order_id = data.get('order_id')
    table = data.get('table')
    items = data.get('items', []) 

    if not order_id or table not in TABLE_NODES:
        return jsonify({"status": "error", "message": "Thông tin không hợp lệ"}), 400

    ROBOT_STATE.update({
        "destination": TABLE_NODES[table],
        "current_order": order_id,
        "status": "READY",
        "current_node": "KITCHEN",
        "order_items": items, 
        "last_update": datetime.now().strftime("%H:%M:%S")
    })
    
    print(f"✅ Đã tạo đơn #{order_id} đi {table} | Món: {', '.join(items) if items else 'Không có'}")
    return jsonify({"status": "success", "order_id": order_id})

@app.route('/api/route', methods=['POST'])
def get_full_route():
    data = request.json or {}
    order_id = data.get('order_id')
    start_node = data.get('start_node')

    if not start_node or start_node not in GRAPH:
        start_node = ROBOT_STATE["current_node"]
    
    if not order_id:
        return jsonify({"error": "Missing order_id"}), 400
    
    dest_node = ROBOT_STATE.get("destination")
    if not dest_node:
        return jsonify({"error": "No destination set"}), 400

    path_nodes, turns = find_path_and_commands(start_node, dest_node)

    if not path_nodes:
        return jsonify({"error": "Path not found"}), 404

    ROBOT_STATE.update({
        "path": path_nodes,
        "turn_queue": turns.copy(),
        "status": "MOVING",
        "current_node": start_node,
        "last_update": datetime.now().strftime("%H:%M:%S")
    })

    print(f"📡 Lộ trình: {start_node} -> {dest_node} | Lệnh: {turns}")
    return jsonify({
        "status": "success",
        "turns": turns,
        "nodes": path_nodes
    })

@app.route('/api/update_position', methods=['POST'])
def update_position():
    data = request.json or {}
    node = data.get('node')
    if node in GRAPH:
        ROBOT_STATE["current_node"] = node
        ROBOT_STATE["last_update"] = datetime.now().strftime("%H:%M:%S")
        return jsonify({"status": "updated", "at": node})
    return jsonify({"status": "error"}), 400

@app.route('/api/get_robot_state')
def get_robot_state():
    return jsonify(ROBOT_STATE)

@app.route('/api/junction_status')
def junction_status():
    return jsonify({"status": "NORMAL"})

@app.route('/api/robot_control')
def robot_control():
    mode = request.args.get('mode')
    if not mode: return jsonify({"error": "Missing mode"}), 400
    ROBOT_STATE["mode"] = mode
    try:
        url = f"http://{IP_ROBOT}/control?mode={mode}"
        res = requests.get(url, timeout=2)
        return res.text, res.status_code
    except:
        return jsonify({"status": "error", "message": "Robot offline"}), 503

@app.route('/api/report_obstacle', methods=['POST'])
def report_obstacle():
    data = request.json or {}
    status = data.get('status')
    
    if status == "BLOCKED":
        ROBOT_STATE["status"] = "BLOCKED"
        print("🚨 CẢNH BÁO: Yetla đang bị chặn đường!")
    else:
        if ROBOT_STATE["status"] == "BLOCKED":
            ROBOT_STATE["status"] = "MOVING" if ROBOT_STATE.get("path") else "IDLE"
            print("🟢 Đường đã thông, Yetla tiếp tục hành trình.")
            
    ROBOT_STATE["last_update"] = datetime.now().strftime("%H:%M:%S")
    return jsonify({"status": "ok"})

# ==========================================
# 4. API TÍCH HỢP AI (VISION + CHAT)
# ==========================================
def speak_on_robot(text):
    if not text: return
    try:
        encoded_text = urllib.parse.quote(text)
        robot_api_url = f"http://{IP_ROBOT}/speak?text={encoded_text}"
        print(f"🔊 Đã ra lệnh AI tự nói qua Loa Robot: {text}")
        requests.get(robot_api_url, timeout=2)
    except Exception as e:
        print(f"❌ Lỗi gửi lệnh nói sang Robot: {e}")

@app.route('/api/tts_only')
def tts_only():
    text = request.args.get('text', '')
    if text:
        speak_on_robot(text)
        return jsonify({"status": "sent"})
    return jsonify({"status": "no_text"}), 400

@app.route('/api/ai_chat', methods=['POST'])
def ai_chat():
    global IS_VISION_PAUSED, PAUSED_FRAME_BYTES
    data = request.json or {}
    user_text = data.get('text', '').lower()

    print(f"🤖 Lệnh giọng nói nhận được từ Web: '{user_text}'")

    vision_keywords = ["đây là cái gì", "con gì đây", "cái gì đây", "nhìn này", "xem cái này", "thấy gì không", "đây là ai"]
    is_vision_request = any(kw in user_text for kw in vision_keywords)

    prompt_base = f"""
    Bạn là một robot phục vụ tại nhà hàng, tên là Yetla. Bạn mang giới tính nữ, có giọng điệu nhẹ nhàng, thông minh, lễ phép và hơi hóm hỉnh.
    Người đang nói chuyện với bạn là chủ nhân của bạn, tên là Mạnh (Nguyễn Tuấn Mạnh).
    Bạn có thể hiểu cả tiếng Việt và tiếng Nhật (trình độ N5).

    Tình trạng hiện tại:
    - Vị trí của Yetla: {ROBOT_STATE['current_node']}
    - Danh sách bàn ăn có thể giao hàng: ban_1, ban_2, ban_3, ban_4.

    YÊU CẦU QUAN TRỌNG:
    1. Trả về kết quả CHỈ DƯỚI ĐỊNH DẠNG JSON MỘT DÒNG DUY NHẤT. KHÔNG ĐƯỢC CHỨA BẤT KỲ VĂN BẢN NÀO KHÁC NGOÀI JSON.
    2. Câu trả lời "reply" tối đa 150 ký tự hoặc 30 từ.
    3. Quy tắc chọn "action":
       - Nếu Mạnh bảo đi giao hàng hoặc ra bàn: action="move", target="ban_1" (hoặc ban_2, 3, 4).
       - Nếu Mạnh bảo dừng lại, đứng yên, thôi: action="stop", target=null.
       - Nếu Mạnh bảo nhảy đi, xoay tròn đi, ăn mừng đi: action="dance", target=null.
       - Nếu Mạnh bảo chạy zigzag đi, chạy chữ z: action="zigzag", target=null.
       - Các trường hợp khác: action=null, target=null.
    4. Cấu trúc JSON bắt buộc:
    {{
        "reply": "Câu trả lời ngắn gọn của bạn",
        "action": "move" hoặc "stop" hoặc "dance" hoặc "zigzag" hoặc null,
        "target": "ban_x" hoặc null
    }}
    """

    ai_response = None

    # --- NHÌN ẢNH (VISION) BẰNG GOOGLE AI ---
    if is_vision_request and google_model:
        print("🛑 Bước 1: Yêu cầu dừng Stream để nhường Camera cho AI...")
        IS_VISION_PAUSED = True 
        time.sleep(0.6) # Đợi 0.6s để luồng generate_frames kịp cap.release()
        
        print("📸 Bước 2: AI đang tiến hành chụp ảnh...")
        image_for_ai = None
        try:
            # Thêm giới hạn thời gian mở camera để tránh treo
            cap = cv2.VideoCapture(f"http://{IP_CAMERA}:81/stream")
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            ret, frame = cap.read()
            cap.release()
            
            if ret:
                print("✅ Chụp ảnh thành công! Đang nén và gửi lên Google AI...")
                # Nén ảnh xuống 50% để upload nhanh hơn
                _, buffer = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 50])
                PAUSED_FRAME_BYTES = buffer.tobytes()
                
                img_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                image_for_ai = Image.fromarray(img_rgb)
            else:
                print("❌ Không lấy được frame từ Camera!")
        except Exception as e:
            print(f"❌ Lỗi khi mở Camera: {e}")

        # Gửi ảnh cho Gemini xử lý
        if image_for_ai:
            try:
                response = google_model.generate_content([
                    f"{prompt_base}\n\nMạnh hỏi: {user_text}\nHãy quan sát vật thể trong ảnh và trả lời Mạnh thật hóm hỉnh và NGẮN GỌN nhé!",
                    image_for_ai
                ])
                ai_response = response.text.strip()
                print(f"👁️ Google Vision phản hồi: {ai_response}")
            except Exception as e:
                print(f"⚠️ Lỗi Google Vision AI: {e}")
        
        # Bỏ đóng băng hình ảnh
        IS_VISION_PAUSED = False 

    # --- CHAT VĂN BẢN BẰNG GROQ AI ---
    if not ai_response:
        if groq_client:
            try:
                print("🚀 Đang gọi Groq...")
                completion = groq_client.chat.completions.create(
                    model="llama-3.3-70b-versatile", 
                    messages=[{"role": "system", "content": prompt_base}, {"role": "user", "content": user_text}],
                    temperature=0.7, 
                    max_tokens=150, 
                    response_format={"type": "json_object"}, 
                    timeout=10.0  
                )
                ai_response = completion.choices[0].message.content
            except Exception as e:
                print(f"⚠️ Groq lỗi: {e}")

    # Xử lý chuỗi JSON
    if ai_response:
        if "```json" in ai_response:
            ai_response = ai_response.split("```json")[1].split("```")[0]
        elif "```" in ai_response:
            ai_response = ai_response.split("```")[1].split("```")[0]
            
        ai_response = ai_response.strip()
        
        try:
            json_data = json.loads(ai_response)
            if "reply" in json_data and json_data["reply"]:
                speak_on_robot(json_data["reply"])
        except Exception as e:
            print(f"Lỗi parse JSON để phát loa: {e}")
            
        return jsonify({"status": "success", "data": ai_response})
    
    # Nếu lỗi cả 2
    IS_VISION_PAUSED = False
    return jsonify({"status": "error", "message": "Dạ Yetla đang bị đau đầu, Mạnh đợi xíu nhé!"})

# ==========================================
# 5. GIAO DIỆN & CAMERA (VIDEO FEED CÓ ĐÓNG BĂNG)
# ==========================================
@app.route('/')
def index(): return render_template('index.html')

@app.route('/order')
def order_page():
    return render_template('order.html')

@app.route('/settings')
def settings_page(): return render_template('settings.html')

@app.route('/api/settings/volume')
def set_vol():
    level = request.args.get('level')
    try:
        res = requests.get(f"http://{IP_ROBOT}/settings/vol?level={level}", timeout=2)
        return res.text
    except: return "Error", 500

@app.route('/api/settings/wifi_reset')
def wifi_reset():
    try: requests.get(f"http://{IP_ROBOT}/settings/wifi_reset", timeout=1); return "OK"
    except: return "OK"

@app.route('/api/settings/reboot')
def reboot_robot():
    try: requests.get(f"http://{IP_ROBOT}/settings/reboot", timeout=1); return "OK"
    except: return "OK"

@app.route('/video_feed')
def video_feed():
    return Response(generate_frames(), mimetype='multipart/x-mixed-replace; boundary=frame')

def generate_frames():
    global IS_VISION_PAUSED, PAUSED_FRAME_BYTES
    stream_url = f"http://{IP_CAMERA}:81/stream"
    
    while True:
        # NẾU CÓ LỆNH ĐÓNG BĂNG -> Gửi liên tục bức ảnh tĩnh
        if IS_VISION_PAUSED:
            if PAUSED_FRAME_BYTES:
                yield (b'--frame\r\nContent-Type: image/jpeg\r\n\r\n' + PAUSED_FRAME_BYTES + b'\r\n')
            time.sleep(0.5) # Ngủ 0.5s cho đỡ tốn CPU
            continue
        
        # NẾU BÌNH THƯỜNG -> Mở camera lấy luồng trực tiếp
        cap = cv2.VideoCapture(stream_url)
        # Ép buffer xuống 1 để lấy ảnh mới nhất, tránh lag
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1) 
        
        while cap.isOpened():
            # Thoát vòng lặp hiện tại ngay lập tức nếu AI đòi chụp ảnh
            if IS_VISION_PAUSED:
                cap.release()
                break
                
            success, frame = cap.read()
            if not success: break
            
            _, buffer = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
            yield (b'--frame\r\nContent-Type: image/jpeg\r\n\r\n' + buffer.tobytes() + b'\r\n')
            
        if cap.isOpened():
            cap.release()
        
        # Đợi 1 chút khi mất kết nối hoặc khi vừa nhả luồng cho AI
        time.sleep(0.1) 

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=False, threaded=True)