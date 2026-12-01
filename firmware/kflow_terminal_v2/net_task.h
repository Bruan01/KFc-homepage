/*
 * 非阻塞取数：把产品固件那套同步 HTTP 原样搬进一个 FreeRTOS 任务。
 *
 * 为什么只能靠任务：Arduino 层没有"非阻塞的 WiFiClientSecure::connect()"。
 * HTTPClient::begin()/GET() 里包含了 TCP 建连和 TLS 握手，公网实测 2.7~9.9 秒，
 * 这段时间任何人都在里面等。探针实测的代价是硬数字：
 *   同步等 2500ms → flush=0（画面彻底冻死）
 *   同样一次真实同步放进 worker → 9865ms 里 UI 跑出去 599 帧（60.7fps）
 * 见 docs/terminal.md §7.14。
 *
 * 好消息是这段代码本来就不"占着 CPU 等"：readChunkSize/eatCrlf/收 body 的循环
 * 全靠 delay() 轮询 available()。delay() 会让出 CPU 给同优先级的别的任务。所以
 * 把它从 loopTask 挪到 worker 任务，lv_timer_handler() 就又能转了——
 * 逻辑一行不用改，改的只是它跑在哪个任务上。
 *
 * 三条纪律，破了就不只是难看，是崩：
 *   1. 只有 worker 碰 s_http/s_tlsConn/s_plainConn 和连接计数。loopTask 想看这些数，
 *      只能通过结果结构体带回，绝不跨任务裸读。
 *   2. 只有 loopTask 碰 lv_*。worker 交回来的就是一块 malloc 的裸字节，
 *      解析和渲染都在 loopTask 做；worker 连结果都不持有。
 *   3. 结果的缓冲区所有权随队列转移：worker malloc、loopTask free。
 *      不做双缓冲、不加锁，因为一次同步几百秒才一回，用不着抠这点内存。
 */
#pragma once

#include <Arduino.h>

enum NetJob {
  NET_JOB_SUMMARY = 1,       // GET /api/terminal/summary，JSON
  NET_JOB_BOARD_MURMUR = 2,  // GET /api/terminal/textboard?slot=murmur，二进制位图
  NET_JOB_BOARD_TOPIC = 3,   // GET /api/terminal/textboard?slot=topic
  NET_JOB_CHECKIN = 4,       // POST /api/terminal/checkin，{}
  NET_JOB_MARK_READ = 5,     // POST /api/terminal/notifications/read，{"all":true}
};

// 一次请求的成品。data 由 worker malloc，loopTask 用完必须 free。
struct NetResult {
  int job;
  int status;         // HTTP 状态码；<0 是本地失败（-1 断连/握手，-2 begin，-3 超长，-5 OOM）
  uint32_t len;       // data 里有效字节数
  uint8_t *data;      // JSON 以 '\0' 结尾；位图是裸字节，不要当字符串
  uint32_t seq;       // 与投递时看到的同一个号，用来配对
  uint32_t elapsedMs; // 这次请求在 worker 里待了多久
  uint8_t reused;     // 本次是否复用了上次的连接（复用率是这套架构的核心收益，必须能看见）
};

// token/base 由调用方从 NVS 读好后交进来；worker 复制一份，之后不再碰 NVS。
// Preferences 不是线程安全的东西，跨任务读写同一个 namespace 是自找麻烦。
void netTaskStart(const String &base, const String &token, bool tlsLoose);

// 换地址 / 换令牌。配对成功、401 清令牌、串口 u 改地址都走这里。
// 这两个函数**只写下一份副本并打一个脏标记**，worker 在下一个请求开始前才采纳。
// 直接把 String 交给对端任务改，是在两个任务之间拆一个引用计数对象——
// 症状不会是"这次请求错了"，而是过半小时崩在 free() 上，那种 bug 查不动。
void netSetBase(const String &base);
void netSetToken(const String &token);
void netSetTlsLoose(bool loose);

// 投递一个请求。队列满了就返回 false（说明上一条还在处理，正常现象）。
bool netPost(int job, uint32_t *seqOut);

// loopTask 取结果。没有就返回 false，绝不等待。
bool netPoll(NetResult &out);

// worker 里的累计连接计数，给状态行用。这三个是单调遥测值，loopTask 可能读到
// 略微过期的一格——它们是仪表盘上的数字，不是需要同步的共享状态，为它们上锁
// 等于把两个任务重新耦回一起。
// 注意没有"当前连接是否活着"这一项：connected() 属于 worker 持有的对象，
// 从 loopTask 调它就是在两个任务之间分食同一个 socket。
void netStats(uint32_t *conns, uint32_t *reuse, uint8_t *lastReused);

// 队列里是否还有没跑完的活。用来避免"签到还没回就 again 点一次"。
bool netPending(void);
