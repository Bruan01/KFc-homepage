/*
 * LVGL 渲染层探针 —— 不是产品固件，别把它当 kflow_terminal 的替代品。
 *
 * 它只回答三个问题，每个都对应一组可打印的数字：
 *
 *   1. flush 能不能走通 TFT_eSPI，且仍然由 TFT_eSPI 独占 SPI 总线。
 *      （不让 LVGL 自带的 IDF SPI 驱动接管，是因为两套驱动抢同一条线必然出问题，
 *       而现有固件在 40MHz 上是实测稳定的。）
 *   2. 局部重绘到底省掉了多少像素——这是 v0.10.2 那个「翻页闪一下白」的根因。
 *      旧写法每翻一页都要 fillScreen(153,600 px) 再重画，中间那几十毫秒整屏变白。
 *      这里连续 2 秒把 flush 的像素数打出来，和整屏 76,800 比，就知道闪不闪。
 *   3. 服务端位图这套协议能不能原样落到一个 lv_canvas 上——混合路线成立与否，
 *      就看这个。板子字节流由 scripts/make_lvgl_probe_board.py 用生产编码器生成，
 *      解出来的墨点数必须等于头文件里带的那个常量，位序错了画面照样「看着像字」，
 *      只有计数能抓到。
 *   4. 一次同步取数会把 lv_timer_handler() 饿死多久。串口发 'b' 现场对比，
 *      这条决定了重构的主线工作量到底在哪。实测 flush=0：画面彻底静止 2.5 秒。
 *   5. 把同一段同步 HTTP 搬进 worker 任务之后，真实的一次公网同步（TLS 握手 +
 *      summary JSON + 16KB chunked 位图）期间，loopTask 还能跑出去多少帧。
 *      每个 [sync] 结果都带 flush_during，这是整场重构的验收线。
 *
 * 不碰配对、不碰 OTA、不碰触摸：那些层与渲染无关，重构时原样继承。
 * 网络凭据读的是产品固件写在 NVS 里的那一份，探针只读不写。
 */

#include <Arduino.h>
#include <ArduinoJson.h>
#include <Preferences.h>
#include <TFT_eSPI.h>
#include <WiFi.h>
#include <esp_heap_caps.h>
#include <esp_memory_utils.h>
#include <lvgl.h>
#include <string.h>

#include "board_probe.h"
#include "net_task.h"

// 网络凭据只有一份，在产品固件目录里且被 .gitignore 忽略。
// 探针相对包含它，而不是复制一份到 kflow_lvgl/ 下——复制过来的那份
// 不在 .gitignore 的覆盖范围里，早晚会连着密码一起进仓库。
#include "../kflow_terminal/config.h"

static const int32_t SW = 240;
static const int32_t SH = 320;
static const uint32_t FULL_PIXELS = (uint32_t)SW * (uint32_t)SH;

// 局部重绘的行带高度。带子越窄，单次 flush 越小、闪动越不可见，但 flush 次数和
// 每帧的 setAddrWindow 开销上升；40 行 = 一屏 8 带，先从旧固件的观感持平处试起。
static const int32_t BUF_LINES = 40;

// 与 kflow_terminal.ino 同一套色值，两边可以拿肉眼直接对比。
static const uint16_t C_PAPER = 0xFFFF;
static const uint16_t C_INK = 0x0000;
static const uint16_t C_MUTED = 0x8410;
static const uint16_t C_ACCENT = 0x0320;

TFT_eSPI tft = TFT_eSPI();

static uint8_t *drawBuf1 = nullptr;
static uint8_t *drawBuf2 = nullptr;
static uint16_t *canvasPx = nullptr;
static lv_draw_buf_t canvasBuf;

static lv_obj_t *tickLabel = nullptr;
static uint32_t tickCount = 0;

// canvas 的行跨距。必须用 lv_draw_buf_width_to_stride() 算，不能想当然写 SW*2：
// LVGL 可能按对齐把每行补长，一旦补长而索引还按 SW 走，画出来的就是一刀切斜的字。
static uint32_t canvasStride = (uint32_t)SW * sizeof(uint16_t);

// 自上次上报以来的 flush 统计；loop() 每 2 秒打印并清零。
static uint32_t statFlushes = 0;
static uint32_t statPixels = 0;
static uint32_t statUs = 0;
static uint32_t statMaxUs = 0;

// 另开一个永不清零的累计帧数。"一次公网同步期间 UI 跑了几帧"要拿首尾差值算，
// 而上面那个每 2 秒被清零一次——拿它做差，得到的是一半真一半 wrap 后的数。
// 这类"计数器被复用成两个用途"的 bug，症状永远是数字看着合理但不对。
static uint32_t statFlushTotal = 0;

static lv_obj_t *canvasObj = nullptr;
static lv_obj_t *netLabel = nullptr;
static lv_obj_t *kLabel = nullptr;

Preferences prefs;
static String g_base;
static String g_token;
static bool g_tlsLoose = false;
static uint32_t g_nextSyncAt = 0;
static uint32_t g_syncFlushBase = 0;
static uint32_t g_syncSeq = 0;
static int g_waitKind = 0;  // 在等哪种结果：0 没有 / 1 summary / 2 board
static uint32_t g_lastInk = 0;
static bool g_boardFromNet = false;

// 探针用 30 秒一轮，产品是 300 秒：这里要看的是同一条链路被反复走的样子。
static const uint32_t PROBE_SYNC_MS = 30000;

// 开机时刻。"关联花了多久""第一次同步发生在第几毫秒"都要拿它做基准，
// 不然是拿 millis() 的绝对值在猜。
static uint32_t g_bootAt = 0;

static uint32_t tickCb(void) { return (uint32_t)millis(); }

// LVGL 画完一块脏区就把 RGB565 交到这里。唯一该做的事是把它推给面板，
// 并且推完一定要调 lv_display_flush_ready()，漏掉的话 LVGL 会停在第一帧不再刷新。
static void flushCb(lv_display_t *disp, const lv_area_t *area, uint8_t *px_map) {
  int32_t w = lv_area_get_width(area);
  int32_t h = lv_area_get_height(area);
  uint32_t n = (uint32_t)w * (uint32_t)h;

  uint32_t t0 = micros();
  tft.startWrite();
  tft.setAddrWindow(area->x1, area->y1, w, h);
  // 第三个参数 true：LVGL 在内存里是小端 RGB565，ILI9341 要高位字节在前。
  // 忘了交换的症状不是报错，是满屏颜色错乱——蓝变绿、深浅颠倒，很容易被误判成面板坏了。
  tft.pushColors((uint16_t *)px_map, n, true);
  tft.endWrite();
  uint32_t dt = (uint32_t)(micros() - t0);

  statFlushes++;
  statFlushTotal++;
  statPixels += n;
  statUs += dt;
  if (dt > statMaxUs) statMaxUs = dt;

  lv_display_flush_ready(disp);
}

// 把服务端板子的 1bpp 点阵画进 canvas 的 RGB565 缓冲。
// 与旧固件 drawBoard() 的区别只有落点：那边是 tft.drawBitmap 直接上屏，
// 这边是写进一张纹理，再由 LVGL 决定什么时候重画它——脏区机制才有意义。
static uint32_t paintBoard(const uint8_t *buf, uint32_t len) {
  if (len < 2) return 0;
  uint16_t count = 0;
  memcpy(&count, buf, 2);
  uint32_t off = 2;
  uint32_t ink = 0;

  for (uint16_t i = 0; i < count; i++) {
    if (off + 12 > len) break;
    uint16_t x, y, w, h, stride, color;
    memcpy(&x, buf + off + 0, 2);
    memcpy(&y, buf + off + 2, 2);
    memcpy(&w, buf + off + 4, 2);
    memcpy(&h, buf + off + 6, 2);
    memcpy(&stride, buf + off + 8, 2);
    memcpy(&color, buf + off + 10, 2);
    off += 12;
    size_t bytes = (size_t)stride * (size_t)h;
    if (!stride || !w || !h || off + bytes > len) break;
    // 坐标来自服务端排版，越界就整块丢掉。旧固件靠 TFT_eSPI 自己截边，
    // 直接写缓冲的这边没有这层保护，不判就会写出 canvasPx 之外。
    if ((uint32_t)x + w > (uint32_t)SW || (uint32_t)y + h > (uint32_t)SH) {
      Serial.printf("[board] block %d out of bounds x=%u y=%u w=%u h=%u\n", i, x, y, w, h);
      off += bytes;
      continue;
    }
    for (uint16_t row = 0; row < h; row++) {
      const uint8_t *src = buf + off + (size_t)row * stride;
      uint16_t *dst = canvasPx + (size_t)(y + row) * (canvasStride / sizeof(uint16_t)) + x;
      for (uint16_t col = 0; col < w; col++) {
        if (src[col >> 3] & (0x80 >> (col & 7))) {
          dst[col] = color;
          ink++;
        }
      }
    }
    off += bytes;
  }
  return ink;
}

// 基线测量：同一块 PSRAM 缓冲整屏推一遍要多久。
// 这个数决定局部重绘的可行性——如果 PSRAM→SPI 比内部 RAM 慢到不能接受，
// 绘制缓冲就得挪回内部 RAM，那 LV_MEM/对象内存的盘子就得跟着重算。
static void benchPush(const char *label, uint32_t caps) {
  size_t bandBytes = (size_t)SW * BUF_LINES * sizeof(uint16_t);
  uint16_t *band = (uint16_t *)heap_caps_malloc(bandBytes, caps);
  if (!band) {
    Serial.printf("[bench] %s alloc failed\n", label);
    return;
  }
  for (uint32_t i = 0; i < (uint32_t)(SW * BUF_LINES); i++) band[i] = 0b11011u;
  Serial.printf("[bench] %s ext=%d band=%u\n", label, esp_ptr_external_ram(band) ? 1 : 0,
                (unsigned)bandBytes);

  // 预热一次：第一次 setAddrWindow 带着初始化的开销，混进来会让后面对比失真。
  tft.startWrite();
  tft.setAddrWindow(0, 0, SW, BUF_LINES);
  tft.pushColors(band, SW * BUF_LINES, true);
  tft.endWrite();

  uint32_t t0 = micros();
  for (int i = 0; i < 8; i++) {  // 8 个 40 行带 = 一整屏
    tft.startWrite();
    tft.setAddrWindow(0, 0, SW, BUF_LINES);
    tft.pushColors(band, SW * BUF_LINES, true);
    tft.endWrite();
  }
  uint32_t dt = (uint32_t)(micros() - t0);
  // 单位是微秒，标签别再写成 ms：第一版就在这里把 34.9ms 读成了 34.9s，
  // 一个 1000 倍的误判，而数字本身完全正常——错的是单位，不是测量。
  Serial.printf("[bench] %s fullscreen push = %luus = %lu.%02lums (%lu px)\n", label, dt,
                (unsigned long)(dt / 1000), (unsigned long)(dt % 1000),
                (unsigned long)FULL_PIXELS);
  heap_caps_free(band);
}

static void tickTimerCb(lv_timer_t *t) {
  (void)t;
  tickCount++;
  // 文本变长变短都会重排这块标签，正好把「只有标签那一条变脏」测出来。
  lv_label_set_text_fmt(tickLabel, "lv_timer #%lu  heap %luK  psram %luK",
                        (unsigned long)tickCount, (unsigned long)(ESP.getFreeHeap() / 1024),
                        (unsigned long)(ESP.getFreePsram() / 1024));
}

static void moveCb(void *obj, int32_t v) { lv_obj_set_x((lv_obj_t *)obj, v); }

// 整张 canvas 铺回纸色。重画网络板子之前必须先清，否则上一轮的墨点会叠在
// 新排版下面——服务端每块的坐标和高度都会变，残留不会整齐地留在框外。
static void fillCanvasPaper(void) {
  uint32_t rowPixels = canvasStride / sizeof(uint16_t);
  for (uint32_t r = 0; r < (uint32_t)SH; r++) {
    uint16_t *dst = canvasPx + (size_t)r * rowPixels;
    for (uint32_t c = 0; c < rowPixels; c++) dst[c] = C_PAPER;
  }
}

static String g_netText;
static uint32_t g_lastElapsedMs = 0;
static uint8_t g_lastReused = 0;
static int g_lastStatus = 0;

// 文本没变就不碰 LVGL：省下的不只是一次重绘，而是那一整条标签带每轮都被标脏。
static void setNetLabel(const String &text) {
  if (text == g_netText) return;
  g_netText = text;
  if (netLabel) lv_label_set_text(netLabel, text.c_str());
}

/*
 * loopTask 这一侧的取数收口：只 poll、只解析、只画。
 *
 * 每个结果都带着 flush_during——从投递到收回来，UI 究竟跑出去多少帧。
 * 这个数就是整场重构的验收线：旧架构下它是 0（'b' 命令实测），
 * 现在它必须是有意义的正数，否则"非阻塞"只是文档里的一句话。
 */
static void handleNet(void) {
  NetResult r;
  while (netPoll(r)) {
    uint32_t framesDuring = statFlushTotal - g_syncFlushBase;
    g_lastElapsedMs = r.elapsedMs;
    g_lastReused = r.reused;
    g_lastStatus = r.status;
    Serial.printf("[sync] job=%d status=%d len=%u elapsed=%lums reused=%d flush_during=%lu\n",
                  r.job, r.status, (unsigned)r.len, (unsigned long)r.elapsedMs, r.reused,
                  (unsigned long)framesDuring);
    // 状态只落到 g_last* 三个数上，标签由 updateWifiLabel() 统一渲染。
    // 这里直接写标签的话，两个写入者会让同一行文本每轮来回变。

    if (r.job == NET_JOB_SUMMARY) {
      if (r.status == 200 && r.data) {
        JsonDocument doc;
        DeserializationError err = deserializeJson(doc, r.data);
        if (err) {
          Serial.printf("[sync] json parse failed: %s\n", err.c_str());
        } else {
          int balance = doc["points"]["balance"] | 0;
          int unread = doc["notifications"]["unread"] | 0;
          int rank = doc["points"]["rank"] | 0;
          int rankTotal = doc["points"]["rank_total"] | 0;
          uint32_t refresh = doc["refresh_seconds"] | 300;
          long epoch = doc["epoch"] | 0;
          Serial.printf("[sync] user=%s balance=%d unread=%d rank=%d/%d refresh=%lus epoch=%ld\n",
                        (const char *)(doc["user"]["username"] | "?"), balance, unread, rank,
                        rankTotal, (unsigned long)refresh, epoch);
          char buf[48];
          if (rank > 0) {
            snprintf(buf, sizeof(buf), "K %d  N %d  R %d/%d", balance, unread, rank, rankTotal);
          } else {
            // rank=0 是"没上榜"，不是"第 0 名"。产品固件同一条规矩。
            snprintf(buf, sizeof(buf), "K %d  N %d", balance, unread);
          }
          lv_label_set_text(kLabel, buf);
          if (epoch > 1700000000L) {
            struct timeval tv;
            tv.tv_sec = (time_t)epoch;
            tv.tv_usec = 0;
            settimeofday(&tv, nullptr);
          }
          g_nextSyncAt = millis() + refresh * 1000UL;
        }
      }
      // 紧接着要一张真实位图：这条才是 16KB chunked + 连接复用的完整路径
      g_syncFlushBase = statFlushTotal;
      g_waitKind = netPost(NET_JOB_BOARD, &g_syncSeq) ? 2 : 0;
    } else {
      if (r.status == 200 && r.data && r.len > 2) {
        fillCanvasPaper();
        g_lastInk = paintBoard(r.data, r.len);
        g_boardFromNet = true;
        lv_obj_invalidate(canvasObj);
        Serial.printf("[board] 用网络板子覆盖内嵌测试：len=%u ink=%lu\n", (unsigned)r.len,
                      (unsigned long)g_lastInk);
      } else {
        Serial.printf("[board] 网络取板失败 status=%d len=%u，保留内嵌板子\n", r.status,
                      (unsigned)r.len);
      }
      g_waitKind = 0;
    }
    // 所有权在这里交回 loopTask，也必须在这里结束。
    if (r.data) free(r.data);
  }

  // 到点投一次。投不出去（上一条还在处理）就下一轮再试——这里等，就等于
  // 把整个改造的前提自己拆掉。
  if (!g_waitKind && WiFi.status() == WL_CONNECTED && (int32_t)(millis() - g_nextSyncAt) >= 0) {
    uint32_t conns = 0, reuse = 0;
    uint8_t lastReused = 0;
    netStats(&conns, &reuse, &lastReused);
    g_syncFlushBase = statFlushTotal;
    if (netPost(NET_JOB_SUMMARY, &g_syncSeq)) {
      g_waitKind = 1;
      Serial.printf("[sync] posted summary at %lums (conns=%lu reuse=%lu)\n",
                    (unsigned long)millis(), (unsigned long)conns, (unsigned long)reuse);
    }
    g_nextSyncAt = millis() + PROBE_SYNC_MS;
  }
}


/*
 * 串口 'b'：量「一次同步 HTTP 会让 UI 冻多久」。
 *
 * 现有固件的取数是同步的——httpGet() 里一路 while 到收完为止，2~10 秒都实测过。
 * 旧渲染器对此无感（本来就是整屏重画一次），但 LVGL 不一样：lv_timer_handler()
 * 不跑就没有任何帧，动画停在原地，触摸也要等它回来。
 *
 * 所以分两段各 2.5 秒对着量：
 *   第一段只 delay，不碰 LVGL —— 模拟今天的同步取数。
 *   第二段 delay 和 lv_timer_handler 交替 —— 模拟改成非阻塞之后。
 * flush 次数的差值就是代价。这是重构真正的门槛，跟画得好不好看无关。
 */
static void measureBlocking(uint32_t ms) {
  // 用 statFlushTotal 而不是 statFlushes：后者每 2 秒被上报器清零，而这里两段各
  // 2.5 秒，正好可能跨越一次清零，差值会借位成一个天文数字。网络搬进 worker 之后
  // 帧是持续不断的，这个坑从"偶尔"变成"必然"。
  uint32_t f0 = statFlushTotal;
  uint32_t t0 = millis();
  while ((uint32_t)(millis() - t0) < ms) delay(50);
  uint32_t blocked = statFlushTotal - f0;

  f0 = statFlushTotal;
  t0 = millis();
  while ((uint32_t)(millis() - t0) < ms) {
    uint32_t wait = lv_timer_handler();
    delay(wait && wait < 20 ? wait : 5);
  }
  uint32_t ticking = statFlushTotal - f0;

  Serial.printf("[block] %lums 同步等待：flush=%lu（画面静止）  同样时长带 tick：flush=%lu\n",
                (unsigned long)ms, (unsigned long)blocked, (unsigned long)ticking);
}

void setup() {
  Serial.begin(115200);
  delay(400);  // 等 CDC 枚举，否则前几行日志在部分主机上丢掉
  g_bootAt = millis();

  Serial.printf("\n=== kflow lvgl probe ===\n");
  Serial.printf("lvgl %d.%d.%d  arduino-esp32 %s\n", LVGL_VERSION_MAJOR, LVGL_VERSION_MINOR,
                LVGL_VERSION_PATCH, ESP.getCoreVersion());

  tft.init();
  tft.setRotation(0);
  tft.fillScreen(C_PAPER);

  Serial.printf("[psram] total=%u free=%u\n", (unsigned)ESP.getPsramSize(),
                (unsigned)ESP.getFreePsram());

  size_t bufBytes = (size_t)SW * BUF_LINES * sizeof(uint16_t);
  uint32_t psramCaps = MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT;
  drawBuf1 = (uint8_t *)heap_caps_malloc(bufBytes, psramCaps);
  drawBuf2 = (uint8_t *)heap_caps_malloc(bufBytes, psramCaps);
  if (!drawBuf1 || !drawBuf2) {
    Serial.printf("[setup] PSRAM alloc failed buf1=%p buf2=%p\n", drawBuf1, drawBuf2);
    while (true) delay(1000);
  }

  benchPush("psram", psramCaps);
  benchPush("internal", MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);

  lv_init();
  lv_tick_set_cb(tickCb);

  // 跨距必须等 lv_init() 之后才算。lv_draw_buf_width_to_stride() 不是纯函数：它经
  // default_handlers.width_to_stride_cb 转发，而这张表要到 lv_init() 内部的
  // lv_draw_buf_init_handlers() 才装上。在那之前回调是 NULL，函数直接 return 0——
  // 实测踩过：0 一路传染成「按 0 字节分配 canvas」，拿到空指针，不判就是写野内存。
  canvasStride = lv_draw_buf_width_to_stride(SW, LV_COLOR_FORMAT_RGB565);
  if (!canvasStride) {
    Serial.printf("[canvas] stride=0：lv_init() 未完成，LVGL 尚未就绪\n");
    while (true) delay(1000);
  }
  canvasPx = (uint16_t *)heap_caps_malloc((size_t)canvasStride * SH, psramCaps);
  if (!canvasPx) {
    Serial.printf("[setup] PSRAM alloc failed canvas=0x%x\n", (unsigned)canvasPx);
    while (true) delay(1000);
  }
  Serial.printf("[canvas] width_to_stride(%d)=%u (SW*2=%d)\n", (int)SW, (unsigned)canvasStride,
                (int)(SW * 2));
  Serial.printf("[setup] draw buf=%u x2  canvas=%u  ext=%d/%d/%d\n", (unsigned)bufBytes,
                (unsigned)(canvasStride * SH), esp_ptr_external_ram(drawBuf1) ? 1 : 0,
                esp_ptr_external_ram(drawBuf2) ? 1 : 0, esp_ptr_external_ram(canvasPx) ? 1 : 0);

  lv_display_t *disp = lv_display_create(SW, SH);
  lv_display_set_color_format(disp, LV_COLOR_FORMAT_RGB565);
  lv_display_set_buffers(disp, drawBuf1, drawBuf2, (uint32_t)bufBytes,
                         LV_DISPLAY_RENDER_MODE_PARTIAL);
  lv_display_set_flush_cb(disp, flushCb);

  lv_obj_t *scr = lv_screen_active();
  lv_obj_set_style_bg_color(scr, lv_color_hex(C_PAPER), 0);
  lv_obj_set_style_text_color(scr, lv_color_hex(C_INK), 0);

  // 底层：一整张全屏 canvas，服务端位图铺在这里。排版坐标完全由字节流决定，
  // 固件不再持有任何「文字位置」的知识——这一条是混合路线的全部价值所在。
  // 9.6 的签名是 (buf, w, h, cf, stride, data, data_size)，返回 lv_result_t。
  // 不接返回值是危险的：stride 与 data_size 不自洽时它直接回 LV_RESULT_INVALID，
  // 而 canvas 照样能创建，症状是一屏雪花而不是报错。
  lv_result_t bufRes =
      lv_draw_buf_init(&canvasBuf, SW, SH, LV_COLOR_FORMAT_RGB565, canvasStride, canvasPx,
                       (uint32_t)canvasStride * SH);
  Serial.printf("[canvas] draw_buf_init=%d\n", (int)bufRes);
  if (bufRes != LV_RESULT_OK) {
    while (true) delay(1000);
  }
  canvasObj = lv_canvas_create(scr);
  lv_canvas_set_draw_buf(canvasObj, &canvasBuf);

  fillCanvasPaper();
  uint32_t ink = paintBoard(PROBE_BOARD, PROBE_BOARD_LEN);
  // 交叉验证：服务端生成时数出来的墨点数必须和这里解出来的一致。
  // 不一致就是位序或 stride 判断错了，这时候屏幕上的字看起来也可能是「对的」，
  // 所以只信这个数，不信眼睛。
  Serial.printf("[board] ink=%lu expect=%lu %s  text=\"%s\"\n", (unsigned long)ink,
                (unsigned long)PROBE_BOARD_INK_BITS,
                ink == PROBE_BOARD_INK_BITS ? "MATCH" : "MISMATCH", PROBE_BOARD_TEXT);
  lv_obj_invalidate(canvasObj);

  // 上层：LVGL 原生对象，只画 ASCII 和几何图形。
  lv_obj_t *title = lv_label_create(scr);
  lv_label_set_text(title, "LVGL PROBE");
  lv_obj_set_style_text_font(title, &lv_font_montserrat_20, 0);
  lv_obj_set_style_text_color(title, lv_color_hex(C_INK), 0);
  lv_obj_set_pos(title, 12, 12);

  lv_obj_t *rule = lv_obj_create(scr);
  lv_obj_set_size(rule, 216, 2);
  lv_obj_set_pos(rule, 12, 40);
  lv_obj_set_style_bg_color(rule, lv_color_hex(C_ACCENT), 0);
  lv_obj_set_style_border_width(rule, 0, 0);
  lv_obj_set_style_radius(rule, 0, 0);

  tickLabel = lv_label_create(scr);
  lv_label_set_text(tickLabel, "lv_timer #0");
  lv_obj_set_style_text_color(tickLabel, lv_color_hex(C_MUTED), 0);
  lv_obj_set_pos(tickLabel, 12, 258);
  lv_timer_create(tickTimerCb, 1000, nullptr);

  // 规则线（y=40）和板子上沿（y=92）之间是空带，两条状态标签放这里，
  // 不会和任何服务端位图重叠——重叠了就没法判断那一行脏区是谁贡献的。
  netLabel = lv_label_create(scr);
  lv_label_set_text(netLabel, "wifi ...");
  lv_obj_set_style_text_color(netLabel, lv_color_hex(C_MUTED), 0);
  lv_obj_set_pos(netLabel, 12, 48);

  kLabel = lv_label_create(scr);
  lv_label_set_text(kLabel, "K -  N -");
  lv_obj_set_style_text_font(kLabel, &lv_font_montserrat_16, 0);
  lv_obj_set_style_text_color(kLabel, lv_color_hex(C_ACCENT), 0);
  lv_obj_set_pos(kLabel, 12, 68);

  // 一个持续移动的小方块：它每帧只让 40x40 变脏，是局部重绘最直接的示波器。
  lv_obj_t *sq = lv_obj_create(scr);
  lv_obj_set_size(sq, 40, 40);
  lv_obj_set_style_bg_color(sq, lv_color_hex(C_ACCENT), 0);
  lv_obj_set_style_border_width(sq, 0, 0);
  lv_obj_set_style_radius(sq, 8, 0);
  lv_obj_set_y(sq, 274);
  lv_anim_t a;
  lv_anim_init(&a);
  lv_anim_set_var(&a, sq);
  lv_anim_set_exec_cb(&a, moveCb);
  lv_anim_set_values(&a, 8, 188);
  lv_anim_set_duration(&a, 1600);
  lv_anim_set_playback_duration(&a, 1600);
  lv_anim_set_repeat_count(&a, LV_ANIM_REPEAT_INFINITE);
  lv_anim_start(&a);

  // ── 网络层接入 ────────────────────────────────────────────────────────────
  // 只读打开 NVS：探针没有资格改产品固件写下的配对凭据，读到什么就用什么。
  // 这一步必须在 netTaskStart 之前完成——worker 一旦起来就不再碰 Preferences，
  // 两个任务同时开同一个 namespace 是未定义行为。
  prefs.begin("kflow", true);
  g_token = prefs.getString("token", "");
  String savedBase = prefs.getString("base", "");
  g_base = (savedBase.startsWith("http://") || savedBase.startsWith("https://"))
               ? savedBase
               : String(KFLOW_BASE);
  g_tlsLoose = prefs.getBool("tlsloose", false);
  prefs.end();
  Serial.printf("[net] base=%s token=%s tls=%s\n", g_base.c_str(),
                g_token.length() ? "yes" : "NONE", g_tlsLoose ? "LOOSE" : "PINNED");

  // 不等 Wi-Fi。begin() 之后立刻返回，连上没有、什么时候连上，由 handleNet()
  // 每轮查一次状态决定——这里加一个 while 等待，整个探针就白做了。
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.printf("[wifi] associating with %s (non-blocking)\n", WIFI_SSID);

  netTaskStart(g_base, g_token, g_tlsLoose);
  // 首轮等连上再投；这里给 4 秒，只是别让第一条日志抢在关联完成之前。
  g_nextSyncAt = millis() + 4000;

  Serial.printf("[setup] ready\n");
}

uint32_t lastReport = 0;
static bool g_wasConnected = false;
static uint32_t g_wifiSince = 0;
static uint32_t g_nextWifiLog = 0;
static bool g_scanned = false;

// 关联没成功时，"一句话都没打"和"打得太少"是两种完全不同的故障。
// 所以断线期间每 5 秒报一次状态，第 12 秒做一次同步扫描。
// 扫描是 loopTask 里的同步调用，它会把 UI 冻住几秒——这不是疏漏，是要顺便
// 量的第二个数：一次同步阻塞操作在 LVGL 下到底是几帧。
static void wifiDiagnose(void) {
  if (g_wasConnected) return;
  uint32_t now = millis();
  if (g_scanned || (int32_t)(now - g_bootAt) < 12000) return;
  g_scanned = true;
  uint32_t f0 = statFlushTotal;
  uint32_t t0 = now;
  int n = WiFi.scanNetworks(false, true);
  uint32_t cost = (uint32_t)(millis() - t0);
  Serial.printf("[scan] %d nets in %lums  flush_during=%lu（同步调用把 UI 冻成这样）\n", n,
                (unsigned long)cost, (unsigned long)(statFlushTotal - f0));
  for (int i = 0; i < n && i < 16; i++) {
    Serial.printf("[scan]  ch=%2d rssi=%4d  %s%s\n", WiFi.channel(i), (int)WiFi.RSSI(i),
                  WiFi.SSID(i).c_str(), WiFi.SSID(i) == WIFI_SSID ? "   <== ours" : "");
  }
  WiFi.scanDelete();
}

// Wi-Fi 状态行。netLabel 只有这一个写入者：取数那边只更新 g_last* 这几个数，
// 由这里统一渲染成一句话。两个地方抢着写同一标签，文本就会每轮来回变，
// 那条标签带每轮都脏——自己给"局部重绘"制造噪声，测出来的 avgpx 就没法看了。
static void updateWifiLabel(void) {
  bool now = (WiFi.status() == WL_CONNECTED);
  if (now && !g_wasConnected) {
    g_wasConnected = true;
    g_wifiSince = millis();
    Serial.printf("[wifi] connected ip=%s rssi=%d after %lums\n",
                  WiFi.localIP().toString().c_str(), (int)WiFi.RSSI(),
                  (unsigned long)(g_wifiSince - g_bootAt));
  } else if (!now && g_wasConnected) {
    g_wasConnected = false;
    Serial.printf("[wifi] lost at %lums\n", (unsigned long)millis());
  }
  if (!g_wasConnected) {
    wifiDiagnose();
    if ((int32_t)(millis() - g_nextWifiLog) >= 0) {
      g_nextWifiLog = millis() + 5000;
      Serial.printf("[wifi] status=%d assoc=%lums ip=%s\n", (int)WiFi.status(),
                    (unsigned long)(millis() - g_bootAt),
                    WiFi.localIP().toString().c_str());
    }
    setNetLabel("wifi associating...");
    return;
  }
  char buf[64];
  snprintf(buf, sizeof(buf), "wifi %d  http %d  %lums %s", (int)WiFi.RSSI(), g_lastStatus,
           (unsigned long)g_lastElapsedMs, g_lastReused ? "reuse" : "newconn");
  setNetLabel(String(buf));
}

void loop() {
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == 'b') measureBlocking(2500);  // 同步取数的代价，见函数注释
    if (c == 's') {                        // 立刻催一轮，不用等 30 秒
      g_nextSyncAt = 0;
      g_waitKind = 0;
      Serial.printf("[sync] forced\n");
    }
  }

  updateWifiLabel();
  handleNet();

  uint32_t wait = lv_timer_handler();
  uint32_t now = millis();

  if (now - lastReport >= 2000) {
    uint32_t span = now - lastReport;
    lastReport = now;
    uint32_t avgPx = statFlushes ? statPixels / statFlushes : 0;
    // 关键是 avgpx 那一栏：单次 flush 只碰整屏的百分之几。
    // 旧写法翻一页 = fillScreen 76800 px 起步，整屏白一下约 35ms；
    // 这里如果 avgpx 只有几百到一两千，脏区机制就是真的在工作。
    Serial.printf(
        "[perf] %lums flush=%lu pushed=%lu avgpx=%lu (%lu%% screen/flush) "
        "avg=%luus max=%luus heap=%lu psram=%lu\n",
        (unsigned long)span, (unsigned long)statFlushes, (unsigned long)statPixels,
        (unsigned long)avgPx, (unsigned long)(avgPx * 100 / FULL_PIXELS),
        (unsigned long)(statFlushes ? statUs / statFlushes : 0), (unsigned long)statMaxUs,
        (unsigned long)(ESP.getFreeHeap() / 1024), (unsigned long)(ESP.getFreePsram() / 1024));
    statFlushes = 0;
    statPixels = 0;
    statUs = 0;
    statMaxUs = 0;
  }

  if (wait && wait < 50) delay(wait);
}
