/*
 * LVGL 渲染层（v2）
 *
 * 这一层只读 state.h 里的 snap / view，绝不写。所有"数据变了"的信号由主程序
 * 发出来，UI 负责把变化摊成尽可能小的脏区。
 *
 * 三条硬规矩，写在代码旁边而不是只写在文档里：
 *   1. 这里每个函数只能在调 lv_timer_handler() 的那个任务（loopTask）里被调。
 *      取数 worker 交回来的是裸字节，解析发生在主程序，UI 只接成品。
 *   2. 中文永远不经过这里。中文是服务端 PIL 排好的 1bpp 位图，经 uiBoardPaint()
 *      原样落到 canvas；固件侧一个汉字都不认。
 *   3. 值没变就不 set_text。LVGL 自己会算脏区，但"把同一个字符串再塞一遍"
 *      照样会把那条标签带标脏——每秒跳一次的时钟和每 300 秒才变一次的数字，
 *      不该有同样的 redraw 面积。
 */
#pragma once

#include <stdint.h>

#include "lvgl.h"

// ── 颜色：与 0.11.0 同一套观感 ──────────────────────────────────────────
// 左边是这里用的 0xRRGGBB，括号里是旧固件的 RGB565 原值，换算是
// 5/6/5 位各自 ×255/31、×255/63。对不上就是这里算错，别去改屏幕。
#define UI_PAPER 0xFFFFFF
#define UI_INK 0x000000
#define UI_MUTED 0x848484    /* 0x8410 */
#define UI_ACCENT 0x006500   /* 0x0320 深绿，只用于强调 */
#define UI_ALERT 0xFF0000    /* 0xF800 未读角标 */
#define UI_RULE 0xCDE6CD     /* 0xCE79 分隔线 */
#define UI_RULE_SOFT 0xE6E2E6 /* 0xE71C 通知条目之间的浅线 */
#define UI_FAINT 0xBCDEBC    /* 0xBDF7 页脚提示 */

// ── 字号映射：对着 lv_conf.h 改 ─────────────────────────────────────────
// 旧固件用 TFT_eSPI 的 font 1/2/4/7，这里一一对到 montserrat。
// 行框高度和字形高度不是一回事，纵向偏移由 UI_TEXT_DY 统一补。
#define UI_F_LABEL (&lv_font_montserrat_12)  // font 1：8px 小标签
#define UI_F_BODY (&lv_font_montserrat_14)   // font 2：11px 正文
#define UI_F_TITLE (&lv_font_montserrat_20)  // font 4：21px 标题
#define UI_F_BIG (&lv_font_montserrat_40)    // font 7：48px 大数字

// ── 生命周期 ────────────────────────────────────────────────────────────
void uiBegin(void);   // lv_init + 缓冲 + flush + 建好所有对象（含暂时隐藏的）
void uiTick(void);    // loop 每轮调一次
void uiPump(void);    // 长流程（OTA 下载）里调：让帧继续走

// ── 模式切换 ────────────────────────────────────────────────────────────
void uiShowSplash(void);
void uiShowData(void);
void uiShowMessage(const char *title, const char *line1, const char *line2);
void uiHideMessage(void);
bool uiMessageShown(void);

// ── 内容刷新（全部幂等：值没变的字段不产生脏区）────────────────────────
void uiRenderSplash(void);  // 首屏所有文字 + 角标
void uiRenderData(void);    // 页眉 + 当前页 + 页脚
void uiRenderFooter(void);  // 只刷页脚（新鲜度标签变了，别动内容带）
void uiRenderBadge(void);   // 只刷未读角标（首屏待机轮询用，别整屏重画）
void uiClockTick(void);     // 每秒：文本变了才写
void uiSetVersion(const char *version);  // uiBegin 之后由主程序告知一次
void uiToast(const char *line1, const char *line2, uint32_t color, uint32_t holdMs);

// ── 中文位图 ────────────────────────────────────────────────────────────
// 字节流格式见 apps/terminal/textboard.py：u16 块数 + 每块 12 字节头 + stride*h 像素。
// 返回画上去的墨点数，用来和服务端算的数交叉验证（位序错了画面照样"看着像字"）。
uint32_t uiBoardPaint(const uint8_t *buf, uint32_t len);
void uiBoardClear(void);
void uiBoardHint(const char *text, const char *sub);

// ── 首屏待机动画 ────────────────────────────────────────────────────────
// dy 是整张立绘的上移量（0~3）。呼吸期间眼睛不能各走各的：它们是立绘图层的
// 子对象，图层动它们就动。0.11.0 那个"眨眼忘减 dy 导致眼睛跳 3px"的 bug，
// 在这个结构下写不出来。
void uiBreath(int dy);
void uiBlink(bool closed);

// ── OTA 画面 ────────────────────────────────────────────────────────────
void uiOtaScreen(const char *version);
void uiOtaProgress(int pct, const char *detail);
void uiOtaMessage(const char *line1, const char *line2, uint32_t color);

// ── 遥测与诊断 ──────────────────────────────────────────────────────────
struct UiStats {
  uint32_t flushes;   // 自上次 uiStatsReset() 以来
  uint32_t pixels;
  uint32_t avgUs;
  uint32_t maxUs;
  uint32_t flushTotal;  // 永不清零：算"某段时间内跑了几帧"必须用它做差
};
void uiStats(UiStats *out);
void uiStatsReset(void);

// 有人（校准页、触摸测试页）绕过 LVGL 直接在面板上画过东西，画完必须叫一声：
// LVGL 不知道自己已经被覆盖了，不重画就会一直显示那块直绘的残留。
void uiExternalDrawDone(void);
