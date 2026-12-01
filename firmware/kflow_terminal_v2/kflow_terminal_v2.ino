/*
 * KFlow 桌面终端 v2 · LVGL 骨架（取数不挡画面）
 *
 * 这一版只改"怎么画、什么时候等"，不改"说什么话"：
 *   · 协议一字未动 —— 还是 /api/terminal/summary + /api/terminal/textboard，
 *     令牌、位图格式、NVS 键名全与 0.11.0 通用。已配对的板子烧上来就能继续用。
 *   · 画的东西也一样 —— 首屏小 K + 五屏数据页 + 页眉页脚，坐标照搬。
 *
 * 真正换掉的是两件事：
 *
 * 1) 渲染从"逐块直绘 SPI"换成 LVGL 对象树。好处不是好看，是脏区可算：
 *    旧固件每秒重画时钟那行字时要连整块背景一起刷，LVGL 只刷那两个字。
 *    呼吸和眨眼也从"手算 dy"变成图层移动——眼睛是立绘的子对象，
 *    不可能再出现"眨眼忘减 dy 跳 3 像素"那种 bug。
 *
 * 2) 取数从 loopTask 挪进 worker 任务（net_task.cpp）。旧固件里一次公网
 *    TLS 握手要占着 loopTask 2.7~9.9 秒，这期间画面是死的（实测 delay
 *    2500ms 期间 flush=0）。搬走之后同一次 9865ms 的握手，UI 跑出去 599 帧。
 *    见 docs/terminal.md §7.14。
 *
 * 因为"等"变成了"稍后回"，所有动作都改成投递 + 回执两段：
 *   投递：netPost(job)      —— 立刻返回，画面继续动
 *   回执：handleNet()       —— loop 里取结果，解析、上色、提示
 * 于是这一版里没有任何一处 delay(1300) 之类的"停下来给你看个提示"。
 * 提示用 uiToast（画在顶层，到点自己消失），画面不会因为一个反馈而冻住。
 *
 * config.h 用相对路径引产品目录的那份，不复制：复制一份出来就绕过了
 * .gitignore 对 firmware/kflow_terminal/config.h 的覆盖，WiFi 密码会被提交。
 *
 * 还没搬过来的（故意留下，不在这次的验收口径里）：配对、OTA、校准页。
 * 撞到就记一条日志说明缺什么，不假装能用。
 *
 * 依赖库：LVGL 9.6、TFT_eSPI（Bodmer）、ArduinoJson 7.x
 */

#include <Arduino.h>
#include <WiFi.h>
#include <ArduinoJson.h>
#include <TFT_eSPI.h>
#include <Preferences.h>
#include <esp_random.h>
#include <sys/time.h>
#include <ctype.h>

#include <lvgl.h>

#include "../kflow_terminal/config.h"

#include "net_task.h"
#include "state.h"
#include "ui_lvgl.h"

#ifndef KFLOW_BASE
#error "缺少 config.h：先复制 firmware/kflow_terminal/config.example.h 并填入 WiFi 与服务地址"
#endif

// ---------------------------------------------------------------- 常量

static const int PIN_BUTTON = 0;  // BOOT 键，按下为 LOW
static const long LONG_PRESS_MS = 3000;
static const uint32_t TAP_DEBOUNCE_MS = 400;
static const uint32_t TOUCH_PROBE_MS = 60;

// WiFi 是非阻塞的：开机就 begin()，之后每轮 loop 看一眼状态。
// 旧固件在这里 WiFi.waitForConnectResult(15000)，屏幕那 15 秒是白的。
static const uint32_t WIFI_RETRY_MS = 15000;
static const uint32_t WIFI_GIVEUP_MS = 20000;  // 超过这个还没连上才敢说"连不上"

static const uint32_t ATTENTION_MS = 20000;
static const uint32_t ATTENTION_HOLD_OFF_MS = 30000;
static const uint32_t SPLASH_POLL_ALERT_MS = 60000;
static const uint32_t SPLASH_POLL_IDLE_MS = 300000;

static const uint32_t BOARD_TTL_MS = 90000;
static const size_t BOARD_MAX_BYTES = 16384;

#ifndef IDLE_TO_SPLASH_SECONDS
#define IDLE_TO_SPLASH_SECONDS 60
#endif
// 触摸的两个开关与 config.h 同源：压力层管"有没有按"，坐标层管"按在哪"，
// 后者实际能不能用取决于有没有校准数据（view.calValid），不取决于这个宏。
#ifndef TOUCH_ENABLED
#define TOUCH_ENABLED 0
#endif
#ifndef TOUCH_TAP_ENABLED
#define TOUCH_TAP_ENABLED 1
#endif
#ifndef DEBUG_SERIAL
#define DEBUG_SERIAL 1
#endif
#ifndef TOUCH_Z_MIN
#define TOUCH_Z_MIN 150
#endif
#ifndef TOUCH_Z_MAX
#define TOUCH_Z_MAX 3950
#endif
#ifndef TOUCH_TAP_STREAK
#define TOUCH_TAP_STREAK 2
#endif

// 呼吸节奏照搬 0.11.0：幅度 2px、12 步约 4.4 秒，两端各停几步。
static const int8_t BREATH_PATTERN[] = {0, 0, 1, 1, 2, 2, 2, 2, 1, 1, 0, 0};
static const uint32_t BREATH_STEP_MS = 370;
static const uint32_t BLINK_CLOSED_MS = 110;
static const uint32_t BLINK_QUICK_MS = 150;
static const uint32_t BLINK_GAP_MIN_MS = 2600;
static const uint32_t BLINK_GAP_MAX_MS = 7200;

#if DEBUG_SERIAL
#define LOGF(...) Serial.printf(__VA_ARGS__)
#else
#define LOGF(...) \
  do {            \
  } while (0)
#endif

enum ButtonEvent { BTN_NONE, BTN_SHORT, BTN_LONG };

// 校准值没写死在编译期而是存 NVS：改一次不用重烧一次。下面的 fallback 只在
// 一次都没校准过时兜底，精度不可信，仅保证不崩；判"能不能用"看 view.calValid。
static const uint16_t TOUCH_CAL_FALLBACK[5] = {320, 3560, 340, 3620, 1};

void logStatus(void);
void wifiTick(void);
void wifiStart(void);
void handleNet(void);
void syncNow(void);
void postSummary(void);
void enterData(void);
void showSplash(void);
void nextPage(void);
void doCheckIn(void);
void markAllRead(void);
void resetIdleAnim(void);
bool consumeNoticeSignal(void);
bool touchTapped(int *outX, int *outY);
ButtonEvent pollButton(void);

TFT_eSPI tft = TFT_eSPI();
Preferences prefs;

// state.h 声明的唯一写权在这里：只有这个文件给 snap / view 赋值。
Snapshot snap;
UiView view;

String g_token;
char g_base[80] = KFLOW_BASE;
bool g_tlsLoose = false;

int g_refreshSeconds = REFRESH_FALLBACK_SECONDS;
uint32_t g_seenNoticeId = 0;
uint32_t g_nextSyncAt = 0;
uint32_t g_nextSplashPoll = 0;
uint32_t g_lastInputAt = 0;
uint32_t g_attnUntil = 0;
bool g_pendingNotice = false;
bool g_syncInFlight = false;

// 每个 job 投递时记一笔"当时第几帧、多少像素、几毫秒"，回执时做差。
// 这套架构要证明的只有一件事：请求在跑的这段时间里画面还在动。
// 光说"非阻塞"没用，得能在日志里直接读出那 10 秒里刷了几帧、动了多少像素。
// 用的是永不清零的 flushTotal 做差，不是"每秒重置的计数器"——后者拿来做差
// 会把跨秒的那几帧算丢。
struct JobTrace {
  uint32_t flushAt = 0;
  uint32_t pixelsAt = 0;
  uint32_t loopsAt = 0;
  uint32_t msAt = 0;
};
JobTrace gTrace[8];

// loop 转了多少圈。这个数字比 flush 更硬：flush 只有在"画面确实脏了"时才发生，
// 而"请求占着 loopTask"会让 loop 一圈都不转。取数期间 loop 圈数照常涨，
// 才是这套架构成立的证据。
volatile uint32_t gLoopPasses = 0;

void tracePost(int job) {
  UiStats st;
  uiStats(&st);
  gTrace[job & 7].flushAt = st.flushTotal;
  gTrace[job & 7].pixelsAt = st.pixels;
  gTrace[job & 7].loopsAt = gLoopPasses;
  gTrace[job & 7].msAt = millis();
}

void traceDone(int job) {
  UiStats st;
  uiStats(&st);
  const JobTrace &t = gTrace[job & 7];
  uint32_t frames = st.flushTotal - t.flushAt;
  uint32_t loops = gLoopPasses - t.loopsAt;
  uint32_t dur = millis() - t.msAt;
  uint32_t px = st.pixels - t.pixelsAt;
  LOGF("[ui] job %d window %lums: loop +%u, %u flushes = %lu fps, %lu px\n", job,
       (unsigned long)dur, (unsigned)loops, (unsigned)frames,
       dur ? (unsigned long)((uint64_t)frames * 1000UL / dur) : 0UL, (unsigned long)px);
}

// 中文位图的本地副本。worker 交回来的那块内存归 loopTask 所有、用完即 free，
// 想留住内容就必须自己拷一份——所以这里持有的是"译完了的成品"，不是中间缓冲。
struct BoardCache {
  bool valid = false;
  uint32_t len = 0;
  uint32_t at = 0;
  uint8_t *data = nullptr;
};
BoardCache g_boards[2];

// WiFi 状态机
wl_status_t g_lastWifiStatus = WL_NO_SHIELD;
bool g_wifiWasConnected = false;
uint32_t g_wifiRetryAt = 0;
uint32_t g_wifiStartedAt = 0;

// 触摸探针：与 0.11.0 同一套判据，只是画面上不再自己画调试数字。
struct TouchProbe {
  uint16_t lastX = 0, lastY = 0, lastZ = 0;
  uint16_t minX = 0xFFFF, maxX = 0, minY = 0xFFFF, maxY = 0;
  uint16_t minZ = 0xFFFF, maxZ = 0;
  uint32_t samples = 0, pressed = 0, zeroXy = 0;
} probe;
uint32_t g_lastProbeAt = 0;
uint16_t g_touchCal[5] = {320, 3560, 340, 3620, 1};

// 待机动画
int g_breathIdx = 0;
uint8_t g_breathDy = 0;
uint32_t g_breathAt = 0;
uint8_t g_blinkState = 0;
uint8_t g_blinkBurst = 0;
uint32_t g_blinkAt = 0;

// ---------------------------------------------------------------- 时钟

bool clockReady() { return time(nullptr) > 1700000000; }

void clockSetTimezone() {
  setenv("TZ", "CST-8", 1);
  tzset();
}

// SNTP 要在 WiFi 连上之后再启动，否则首个请求发不出去，之后就一直是 --:--。
void clockBegin() {
  configTime(8 * 3600, 0, "ntp.aliyun.com", "ntp.tencent.com", "pool.ntp.org");
  clockSetTimezone();  // configTime 会重写 TZ，这里再兜一次
  LOGF("[clock] sntp started\n");
}

// 服务端时间兜底。很多网络屏蔽 UDP/123，NTP 对不上时就用接口里的 epoch。
void applyEpoch(time_t epoch) {
  if (epoch <= 1700000000) return;
  struct timeval tv;
  tv.tv_sec = epoch;
  tv.tv_usec = 0;
  settimeofday(&tv, nullptr);
}

// ---------------------------------------------------------------- WiFi

void wifiStart() {
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  g_wifiStartedAt = millis();
  g_wifiRetryAt = millis() + WIFI_RETRY_MS;
  LOGF("[wifi] begin ssid=%s (non-blocking)\n", WIFI_SSID);
}

void wifiRetry() {
  LOGF("[wifi] retry status=%d\n", (int)WiFi.status());
  WiFi.disconnect(false);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  g_wifiRetryAt = millis() + WIFI_RETRY_MS;
}

// 每轮都跑：状态变了记一行，连上/掉线各做一次该做的事。绝不在这里等。
void wifiTick() {
  wl_status_t st = WiFi.status();
  if (st != g_lastWifiStatus) {
    g_lastWifiStatus = st;
    LOGF("[wifi] status=%d rssi=%d ip=%s\n", (int)st, (int)WiFi.RSSI(),
         st == WL_CONNECTED ? WiFi.localIP().toString().c_str() : "-");
  }

  if (st == WL_CONNECTED) {
    view.wifiFailed = false;
    if (g_wifiWasConnected) return;  // 已经处理过这次连接了

    g_wifiWasConnected = true;
    view.offline = false;
    LOGF("[wifi] connected rssi=%d\n", (int)WiFi.RSSI());
    if (!clockReady()) clockBegin();
    if (view.hasToken) {
      syncNow();  // 掉线期间攒的"离线"状态要靠这一次真正同步摘掉
    } else {
      uiRenderSplash();
    }
    return;
  }

  // 没连上
  g_wifiWasConnected = false;
  view.offline = true;
  if ((int32_t)(millis() - g_wifiStartedAt) >= 0 &&
      millis() - g_wifiStartedAt > WIFI_GIVEUP_MS && !view.wifiFailed) {
    view.wifiFailed = true;
    LOGF("[wifi] still not associated after %lums\n", (unsigned long)WIFI_GIVEUP_MS);
    uiRenderSplash();
  }
  if ((int32_t)(millis() - g_wifiRetryAt) >= 0) wifiRetry();
}

// ---------------------------------------------------------------- NVS 缓存

// 键名与格式和 0.11.0 完全一致：老设备升级上来还能读出上次的数据。
void saveSnapshotCache() {
  if (!snap.valid) return;

  // NVS 有擦写寿命（约 10 万次）：300 秒刷一次，一年就把额度用光了。
  String fingerprint = String(snap.balance) + "|" + String(snap.unread) + "|" +
                       String(snap.badges) + "|" + String(snap.topics) + "|" +
                       String(snap.streak) + "|" + snap.lastLabel;
  static String lastFingerprint;
  static uint32_t lastSavedAt = 0;
  bool stale = (millis() - lastSavedAt) > 3600000UL;
  if (fingerprint == lastFingerprint && !stale) return;

  JsonDocument doc;
  doc["u"] = snap.username;
  doc["t"] = snap.serverTime;
  doc["l"] = snap.lastLabel;
  doc["ti"] = snap.lastTitle;
  doc["b"] = snap.balance;
  doc["n"] = snap.unread;
  doc["g"] = snap.badges;
  doc["s"] = snap.streak;
  doc["p"] = snap.topics;
  doc["r"] = snap.replies;
  doc["k"] = snap.likes;
  doc["a"] = snap.activeDays;
  doc["rk"] = snap.rank;
  doc["rt"] = snap.rankTotal;
  char key[4];
  for (int i = 0; i < snap.itemCount && i < 3; i++) {
    snprintf(key, sizeof(key), "l%d", i);
    doc[key] = snap.items[i].label;
    snprintf(key, sizeof(key), "t%d", i);
    doc[key] = snap.items[i].title;
  }
  String out;
  serializeJson(doc, out);
  prefs.putString("cache", out);
  lastFingerprint = fingerprint;
  lastSavedAt = millis();
  LOGF("[cache] saved %u bytes\n", (unsigned)out.length());
}

bool loadSnapshotCache() {
  String raw = prefs.getString("cache", "");
  if (!raw.length()) return false;

  JsonDocument doc;
  if (deserializeJson(doc, raw)) {
    LOGF("[cache] corrupt, ignored\n");
    return false;
  }
  snap.username = doc["u"].as<String>();
  snap.serverTime = doc["t"].as<String>();
  snap.lastLabel = doc["l"].as<String>();
  snap.lastTitle = doc["ti"].as<String>();
  snap.balance = doc["b"] | 0;
  snap.unread = doc["n"] | 0;
  snap.badges = doc["g"] | 0;
  snap.streak = doc["s"] | 0;
  snap.topics = doc["p"] | 0;
  snap.replies = doc["r"] | 0;
  snap.likes = doc["k"] | 0;
  snap.activeDays = doc["a"] | 0;
  snap.rank = doc["rk"] | 0;
  snap.rankTotal = doc["rt"] | 0;
  char key[4];
  snap.itemCount = 0;
  for (int i = 0; i < 3; i++) {
    snprintf(key, sizeof(key), "l%d", i);
    String label = doc[key] | "";
    snprintf(key, sizeof(key), "t%d", i);
    String title = doc[key] | "";
    if (!label.length()) break;
    snap.items[i].label = label;
    snap.items[i].title = title;
    snap.itemCount = i + 1;
  }
  if (snap.itemCount > 0) {
    snap.lastLabel = snap.items[0].label;
    snap.lastTitle = snap.items[0].title;
  }
  snap.valid = true;
  view.fromCache = true;
  LOGF("[cache] loaded %u bytes balance=%d\n", (unsigned)raw.length(), snap.balance);
  return true;
}

bool loadTouchCal() {
  uint8_t buf[10];
  if (prefs.getBytes("tcal", buf, 10) != 10) {
    LOGF("[cal] none in nvs -> tap layer only\n");
    return false;
  }
  memcpy(g_touchCal, buf, 10);
  static const uint16_t CAL_MIN_SPAN = 800;
  if (g_touchCal[1] <= g_touchCal[0] + CAL_MIN_SPAN ||
      g_touchCal[3] <= g_touchCal[2] + CAL_MIN_SPAN) {
    LOGF("[cal] nvs rejected: span too small\n");
    return false;
  }
  view.calValid = true;
  tft.setTouch(g_touchCal);
  LOGF("[cal] loaded x=%u..%u y=%u..%u rot=%u\n", g_touchCal[0], g_touchCal[1], g_touchCal[2],
       g_touchCal[3], g_touchCal[4]);
  return true;
}

// ---------------------------------------------------------------- 取数投递

void postSummary() {
  if (!view.hasToken) return;
  // 没连上就别投：worker 里第一件事就是 WiFi.status() 检查，投了也是白投，
  // 而且会把这一轮的刷新窗口当成"已经试过了"往后推 300 秒。
  if (WiFi.status() != WL_CONNECTED) {
    LOGF("[sync] wifi not up, not posted\n");
    g_nextSyncAt = millis() + 10000;
    return;
  }
  uint32_t seq = 0;
  if (netPost(NET_JOB_SUMMARY, &seq)) {
    g_syncInFlight = true;
    tracePost(NET_JOB_SUMMARY);
    LOGF("[sync] posted seq=%u\n", (unsigned)seq);
  } else {
    LOGF("[sync] worker busy, skip this round\n");
  }
}

void requestBoard(int slot) {
  BoardCache &c = g_boards[slot];
  if (c.valid && (millis() - c.at) < BOARD_TTL_MS) {
    uiBoardPaint(c.data, c.len);
    LOGF("[board] slot=%d from cache len=%u\n", slot, (unsigned)c.len);
    return;
  }
  uint32_t seq = 0;
  int job = slot == 0 ? NET_JOB_BOARD_MURMUR : NET_JOB_BOARD_TOPIC;
  if (netPost(job, &seq)) {
    uiBoardHint("loading...", "the server is rendering this page");
    tracePost(job);
    LOGF("[board] slot=%d posted seq=%u\n", slot, (unsigned)seq);
  } else {
    uiBoardHint("busy", "tap again in a moment");
  }
}

// 把结果块存成自己的副本；旧副本先留着画到换页为止，这里只做替换。
bool cacheBoard(int slot, const uint8_t *src, uint32_t len) {
  if (!src || len < 2 || len > BOARD_MAX_BYTES) return false;
  BoardCache &c = g_boards[slot];
  if (!c.data) c.data = (uint8_t *)ps_malloc(BOARD_MAX_BYTES);
  if (!c.data) return false;
  memcpy(c.data, src, len);
  c.len = len;
  c.at = millis();
  c.valid = true;
  return true;
}

// ---------------------------------------------------------------- 取数回执

// 摘要的解析。字段与 0.11.0 的 fetchSummary 一一对应，只是数据来源从
// "httpCall 返回的 String"变成"worker 交回来的那块字节"。
void applySummary(NetResult &res) {
  g_syncInFlight = false;

  if (res.status == 401 || res.status == 403) {
    LOGF("[sync] token rejected http=%d, clearing\n", res.status);
    g_token = "";
    view.hasToken = false;
    prefs.remove("token");
    netSetToken("");
    g_nextSyncAt = millis() + 10000;  // 不再按正常节奏刷：现在没资格刷
    return;
  }

  if (res.status != 200) {
    // 没拿到新数据就承认屏幕上这份是旧的。
    view.fromCache = snap.valid;
    view.offline = true;
    LOGF("[sync] http=%d len=%u -> offline\n", res.status, (unsigned)res.len);
    g_nextSyncAt = millis() + 60000UL;
    if (!snap.valid) {
      uiShowMessage("No data", view.hasToken ? "Retrying in a minute"
                                             : "Pairing not implemented in v2 yet",
                    "");
    }
    return;
  }

  JsonDocument doc;
  if (deserializeJson(doc, (const char *)res.data)) {
    LOGF("[sync] json parse failed bytes=%u\n", (unsigned)res.len);
    view.offline = true;
    g_nextSyncAt = millis() + 60000UL;
    return;
  }

  snap.username = doc["user"]["display_name"].as<String>();
  snap.deviceName = doc["device"]["name"].as<String>();
  snap.serverTime = doc["server_time"].as<String>();
  applyEpoch((time_t)(doc["epoch"] | 0));
  snap.balance = doc["points"]["balance"] | 0;
  snap.unread = doc["notifications"]["unread"] | 0;
  snap.badges = doc["community"]["badges"] | 0;
  snap.streak = doc["points"]["streak"] | 0;
  snap.topics = doc["community"]["topics"] | 0;
  snap.replies = doc["community"]["replies"] | 0;
  snap.likes = doc["community"]["likes_received"] | 0;
  snap.activeDays = doc["community"]["active_days"] | 0;
  snap.rank = doc["points"]["rank"] | 0;
  snap.rankTotal = doc["points"]["rank_total"] | 0;

  // 增量只跟"本次开机内的上一次联网同步"比。不跟缓存比：缓存可能是三天前的，
  // 屏幕上写"+30"会让人以为是刚才涨的。
  static int lastNetBalance = 0;
  static bool haveLastNet = false;
  snap.balanceDelta = haveLastNet ? (snap.balance - lastNetBalance) : 0;
  lastNetBalance = snap.balance;
  haveLastNet = true;

  if (!doc["checkin"].isNull()) {
    snap.checkinDone = doc["checkin"]["done"] | false;
    snap.checkinReward = doc["checkin"]["reward"] | 0;
    snap.checkinKnown = true;
  }

  JsonArray items = doc["notifications"]["items"].as<JsonArray>();
  snap.itemCount = 0;
  for (JsonObject row : items) {
    if (snap.itemCount >= 3) break;
    snap.items[snap.itemCount].label = row["label"].as<String>();
    snap.items[snap.itemCount].title = row["title"].as<String>();
    snap.items[snap.itemCount].isRead = row["is_read"] | false;
    snap.itemCount++;
  }
  if (snap.itemCount > 0) {
    snap.lastLabel = snap.items[0].label;
    snap.lastTitle = snap.items[0].title;
  } else {
    snap.lastLabel = "";
    snap.lastTitle = "";
  }

  // 新通知水位线：第一次建立时不弹，那一堆未读是"以前就有"，不是"刚刚到"。
  int latestId = doc["notifications"]["latest_id"] | 0;
  snap.latestId = latestId;
  if (g_seenNoticeId == 0) {
    if (latestId > 0) {
      g_seenNoticeId = (uint32_t)latestId;
      prefs.putUInt("nid", g_seenNoticeId);
      LOGF("[notice] baseline id=%u\n", g_seenNoticeId);
    }
  } else if ((uint32_t)latestId > g_seenNoticeId && snap.unread > 0) {
    g_pendingNotice = true;
    LOGF("[notice] new id=%d (seen=%u) unread=%d\n", latestId, g_seenNoticeId, snap.unread);
  }

  g_refreshSeconds = doc["refresh_seconds"] | REFRESH_FALLBACK_SECONDS;
  snap.valid = true;
  view.offline = false;
  view.fromCache = false;
  view.lastSyncEpoch = time(nullptr);
  // 摘要刷新了，中文页可能也变了。只标过期不立刻重取：翻到那两页才拉。
  g_boards[0].valid = false;
  g_boards[1].valid = false;
  saveSnapshotCache();

  LOGF("[sync] ok balance=%d unread=%d delta=%d rank=%d/%d ms=%u reused=%d\n", snap.balance,
       snap.unread, snap.balanceDelta, snap.rank, snap.rankTotal, (unsigned)res.elapsedMs,
       (int)res.reused);

  // 先消费提醒信号再渲染：一次同步只画一次屏，不会先画旧页再弹新页。
  bool popped = consumeNoticeSignal();
  if (uiMessageShown()) uiHideMessage();
  if (!popped) {
    if (view.mode == MODE_DATA)
      uiRenderData();
    else
      uiRenderSplash();
  }
  if (popped) LOGF("[notice] popped to notice page\n");
}

void applyBoard(int slot, NetResult &res) {
  // 人可能已经翻走了：位图请求是几秒前投的，回执回来时当前页未必还对得上。
  // 对不上就只存不画——canvas 是盖在内容带上的顶层，往通知页上贴一张碎碎念
  // 是真机读屏读出来的事故（第 4 屏上半截被中文压住），不是想象中的风险。
  int wantPage = slot == 0 ? PAGE_MURMUR : PAGE_TOPIC;
  bool onPage = view.page == wantPage;

  if (res.status != 200 || res.len < 2) {
    LOGF("[board] slot=%d http=%d len=%u -> hint\n", slot, res.status, (unsigned)res.len);
    if (onPage) uiBoardHint("can't load", "tap the lower band to refresh");
    return;
  }
  if (!cacheBoard(slot, res.data, res.len)) {
    if (onPage) uiBoardHint("no room", "psram allocation failed");
    LOGF("[board] slot=%d cache failed len=%u\n", slot, (unsigned)res.len);
    return;
  }
  if (!onPage) {
    LOGF("[board] slot=%d cached only (page=%d)\n", slot, view.page);
    return;
  }
  uint32_t ink = uiBoardPaint(res.data, res.len);
  // 服务端画了 0 点墨通常是"这一屏确实没内容"（新号没发过帖）。
  // 这时候留白不如留一句话：白屏读起来像坏了，"empty"读起来是数据。
  if (ink == 0) uiBoardHint("(nothing here)", "this feed is empty");
  LOGF("[board] slot=%d len=%u ink=%u ms=%u reused=%d\n", slot, (unsigned)res.len,
       (unsigned)ink, (unsigned)res.elapsedMs, (int)res.reused);
}

void applyCheckin(NetResult &res) {
  if (res.status != 200) {
    char why[24];
    if (res.status < 0)
      snprintf(why, sizeof(why), "no connection");
    else
      snprintf(why, sizeof(why), "http %d", res.status);
    LOGF("[checkin] %s\n", why);
    uiToast("NO SIGNAL", why, UI_INK, 1400);
    return;
  }
  JsonDocument doc;
  if (deserializeJson(doc, (const char *)res.data)) {
    uiToast("BAD REPLY", "try again later", UI_INK, 1400);
    return;
  }
  bool awarded = doc["awarded"] | false;
  int points = doc["points"] | 0;
  snap.balance = doc["balance"] | snap.balance;
  snap.streak = doc["streak"] | snap.streak;
  snap.checkinDone = true;
  snap.checkinKnown = true;
  snap.checkinReward = doc["reward"] | snap.checkinReward;
  view.offline = false;
  saveSnapshotCache();
  LOGF("[checkin] awarded=%d points=%d balance=%d\n", (int)awarded, points, snap.balance);

  if (awarded) {
    char line[16];
    snprintf(line, sizeof(line), "+%d K", points);
    uiToast(line, "checked in today", UI_ACCENT, 1600);
  } else {
    uiToast("ALREADY", "come back tomorrow", UI_MUTED, 1200);
  }
  if (view.mode == MODE_DATA) uiRenderData();
}

void applyMarkRead(NetResult &res) {
  if (res.status != 200) {
    char why[24];
    if (res.status < 0)
      snprintf(why, sizeof(why), "no connection");
    else
      snprintf(why, sizeof(why), "http %d", res.status);
    LOGF("[read] %s\n", why);
    uiToast("NO SIGNAL", why, UI_INK, 1400);
    return;
  }
  JsonDocument doc;
  if (deserializeJson(doc, (const char *)res.data)) {
    uiToast("BAD REPLY", "try again later", UI_INK, 1400);
    return;
  }
  int cleared = doc["cleared"] | 0;
  // 用服务端回的数字，不用本地猜：本地只知道"我看到的那几条"。
  snap.unread = doc["unread"] | 0;
  for (int i = 0; i < snap.itemCount; i++) snap.items[i].isRead = true;
  saveSnapshotCache();  // 不落盘的话重启后红点又亮，看起来像"清了个假的"
  LOGF("[read] cleared=%d unread=%d\n", cleared, snap.unread);

  char line[16];
  snprintf(line, sizeof(line), "%d CLEARED", cleared);
  uiToast(line, "red dot is gone", UI_ACCENT, 1400);
  if (view.mode == MODE_DATA) uiRenderData();
}

// 结果一律在这里落地，loop 里每轮排空一次。谁投递的不重要，job 已经说明了一切。
void handleNet() {
  NetResult res;
  while (netPoll(res)) {
    // 先量窗口再处理内容：apply* 里只标脏不 flush，flush 只在 uiTick 发生，
    // 所以这里的差值就是"从投递到回执"整段里画面真正动了多少次。
    traceDone(res.job);
    switch (res.job) {
      case NET_JOB_SUMMARY:
        applySummary(res);
        break;
      case NET_JOB_BOARD_MURMUR:
        applyBoard(0, res);
        break;
      case NET_JOB_BOARD_TOPIC:
        applyBoard(1, res);
        break;
      case NET_JOB_CHECKIN:
        applyCheckin(res);
        break;
      case NET_JOB_MARK_READ:
        applyMarkRead(res);
        break;
      default:
        LOGF("[net] unknown job=%d\n", res.job);
    }
    if (res.data) free(res.data);
    uint32_t conns = 0, reuse = 0;
    uint8_t reused = 0;
    netStats(&conns, &reuse, &reused);
    LOGF("[net] job=%d status=%d len=%u ms=%u reused=%d conns=%u reuse=%u heap=%u\n", res.job,
         res.status, (unsigned)res.len, (unsigned)res.elapsedMs, (int)reused, (unsigned)conns,
         (unsigned)reuse, (unsigned)ESP.getFreeHeap());
  }
}

// ---------------------------------------------------------------- 动作

bool consumeNoticeSignal() {
  if (!g_pendingNotice) return false;
  g_pendingNotice = false;
  g_seenNoticeId = (uint32_t)snap.latestId;
  prefs.putUInt("nid", g_seenNoticeId);

  bool busy = (view.mode == MODE_DATA) && (millis() - g_lastInputAt < ATTENTION_HOLD_OFF_MS);
  if (busy) {
    LOGF("[notice] arrives while busy -> badge only\n");
    return false;
  }
  g_attnUntil = millis() + ATTENTION_MS;
  view.page = PAGE_NOTICE;
  view.mode = MODE_DATA;
  g_lastInputAt = millis();
  uiShowData();
  LOGF("[notice] pop to notice page, %us\n", (unsigned)(ATTENTION_MS / 1000));
  return true;
}

void syncNow() {
  if (g_syncInFlight || netPending()) {
    LOGF("[sync] already running\n");
    return;
  }
  g_nextSyncAt = millis() + g_refreshSeconds * 1000UL;
  postSummary();
}

void enterData() {
  view.mode = MODE_DATA;
  g_lastInputAt = millis();
  view.page = PAGE_HOME;
  uiShowData();  // 先把屏幕切过去（有缓存就先摆缓存），不等网络
  if (!snap.valid || (int32_t)(millis() - g_nextSyncAt) >= 0) syncNow();
}

void showSplash() {
  view.mode = MODE_SPLASH;
  g_attnUntil = 0;
  resetIdleAnim();
  uiShowSplash();
}

void nextPage() {
  int next = (view.page + 1) % PAGE_COUNT;
  view.page = next;
  g_lastInputAt = millis();
  // 两页中文的正文不在设备上，翻到就得先问服务端要；其余页纯本地渲染。
  if (next == PAGE_MURMUR) {
    uiRenderData();
    requestBoard(0);
    return;
  }
  if (next == PAGE_TOPIC) {
    uiRenderData();
    requestBoard(1);
    return;
  }
  uiRenderData();
}

void doCheckIn() {
  if (!view.hasToken) return;
  if (snap.checkinKnown && snap.checkinDone) {
    // 已知签过了就别白跑一趟网络。
    uiToast("ALREADY", "come back tomorrow", UI_MUTED, 1200);
    return;
  }
  uint32_t seq = 0;
  if (!netPost(NET_JOB_CHECKIN, &seq)) {
    uiToast("BUSY", "another request is running", UI_MUTED, 1200);
    return;
  }
  tracePost(NET_JOB_CHECKIN);
  uiToast("CHECK IN", "talking to server", UI_MUTED, 1500);
}

void markAllRead() {
  if (!view.hasToken) return;
  if (snap.unread == 0) {
    uiToast("ALL READ", "nothing to clear", UI_MUTED, 1100);
    return;
  }
  uint32_t seq = 0;
  if (!netPost(NET_JOB_MARK_READ, &seq)) {
    uiToast("BUSY", "another request is running", UI_MUTED, 1200);
    return;
  }
  tracePost(NET_JOB_MARK_READ);
  uiToast("CLEAR", "marking as read", UI_MUTED, 1500);
}

// 坐标层可用时，一次点按按 y 分带派活。同一块区域在不同页干不同的事。
void handleZoneTap(int x, int y) {
  (void)x;
  g_lastInputAt = millis();
  if (y < ZONE_CHECKIN_END) {
    if (view.page == PAGE_NOTICE)
      markAllRead();
    else
      doCheckIn();
  } else if (y < ZONE_NEXT_END) {
    nextPage();
  } else {
    syncNow();
  }
}

// ---------------------------------------------------------------- 待机动画

void resetIdleAnim() {
  g_breathIdx = 0;
  g_breathDy = 0;
  g_breathAt = millis() + BREATH_STEP_MS;
  g_blinkState = 0;
  g_blinkBurst = 0;
  g_blinkAt = millis() + random(900, 2600);
  uiBreath(0);
  uiBlink(false);
}

void idleAnimTick() {
  if (view.mode != MODE_SPLASH) return;
  uint32_t now = millis();

  if ((int32_t)(now - g_breathAt) >= 0) {
    g_breathAt = now + BREATH_STEP_MS;
    g_breathIdx = (g_breathIdx + 1) % (sizeof(BREATH_PATTERN) / sizeof(BREATH_PATTERN[0]));
    uint8_t dy = (uint8_t)BREATH_PATTERN[g_breathIdx];
    if (dy != g_breathDy) {
      g_breathDy = dy;
      uiBreath(dy);  // 图层一动，挂在它下面的眼睛跟着动，不可能脱节
    }
  }

  if ((int32_t)(now - g_blinkAt) < 0) return;
  if (g_blinkState == 0) {
    g_blinkState = 1;
    uiBlink(true);
    g_blinkAt = now + BLINK_CLOSED_MS;
    return;
  }
  g_blinkState = 0;
  uiBlink(false);
  uint32_t gap = random(BLINK_GAP_MIN_MS, BLINK_GAP_MAX_MS);
  if (g_blinkBurst > 0) {
    g_blinkBurst--;
    gap = BLINK_QUICK_MS;
  } else if (random(100) < 20) {
    g_blinkBurst = 1;  // 偶尔连眨两下，像真人
    gap = BLINK_QUICK_MS;
  }
  g_blinkAt = now + gap;
}

// 静置轮询：首屏是"没在看内容"的状态，但恰恰是它最该先知道有新东西。
void splashTick() {
  if (!view.hasToken) return;
  if ((int32_t)(millis() - g_nextSplashPoll) < 0) return;
  g_nextSplashPoll =
      millis() + (snap.unread > 0 ? SPLASH_POLL_ALERT_MS : SPLASH_POLL_IDLE_MS);
  postSummary();
}

// ---------------------------------------------------------------- 触摸与按键

void probeTouch() {
  if (millis() - g_lastProbeAt < TOUCH_PROBE_MS) return;
  g_lastProbeAt = millis();

  uint16_t rx = 0, ry = 0;
  tft.getTouchRaw(&rx, &ry);
  uint16_t rz = tft.getTouchRawZ();

  probe.samples++;
  probe.lastX = rx;
  probe.lastY = ry;
  probe.lastZ = rz;
  if (rx < probe.minX) probe.minX = rx;
  if (rx > probe.maxX) probe.maxX = rx;
  if (ry < probe.minY) probe.minY = ry;
  if (ry > probe.maxY) probe.maxY = ry;
  if (rz < probe.minZ) probe.minZ = rz;
  if (rz > probe.maxZ) probe.maxZ = rz;
  if (rx == 0 && ry == 0) probe.zeroXy++;
  if (rz > TOUCH_Z_MIN && rz < TOUCH_Z_MAX) probe.pressed++;
}

bool touchRawPressed() {
  if (probe.lastX == 0 && probe.lastY == 0) return false;  // T_DIN 悬空的典型读数
  return probe.lastZ > TOUCH_Z_MIN && probe.lastZ < TOUCH_Z_MAX;
}

// 两层判据：校准过走坐标层（顺带把坐标带出去，分带交互全靠它），
// 没校准只认压力边沿（点哪都算同一次点按，只知道"有人碰了屏幕"）。
bool touchTapped(int *outX = nullptr, int *outY = nullptr) {
  static bool armed = false;
  static bool wasDown = false;
  static uint32_t lastTapAt = 0;

  if (outX) *outX = -1;
  if (outY) *outY = -1;

  uint32_t now = millis();

#if TOUCH_ENABLED
  if (view.calValid) {
    uint16_t x = 0, y = 0;
    if (tft.getTouch(&x, &y) && now - lastTapAt > TAP_DEBOUNCE_MS) {
      lastTapAt = now;
      if (outX) *outX = (int)x;
      if (outY) *outY = (int)y;
      return true;
    }
    return false;
  }
#endif

#if TOUCH_TAP_ENABLED
  static uint8_t streak = 0;
  bool down = touchRawPressed();
  if (!down) {  // 松手：解除消抖，允许下一次点按
    armed = true;
    wasDown = false;
    streak = 0;
    return false;
  }
  if (!armed || wasDown) return false;  // 上电就"按着"不算数；一直按着只算一次
  if (++streak < TOUCH_TAP_STREAK) return false;
  streak = 0;
  wasDown = true;
  if (now - lastTapAt < TAP_DEBOUNCE_MS) return false;
  lastTapAt = now;
  return true;
#else
  return false;
#endif
}

ButtonEvent pollButton() {
  static bool wasDown = false;
  static uint32_t downAt = 0;
  static bool longFired = false;
  ButtonEvent event = BTN_NONE;

  bool down = digitalRead(PIN_BUTTON) == LOW;
  if (down && !wasDown) {
    downAt = millis();
    longFired = false;
  }
  if (down && !longFired && millis() - downAt > LONG_PRESS_MS) {
    longFired = true;
    event = BTN_LONG;
  }
  if (!down && wasDown && !longFired && millis() - downAt > 40) {
    event = BTN_SHORT;
  }
  wasDown = down;
  return event;
}

// ---------------------------------------------------------------- 串口

void dumpScreen() {
  static const int W = 240;
  static const int H = 320;
  Serial.print("IMG 240 320 565\n");
  static uint16_t row[W];
  for (int y = 0; y < H; y++) {
    tft.readRect(0, y, W, 1, row);
    for (int x = 0; x < W; x++) {
      uint16_t v = row[x];
      uint16_t fixed = (uint16_t)((v >> 8) | (v << 8));  // readRect 读回字节是反的
      Serial.write((uint8_t)(fixed >> 8));
      Serial.write((uint8_t)(fixed & 0xFF));
    }
  }
  Serial.print("\nIMG_END\n");
}

void dumpBoard(int slot) {
  BoardCache &c = g_boards[slot];
  LOGF("[dump] slot=%d valid=%d len=%u\n", slot, c.valid ? 1 : 0, (unsigned)c.len);
  if (!c.data || c.len < 2) return;
  uint16_t count = 0;
  memcpy(&count, c.data, 2);
  LOGF("[dump] count=%u head=%02X%02X%02X%02X\n", (unsigned)count, c.data[0], c.data[1],
       c.data[2], c.data[3]);
}

void logStatus() {
  UiStats st;
  uiStats(&st);
  LOGF("\n--- status ---\n");
  LOGF("[st] mode=%d page=%d valid=%d offline=%d cached=%d cal=%d touch=%d\n",
       (int)view.mode, view.page, snap.valid ? 1 : 0, view.offline ? 1 : 0,
       view.fromCache ? 1 : 0, view.calValid ? 1 : 0, view.touchSeen ? 1 : 0);
  LOGF("[st] wifi=%d rssi=%d failed=%d ip=%s\n", (int)WiFi.status(), (int)WiFi.RSSI(),
       view.wifiFailed ? 1 : 0,
       WiFi.status() == WL_CONNECTED ? WiFi.localIP().toString().c_str() : "-");
  LOGF("[st] base=%s token=%s tls=%s heap=%u psram=%u\n", g_base,
       view.hasToken ? "yes" : "no", g_tlsLoose ? "LOOSE" : "PINNED",
       (unsigned)ESP.getFreeHeap(), (unsigned)ESP.getFreePsram());
  LOGF("[st] balance=%d unread=%d streak=%d rank=%d/%d delta=%d\n", snap.balance, snap.unread,
       snap.streak, snap.rank, snap.rankTotal, snap.balanceDelta);
  LOGF("[ui] flush=%u avgpx=%u avg=%uus max=%us loop=%u\n", (unsigned)st.flushTotal,
       st.flushes ? (unsigned)(st.pixels / st.flushes) : 0, (unsigned)st.avgUs,
       (unsigned)st.maxUs, (unsigned)gLoopPasses);
  uint32_t conns = 0, reuse = 0;
  uint8_t reused = 0;
  netStats(&conns, &reuse, &reused);
  LOGF("[net] conns=%u reuse=%u pending=%d\n", (unsigned)conns, (unsigned)reuse,
       netPending() ? 1 : 0);
  LOGF("[touch] n=%u press=%u zero=%d last=%u/%u/%u range x %u..%u y %u..%u z %u..%u\n",
       (unsigned)probe.samples, (unsigned)probe.pressed, (int)probe.zeroXy, probe.lastX,
       probe.lastY, probe.lastZ, probe.minX, probe.maxX, probe.minY, probe.maxY, probe.minZ,
       probe.maxZ);
  LOGF("[anim] dy=%u blink=%u\n", (unsigned)g_breathDy, (unsigned)g_blinkState);
  LOGF("[time] %ld clock=%d\n", (long)time(nullptr), clockReady() ? 1 : 0);
}

void serialSetBase() {
  String line;
  uint32_t until = millis() + 5000;
  while ((int32_t)(millis() - until) < 0) {
    while (Serial.available()) line += (char)Serial.read();
    if (line.length() > 4 && line.indexOf('\n') >= 0) break;
    delay(20);
  }
  line.trim();
  if (!(line.startsWith("http://") || line.startsWith("https://"))) {
    LOGF("[base] rejected: %s\n", line.c_str());
    return;
  }
  strncpy(g_base, line.c_str(), sizeof(g_base) - 1);
  g_base[sizeof(g_base) - 1] = 0;
  prefs.putString("base", line);
  netSetBase(line);  // 只写副本 + 打脏标记，worker 下个请求前才采纳
  LOGF("[base] set %s (saved, adopted before next request)\n", g_base);
}

void handleSerial() {
#if DEBUG_SERIAL
  if (!Serial.available()) return;
  int c = Serial.peek();
  while (Serial.available()) Serial.read();

  switch (tolower(c)) {
    case 's':
      LOGF("[sync] manual\n");
      syncNow();
      break;
    case 't':
      if (view.mode == MODE_DATA) {
        view.page = PAGE_HOME;
        uiRenderData();
      } else {
        enterData();
      }
      break;
    case 'p':
      if (view.mode != MODE_DATA) {
        view.mode = MODE_DATA;
        g_lastInputAt = millis();
        uiShowData();
      }
      nextPage();
      break;
    case 'j':
      markAllRead();
      break;
    case 'k':
      doCheckIn();
      break;
    case 'u':
      serialSetBase();
      break;
    case 'l':
      g_tlsLoose = !g_tlsLoose;
      prefs.putBool("tlsloose", g_tlsLoose);
      netSetTlsLoose(g_tlsLoose);
      LOGF("[tls] %s (saved)\n",
           g_tlsLoose ? "LOOSE - no cert check" : "PINNED - root CA verify");
      break;
    case 'n':
      uiTick();  // 让最后一帧先落屏，再读回来
      dumpScreen();
      break;
    case 'y':
      dumpBoard(0);
      dumpBoard(1);
      break;
    case 'r':
      probe = TouchProbe();
      g_lastProbeAt = 0;
      LOGF("[probe] reset. press the screen a few times, then send any key.\n");
      break;
    case 'i':
      LOGF("[pair] pairing is not in the v2 skeleton yet (task #5). token=%s\n",
           view.hasToken ? "present" : "MISSING - use 0.11.0 to pair");
      break;
    case 'o':
      LOGF("[ota] ota is not in the v2 skeleton yet (task #5)\n");
      break;
    case 'c':
      LOGF("[cal] calibration is not in the v2 skeleton yet (task #4). calValid=%d\n",
           view.calValid ? 1 : 0);
      break;
    default:
      logStatus();
      break;
  }
#endif
}

// ---------------------------------------------------------------- 生命周期

void setup() {
  Serial.begin(115200);
  pinMode(PIN_BUTTON, INPUT_PULLUP);
  // 眨眼间隔是随机的。不播种的话每次上电都是同一串节奏。
  randomSeed(esp_random());

  LOGF("\n[boot] kflow terminal v2 fw=%s device=%s\n", FIRMWARE_VERSION, DEVICE_ID);

  tft.init();
  tft.setRotation(0);
  tft.fillScreen(TFT_WHITE);
  tft.setTextDatum(TL_DATUM);
  tft.setSwapBytes(true);  // LVGL 的 RGB565 缓冲区要按面板字节序推

  prefs.begin("kflow", false);  // 与 0.11.0 同一个 namespace：令牌、地址、缓存直接继承
  g_token = prefs.getString("token", "");
  view.hasToken = g_token.length() > 0;

  String savedBase = prefs.getString("base", "");
  if (savedBase.startsWith("http://") || savedBase.startsWith("https://")) {
    strncpy(g_base, savedBase.c_str(), sizeof(g_base) - 1);
    g_base[sizeof(g_base) - 1] = 0;
    LOGF("[base] nvs=%s\n", g_base);
  }
  g_tlsLoose = prefs.getBool("tlsloose", false);
  LOGF("[tls] %s\n", g_tlsLoose ? "LOOSE(no verify) - send l to restore" : "PINNED");

  if (!loadTouchCal()) {
    memcpy(g_touchCal, TOUCH_CAL_FALLBACK, sizeof(g_touchCal));
    tft.setTouch(g_touchCal);
    LOGF("[cal] no calibration -> tap layer only\n");
  }
  loadSnapshotCache();
  g_seenNoticeId = prefs.getUInt("nid", 0);

  clockSetTimezone();

  // 先出画面，再碰网络：首屏通电即现，一帧都不等。
  uiBegin();
  // 版本号带 -lvgl 后缀：并排验收时要一眼分清两块屏各跑什么，而 config.h 里
  // 的 FIRMWARE_VERSION 是 OTA 比对用的，不能改。
  uiSetVersion(FIRMWARE_VERSION "-lvgl");
  showSplash();

  // worker 起来之后，取数就再也不占用 loopTask。
  netTaskStart(String(g_base), g_token, g_tlsLoose);
  for (int i = 0; i < 2; i++) g_boards[i].data = (uint8_t *)ps_malloc(BOARD_MAX_BYTES);

  wifiStart();
  g_nextSyncAt = millis() + 15000;  // 连上之后再投第一次同步
  g_nextSplashPoll = millis() + 45000;

  // 开机不抢屏：角标已经把未读摆在首屏上了，再弹一次通知页是重复打扰。
  if (snap.latestId > 0 && (uint32_t)snap.latestId > g_seenNoticeId) {
    g_seenNoticeId = (uint32_t)snap.latestId;
    prefs.putUInt("nid", g_seenNoticeId);
  }
  LOGF("[boot] setup done heap=%u psram=%u\n", (unsigned)ESP.getFreeHeap(),
       (unsigned)ESP.getFreePsram());
}

void loop() {
  gLoopPasses++;
  uiTick();  // lv_timer_handler：所有绘制都从这里出去
  uiClockTick();  // 秒针：文本变了才写，没变不产生脏区
  handleSerial();
  handleNet();
  wifiTick();
  probeTouch();  // 无论什么模式都在采样：压力层靠它，触摸坏了也要能诊断

  if (view.mode == MODE_DATA && uiMessageShown() && snap.valid) {
    uiHideMessage();
    uiShowData();
  }

  ButtonEvent button = pollButton();
  int tapX = -1, tapY = -1;
  bool tapped = touchTapped(&tapX, &tapY);
  if (tapped) view.touchSeen = true;
  if (tapped || button == BTN_SHORT) g_lastInputAt = millis();

  if (view.mode == MODE_SPLASH) {
    if (button == BTN_LONG) {
      LOGF("[cal] long press -> calibration not in the v2 skeleton yet (task #4)\n");
    } else if (tapped || button == BTN_SHORT) {
      if (!view.hasToken) {
        uiShowMessage("NOT PAIRED", "pairing is not in the v2 skeleton",
                      "flash 0.11.0 to pair, then re-flash v2");
        return;
      }
      enterData();
    } else {
      splashTick();
      idleAnimTick();
    }
    delay(20);
    return;
  }

  if (view.mode == MODE_DATA) {
    if (tapped) {
      g_attnUntil = 0;  // 人已经动了，提醒窗口作废，别再抢屏
      if (tapY >= 0)
        handleZoneTap(tapX, tapY);  // 坐标层可用：真的知道点在哪
      else
        nextPage();                 // 没校准：不知道点在哪，只做最无害的那件事
      delay(20);
      return;
    }
    if (button == BTN_SHORT) {
      g_attnUntil = 0;
      showSplash();
      return;
    }
    if (button == BTN_LONG) {
      // 0.11.0 的长按是"先让服务端松绑再清本地令牌"。只清本地会被 409 卡死，
      // 所以这条得等 unbind 也搬进 worker（task #5）才能给——半成品比不做更坏。
      LOGF("[btn] unbind needs the POST that v2 does not post yet; ignored\n");
    }

    // 提醒到点：还停在通知页就退回首屏；人翻去别处就不打扰。
    if (g_attnUntil && (int32_t)(millis() - g_attnUntil) >= 0) {
      g_attnUntil = 0;
      if (view.page == PAGE_NOTICE) {
        showSplash();
        return;
      }
    }
    if (millis() - g_lastInputAt > IDLE_TO_SPLASH_SECONDS * 1000UL) {
      showSplash();
      return;
    }
    if ((int32_t)(millis() - g_nextSyncAt) >= 0 && view.hasToken) syncNow();
    delay(20);
    return;
  }

  delay(20);
}
