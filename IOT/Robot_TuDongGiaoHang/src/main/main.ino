#include <Arduino.h>
#include <WiFi.h>
#include <WiFiManager.h> 
#include <WebServer.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>
#include <vector>

// ===== ĐÃ XÓA BLUETOOTH, CHỈ GIỮ LẠI AUDIO I2S =====
#include "Audio.h"

// ===== I2S PINS (THEO YÊU CẦU CỦA MẠNH) =====
#define I2S_LRC       5
#define I2S_BCLK      18
#define I2S_DOUT      19

// ===== ĐÈN LED XANH BÁO TRẠNG THÁI NÓI =====
#define STATUS_LED    2

Audio audio;
// ============================================

WebServer server(80);

#define trig 23
#define echo 22
int gioihan = 20;

// ===== MOTOR =====
#define EnA 27
#define EnB 26
#define In1 15
#define In2 2
#define In3 4
#define In4 16

// ===== LINE SENSOR =====
#define Pin_ss1 34 
#define Pin_ss2 35
#define Pin_ss3 32
#define Pin_ss4 33
#define Pin_ss5 25 

// ===== SERVER CONFIG =====
const char* SERVER_URL = "http://192.168.100.71:5000"; 
String robotID = "AutoX_01";
String currentNode = "KITCHEN";
String currentOrderID = "001";

// ===== RUN STATE =====
bool isMoving = false;
bool isTurning = false;

// ===== PWM =====
const int freq = 1000;
const int resolution = 8;
const int chA = 0;
const int chB = 1;
uint8_t base_speed = 95;
uint8_t turn_speed = 120;

// ===== PATH QUEUE =====
std::vector<String> turnQueue;

// ===== TIMING & SAFETY =====
unsigned long lastJunctionTime = 0;
const unsigned long JUNCTION_COOLDOWN = 1500;  

// ===== OBSTACLE =====
bool isBlocked = false;
unsigned long lastBlockTime = 0;
bool obstacleNotified = false; // Cờ để chỉ báo cáo 1 lần khi bị chặn

// ===== BUZZER + LED =====
// Đã chuyển BUZZER sang 21 để nhường chân 18 cho I2S_BCLK
#define BUZZER 21 
// ĐÃ SỬA: Chuyển chân LED vật cản sang 13 để không tranh giành chân 19 của Loa nữa
#define LED 13

void writeMotorPwm(int pwmLeft, int pwmRight);

// =============================================
// HÀM TẮT ĐÈN LED KHI NÓI XONG
// =============================================
void audio_eof_speech(const char *info){
  digitalWrite(STATUS_LED, LOW);
  Serial.println("✅ Đã nói xong.");
}
void audio_eof_mp3(const char *info){
  digitalWrite(STATUS_LED, LOW);
  Serial.println("✅ Đã phát nhạc xong.");
}

// =============================================
// GỬI BÁO CÁO VẬT CẢN LÊN SERVER 
// =============================================
void sendObstacleAlert(bool blocked) {
  if (WiFi.status() != WL_CONNECTED) return;
  
  HTTPClient http;
  http.begin(String(SERVER_URL) + "/api/report_obstacle");
  http.addHeader("Content-Type", "application/json");

  StaticJsonDocument<128> doc;
  doc["robot_id"] = robotID;
  doc["status"] = blocked ? "BLOCKED" : "CLEAR";

  String payload;
  serializeJson(doc, payload);
  
  int httpCode = http.POST(payload); 
  http.end();
  Serial.printf("[OBSTACLE] Đã báo cáo trạng thái: %s\n", blocked ? "BỊ CHẶN" : "HẾT CHẶN");
}

// =============================================
// REQUEST FULL PATH FROM SERVER
// =============================================
void requestFullPath() {
  turnQueue.clear();

  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("[WiFi] Mất kết nối → fallback STRAIGHT");
    turnQueue.push_back("STRAIGHT");
    return;
  }

  HTTPClient http;
  http.begin(String(SERVER_URL) + "/api/route");
  http.addHeader("Content-Type", "application/json");

  StaticJsonDocument<256> doc;
  doc["robot_id"] = robotID;
  doc["order_id"] = currentOrderID;
  doc["start_node"] = currentNode;

  String payload;
  serializeJson(doc, payload);

  int httpCode = http.POST(payload);
  if (httpCode == 200) {
    String response = http.getString();
    Serial.println("[SERVER] Full path: " + response);

    StaticJsonDocument<1024> respDoc;
    DeserializationError err = deserializeJson(respDoc, response);

    if (!err && respDoc.containsKey("turns")) {
      JsonArray turns = respDoc["turns"].as<JsonArray>();
      for (JsonVariant v : turns) {
        turnQueue.push_back(v.as<String>());
      }
      if (respDoc.containsKey("final_node")) {
        currentNode = respDoc["final_node"].as<String>();
      }
      Serial.printf("[PATH] Nhận được %d lệnh rẽ\n", turnQueue.size());
    }
  } else {
    Serial.printf("[SERVER] Error %d → fallback STRAIGHT\n", httpCode);
    turnQueue.push_back("STRAIGHT");
  }
  http.end();
}

// =============================================
// HANDLE CONTROL
// =============================================
void handleControl() {
  if (server.hasArg("mode")) {
    String m = server.arg("mode");
    if (m == "ON" || m == "LINE") {
      isMoving = true;
      requestFullPath();
      Serial.println("🟢 START + ĐÃ LẤY ĐƯỜNG ĐI NGẮN NHẤT");
    } 
    else if (m == "OFF" || m == "STOP") {
      isMoving = false;
      turnQueue.clear();
      writeMotorPwm(0, 0);
      Serial.println("🔴 STOP");
    }
  }
  server.send(200, "text/plain", "OK");
}

// =============================================
// SETUP
// =============================================
void setup() {
  Serial.begin(115200);
  WiFi.setSleep(false);
  
  // Khởi tạo đèn LED trạng thái
  pinMode(STATUS_LED, OUTPUT);
  digitalWrite(STATUS_LED, LOW);

  // --- THIẾT LẬP I2S CHO AUDIO (PHÁT TIẾNG NÓI) ---
  audio.setPinout(I2S_BCLK, I2S_LRC, I2S_DOUT);
  audio.setVolume(21); // Âm lượng tối đa
  // -----------------------------------------------

  WiFiManager wm;
  // wm.resetSettings();
  wm.autoConnect("AutoX_Robot");

  // --- API LẮNG NGHE LỆNH PHÁT LOA TỪ SERVER ---
  server.on("/speak", []() {
    // Chỉ dùng Text để AI tự nói trực tiếp như loa Sepay
    if (server.hasArg("text")) {
      String speechText = server.arg("text");
      Serial.println("🗣️ AI Đang nói: " + speechText);
      digitalWrite(STATUS_LED, HIGH); // Bật đèn xanh
      audio.connecttospeech(speechText.c_str(), "vi");
      server.send(200, "text/plain", "OK Speaking...");
    } else {
      server.send(400, "text/plain", "Missing 'text' parameter");
    }
  });
  // ---------------------------------------------------------

  // --- CÁC API NHẬN LỆNH TỪ TRANG SETTINGS CỦA WEB ---
  server.on("/settings/vol", []() {
    if (server.hasArg("level")) {
      int vol = server.arg("level").toInt();
      audio.setVolume(vol);
    }
    server.send(200, "text/plain", "OK");
  });

  server.on("/settings/wifi_reset", []() {
    server.send(200, "text/plain", "Resetting WiFi...");
    delay(500);
    WiFi.disconnect(true, true); 
    ESP.restart();
  });

  server.on("/settings/reboot", []() {
    server.send(200, "text/plain", "Rebooting...");
    delay(500);
    ESP.restart();
  });
  // ---------------------------------------------------------

  server.on("/control", handleControl);
  server.on("/status", []() {
    if (isBlocked) server.send(200, "text/plain", "BLOCKED");
    else if (!isMoving) server.send(200, "text/plain", "STOP");
    else server.send(200, "text/plain", "RUNNING");
  });

  server.begin();

  pinMode(In1, OUTPUT); pinMode(In2, OUTPUT);
  pinMode(In3, OUTPUT); pinMode(In4, OUTPUT);
  pinMode(trig, OUTPUT); pinMode(echo, INPUT);
  pinMode(BUZZER, OUTPUT);
  pinMode(LED, OUTPUT); // Đã là chân 13, an toàn cho Loa

  ledcSetup(chA, freq, resolution);
  ledcSetup(chB, freq, resolution);
  ledcAttachPin(EnA, chA);
  ledcAttachPin(EnB, chB);

  pinMode(Pin_ss1, INPUT); pinMode(Pin_ss2, INPUT);
  pinMode(Pin_ss3, INPUT); pinMode(Pin_ss4, INPUT);
  pinMode(Pin_ss5, INPUT);

  Serial.println("✅ AutoX Robot Ready! (Giữ logic cũ, thêm Dừng chờ Server)");
}

// =============================================
// LOOP
// =============================================
void loop() {
  server.handleClient();
  
  // --- DUY TRÌ ÂM THANH I2S ---
  audio.loop(); 

  if (!isMoving) {
    writeMotorPwm(0, 0);
    return;
  }

  // Obstacle detection
  int dist = getDistance();
  if (dist > 0 && dist < gioihan) {
    if (!isBlocked) {
      isBlocked = true;
      lastBlockTime = millis();
      if (!obstacleNotified) {
        sendObstacleAlert(true);
        obstacleNotified = true;
      }
    }
  } else if (millis() - lastBlockTime > 1500) { 
    if (isBlocked) {
      isBlocked = false;
      obstacleNotified = false; 
      sendObstacleAlert(false); 
    }
  }

  if (isBlocked) {
    writeMotorPwm(0, 0);
    digitalWrite(LED, HIGH);
    digitalWrite(BUZZER, millis() % 500 < 250);
    return;
  }

  digitalWrite(LED, LOW);
  digitalWrite(BUZZER, LOW);

  int error = readLinePosition();

  // ----- ĐỌC TRẠNG THÁI CẢM BIẾN (Logic y hệt của bạn) -----
  bool ss1 = !digitalRead(Pin_ss1);
  bool ss2 = !digitalRead(Pin_ss2);
  bool ss3 = !digitalRead(Pin_ss3);
  bool ss4 = !digitalRead(Pin_ss4);
  bool ss5 = !digitalRead(Pin_ss5);

  // 1. Nhận diện Ngã tư bình thường
  bool isJunction = (ss1 && ss5) || (ss2 && ss3 && ss4);

  // 2. Nhận diện Vạch Dừng đặc biệt
  bool isStopPattern = (ss1 && ss2 && !ss3 && ss4 && ss5);

  // ===== XỬ LÝ NGÃ TƯ & QUY TRÌNH CHỜ SERVER =====
  if (!isTurning && (isJunction || isStopPattern) && (millis() - lastJunctionTime > JUNCTION_COOLDOWN)) {
    
    // --- 1. DỪNG HẲN XE LẠI VÀ BÁO HIỆU ---
    writeMotorPwm(0, 0);
    Serial.println("🛑 Chạm ngã tư - Đang dừng chờ lệnh từ Server...");
    
    digitalWrite(BUZZER, HIGH); delay(80); digitalWrite(BUZZER, LOW);
    
    // --- 2. CHỜ LỆNH TỪ SERVER (Tối đa 3 giây) ---
    if (turnQueue.empty()) {
      Serial.println("[PATH] Queue rỗng → Request path mới");
      requestFullPath(); 
      unsigned long waitStart = millis();
      // Vòng lặp chờ 3 giây, vẫn duy trì audio/web để không bị lag
      while (turnQueue.empty() && (millis() - waitStart < 3000)) {
         server.handleClient();
         audio.loop(); 
         delay(10);
      }
    }
    
    // Lấy lệnh sau khi chờ (nếu có)
    String nextTurn = "STRAIGHT"; 
    if (!turnQueue.empty()) {
        nextTurn = turnQueue.front();
    }

    // --- 3. THỰC HIỆN LỆNH ---

    // LOGIC DỪNG TẠI BÀN
    if (nextTurn == "STOP") {
       if (isStopPattern || isJunction) { 
          isTurning = true; // Set cờ để tránh loop
          isMoving = false;
          turnQueue.clear();
          writeMotorPwm(0, 0);
          Serial.println("🎯 ĐÃ ĐẾN ĐÍCH - DỪNG TẠI VẠCH SỌC");
          for(int i=0; i<6; i++){ 
              digitalWrite(BUZZER, HIGH); delay(200); 
              digitalWrite(BUZZER, LOW); delay(200); 
          }
          isTurning = false;
          return;
       }
    }

    // LOGIC RẼ TẠI NGÃ TƯ (Logic y hệt của bạn)
    if (isJunction && nextTurn != "STOP") {
        isTurning = true;
        lastJunctionTime = millis();
        
        if (!turnQueue.empty()) {
             turnQueue.erase(turnQueue.begin());
        }
        
        Serial.print("[PATH] Thực hiện lệnh: "); Serial.println(nextTurn);
        writeMotorPwm(0, 0);
        delay(200); // Dừng ngắn

        unsigned long startTurn = millis();

        if (nextTurn == "LEFT") {
          Serial.println("[TURN] === RẼ TRÁI ===");
          writeMotorPwm(-150, 150); 
          delay(400); // Xoay thoát vạch hiện tại
          
          while (millis() - startTurn < 2600) {
            int ss1_val = !digitalRead(Pin_ss1);
            int ss2_val = !digitalRead(Pin_ss2);
            if (ss1_val || ss2_val) break; // Bắt được line mới
            writeMotorPwm(-130, 195);
            delay(6);
          }
        } 
        else if (nextTurn == "RIGHT") {
          Serial.println("[TURN] === RẼ PHẢI ===");
          writeMotorPwm(150, -150); 
          delay(400); 

          while (millis() - startTurn < 2600) {
            int ss4_val = !digitalRead(Pin_ss4);
            int ss5_val = !digitalRead(Pin_ss5);
            if (ss4_val || ss5_val) break;
            writeMotorPwm(195, -130);
            delay(6);
          }
        } 
        else if (nextTurn == "STRAIGHT") {
          Serial.println("[TURN] Đi thẳng qua ngã tư");
          writeMotorPwm(108, 108);
          delay(550);
        }

        writeMotorPwm(0, 0);
        delay(160);
        isTurning = false;
        return;
    }
  }

  // Chạy line bình thường
  robotMove(error);
}

// ===== CÁC HÀM CÒN LẠI (GIỮ NGUYÊN CỦA BẠN) =====
int readLinePosition() {
  int s1 = !digitalRead(Pin_ss1), s2 = !digitalRead(Pin_ss2), s3 = !digitalRead(Pin_ss3),
      s4 = !digitalRead(Pin_ss4), s5 = !digitalRead(Pin_ss5);
  
  if (!s1 && !s2 && !s3 && !s4 && !s5) return 999;

  int error = 0, count = 0;
  if (s1) { error -= 4; count++; }
  if (s2) { error -= 2; count++; }
  if (s3) { count++; }
  if (s4) { error += 2; count++; }
  if (s5) { error += 4; count++; }
  return count ? error / count : 0;
}

void robotMove(int error) {
  if (error == 999) return;
  int speed = base_speed;
  if (abs(error) >= 2) speed = turn_speed;

  int l = speed, r = speed;
  int corr = abs(error) * 22;

  if (error < 0) { r += corr; l -= corr; }
  else if (error > 0) { l += corr; r -= corr; }

  writeMotorPwm(l, r);
}

// =============================================
// HÀM QUAN TRỌNG: ĐẢO MOTOR TRÁI (In3, In4)
// =============================================
void writeMotorPwm(int pwmLeft, int pwmRight) {
  pwmLeft  = constrain(pwmLeft,  -255, 255);
  pwmRight = constrain(pwmRight, -255, 255);

  // Right motor (EnA)
  if (pwmRight >= 0) {
    digitalWrite(In1, HIGH); digitalWrite(In2, LOW);
  } else {
    digitalWrite(In1, LOW); digitalWrite(In2, HIGH);
  }
  ledcWrite(chA, abs(pwmRight));

  // Left motor (EnB) - ĐẢO LOGIC
  if (pwmLeft >= 0) {
    digitalWrite(In3, LOW); digitalWrite(In4, HIGH); 
  } else {
    digitalWrite(In3, HIGH); digitalWrite(In4, LOW); 
  }
  ledcWrite(chB, abs(pwmLeft));
}

int getDistance() {
  digitalWrite(trig, LOW); delayMicroseconds(2);
  digitalWrite(trig, HIGH); delayMicroseconds(10);
  digitalWrite(trig, LOW);
  long d = pulseIn(echo, HIGH, 15000);
  return (d == 0) ? 999 : d * 0.034 / 2;
}