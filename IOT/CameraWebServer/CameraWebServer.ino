#include "esp_camera.h"
#include <WiFi.h>

#define CAMERA_MODEL_AI_THINKER // Đảm bảo chọn đúng mẫu AI-THINKER
#include "camera_pins.h"

const char* ssid = "Oki";
const char* password = "888888888";

void startCameraServer();
void setupLedFlash(int pin);

void setup() {
  Serial.begin(115200);
  Serial.setDebugOutput(false); // Giảm bớt debug để tăng tốc độ log

  camera_config_t config;
  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer = LEDC_TIMER_0;
  config.pin_d0 = Y2_GPIO_NUM;
  config.pin_d1 = Y3_GPIO_NUM;
  config.pin_d2 = Y4_GPIO_NUM;
  config.pin_d3 = Y5_GPIO_NUM;
  config.pin_d4 = Y6_GPIO_NUM;
  config.pin_d5 = Y7_GPIO_NUM;
  config.pin_d6 = Y8_GPIO_NUM;
  config.pin_d7 = Y9_GPIO_NUM;
  config.pin_xclk = XCLK_GPIO_NUM;
  config.pin_pclk = PCLK_GPIO_NUM;
  config.pin_vsync = VSYNC_GPIO_NUM;
  config.pin_href = HREF_GPIO_NUM;
  config.pin_sscb_sda = SIOD_GPIO_NUM;
  config.pin_sscb_scl = SIOC_GPIO_NUM;
  config.pin_pwdn = PWDN_GPIO_NUM;
  config.pin_reset = RESET_GPIO_NUM;
  
  // 1. TĂNG TỐC ĐỘ XCLK (Tăng tốc độ xử lý cảm biến)
  config.xclk_freq_hz = 20000000; 
  
  config.pixel_format = PIXFORMAT_JPEG;
  config.grab_mode = CAMERA_GRAB_LATEST; // Luôn lấy khung hình mới nhất, giảm độ trễ
  config.fb_location = CAMERA_FB_IN_PSRAM;
  config.fb_count = 2; // Sử dụng 2 buffer để vừa truyền vừa chụp khung hình mới

  // 2. GIẢM ĐỘ PHÂN GIẢI (CỰC KỲ QUAN TRỌNG ĐỂ GIẢM LAG)
  // Thay vì UXGA (1600x1200), dùng VGA (640x480) để AI vẫn nhìn rõ nhưng cực nhanh.
  if(psramFound()){
    config.frame_size = FRAMESIZE_VGA; 
    config.jpeg_quality = 15; // Tăng số này (10-63) để file nhẹ hơn, truyền nhanh hơn
  } else {
    config.frame_size = FRAMESIZE_QVGA;
    config.jpeg_quality = 20;
  }

  // Khởi tạo camera
  esp_err_t err = esp_camera_init(&config);
  if (err != ESP_OK) {
    Serial.printf("Camera init failed with error 0x%x", err);
    return;
  }

  sensor_t * s = esp_camera_sensor_get();
  // 3. TỐI ƯU SENSOR
  s->set_framesize(s, FRAMESIZE_VGA); // Cố định ở VGA để ổn định luồng truyền

  WiFi.begin(ssid, password);
  WiFi.setSleep(false); // Tắt chế độ ngủ của WiFi để duy trì kết nối tốc độ cao

  while (WiFi.status() != WL_CONNECTED) {
    delay(500);
    Serial.print(".");
  }
  Serial.println("\nWiFi connected");

  startCameraServer();

  Serial.print("Camera Ready! IP: http://");
  Serial.println(WiFi.localIP());
}

void loop() {
  delay(10000);
}