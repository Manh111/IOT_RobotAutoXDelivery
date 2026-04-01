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
import random

app = Flask(__name__)

MUSIC_DIR = os.path.join('static', 'music')
if not os.path.exists(MUSIC_DIR):
    os.makedirs(MUSIC_DIR)

# Tạo thư mục static để lưu file âm thanh tạm thời
if not os.path.exists('static'):
    os.makedirs('static')

# ==========================================
# 1. CẤU HÌNH CƠ BẢN VÀ BIẾN TOÀN CỤC MỚI
# ==========================================
IP_CAMERA = "172.20.10.2"
IP_ROBOT = "172.20.10.3"
SERVER_IP = "172.20.10.5" 

ROBOT_STATE = {
    "status": "IDLE",
    "mode": "LINE",
    "current_node": "KITCHEN",
    "current_order": None,
    "destination": None,
    "path": [],
    "turn_queue": [],
    "last_update": datetime.now().strftime("%H:%M:%S"),
    "last_heard": "Đang chờ Mạnh ra lệnh..."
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
# ==========================================
# 2. GRAPH & ALGORITHM - BẢN ĐỒ HOÀN THIỆN
# ==========================================
GRAPH = {
    "KITCHEN": [("J4", "STRAIGHT", 1)],
    "J4": [("KITCHEN", "STRAIGHT", 1), ("J5", "STRAIGHT", 1)],
    "J5": [("J4", "STRAIGHT", 1), ("J6", "STRAIGHT", 1), ("B1", "LEFT", 1), ("B2", "RIGHT", 1)], 
    "J6": [("J5", "STRAIGHT", 1), ("J3", "STRAIGHT", 1)], 
    "J3": [("J6", "STRAIGHT", 1), ("B3", "RIGHT", 1), ("B4", "LEFT", 1)],

    # BÀN 1 VỀ BẾP: Thẳng (thoát vạch), Trái (ngã tư), Thẳng (vào bếp), Stop
    "B1": [("J_RET_B1_1", "STRAIGHT", 1)], 
    "J_RET_B1_1": [("J_RET_B1_2", "LEFT", 1)],
    "J_RET_B1_2": [("KITCHEN", "STRAIGHT", 1)],

    # BÀN 2 VỀ BẾP: Thẳng (thoát vạch), Phải (ngã tư), Thẳng (vào bếp), Stop (Đối xứng B1)
    "B2": [("J_RET_B2_1", "STRAIGHT", 1)], 
    "J_RET_B2_1": [("J_RET_B2_2", "RIGHT", 1)],
    "J_RET_B2_2": [("KITCHEN", "STRAIGHT", 1)],

    # BÀN 3 VỀ BẾP: Đi thẳng 1 mạch, bám line về Bếp
    "B3": [("KITCHEN", "STRAIGHT", 1)], 
    
    # BÀN 4 VỀ BẾP: Đi thẳng 1 mạch, bám line về Bếp (Đối xứng của đường thẳng vẫn là đường thẳng)
    "B4": [("KITCHEN", "STRAIGHT", 1)]
}

TABLE_NODES = {
    "ban_1": "B1",
    "ban_2": "B2",
    "ban_3": "B3",
    "ban_4": "B4",
    "bep": "KITCHEN",
    "kitchen": "KITCHEN",
    "KITCHEN": "KITCHEN"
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
    
    # THAY ĐỔI TẠI ĐÂY: Nếu từ bàn về, không UTURN nữa mà đi thẳng ra ngã tư đầu tiên
    if start != "KITCHEN":
        turns.append("STRAIGHT")

    # Duyệt từ node thứ 2 trong Path để lấy lệnh cho các ngã tư tiếp theo
    for i in range(1, len(path_nodes) - 1):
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
        return jsonify({"status": "error", "message": "Thôngত্তি không hợp lệ"}), 400

    ROBOT_STATE.update({
        "destination": TABLE_NODES[table],
        "current_order": order_id,
        "status": "READY",
        "order_items": items, 
        "last_update": datetime.now().strftime("%H:%M:%S")
    })
    
    print(f"✅ Đã tạo đơn #{order_id} đi {table} | Món: {', '.join(items) if items else 'Không có'}")
    return jsonify({"status": "success", "order_id": order_id})

@app.route('/api/route', methods=['POST'])
def get_full_route():
    data = request.json or {}
    order_id = data.get('order_id')
    
    # Ưu tiên lấy start_node từ request (nếu ESP32 có gửi lên), nếu không thì lấy từ trạng thái hiện tại
    start_node = data.get('start_node')
    if not start_node:
        start_node = ROBOT_STATE.get("current_node", "KITCHEN")
    
    dest_node = data.get('destination_node') 
    if not dest_node:
        dest_node = ROBOT_STATE.get("destination")
        
    if not dest_node:
        print("Lỗi: Chưa set đích đến")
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


@app.route('/api/random_music')
def random_music():
    try:
        songs = [f for f in os.listdir(MUSIC_DIR) if f.endswith(('.mp3', '.wav'))]
        if not songs:
            return jsonify({"status": "error", "message": "Folder music đang trống không có bài nào để quẩy!"}), 400
        
        try:
            requests.get(f"http://{IP_ROBOT}/control?mode=OFF", timeout=1)
            print("🛑 Đã ra lệnh cho Yetla dừng lại để chuẩn bị biểu diễn văn nghệ.")
        except Exception as e:
            print(f"⚠️ Cảnh báo: Robot không phản hồi lệnh dừng ({e}), nhưng vẫn sẽ thử phát nhạc.")

        random_song = random.choice(songs)
        encoded_name = urllib.parse.quote(random_song)
        song_url = f"http://{SERVER_IP}:5000/static/music/{encoded_name}"
        
        requests.get(f"http://{IP_ROBOT}/music?mode=play&url={song_url}", timeout=2)
        
        print(f"🎲 DJ Yetla đã chọn bài ngẫu nhiên: {random_song}")
        ROBOT_STATE["last_heard"] = f"DJ Yetla đang phát bài: {random_song}"
        return jsonify({"status": "success", "song": random_song})
        
    except Exception as e:
        print(f"❌ Lỗi nghiêm trọng tại hàm random_music: {e}")
        return jsonify({"status": "error", "message": str(e)}), 503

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
# 4. API TÍCH HỢP AI (VISION + CHAT + AUDIO)
# ==========================================

def speak_on_robot(text):
    if not text: return
    try:
        encoded_text = urllib.parse.quote(text)
        robot_api_url = f"http://{IP_ROBOT}/speak?text={encoded_text}"
        print(f"🔊 Đã ra lệnh AI tự nói qua Loa Robot: {text}")
        requests.get(robot_api_url, timeout=5)
    except Exception as e:
        print(f"❌ Lỗi gửi lệnh nói sang Robot: {e}")

def ai_process_thread(user_text):
    time.sleep(0.5)
    current_time_str = datetime.now().strftime("%H:%M:%S")
    current_date_str = datetime.now().strftime("%d/%m/%Y")

    prompt_base = f"""
    Bạn là một robot phục vụ tại nhà hàng, tên là Yetla. Bạn mang giới tính nữ, có giọng điệu nhẹ nhàng, thông minh, lễ phép và hơi hóm hỉnh.
    Người đang nói chuyện với bạn là chủ nhân của bạn, tên là Mạnh (Nguyễn Tuấn Mạnh).
    Bạn có thể hiểu cả tiếng Việt và tiếng Nhật (trình độ N5).

    Tình trạng hiện tại:
    - Vị trí của Yetla: {ROBOT_STATE['current_node']}
    - Danh sách bàn ăn có thể giao hàng: ban_1, ban_2, ban_3, ban_4. Khu vực xuất phát là KITCHEN.
    - Thời gian hiện tại: {current_time_str} ngày {current_date_str}. (HÃY SỬ DỤNG THỜI GIAN NÀY NẾU ĐƯỢC HỎI MẤY GIỜ)

    YÊU CẦU QUAN TRỌNG:
    1. Trả về kết quả CHỈ DƯỚI ĐỊNH DẠNG JSON MỘT DÒNG DUY NHẤT. KHÔNG ĐƯỢC CHỨA BẤT KỲ VĂN BẢN NÀO KHÁC NGOÀI JSON.
    2. Câu trả lời "reply" tối đa 150 ký tự hoặc 30 từ. Hãy trả lời thành câu hoàn chỉnh và thân thiện.
    3. Quy tắc chọn "action":
       - Nếu Mạnh bảo đi giao hàng hoặc ra bàn: action="move", target="ban_1", "ban_2", "ban_3" hoặc "ban_4".
       - Nếu Mạnh bảo quay về bếp, về nhà: action="move", target="KITCHEN".
       - Nếu Mạnh bảo dừng lại, đứng yên, thôi: action="stop", target=null.
       - Nếu Mạnh bảo nhảy đi, xoay tròn đi, ăn mừng đi: action="dance", target=null.
       - Nếu Mạnh bảo chạy zigzag đi, chạy chữ z: action="zigzag", target=null.
       - Các trường hợp khác: action=null, target=null.
       - Mở nhạc ngẫu nhiên/Nghe nhạc: action="random_music"
    4. Cấu trúc JSON bắt buộc:
    {{
        "reply": "Câu trả lời ngắn gọn của bạn",
        "action": "random_music" hoặc "move" hoặc "stop" hoặc "dance" hoặc "zigzag" hoặc null,
        "target": "ban_x" hoặc "KITCHEN" hoặc null

    }}
    """

    ai_response = None

    vision_keywords = ["đây là cái gì", "con gì đây", "cái gì đây", "nhìn này", "xem cái này", "thấy gì không", "đây là ai"]
    if any(kw in user_text for kw in vision_keywords) and google_model:
        print("🛑 Bước 1: Yêu cầu dừng Stream để nhường Camera cho AI...")
        global IS_VISION_PAUSED, PAUSED_FRAME_BYTES
        IS_VISION_PAUSED = True 
        time.sleep(0.6)
        
        print("📸 Bước 2: AI đang tiến hành chụp ảnh...")
        image_for_ai = None
        try:
            cap = cv2.VideoCapture(f"http://{IP_CAMERA}:81/stream")
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            ret, frame = cap.read()
            cap.release()
            
            if ret:
                print("✅ Chụp ảnh thành công! Đang nén và gửi lên Google AI...")
                _, buffer = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 50])
                PAUSED_FRAME_BYTES = buffer.tobytes()
                img_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                image_for_ai = Image.fromarray(img_rgb)
            else:
                print("❌ Không lấy được frame từ Camera!")
        except Exception as e:
            print(f"❌ Lỗi khi mở Camera: {e}")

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
        
        IS_VISION_PAUSED = False 

    if not ai_response:
        if groq_client:
            try:
                print(f"🚀 Đang gọi Groq xử lý lệnh: '{user_text}'")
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

    if ai_response:
        if "```json" in ai_response:
            ai_response = ai_response.split("```json")[1].split("```")[0]
        elif "```" in ai_response:
            ai_response = ai_response.split("```")[1].split("```")[0]
            
        ai_response = ai_response.strip()
        
        try:
            json_data = json.loads(ai_response)

            if json_data.get("action") == "random_music":
                print("🎲 Lệnh từ AI: Mở nhạc ngẫu nhiên")
                requests.get(f"http://{SERVER_IP}:5000/api/random_music", timeout=1)

            elif json_data.get("action") == "do_mixi" or json_data.get("action") == "dance":
                print("🕺 Lệnh từ AI: Nhảy Do Mixi")
                dance_url = f"http://{SERVER_IP}:5000/static/music/do_mixi.mp3"
                requests.get(f"http://{IP_ROBOT}/music?mode=play&url={urllib.parse.quote(dance_url)}", timeout=1)
                
            # ĐÃ CẬP NHẬT TẠI ĐÂY: XỬ LÝ LỆNH MOVE THÔNG MINH HƠN
            elif json_data.get("action") == "move" and json_data.get("target"):
                target_raw = json_data.get("target").lower()
                
                # Lọc chuỗi đầu vào để tìm ra đúng ban_1, ban_2...
                target_key = target_raw.replace(" ", "_").replace("bàn", "ban")
                if "ban" not in target_key and target_key in ["1", "2", "3", "4"]:
                    target_key = f"ban_{target_key}"

                target_node = TABLE_NODES.get(target_key)
                
                if target_node:
                    print(f"🚚 Lệnh từ AI: Di chuyển đến {target_node}")
                    
                    ROBOT_STATE.update({
                        "destination": target_node,
                        "status": "MOVING",
                        "current_order": f"VOICE_{random.randint(100, 999)}",
                        "last_update": datetime.now().strftime("%H:%M:%S")
                    })
                    
                    # Gọi trực tiếp Robot chạy luôn
                    try:
                         requests.get(f"http://{IP_ROBOT}/control?mode=ON", timeout=1.5)
                    except Exception as e:
                         print(f"⚠️ Robot không phản hồi lệnh bật: {e}")
                else:
                    print(f"❌ AI trả về mục tiêu không hợp lệ: {target_raw}")

            if "reply" in json_data and json_data["reply"]:
                speak_on_robot(json_data["reply"])
                ROBOT_STATE["last_heard"] = f"Yetla: {json_data['reply']}"
                
        except Exception as e:
            print(f"❌ Lỗi xử lý JSON AI: {e}")
            print(f"Nội dung AI trả về lỗi: {ai_response}")

@app.route('/api/process_audio', methods=['POST'])
def process_audio():
    audio_data = request.get_data()
    if not audio_data:
        print("⚠️ Yêu cầu bị rỗng!")
        return jsonify({"status": "error", "message": "Empty payload"}), 400

    print(f"📥 Đã nhận {len(audio_data)} bytes âm thanh từ Robot Yetla. Đang dịch...")
    
    def handle_audio_processing():
        try:
            import speech_recognition as sr
            recognizer = sr.Recognizer()
            
            audio_src = sr.AudioData(audio_data, 16000, 2)
            text = recognizer.recognize_google(audio_src, language="vi-VN").lower()
            print(f"🎤 Yetla nghe được: '{text}'")

            ROBOT_STATE["last_heard"] = f"Mạnh vừa gọi: {text}"
            
            wake_words = [
                "yet la", "yết la", "dép la", "dét la", "ét la", "yết là", "dép lào", "dép là",
                "hài việt là", "hài jetstar", "giày dép da", "hài gala", 
                "hay tesla", "hài tết là", "hài tết", "tesla", "tết là", 
                "hài hiệp là", "hài đẹp là", "hay ghép là", "ghép là",
                "hey yetla", "hi yetla", "anh biết là", "ai biết là"
            ]

            found_wake_word = None
            for word in wake_words:
                if word in text:
                    found_wake_word = word
                    break

            if found_wake_word:
                command = text.replace(found_wake_word, "").strip()
                if not command: 
                    command = "chào anh mạnh đi"
                ai_process_thread(command)
            else:
                print(f"⚠️ Bỏ qua do không có từ khóa đánh thức.")

        except sr.UnknownValueError:
            print("⚠️ Không nghe rõ tiếng.")
            ROBOT_STATE["last_heard"] = "Yetla không nghe rõ..."
        except Exception as e:
            print(f"❌ Lỗi STT: {e}")

    threading.Thread(target=handle_audio_processing).start()
    return jsonify({"status": "success", "message": "Received audio"}), 200

@app.route('/api/tts_only')
def tts_only():
    text = request.args.get('text', '')
    if text:
        speak_on_robot(text)
        return jsonify({"status": "sent"})
    return jsonify({"status": "no_text"}), 400

@app.route('/api/ai_chat', methods=['POST'])
def ai_chat():
    data = request.json or {}
    user_text = data.get('text', '').lower()
    print(f"🤖 Lệnh giọng nói nhận được từ Web: '{user_text}'")
    threading.Thread(target=ai_process_thread, args=(user_text,)).start()
    return jsonify({"status": "success"})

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

@app.route('/api/toggle_robot_mic')
def toggle_robot_mic():
    status = request.args.get('status') 
    if not status:
        return jsonify({"status": "error", "message": "Thiếu tham số status"}), 400
    print(f"📡 Đang yêu cầu Robot chuyển Mic sang trạng thái: {status}")
    try:
        url = f"http://{IP_ROBOT}/control_mic?status={status}"
        response = requests.get(url, timeout=3)
        if response.status_code == 200:
            return jsonify({"status": "success", "robot_response": response.text})
        else:
            return jsonify({"status": "error", "message": "Robot trả về lỗi"}), 500
    except Exception as e:
        print(f"❌ Lỗi kết nối tới Robot: {e}")
        return jsonify({"status": "error", "message": "Không thể kết nối tới Robot (Offline?)"}), 503

@app.route('/video_feed')
def video_feed():
    return Response(generate_frames(), mimetype='multipart/x-mixed-replace; boundary=frame')

def generate_frames():
    global IS_VISION_PAUSED, PAUSED_FRAME_BYTES
    stream_url = f"http://{IP_CAMERA}:81/stream"
    
    while True:
        if IS_VISION_PAUSED:
            if PAUSED_FRAME_BYTES:
                yield (b'--frame\r\nContent-Type: image/jpeg\r\n\r\n' + PAUSED_FRAME_BYTES + b'\r\n')
            time.sleep(0.5) 
            continue
        
        cap = cv2.VideoCapture(stream_url)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1) 
        
        while cap.isOpened():
            if IS_VISION_PAUSED:
                cap.release()
                break
                
            success, frame = cap.read()
            if not success: break
            
            _, buffer = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
            yield (b'--frame\r\nContent-Type: image/jpeg\r\n\r\n' + buffer.tobytes() + b'\r\n')
            
        if cap.isOpened():
            cap.release()
        
        time.sleep(0.1) 

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=False, threaded=True)