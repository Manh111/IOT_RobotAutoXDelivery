#include <Arduino.h>
#include <WiFi.h>
#include <WiFiManager.h> 
#include <WebServer.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>
#include <vector>

// ===== CHỈ GIỮ LẠI AUDIO I2S (LOA) =====
#include "Audio.h"

// ===== I2S PINS =====
#define I2S_LRC       5
#define I2S_BCLK      18
#define I2S_DOUT      19

// ===== ĐÈN LED XANH BÁO TRẠNG THÁI NÓI =====
#define STATUS_LED    3
TaskHandle_t AudioTask;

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
#define Pin_ss3 32 // MẮT GIỮA DÙNG ĐỂ DỪNG TẠI ĐIỂM TRẮNG
#define Pin_ss4 33
#define Pin_ss5 25 

// ===== SERVER CONFIG =====
const char* SERVER_URL = "http://172.20.10.5:5000"; 
String robotID = "AutoX_01";
String currentNode = "KITCHEN";
String currentOrderID = "001";

// ===== THÔNG SỐ PID =====
float Kp = 38.0;  
float Ki = 0.02;  
float Kd = 22.0;  

float integral = 0;
float lastError = 0;
// ===================================

// ===== RUN STATE =====
bool isMoving = false;
bool isTurning = false;

// ===== PWM =====
const int freq = 1000;
const int resolution = 8;
const int chA = 0;
const int chB = 1;
uint8_t base_speed = 90;
uint8_t turn_speed = 120;

// ===== PATH QUEUE =====
std::vector<String> turnQueue;

// ===== TIMING & SAFETY =====
unsigned long lastJunctionTime = 0;
const unsigned long JUNCTION_COOLDOWN = 800;  
// Giảm Cooldown để xe luôn sẵn sàng dừng ngay khi chạm vạch trắng
const unsigned long STOP_CONDITION_COOLDOWN = 700; 

// ===== OBSTACLE =====
bool isBlocked = false;
unsigned long lastBlockTime = 0;
bool obstacleNotified = false; 

// ===== BUZZER + LED =====
#define BUZZER 21
#define LED 17

void writeMotorPwm(int pwmLeft, int pwmRight);

// =============================================
// CÁC HÀM CƠ BẢN
// =============================================
void audio_eof_speech(const char *info){
  digitalWrite(STATUS_LED, LOW);
  Serial.println("✅ Đã nói xong.");
}
void audio_eof_mp3(const char *info){
  digitalWrite(STATUS_LED, LOW);
  Serial.println("✅ Đã phát nhạc xong.");
}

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

void updatePositionToServer(String node) {
  if (WiFi.status() != WL_CONNECTED) return;
  HTTPClient http;
  http.begin(String(SERVER_URL) + "/api/update_position");
  http.addHeader("Content-Type", "application/json");
  StaticJsonDocument<128> doc;
  doc["node"] = node;
  String payload;
  serializeJson(doc, payload);
  http.POST(payload);
  http.end();
  Serial.println("📡 Đã báo vị trí về Server: " + node);
}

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
      Serial.printf("[PATH] Nhận được %d lệnh rẽ\n", turnQueue.size());
    }
  } else {
    Serial.printf("[SERVER] Error %d → fallback STRAIGHT\n", httpCode);
    turnQueue.push_back("STRAIGHT");
  }
  http.end();
}

void resetPID() {
  integral = 0;
  lastError = 0;
}

// =============================================
// HÀM ĐIỀU KHIỂN (VỌT ĐI LUÔN)
// =============================================
void handleControl() {
  if (server.hasArg("mode")) {
    String m = server.arg("mode");
    if (m == "ON" || m == "LINE") {
      resetPID(); 
      isMoving = true;
      requestFullPath(); 
      
      if (currentNode != "KITCHEN" && !turnQueue.empty() && turnQueue.front() == "STRAIGHT") {
        Serial.println("🚀 Khởi hành: Đi thẳng vọt khỏi bàn ăn...");
        writeMotorPwm(95, 95); 
        delay(500); 
        
        turnQueue.erase(turnQueue.begin()); 
        lastJunctionTime = millis(); 
      }

      Serial.println("🟢 BẮT ĐẦU CHẠY THEO LINE");
    } 
    else if (m == "OFF" || m == "STOP") {
      isMoving = false;
      turnQueue.clear();
      writeMotorPwm(0, 0);
      Serial.println("🔴 DỪNG XE");
    }
  }
  server.send(200, "text/plain", "OK");
}

// =============================================
// AUDIO TASK (ƯU TIÊN XỬ LÝ LOA)
// =============================================
void AudioLoopTask(void * pvParameters) {
  for(;;) {
    audio.loop(); 
    vTaskDelay(2 / portTICK_PERIOD_MS); 
  }
}

// =============================================
// SETUP
// =============================================
void setup() {
  Serial.begin(115200);
  WiFi.setSleep(false);
  
  pinMode(STATUS_LED, OUTPUT);
  digitalWrite(STATUS_LED, LOW);

  audio.setPinout(I2S_BCLK, I2S_LRC, I2S_DOUT);
  audio.setVolume(21); 

  WiFiManager wm;
  wm.autoConnect("AutoX_Robot");

  server.on("/speak", []() {
    if (server.hasArg("text")) {
      String speechText = server.arg("text");
      Serial.println("🗣️ AI Đang nói: " + speechText);
      digitalWrite(STATUS_LED, HIGH); 
      audio.connecttospeech(speechText.c_str(), "vi");
      server.send(200, "text/plain", "OK Speaking...");
    } else {
      server.send(400, "text/plain", "Missing 'text' parameter");
    }
  });

  server.on("/music", []() {
    if (server.hasArg("mode")) {
      String mode = server.arg("mode");
      if (mode == "play" && server.hasArg("url")) {
        String musicUrl = server.arg("url");
        Serial.println("🎵 DJ Yetla đang lên nhạc: " + musicUrl);
        
        if(audio.isRunning()) audio.stopSong(); 
        
        audio.connecttohost(musicUrl.c_str());
        server.send(200, "text/plain", "Playing...");
      } 
      else if (mode == "stop") {
        Serial.println("🛑 Đã dừng nhạc.");
        audio.stopSong();
        server.send(200, "text/plain", "Stopped");
      }
    } else {
      server.send(400, "text/plain", "Missing parameters");
    }
  });

  server.on("/settings/vol", []() {
    if (server.hasArg("level")) {
      int vol = server.arg("level").toInt();
      audio.setVolume(vol);
    }
    server.send(200, "text/plain", "OK");
  });

  server.on("/settings/wifi_reset", []() {
    server.send(200, "text/plain", "Resetting WiFi...");
    delay(500); WiFi.disconnect(true, true); ESP.restart();
  });

  server.on("/settings/reboot", []() {
    server.send(200, "text/plain", "Rebooting...");
    delay(500); ESP.restart();
  });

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
  pinMode(LED, OUTPUT); 

  ledcSetup(chA, freq, resolution); 
  ledcSetup(chB, freq, resolution); 
  
  ledcAttachPin(EnA, chA); 
  ledcAttachPin(EnB, chB); 

  pinMode(Pin_ss1, INPUT); pinMode(Pin_ss2, INPUT);
  pinMode(Pin_ss3, INPUT); pinMode(Pin_ss4, INPUT);
  pinMode(Pin_ss5, INPUT);

  xTaskCreatePinnedToCore(AudioLoopTask, "AudioTask", 8192, NULL, 2, &AudioTask, 1);

  Serial.println("✅ AutoX Robot Ready! Đã tối ưu hóa Loa.");
}

// =============================================
// LOOP 
// =============================================
void loop() {
  server.handleClient();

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

  // Đọc giá trị từng cảm biến
  bool ss1 = !digitalRead(Pin_ss1);
  bool ss2 = !digitalRead(Pin_ss2);
  bool ss3 = !digitalRead(Pin_ss3);
  bool ss4 = !digitalRead(Pin_ss4);
  bool ss5 = !digitalRead(Pin_ss5);

  String currentCommand = "";
  if (!turnQueue.empty()) {
    currentCommand = turnQueue.front();
  }

  // ===== TRƯỜNG HỢP 1: LỆNH ĐANG LÀ STOP =====
  if (currentCommand == "STOP") {
      robotMove(error); 

      if (!ss3) {
          Serial.println("🚨 PHÁT HIỆN VẠCH TRẮNG - PHANH GẤP!");
          
          writeMotorPwm(-200, -200); 
          delay(120); 
          
          isMoving = false;
          writeMotorPwm(0, 0);
          turnQueue.clear(); 
          
          HTTPClient http;
          http.begin(String(SERVER_URL) + "/api/get_robot_state");
          int httpCode = http.GET();
          if (httpCode == 200) {
            String response = http.getString();
            StaticJsonDocument<512> doc;
            deserializeJson(doc, response);
            if (doc.containsKey("destination")) {
              currentNode = doc["destination"].as<String>();
            }
          }
          http.end();

          updatePositionToServer(currentNode);

          Serial.print("🎯 ĐÃ DỪNG XE VÀ ĐỒNG BỘ VỊ TRÍ TẠI: "); 
          Serial.println(currentNode);
          
          for(int i=0; i<3; i++){ 
              digitalWrite(BUZZER, HIGH); delay(80); 
              digitalWrite(BUZZER, LOW); delay(50); 
          }
          isTurning = false;
          return; 
      }
      return; 
  }

  // ===== TRƯỜNG HỢP 2: LỆNH LÀ RẼ HOẶC ĐI THẲNG =====
  bool isJunction = (ss1 && ss5) || (ss2 && ss3 && ss4);
  
  if (!isTurning && isJunction && (millis() - lastJunctionTime > JUNCTION_COOLDOWN)) {
    
    writeMotorPwm(0, 0);
    Serial.println("🛑 Chạm ngã tư - Đang dừng chờ lệnh từ Server...");
    
    digitalWrite(BUZZER, HIGH); delay(80); digitalWrite(BUZZER, LOW);
    
    if (turnQueue.empty()) {
      Serial.println("[PATH] Queue rỗng → Request path mới");
      requestFullPath(); 
      unsigned long waitStart = millis();
      while (turnQueue.empty() && (millis() - waitStart < 3000)) {
         server.handleClient();
         delay(10);
      }
    }
    
    String nextTurn = "STRAIGHT"; 
    if (!turnQueue.empty()) {
        nextTurn = turnQueue.front();
    }

    if (nextTurn == "STOP") {
        return; 
    }

    // Xử lý các lệnh Rẽ/Thẳng/Quay Đầu
    if (isJunction && nextTurn != "STOP") {
        isTurning = true;
        
        if (!turnQueue.empty()) {
             turnQueue.erase(turnQueue.begin());
        }
        
        Serial.print("[PATH] Thực hiện lệnh: "); Serial.println(nextTurn);
        writeMotorPwm(0, 0);
        delay(200); 

        unsigned long startTurn = millis();

        if (nextTurn == "LEFT") {
          Serial.println("[TURN] === RẼ TRÁI ===");
          writeMotorPwm(-160, 160); 
          delay(400); 
          
          while (millis() - startTurn < 2600) {
            int ss1_val = !digitalRead(Pin_ss1);
            int ss2_val = !digitalRead(Pin_ss2);
            if (ss1_val || ss2_val) break; 
            writeMotorPwm(-130, 180); 
            delay(6);
          }
        } 
        else if (nextTurn == "RIGHT") {
          Serial.println("[TURN] === RẼ PHẢI ===");
          writeMotorPwm(170, -170); 
          delay(400); 

          while (millis() - startTurn < 2600) {
            int ss4_val = !digitalRead(Pin_ss4);
            int ss5_val = !digitalRead(Pin_ss5);
            if (ss4_val || ss5_val) break;
            writeMotorPwm(180, -150); 
            delay(6);
          }
        } 
        else if (nextTurn == "UTURN") {
          Serial.println("[TURN] === QUAY ĐẦU 180 ĐỘ ===");
          writeMotorPwm(170, -170); 
          delay(1000); 
          
          while (millis() - startTurn < 3500) { 
            if (digitalRead(Pin_ss3) == LOW) break;
            writeMotorPwm(180, -180); 
            delay(5);
          }
        }
        else if (nextTurn == "STRAIGHT") {
          Serial.println("[TURN] Đi thẳng qua ngã tư");
          writeMotorPwm(125, 125);
          delay(550);
        }

        writeMotorPwm(0, 0);
        delay(160);
        resetPID(); 
        
        lastJunctionTime = millis(); 
        isTurning = false;
        return;
    }
  }

  robotMove(error);
}

// ===== CÁC HÀM CÒN LẠI =====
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

// ===== HÀM ĐƯỢC SỬA BẰNG PID =====
void robotMove(int error) {
  if (error == 999) return;

  // Tính toán PID
  float P = Kp * (float)error;
  integral += (float)error;
  integral = constrain(integral, -150, 150); 
  float I = Ki * integral;
  float D = Kd * ((float)error - lastError);

  float pidValue = P + I + D;
  lastError = (float)error;

  int l = base_speed + (int)pidValue;
  int r = base_speed - (int)pidValue;

  writeMotorPwm(l, r);
}

void writeMotorPwm(int pwmLeft, int pwmRight) {
  pwmLeft  = constrain(pwmLeft,  -255, 255);
  pwmRight = constrain(pwmRight, -255, 255);

  if (pwmRight >= 0) {
    digitalWrite(In1, HIGH); digitalWrite(In2, LOW);
  } else {
    digitalWrite(In1, LOW); digitalWrite(In2, HIGH);
  }
  ledcWrite(chA, abs(pwmRight));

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
  long d = pulseIn(echo, HIGH, 8000); 
  return (d == 0) ? 999 : d * 0.034 / 2;
}