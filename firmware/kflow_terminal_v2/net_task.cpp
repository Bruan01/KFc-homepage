#include "net_task.h"

#include <HTTPClient.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"

// 根证书与产品固件共用同一份头文件，不在这里复制第二份。
// 证书这种东西一旦有两份，迟早有一处先过期，而先过期那处往往正好是 OTA 用的那条。
#include "../kflow_terminal/tls_roots.h"

static const uint32_t HTTP_TIMEOUT_MS = 8000;
// 赶在服务端 keep-alive 之前主动关。这个 45 秒是实测出来的，不是猜的：
// 生产 nginx 默认 75s，但链路上还有一层，留了余量。
static const uint32_t NET_IDLE_CLOSE_MS = 45000;

static const size_t SUMMARY_MAX_BYTES = 4096;
static const size_t BOARD_MAX_BYTES = 16384;
static const uint8_t SUMMARY_SLACK = 1;  // JSON 结尾要留一个 '\0'

// 下面的东西全部归 worker 任务所有。loopTask 一个都不许直接碰。
static HTTPClient s_http;
static WiFiClient s_plainConn;
static WiFiClientSecure s_tlsConn;
static bool s_tlsConfigured = false;
static bool s_tlsLoose = false;
static String s_base;
static String s_token;
static bool s_tlsLooseWant = false;

// ── 跨任务改口令：双缓冲 + 一个字节的下标翻转 ──────────────────────────────
// 配对成功、401 清令牌、串口 u 换地址，这些都要改 base/token。但它们发生在
// loopTask，而读它们的是 worker。直接把 String 交给对端任务改，是在两个任务
// 之间拆一个引用计数对象——症状不是"这次请求错了"，是半小时后崩在 free() 里。
// 双缓冲的代价是 3×96 字节，换来的是：写的一方永远动的是**没在被读的那一格**，
// 发布动作是一个对齐字节写（xtensa 上不可撕裂）。最坏情况 worker 用一次旧值，
// 而"下一轮才用上新令牌"是完全正常的语义——旧的那条本来就该被 401 打回来。
static const size_t NET_STR_MAX = 96;
static char s_baseBuf[2][NET_STR_MAX];
static char s_tokenBuf[2][NET_STR_MAX];
static volatile uint8_t s_basePub = 0;
static volatile uint8_t s_tokenPub = 0;
static volatile uint8_t s_baseDirty = 0;
static volatile uint8_t s_tokenDirty = 0;
static volatile uint8_t s_tlsDirty = 0;

static void publishStr(char buf[2][NET_STR_MAX], volatile uint8_t &pub, const String &value) {
  uint8_t w = (uint8_t)(1 - pub);  // 写对方那格：worker 正在读的是 pub 那一格
  strncpy(buf[w], value.c_str(), NET_STR_MAX - 1);
  buf[w][NET_STR_MAX - 1] = 0;
  pub = w;                          // 一个字节写，翻转即发布
}

// 遥测计数器：单调递增，允许被 loopTask 读到一个略微过期的值。
// 这不是共享状态，是仪表盘上的数字——为它上锁会把两个任务重新耦合回一起。
static volatile uint32_t s_conns = 0;
static volatile uint32_t s_reuse = 0;
static volatile uint8_t s_lastReused = 0;
static uint32_t s_seq = 0;
static uint32_t s_netLastUse = 0;
static bool s_started = false;

struct NetJobMsg {
  int job;
  uint32_t seq;
};

static QueueHandle_t s_jobQ = nullptr;
static QueueHandle_t s_resultQ = nullptr;

static bool isHttps(void) { return s_base.startsWith("https://"); }

// 与产品固件 tlsConfigure() 逐字一致：三处调用点合一个函数，
// 严格档失败就是失败，绝不偷偷退回宽松。
static bool tlsConfigure(WiFiClientSecure &tls) {
  if (s_tlsLoose) {
    tls.setInsecure();
    return false;
  }
  tls.setCACert(KFLOW_ROOT_CA_PEM);
  return true;
}

static void netCloseConn(void) {
  s_plainConn.stop();
  s_tlsConn.stop();
  s_tlsConfigured = false;
  // 让 HTTPClient 把内部 _client/_canReuse 一起复位，否则它以为手上那条还活着，
  // 下一个请求会往已经停掉的 socket 里写。
  s_http.end();
}

static void netIdleTick(void) {
  if (!s_netLastUse) return;
  if (millis() - s_netLastUse < NET_IDLE_CLOSE_MS) return;
  if (!s_plainConn.connected() && !s_tlsConn.connected()) return;
  netCloseConn();
  s_netLastUse = 0;
  Serial.printf("[net] idle close (heap=%u)\n", (unsigned)ESP.getFreeHeap());
}

static bool netBegin(const String &path, uint32_t timeoutMs) {
  bool alive = isHttps() ? (bool)s_tlsConn.connected() : (bool)s_plainConn.connected();

  s_http.setTimeout(timeoutMs);

  bool ok;
  if (isHttps()) {
    if (!s_tlsConfigured) {
      tlsConfigure(s_tlsConn);
      s_tlsConfigured = true;
    }
    ok = s_http.begin(s_tlsConn, s_base + path);
  } else {
    ok = s_http.begin(s_plainConn, s_base + path);
  }
  if (!ok) return false;

  // begin() 之后才设：begin 内部会按 URL 重算这个开关。
  s_http.setReuse(true);

  if (alive) {
    s_reuse++;
  } else {
    s_conns++;
  }
  s_lastReused = alive ? 1 : 0;
  s_netLastUse = millis();
  return true;
}

static void netEnd(bool clean) {
  if (!clean) s_http.setReuse(false);
  s_http.end();
  if (!clean) netCloseConn();
}

static int32_t readChunkSize(WiFiClient *stream, uint32_t budgetMs) {
  uint32_t val = 0;
  int digits = 0;
  uint32_t t0 = millis();
  while (millis() - t0 < budgetMs) {
    if (!stream->available()) {
      delay(5);
      continue;
    }
    int c = stream->read();
    if (c < 0) break;
    if (c == '\n') return digits ? (int32_t)val : -1;
    if (c == '\r') continue;
    if (c == ';') {
      // chunk 扩展参数，整行丢掉
      while (millis() - t0 < budgetMs) {
        if (!stream->available()) {
          delay(5);
          continue;
        }
        if (stream->read() == '\n') return digits ? (int32_t)val : -1;
      }
      return -1;
    }
    int d;
    if (c >= '0' && c <= '9') d = c - '0';
    else if (c >= 'a' && c <= 'f') d = c - 'a' + 10;
    else if (c >= 'A' && c <= 'F') d = c - 'A' + 10;
    else return -1;
    val = val * 16 + (uint32_t)d;
    if (++digits > 7) return -1;
  }
  return -1;
}

static bool eatCrlf(WiFiClient *stream, uint32_t budgetMs) {
  uint32_t t0 = millis();
  while (millis() - t0 < budgetMs) {
    if (!stream->available()) {
      delay(2);
      continue;
    }
    if (stream->read() == '\n') return true;
  }
  return false;
}

// 把 base 拆成主机名和端口，只为分相计时用。
static void splitHost(const String &base, String &host, uint16_t &port) {
  String rest = base;
  port = 80;
  if (rest.startsWith("https://")) {
    rest = rest.substring(8);
    port = 443;
  } else if (rest.startsWith("http://")) {
    rest = rest.substring(7);
  }
  int slash = rest.indexOf('/');
  if (slash >= 0) rest = rest.substring(0, slash);
  int colon = rest.indexOf(':');
  if (colon >= 0) {
    port = (uint16_t)rest.substring(colon + 1).toInt();
    rest = rest.substring(0, colon);
  }
  host = rest;
}

// GET 一个 JSON。结果 malloc 出来、以 '\0' 结尾，所有权交给 loopTask。
//
// 分相计时是这里存在的理由：冷启动 9 秒这件事，只有拆成「域名 / 建连+握手+等头 /
// 收 body」三段，才知道该优化的是哪一段。不拆就只能猜，而"服务器慢"和"握手慢"
// 这两种猜法指向完全不同的改法。
static int fetchJson(const String &path, const char *method, const char *body, uint8_t **outBuf,
                   uint32_t *outLen) {
  *outBuf = nullptr;
  *outLen = 0;
  if (WiFi.status() != WL_CONNECTED) return -1;

  uint32_t t0 = millis();
  String host;
  uint16_t port = 443;
  splitHost(s_base, host, port);
  IPAddress addr;
  bool dnsOk = WiFi.hostByName(host.c_str(), addr);
  uint32_t dnsMs = (uint32_t)(millis() - t0);

  if (!netBegin(path, HTTP_TIMEOUT_MS)) return -2;
  uint32_t beginMs = (uint32_t)(millis() - t0);

  s_http.addHeader("Accept", "application/json");
  if (s_token.length()) s_http.addHeader("Authorization", "Bearer " + s_token);
  const bool isPost = (strcmp(method, "POST") == 0);
  if (isPost && body && *body) s_http.addHeader("Content-Type", "application/json");

  int status = isPost ? s_http.POST(body ? body : "") : s_http.GET();
  uint32_t getMs = (uint32_t)(millis() - t0);
  String resp = status > 0 ? s_http.getString() : String("");
  netEnd(status > 0);
  uint32_t bodyMs = (uint32_t)(millis() - t0);

  Serial.printf("[phase] %s reused=%d dns=%lu begin=%lu get=%lu body=%lu total=%lu %s:%u\n",
                path.c_str(), s_lastReused ? 1 : 0, (unsigned long)dnsMs,
                (unsigned long)(beginMs - dnsMs), (unsigned long)(getMs - beginMs),
                (unsigned long)(bodyMs - getMs), (unsigned long)bodyMs,
                dnsOk ? addr.toString().c_str() : "DNS-FAIL", (unsigned)port);

  if (status == -1 && isHttps()) {
    // cert=verify 只说明"这次是开着校验跑的"，不说明失败原因是证书。真正的原因
    // 在 esp-tls 那句 lastError 里：是"root not found"（换 CA 了，该补根证书或切
    // 宽松档）、还是"future dated / expired"（时钟没对上）、还是单纯的连接超时
    // ——三种的处置完全不同，混成一行"handshake failed"就只能瞎猜。
    // lastError 是老的 (buf,size) 形态，不是返回 String 的那个名字。
    char err[96] = {0};
    s_tlsConn.lastError(err, sizeof(err));
    Serial.printf("[tls] %s failed: mode=%s reused=%d err=%s\n", path.c_str(),
                  s_tlsLoose ? "LOOSE(no verify)" : "PINNED", s_lastReused ? 1 : 0,
                  err[0] ? err : "(none)");
    if (s_lastReused) Serial.printf("[tls]   stale keep-alive? next request reconnects\n");
  }
  if (status != 200 || resp.length() == 0) return status > 0 ? status : -1;
  if (resp.length() > SUMMARY_MAX_BYTES) return -3;

  uint8_t *buf = (uint8_t *)malloc(resp.length() + SUMMARY_SLACK);
  if (!buf) return -5;
  memcpy(buf, resp.c_str(), resp.length());
  buf[resp.length()] = 0;
  *outBuf = buf;
  *outLen = resp.length();
  return 200;
}

// 二进制 GET。逐字搬产品固件的 httpGetBinary()，包括那两个只在部署后才现形的坑：
// chunked 块头不能当像素、终止块后面那个空行必须吃掉。
static int fetchBinary(const String &path, uint8_t **outBuf, uint32_t *outLen) {
  *outBuf = nullptr;
  *outLen = 0;
  if (WiFi.status() != WL_CONNECTED) return -1;
  if (!netBegin(path, HTTP_TIMEOUT_MS)) return -2;

  s_http.addHeader("Accept", "application/octet-stream");
  if (s_token.length()) s_http.addHeader("Authorization", "Bearer " + s_token);

  int status = s_http.GET();
  if (status != 200) {
    netEnd(false);
    return status;
  }

  int announced = s_http.getSize();
  if (announced > 0 && (size_t)announced > BOARD_MAX_BYTES) {
    netEnd(false);
    return -3;
  }

  uint8_t *buf = (uint8_t *)malloc(BOARD_MAX_BYTES);
  if (!buf) {
    netEnd(false);
    return -5;
  }

  WiFiClient *stream = s_http.getStreamPtr();
  size_t outLenLocal = 0;
  uint32_t lastByteAt = millis();
  bool clean = false;

  if (announced > 0) {
    size_t want = (size_t)announced;
    while (outLenLocal < want && millis() - lastByteAt < 5000) {
      size_t avail = stream->available();
      if (!avail) {
        if (!s_http.connected() && outLenLocal > 0) break;
        delay(10);
        continue;
      }
      size_t room = BOARD_MAX_BYTES - outLenLocal;
      size_t take = avail < room ? avail : room;
      size_t got = stream->readBytes(buf + outLenLocal, take);
      if (!got) break;
      outLenLocal += got;
      lastByteAt = millis();
    }
    clean = (outLenLocal == want);
  } else {
    while (outLenLocal < BOARD_MAX_BYTES) {
      int32_t chunk = readChunkSize(stream, 8000);
      if (chunk < 0) break;
      if (chunk == 0) {
        eatCrlf(stream, 2000);
        clean = true;
        break;
      }
      size_t need = (size_t)chunk;
      bool drained = true;
      while (need > 0 && outLenLocal < BOARD_MAX_BYTES) {
        size_t avail = stream->available();
        if (!avail) {
          if (!s_http.connected()) {
            drained = false;
            break;
          }
          if (millis() - lastByteAt > 5000) {
            drained = false;
            break;
          }
          delay(5);
          continue;
        }
        size_t room = BOARD_MAX_BYTES - outLenLocal;
        size_t take = avail < need ? avail : need;
        if (take > room) take = room;
        size_t got = stream->readBytes(buf + outLenLocal, take);
        if (!got) {
          drained = false;
          break;
        }
        outLenLocal += got;
        need -= got;
        lastByteAt = millis();
      }
      if (!drained || need > 0) break;
      eatCrlf(stream, 2000);
    }
  }

  netEnd(clean);
  if (outLenLocal == 0) {
    free(buf);
    return -4;
  }
  *outBuf = buf;
  *outLen = (uint32_t)outLenLocal;
  return 200;
}

// 每次开工前采纳一次。放在这里而不是"检测到就立刻换"，是为了让一次请求内部的
// base / token / tlsLoose 三者绝对一致——中途换地址会让 Host 头和 socket 不是
// 同一个站点，那种请求就算返回 200 也不能信。
static void adoptPublished(void) {
  if (s_tlsDirty) {
    s_tlsDirty = 0;
    if (s_tlsLoose != s_tlsLooseWant) {
      s_tlsLoose = s_tlsLooseWant;
      s_tlsConfigured = false;  // 档位变了，下次 begin 前重装证书
      netCloseConn();
      Serial.printf("[net] tls -> %s\n", s_tlsLoose ? "LOOSE(no verify)" : "PINNED");
    }
  }
  if (s_baseDirty) {
    s_baseDirty = 0;
    String next = String(s_baseBuf[s_basePub]);
    if (next != s_base) {
      s_base = next;
      s_tlsConfigured = false;
      netCloseConn();  // 换主机就是换连接：复用旧 socket 等于把老站点用在新地址上
      Serial.printf("[net] base -> %s\n", s_base.c_str());
    }
  }
  if (s_tokenDirty) {
    s_tokenDirty = 0;
    s_token = String(s_tokenBuf[s_tokenPub]);
  }
}

static void runJob(const NetJobMsg &msg) {
  adoptPublished();
  NetResult res;
  memset(&res, 0, sizeof(res));
  res.job = msg.job;
  res.seq = msg.seq;
  res.data = nullptr;
  res.len = 0;

  uint32_t t0 = millis();
  switch (msg.job) {
    case NET_JOB_SUMMARY:
      res.status = fetchJson("/api/terminal/summary", "GET", "", &res.data, &res.len);
      break;
    case NET_JOB_BOARD_MURMUR:
      res.status = fetchBinary("/api/terminal/textboard?slot=murmur", &res.data, &res.len);
      break;
    case NET_JOB_BOARD_TOPIC:
      res.status = fetchBinary("/api/terminal/textboard?slot=topic", &res.data, &res.len);
      break;
    case NET_JOB_CHECKIN:
      // 签到的响应只有一百来字节，走 JSON 那条通道一起交给 loopTask 解析。
      res.status = fetchJson("/api/terminal/checkin", "POST", "{}", &res.data, &res.len);
      break;
    case NET_JOB_MARK_READ:
      res.status = fetchJson("/api/terminal/notifications/read", "POST", "{\"all\":true}",
                             &res.data, &res.len);
      break;
    default:
      res.status = -9;  // 没这个 job：投错了，不是网络问题
      break;
  }
  res.elapsedMs = (uint32_t)(millis() - t0);
  // 只能在请求跑完之后取：netBegin 之前 s_lastReused 反映的是上一次请求。
  // 提前读会得到一个"看起来对"的假数字，复用率于是永远虚高或虚低一格。
  res.reused = s_lastReused;

  if (xQueueSend(s_resultQ, &res, 0) != pdTRUE) {
    // loopTask 不收，就地释放，绝不能泄漏这块 buffer
    if (res.data) free(res.data);
    Serial.printf("[net] result dropped job=%d（loopTask 没在收）\n", msg.job);
  }
}

static void workerTask(void *arg) {
  (void)arg;
  for (;;) {
    NetJobMsg msg;
    if (xQueueReceive(s_jobQ, &msg, pdMS_TO_TICKS(200)) == pdTRUE) runJob(msg);
    netIdleTick();
  }
}

void netTaskStart(const String &base, const String &token, bool tlsLoose) {
  // 先复制参数再建任务：worker 一起来就可能被立刻投活，那时 s_base 必须已经就位。
  // 这里直接写本体而不是走 publish——此刻任务还不存在，没有并发。
  s_base = base;
  s_token = token;
  s_tlsLoose = tlsLoose;
  s_tlsLooseWant = tlsLoose;
  strncpy(s_baseBuf[0], base.c_str(), NET_STR_MAX - 1);
  strncpy(s_tokenBuf[0], token.c_str(), NET_STR_MAX - 1);
  if (s_started) return;

  s_jobQ = xQueueCreate(4, sizeof(NetJobMsg));
  s_resultQ = xQueueCreate(4, sizeof(NetResult));
  if (!s_jobQ || !s_resultQ) {
    Serial.println("[net] queue 创建失败");
    return;
  }

  // 钉在 core 0。理由：TLS 握手的数学是在调用它的那个任务里跑的，
  // 留在 core 1 就会和 lv_timer_handler + SPI 推像素抢同一个核；
  // core 0 上本来就有 LWIP，那是网络的地盘。
  // 但这个决定要接受实测审判——[sync] 那行会打出握手期间 loopTask 真的跑出去
  // 多少帧，帧数掉没了就是选错，改 core 1 重来。
  TaskHandle_t handle = nullptr;
  if (xTaskCreatePinnedToCore(workerTask, "kflow_net", 12288, nullptr, 1, &handle, 0) != pdPASS) {
    Serial.println("[net] worker 任务创建失败");
    return;
  }
  s_started = true;
  Serial.printf("[net] worker on core0 stack=12288 base=%s tls=%s\n", s_base.c_str(),
                s_tlsLoose ? "LOOSE" : "PINNED");
}

void netSetBase(const String &base) {
  publishStr(s_baseBuf, s_basePub, base);
  s_baseDirty = 1;
}

void netSetToken(const String &token) {
  publishStr(s_tokenBuf, s_tokenPub, token);
  s_tokenDirty = 1;
}

// TLS 档位单独一个入口：串口 l 只改校验档、不改地址，但一样等 worker 采纳。
void netSetTlsLoose(bool loose) {
  s_tlsLooseWant = loose;
  s_tlsDirty = 1;
}

bool netPending(void) { return s_jobQ && uxQueueMessagesWaiting(s_jobQ) > 0; }

bool netPost(int job, uint32_t *seqOut) {
  if (!s_started) return false;
  NetJobMsg msg;
  msg.job = job;
  msg.seq = ++s_seq;
  // 非阻塞投递：队列满了就丢掉这一次，下一次同步周期再投。
  // 在这里等结果就等于把"不阻塞"这个前提自己拆了。
  if (xQueueSend(s_jobQ, &msg, 0) != pdTRUE) return false;
  if (seqOut) *seqOut = msg.seq;
  return true;
}

bool netPoll(NetResult &out) {
  if (!s_resultQ) return false;
  return xQueueReceive(s_resultQ, &out, 0) == pdTRUE;
}

void netStats(uint32_t *conns, uint32_t *reuse, uint8_t *lastReused) {
  if (conns) *conns = s_conns;
  if (reuse) *reuse = s_reuse;
  if (lastReused) *lastReused = s_lastReused;
}
