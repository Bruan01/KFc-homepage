/*
 * 非阻塞取数：把现有固件那套同步 HTTP 原样搬进一个 FreeRTOS 任务。
 *
 * 为什么只能靠任务：Arduino 层没有"非阻塞的 WiFiClientSecure::connect()"。
 * HTTPClient::begin()/GET() 里包含了 TCP 建连和 TLS 握手，冷启动实测 2~10 秒，
 * 这段时间任何人都在里面等。探针里 'b' 那条命令量出来的就是这个：
 * 同步等 2500ms → flush=0，画面完全静止。
 *
 * 但好消息是这段代码本来就不"占着 CPU 等"：readChunkSize/eatCrlf/收 body 的
 * 循环全靠 delay() 轮询 available()。delay() 会让出 CPU 给同优先级的别的任务。
 * 所以把它从 loopTask 挪到 worker 任务，lv_timer_handler() 就又能转了——
 * 逻辑一行不用改，改的只是它跑在哪个任务上。
 *
 * 三条纪律，破了就不只是难看，是崩：
 *   1. 只有 worker 碰 g_http/g_tlsConn/g_plainConn 和连接计数。loopTask 想看这些数，
 *      只能通过结果结构体带回，绝不跨任务裸读。
 *   2. 只有 loopTask 碰 lv_*。worker 交回来的就是一块 malloc 的裸字节，
 *      解析和渲染都在 loopTask 做；worker 连结果都不持有。
 *   3. 结果的缓冲区所有权随队列转移：worker malloc、loopTask free。
 *      不做双缓冲、不加锁，因为一次同步 300 秒才一回，用不着抠这点内存。
 */
#pragma once

#include <Arduino.h>

enum NetJob {
  NET_JOB_SUMMARY = 1,  // GET /api/terminal/summary，JSON
  NET_JOB_BOARD = 2,    // GET /api/terminal/textboard?slot=…，二进制位图
  NET_JOB_BOARD_TOPIC = 3,
};

// 一次请求的成品。data 由 worker malloc，loopTask 用完必须 free。
struct NetResult {
  int job;
  int status;         // HTTPClient 状态码；<0 是本地失败（-1 断连/握手，-2 begin，-3 超长）
  uint32_t len;       // data 里有效字节数
  uint8_t *data;      // JSON 以 '\0' 结尾；位图是裸字节，不要当字符串
  uint32_t seq;       // 与投递时看到的同一个号，用来配对
  uint32_t elapsedMs; // 这次请求在 worker 里待了多久
  uint8_t reused;     // 本次是否复用了上次的连接（复用率是这套架构的核心收益，必须能看见）
};

// token/base 由调用方从 NVS 读好后交进来；worker 复制一份，之后不再碰 NVS。
// Preferences 不是线程安全的东西，跨任务读写同一个 namespace 是自找麻烦。
void netTaskStart(const String &base, const String &token, bool tlsLoose);

// 投递一个请求。队列满了就返回 false（说明上一次还没处理完，正常现象）。
bool netPost(int job, uint32_t *seqOut);

// loopTask 取结果。没有就返回 false，绝不等待。
bool netPoll(NetResult &out);

// worker 里的累计连接计数，给状态行用。这三个是单调遥测值，loopTask 可能读到
// 略微过期的一格——它们是仪表盘上的数字，不是需要同步的共享状态，为它们上锁
// 等于把两个任务重新耦回一起。
// 注意没有"当前连接是否活着"这一项：connected() 属于 worker 持有的对象，
// 从 loopTask 调它就是在两个任务之间分食同一个 socket。
void netStats(uint32_t *conns, uint32_t *reuse, uint8_t *lastReused);
