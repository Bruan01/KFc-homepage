/*
 * 共享状态：产品主程序（kflow_terminal_v2.ino）拥有这些数据的**唯一写权**，
 * UI 层（ui_lvgl.cpp）只读。
 *
 * 为什么要单独一个头：渲染代码搬进 LVGL 之后，"画面长什么样"和"数据是什么"
 * 必须能分开编译，否则每改一次排版就要重编一遍网络层。更实际的理由是
 * ui_lvgl.cpp 里绝不可能出现 snap.balance = ... 这种赋值——只有主程序能改，
 * 看得到 extern 声明和定义分家，才看得住这条边界。
 */
#pragma once

#include <Arduino.h>
#include <time.h>

struct NotifItem {
  String label;
  String title;
  bool isRead = false;
};

// 一次摘要的全部可见信息。字段与 0.11.0 的 Snapshot 一一对应，
// 这样离线缓存（NVS 的 "cache" 键）的格式不用改——老设备升级上来还能读出上次的数据。
struct Snapshot {
  bool valid = false;
  String username;
  String deviceName;
  String serverTime;
  String lastLabel;
  String lastTitle;
  int balance = 0;
  int unread = 0;
  int badges = 0;
  int streak = 0;
  // 贡献分名次。rank=0 表示没上榜（分数为 0 或账号停用），整行隐藏，
  // 而不是显示"第 0 名"——那种数字比不显示更让人困惑。
  int rank = 0;
  int rankTotal = 0;
  // 这次同步相对上次的积分变化，0 表示没变。不缓存：看到"这是上次之后的变化"
  // 要的是这一次的增量，重启后还原一个陈年差值毫无意义。
  int balanceDelta = 0;
  int topics = 0;
  int replies = 0;
  int likes = 0;       // 收到的赞
  int activeDays = 0;  // 活跃天数
  int latestId = 0;    // 最新一条通知的 id，设备拿它当「水位线」判有没有新的
  NotifItem items[3];  // 最新三条：一屏列完，不用来回翻
  int itemCount = 0;
  // 签到状态不缓存：缓存是"上次看到的样子"，跨天就会撒谎。
  // 只有本次真的问过服务端（或真的签到过）才算知道。
  bool checkinDone = false;
  bool checkinKnown = false;
  int checkinReward = 0;
};

enum ScreenMode { MODE_SPLASH, MODE_DATA, MODE_CALIBRATE, MODE_TOUCHTEST, MODE_MESSAGE };

// 五屏的编号。放在这里而不是 UI 里：主程序的分带交互要按页决定"上带是签到还是
// 清红点"，UI 要按页决定显示哪个分组——同一套语义，两处读，只能有一份。
static const int PAGE_HOME = 0;
static const int PAGE_STATS = 1;
static const int PAGE_MURMUR = 2;
static const int PAGE_TOPIC = 3;
static const int PAGE_NOTICE = 4;
static const int PAGE_COUNT = 5;

// 数据页分三段：上带签到、中带翻页、下带刷新。两条分界刻意和屏幕上的横线对齐
//（112 是积分块下面那条、252 是页脚上面那条），屏幕上因此看得见边界——
// 看不见的"分区"等于没有分区。UI 画刻度、主程序判点按，用的是同一对数。
static const int ZONE_CHECKIN_END = 112;  // y < 112        -> 签到
static const int ZONE_NEXT_END = 252;     // 112 <= y < 252 -> 翻页；>= 252 -> 刷新

// 渲染要读、但属于"交互/连接状态"而不是"服务端数据"的那几个标志。
// 单独一个结构体，是为了让 ui_lvgl.cpp 的输入一眼看完：
// 屏幕上任何一个小圆点的颜色，都能在这里找到它的判据。
struct UiView {
  ScreenMode mode = MODE_SPLASH;
  int page = 0;
  bool calValid = false;      // 坐标层能不能用：不能用就不画分带刻度，那是骗人
  bool wifiFailed = false;    // 真试过并失败，不是"还没连上"
  bool touchSeen = false;     // 收到过一次真实触摸：首屏那颗绿点的唯一判据
  bool hasToken = false;
  bool offline = false;
  bool fromCache = false;
  bool otaRunning = false;
  time_t lastSyncEpoch = 0;
};

extern Snapshot snap;
extern UiView view;
