/*
 * LVGL 渲染层实现（v2）
 *
 * 对象树在 uiBegin() 里一次建完——首屏、五个数据页、消息页、OTA、toast 全都在，
 * 只是隐藏。之后所有"刷新"都只做两件事：改属性、挪可见性。
 *
 * 这样做不是为了好看。0.11.0 的 renderPage() 第一步是 fillScreen(白)，
 * 于是每次翻页都要重推整屏 76,800 像素，"闪一下"就写在那行代码里。
 * 对象常驻之后，翻页的脏区只剩内容带，页眉页脚一个像素都不用重画。
 * 这条成立与否，验收时拿 avgpx 量，不靠感觉。
 */
#include "ui_lvgl.h"

#include <TFT_eSPI.h>
#include <esp_heap_caps.h>
#include <string.h>
#include <time.h>

#include "../kflow_terminal/xiaok_face.h"
#include "../kflow_terminal/xiaok_splash.h"
#include "state.h"

// 面板实例归主程序所有，这里只借它推像素：SPI 总线只能有一个主人，
// 而 flush 回调必须和 LVGL 跑在同一个任务里——主人恰好就是该碰 UI 的那个人。
extern TFT_eSPI tft;

static const int32_t SW = 240;
static const int32_t SH = 320;

// 局刷的行带高度。带子越窄，单次 flush 越小、越看不出闪，但每带一次
// setAddrWindow 的固定开销上升。40 行 = 一屏 8 带，是探针上实测持平旧观感的值。
static const int32_t BUF_LINES = 40;

// 同一行文字，LVGL 的 line box 顶比 TFT_eSPI 的字形顶低约 2px。
// 所有 y 从 0.11.0 逐字照抄，只在这一处统一补偿——分散到每个坐标里改，
// 迟早有一处忘补，然后开始怀疑字体。
static const int UI_TEXT_DY = -2;

// 中文位图的落点。服务端排版（apps/terminal/textboard.py 的 LAYOUT）把内容压在
// y=44..242，所以纹理只铺 40..251：页眉页脚在物理上就不可能被位图盖住，
// 而不是靠"记得别画到那儿"。
static const int32_t BOARD_TOP = 40;
static const int32_t BOARD_H = 212;

static const int BOARD_HEADER_BYTES = 12;  // x,y,w,h,stride,color 各 2 字节
static const uint16_t BOARD_PAPER = 0xFFFF;

static const unsigned UI_LINE_MAX = 96;  // 单行文本缓冲上限

// 量文字宽度时要一个"绝不 wrap"的上界。LV_COORD_MAX 没出现在这个 Arduino 包的
// 公开头文件里，就用它的同值字面量：EXPAND 模式下这个数根本不参与计算。
static const int32_t UI_MEASURE_W = 0x7FFFFFF0;

static const int SPLASH_CLOCK_X = 188;
static const int SPLASH_BADGE_RIGHT = 228;
static const int SPLASH_BADGE_Y = 286;
static const int BADGE_H = 15;
static const int BADGE_PAD = 4;

static const char *sVersion = "";

// ---------------------------------------------------------------- 基底：缓冲与 flush

static uint8_t *drawBuf1 = nullptr;
static uint8_t *drawBuf2 = nullptr;
static uint16_t *boardPx = nullptr;  // 中文位图纹理
static uint16_t *padPx = nullptr;    // 呼吸补条纹理
static lv_draw_buf_t boardBuf;
static lv_draw_buf_t padBuf;
static uint32_t texStride = (uint32_t)SW;  // 纹理行跨距，单位=像素
static bool sUiReady = false;

static uint32_t sFlushes = 0;
static uint32_t sPixels = 0;
static uint32_t sUs = 0;
static uint32_t sMaxUs = 0;
// 永不清零的累计帧数。"一次同步期间 UI 跑了几帧"要拿首尾差值算，
// 而 sFlushes 会被 uiStatsReset() 清零——拿它做差，得到的是一半真一半 wrap 的数。
static uint32_t sFlushTotal = 0;

static uint32_t tickCb(void) { return (uint32_t)millis(); }

static void flushCb(lv_display_t *disp, const lv_area_t *area, uint8_t *px_map) {
  int32_t w = lv_area_get_width(area);
  int32_t h = lv_area_get_height(area);
  uint32_t n = (uint32_t)w * (uint32_t)h;

  uint32_t t0 = micros();
  tft.startWrite();
  tft.setAddrWindow(area->x1, area->y1, w, h);
  // 第三个参数 true：LVGL 在内存里是小端 RGB565，ILI9341 要高位字节在前。
  // 忘了交换的症状不是报错，是满屏颜色错乱——很容易被误判成面板坏了。
  tft.pushColors((uint16_t *)px_map, n, true);
  tft.endWrite();
  uint32_t dt = (uint32_t)(micros() - t0);

  sFlushes++;
  sFlushTotal++;
  sPixels += n;
  sUs += dt;
  if (dt > sMaxUs) sMaxUs = dt;

  lv_display_flush_ready(disp);
}

// ---------------------------------------------------------------- 小工具

static lv_obj_t *mkGroup(lv_obj_t *parent, int32_t w, int32_t h, int32_t x, int32_t y) {
  lv_obj_t *o = lv_obj_create(parent);
  // 主题默认会给容器塞上白底、边框、内边距和滚动条。不去干净，
  // 症状是分组之间凭空多出 1px 灰边，很难怀疑到这里。
  lv_obj_remove_style_all(o);
  lv_obj_set_size(o, w, h);
  lv_obj_set_pos(o, x, y);
  lv_obj_clear_flag(o, LV_OBJ_FLAG_SCROLLABLE);
  return o;
}

static lv_obj_t *mkLine(lv_obj_t *parent, int x, int y, int w, uint32_t color) {
  lv_obj_t *o = lv_obj_create(parent);
  lv_obj_remove_style_all(o);
  lv_obj_set_size(o, w, 1);
  lv_obj_set_pos(o, x, y);
  lv_obj_set_style_bg_color(o, lv_color_hex(color), 0);
  lv_obj_set_style_bg_opa(o, LV_OPA_COVER, 0);
  lv_obj_clear_flag(o, LV_OBJ_FLAG_SCROLLABLE);
  return o;
}

// ring!=0 时是空心圈（未当前页的点），否则是实心圆点。
static lv_obj_t *mkDisc(lv_obj_t *parent, int cx, int cy, int r, uint32_t fill, uint32_t ring) {
  lv_obj_t *o = lv_obj_create(parent);
  lv_obj_remove_style_all(o);
  lv_obj_set_size(o, r * 2 + 1, r * 2 + 1);
  lv_obj_set_pos(o, cx - r, cy - r);
  lv_obj_set_style_radius(o, r, 0);
  lv_obj_clear_flag(o, LV_OBJ_FLAG_SCROLLABLE);
  // bg_color 一定要设，和"有没有描边"是两件独立的事。
  // 之前只在 ring==0 时设 bg，于是带圈的点从来没有填充色；页码指示把当前页
  // 切成 bg_opa=COVER 时，填的是主题默认的白色——结果"当前页"那颗点直接消失，
  // 而其它四颗空心圈照常。真机读屏确认：五个点里只剩四个有像素。
  lv_obj_set_style_bg_color(o, lv_color_hex(fill), 0);
  if (ring) {
    lv_obj_set_style_bg_opa(o, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(o, 1, 0);
    lv_obj_set_style_border_color(o, lv_color_hex(ring), 0);
    lv_obj_set_style_border_opa(o, LV_OPA_COVER, 0);
  } else {
    lv_obj_set_style_bg_opa(o, LV_OPA_COVER, 0);
  }
  return o;
}

// 一行文字。w>0 时给固定宽度——右对齐靠它，不靠"运行时量完宽度再算 x"：
// 那样每改一次文本都要重算坐标，而量出来的宽度还未必等于 LVGL 实际排版的结果。
static lv_obj_t *mkText(lv_obj_t *parent, int x, int y, int w, const lv_font_t *font,
                        uint32_t color, bool rightAlign) {
  lv_obj_t *o = lv_label_create(parent);
  lv_obj_remove_style_all(o);
  lv_obj_set_pos(o, x, y + UI_TEXT_DY);
  lv_obj_set_style_text_font(o, font, 0);
  lv_obj_set_style_text_color(o, lv_color_hex(color), 0);
  // CLIP 而不是 WRAP：这里每一行都是单行，超宽由 fitText 提前裁好。
  // 留着 WRAP 的话，一条长标题会在页面上凭空多出第二行，把下面的内容顶歪。
  lv_label_set_long_mode(o, LV_LABEL_LONG_MODE_CLIP);
  lv_obj_set_width(o, w > 0 ? w : LV_SIZE_CONTENT);
  lv_obj_set_height(o, lv_font_get_line_height(font));
  lv_obj_set_style_text_align(o, rightAlign ? LV_TEXT_ALIGN_RIGHT : LV_TEXT_ALIGN_LEFT, 0);
  lv_label_set_text(o, "");
  return o;
}

static int32_t textW(const char *s, const lv_font_t *font) {
  lv_point_t pt;
  lv_text_get_size(&pt, s, font, 0, 0, UI_MEASURE_W, LV_TEXT_FLAG_EXPAND);
  return pt.x;
}

// 裁到 maxW，末尾补 ".."，观感对齐旧固件的 truncate()。
// 不用 LV_LABEL_LONG_MODE_DOT：它补的是 U+2026，montserrat 的字形集里没有这个码位，
// 屏幕上会变成一个空格，看着像文字被啃掉一口。
//
// 返回的是内部静态缓冲，所以一个表达式里不能同时取两次结果；
// 用完立刻 setText 就好。
static const char *fitText(const char *text, int32_t maxW, const lv_font_t *font) {
  static char out[UI_LINE_MAX];
  if (!text || !text[0]) return "";
  if (textW(text, font) <= maxW) return text;
  size_t n = strlen(text);
  if (n >= sizeof(out)) n = sizeof(out) - 3;
  memcpy(out, text, n);
  out[n] = 0;
  int32_t dots = textW("..", font);
  while (n > 1 && textW(out, font) + dots > maxW) {
    out[--n] = 0;
  }
  strcat(out, "..");
  return out;
}

// 只在文本真的变了时才写。LVGL 不会因为"新内容和旧的一样"跳过 invalidate，
// 所以这一句就是"时钟每秒脏 40px"和"每秒脏一整条"的区别。
static void setText(lv_obj_t *lbl, const char *text) {
  if (!lbl) return;
  const char *cur = lv_label_get_text(lbl);
  if (cur && strcmp(cur, text) == 0) return;
  lv_label_set_text(lbl, text);
}

static void setNum(lv_obj_t *lbl, int v) {
  char buf[16];
  snprintf(buf, sizeof(buf), "%d", v);
  setText(lbl, buf);
}

static void setVisible(lv_obj_t *o, bool on) {
  if (!o) return;
  if (on) {
    lv_obj_clear_flag(o, LV_OBJ_FLAG_HIDDEN);
  } else {
    lv_obj_add_flag(o, LV_OBJ_FLAG_HIDDEN);
  }
}

static bool isAscii(const char *s) {
  for (const char *p = s; *p; p++) {
    if ((uint8_t)*p > 0x7E) return false;
  }
  return true;
}

// RGB565 常量数组直接当纹理用。stride 按 2 字节/像素给；LVGL 拷贝时按原生
// 小端取值，flush 再统一交换——终点和旧固件 setSwapBytes(true)+pushImage 逐字节相同。
static void initImg(lv_image_dsc_t *d, const uint16_t *px, uint32_t w, uint32_t h) {
  memset(d, 0, sizeof(*d));
  d->header.magic = LV_IMAGE_HEADER_MAGIC;
  d->header.cf = LV_COLOR_FORMAT_RGB565;
  d->header.w = (uint16_t)w;
  d->header.h = (uint16_t)h;
  d->header.stride = (uint16_t)(w * sizeof(uint16_t));
  d->data_size = (uint32_t)d->header.stride * h;
  d->data = (const uint8_t *)px;
}

// 时钟文本。从 0.11.0 的 clockText()/hhmmLocal() 原样搬来，只留这一份：
// 现在只有 UI 需要把时间写成字符串，主程序那边不再有屏上文本。
static const char *clockText(bool withSeconds) {
  static char buf[12];
  time_t now = time(nullptr);
  if (now <= 1700000000) {
    snprintf(buf, sizeof(buf), "%s", withSeconds ? "--:--:--" : "--:--");
    return buf;
  }
  struct tm info;
  localtime_r(&now, &info);  // 主程序已 configTime 设好 TZ，这里直接是本地时间
  if (withSeconds)
    snprintf(buf, sizeof(buf), "%02d:%02d:%02d", info.tm_hour, info.tm_min, info.tm_sec);
  else
    snprintf(buf, sizeof(buf), "%02d:%02d", info.tm_hour, info.tm_min);
  return buf;
}

static const char *hhmmLocal(time_t t) {
  static char buf[8];
  if (t <= 1700000000) {
    snprintf(buf, sizeof(buf), "%s", "--:--");
    return buf;
  }
  struct tm info;
  localtime_r(&t, &info);
  snprintf(buf, sizeof(buf), "%02d:%02d", info.tm_hour, info.tm_min);
  return buf;
}

// ---------------------------------------------------------------- 对象表

// 首屏
static lv_obj_t *spGrp = nullptr;
static lv_obj_t *spPad = nullptr;  // 呼吸补条：立绘底边下面 4px
static lv_obj_t *spLayer = nullptr;
static lv_obj_t *spImg = nullptr;
static lv_image_dsc_t dscSplash;  // 必须 static：描述符比这一帧活得久，
static lv_image_dsc_t dscEyeLOpen, dscEyeLClosed, dscEyeROpen, dscEyeRClosed;
static lv_obj_t *spEyeL = nullptr;
static lv_obj_t *spEyeR = nullptr;
static lv_obj_t *spTitle = nullptr;
static lv_obj_t *spClock = nullptr;
static lv_obj_t *spHint = nullptr;
static lv_obj_t *spTouchDot = nullptr;
static lv_obj_t *spVersion = nullptr;
static lv_obj_t *spCalHint = nullptr;
static lv_obj_t *spBadge = nullptr;
static lv_obj_t *spBadgeText = nullptr;

// 数据页骨架
static lv_obj_t *daGrp = nullptr;
static lv_obj_t *daBoard = nullptr;  // 中文位图
static lv_obj_t *daBoardHint = nullptr;
static lv_obj_t *daBoardSub = nullptr;
static lv_obj_t *hdBadge = nullptr;
static lv_obj_t *hdBadgeText = nullptr;
static lv_obj_t *hdDots[PAGE_COUNT];
static int hdDotLit = -1;  // 当前点亮第几颗：只有变了才重排样式
static lv_obj_t *ftClock = nullptr;
static lv_obj_t *ftSync = nullptr;
static lv_obj_t *ftZone = nullptr;
static lv_obj_t *ftBoot = nullptr;
static lv_obj_t *ftTick1 = nullptr;
static lv_obj_t *ftTick2 = nullptr;

static lv_obj_t *pgGrp[PAGE_COUNT];

// 第 0 屏 概览
static lv_obj_t *hmBalance = nullptr;
static lv_obj_t *hmStreak = nullptr;
static lv_obj_t *hmDelta = nullptr;
static lv_obj_t *hmCheckin = nullptr;
static lv_obj_t *hmStatVal[3];
static lv_obj_t *hmLastLabel = nullptr;
static lv_obj_t *hmLastTitle = nullptr;
static lv_obj_t *hmAllClear = nullptr;

// 第 1 屏 社区
static lv_obj_t *stRank = nullptr;
static lv_obj_t *stRowVal[5];

// 第 4 屏 通知
static lv_obj_t *ntBadge = nullptr;
static lv_obj_t *ntBadgeText = nullptr;
static lv_obj_t *ntAllClear = nullptr;
static lv_obj_t *ntTag[3];   // 来源标签（"reply"/"mention"…），强调色
static lv_obj_t *ntTitle[3];  // 标题
static lv_obj_t *ntDot[3];    // 未读红点
static lv_obj_t *ntRule[2];

// 消息页 / OTA
static lv_obj_t *msGrp = nullptr;
static lv_obj_t *msTitle = nullptr;
static lv_obj_t *msLine1 = nullptr;
static lv_obj_t *msLine2 = nullptr;
static lv_obj_t *msBarBg = nullptr;
static lv_obj_t *msBar = nullptr;

// toast
static lv_obj_t *tsGrp = nullptr;
static lv_obj_t *tsLine1 = nullptr;
static lv_obj_t *tsLine2 = nullptr;
static lv_timer_t *tsTimer = nullptr;

// 上一次贴进 canvas 的区域（屏幕坐标）。换内容前先把这块刷回纸色再 invalidate，
// 脏区因此只跟服务端真正画过字的条带有关，而不是整屏。
static lv_area_t sBoardPrev = {0, 0, -1, -1};
static bool sBoardPrevValid = false;

// ---------------------------------------------------------------- 建造

static lv_obj_t *mkBadgePill(lv_obj_t *parent, int rightX, int y, lv_obj_t **textOut) {
  lv_obj_t *pill = lv_obj_create(parent);
  lv_obj_remove_style_all(pill);
  lv_obj_set_size(pill, 1, BADGE_H);
  lv_obj_set_pos(pill, rightX - 1, y);
  lv_obj_set_style_bg_color(pill, lv_color_hex(UI_ALERT), 0);
  lv_obj_set_style_bg_opa(pill, LV_OPA_COVER, 0);
  lv_obj_set_style_radius(pill, 4, 0);
  lv_obj_clear_flag(pill, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_t *t = lv_label_create(pill);
  lv_obj_remove_style_all(t);
  lv_obj_set_pos(t, BADGE_PAD, 1);  // 胶囊里的数字：不跟正文一样补 DY，行高本来就贴着边
  lv_obj_set_style_text_font(t, UI_F_LABEL, 0);
  lv_obj_set_style_text_color(t, lv_color_hex(UI_PAPER), 0);
  lv_label_set_text(t, "");
  setVisible(pill, false);
  *textOut = t;
  return pill;
}

// count<=0 整块隐藏：没有未读时那 92px 的清除区不该被反复重画。
static void updateBadge(lv_obj_t *pill, lv_obj_t *text, int rightX, int y, int count) {
  if (!pill || !text) return;
  if (count <= 0) {
    setVisible(pill, false);
    return;
  }
  char num[8];
  const char *s;
  if (count > 99) {
    s = "99+";
  } else {
    snprintf(num, sizeof(num), "%d", count);
    s = num;
  }
  setText(text, s);
  int w = (int)textW(s, UI_F_LABEL) + BADGE_PAD * 2;
  lv_obj_set_size(pill, w, BADGE_H);
  lv_obj_set_pos(pill, rightX - w, y);
  setVisible(pill, true);
}

static void buildSplash(void) {
  spGrp = mkGroup(lv_screen_active(), SW, SH, 0, 0);

  // 补条必须建在图层之前：同一个父下面，后建的画在上面。
  // dy=0 时立绘盖住它，dy>0 时露出来的那几行由它接住——谁压谁由建造顺序定，
  // 不靠运行时调 z 序。
  spPad = lv_canvas_create(spGrp);
  if (padPx && lv_draw_buf_init(&padBuf, SW, 4, LV_COLOR_FORMAT_RGB565, texStride * 2, padPx,
                                 (size_t)texStride * 4 * 2) == LV_RESULT_OK) {
    lv_canvas_set_draw_buf(spPad, &padBuf);
    lv_obj_set_pos(spPad, 0, XIAOK_SPLASH_H - 4);
  } else {
    Serial.println("[ui] 补条缓冲没就位：呼吸时立绘底下会露出随机像素");
  }

  // 图层：呼吸就是它上下挪。眼睛是它的子对象，于是自动跟着走——
  // 0.11.0 那个"眨眼忘减 dy、眼睛每跳一次位移 3px"的 bug，在这个结构下写不出来。
  spLayer = mkGroup(spGrp, XIAOK_SPLASH_W, XIAOK_SPLASH_H, 0, 0);

  spImg = lv_image_create(spLayer);
  initImg(&dscSplash, xiaok_splash, XIAOK_SPLASH_W, XIAOK_SPLASH_H);
  lv_image_set_src(spImg, &dscSplash);

  initImg(&dscEyeLOpen, xiaok_eye_l_open, XIAOK_EYE_L_OPEN_W, XIAOK_EYE_L_OPEN_H);
  initImg(&dscEyeLClosed, xiaok_eye_l_closed, XIAOK_EYE_L_CLOSED_W, XIAOK_EYE_L_CLOSED_H);
  initImg(&dscEyeROpen, xiaok_eye_r_open, XIAOK_EYE_R_OPEN_W, XIAOK_EYE_R_OPEN_H);
  initImg(&dscEyeRClosed, xiaok_eye_r_closed, XIAOK_EYE_R_CLOSED_W, XIAOK_EYE_R_CLOSED_H);
  // 开闭两帧的 X/Y/W/H 相同，所以 uiBlink() 只换 src，坐标一律不动。
  spEyeL = lv_image_create(spLayer);
  lv_image_set_src(spEyeL, &dscEyeLOpen);
  lv_obj_set_pos(spEyeL, XIAOK_EYE_L_OPEN_X, XIAOK_EYE_L_OPEN_Y);
  spEyeR = lv_image_create(spLayer);
  lv_image_set_src(spEyeR, &dscEyeROpen);
  lv_obj_set_pos(spEyeR, XIAOK_EYE_R_OPEN_X, XIAOK_EYE_R_OPEN_Y);

  // 以下全在 y>=262：呼吸只挪图层，永远压不到这些文字。
  lv_obj_t *p = spGrp;
  spTitle = mkText(p, 12, 262, SPLASH_CLOCK_X - 12 - 4, UI_F_TITLE, UI_INK, false);
  setText(spTitle, "HI, I'M K");
  spClock = mkText(p, SPLASH_CLOCK_X, 268, SW - SPLASH_CLOCK_X - 12, UI_F_BODY, UI_INK, true);
  spHint = mkText(p, 14, 294, 140, UI_F_BODY, UI_MUTED, false);
  spTouchDot = mkDisc(p, 5, 301, 3, UI_ACCENT, 0);
  setVisible(spTouchDot, false);
  spBadge = mkBadgePill(p, SPLASH_BADGE_RIGHT, SPLASH_BADGE_Y, &spBadgeText);
  spVersion = mkText(p, 12, 306, SPLASH_BADGE_RIGHT - 12, UI_F_LABEL, UI_MUTED, true);
  spCalHint = mkText(p, 12, 310, 200, UI_F_LABEL, UI_MUTED, false);
  setText(spCalHint, "hold BOOT: calibrate");
}

static void buildData(void) {
  daGrp = mkGroup(lv_screen_active(), SW, SH, 0, 0);

  // canvas 先建，于是永远在所有标签下面。
  daBoard = lv_canvas_create(daGrp);
  if (boardPx && lv_draw_buf_init(&boardBuf, SW, BOARD_H, LV_COLOR_FORMAT_RGB565, texStride * 2,
                                  boardPx, (size_t)texStride * BOARD_H * 2) == LV_RESULT_OK) {
    lv_canvas_set_draw_buf(daBoard, &boardBuf);
    lv_obj_set_pos(daBoard, 0, BOARD_TOP);
  } else {
    Serial.println("[ui] 位图缓冲没就位：碎碎念/帖子两页会空白");
  }
  daBoardHint = mkText(daGrp, 12, 92, 216, UI_F_BODY, UI_MUTED, false);
  daBoardSub = mkText(daGrp, 12, 118, 216, UI_F_LABEL, UI_MUTED, false);
  setVisible(daBoardHint, false);
  setVisible(daBoardSub, false);

  // 页眉：常驻，翻页时一个像素都不重画。
  lv_obj_t *brand = mkText(daGrp, 12, 12, 90, UI_F_BODY, UI_INK, false);
  setText(brand, "KFLOW");
  hdBadge = mkBadgePill(daGrp, 104, 12, &hdBadgeText);
  for (int i = 0; i < PAGE_COUNT; i++) {
    // 点从右往左排：末位固定贴 228，页数变了也不用重算起始坐标。
    int cx = 228 - (PAGE_COUNT - 1 - i) * 9;
    hdDots[i] = mkDisc(daGrp, cx, 19, 3, UI_ACCENT, UI_RULE);
  }
  mkLine(daGrp, 0, 38, SW, UI_RULE);

  // 五个页面分组：只铺内容带，页眉页脚不属于任何一页。
  for (int i = 0; i < PAGE_COUNT; i++) {
    pgGrp[i] = mkGroup(daGrp, SW, BOARD_H, 0, BOARD_TOP);
    setVisible(pgGrp[i], false);
  }

  // ── 第 0 屏 概览。组内 y = 屏幕 y - BOARD_TOP。
  lv_obj_t *p = pgGrp[PAGE_HOME];
  setText(mkText(p, 12, 50 - BOARD_TOP, 100, UI_F_LABEL, UI_MUTED, false), "K POINTS");
  hmBalance = mkText(p, 14, 62 - BOARD_TOP, 132, UI_F_BIG, UI_INK, false);
  hmStreak = mkText(p, 150, 76 - BOARD_TOP, 78, UI_F_BODY, UI_MUTED, true);
  hmDelta = mkText(p, 150, 96 - BOARD_TOP, 78, UI_F_LABEL, UI_ACCENT, true);
  hmCheckin = mkText(p, 120, 52 - BOARD_TOP, 108, UI_F_LABEL, UI_MUTED, true);
  mkLine(p, 0, 112 - BOARD_TOP, SW, UI_RULE);
  const char *statLbl[3] = {"UNREAD", "BADGES", "TOPICS"};
  const int statX[3] = {14, 96, 178};
  for (int i = 0; i < 3; i++) {
    setText(mkText(p, statX[i], 116 - BOARD_TOP, 76, UI_F_LABEL, UI_MUTED, false), statLbl[i]);
    hmStatVal[i] = mkText(p, statX[i], 128 - BOARD_TOP, 76, UI_F_TITLE, UI_INK, false);
  }
  mkLine(p, 0, 166 - BOARD_TOP, SW, UI_RULE);
  setText(mkText(p, 12, 178 - BOARD_TOP, 100, UI_F_LABEL, UI_MUTED, false), "LATEST");
  hmLastLabel = mkText(p, 12, 194 - BOARD_TOP, 216, UI_F_BODY, UI_INK, false);
  hmLastTitle = mkText(p, 12, 216 - BOARD_TOP, 216, UI_F_BODY, UI_MUTED, false);
  hmAllClear = mkText(p, 12, 198 - BOARD_TOP, 216, UI_F_BODY, UI_MUTED, false);
  setText(hmAllClear, "All clear");

  // ── 第 1 屏 社区
  p = pgGrp[PAGE_STATS];
  setText(mkText(p, 12, 46 - BOARD_TOP, 150, UI_F_TITLE, UI_INK, false), "COMMUNITY");
  stRank = mkText(p, 120, 54 - BOARD_TOP, 108, UI_F_BODY, UI_ACCENT, true);
  // 名次没做成第六行：六行要塞进 30px 行距，而 40px 数字本身高 48，
  // 实测数字会压到下一行的标签上。它本来也不是"计数"，是"我在哪"。
  const char *rowLbl[5] = {"TOPICS", "REPLIES", "LIKES IN", "ACTIVE DAYS", "BADGES"};
  for (int i = 0; i < 5; i++) {
    int y = 76 + i * 34;
    setText(mkText(p, 12, y - BOARD_TOP, 110, UI_F_LABEL, UI_MUTED, false), rowLbl[i]);
    stRowVal[i] = mkText(p, 108, y - 6 - BOARD_TOP, 120, UI_F_TITLE, UI_INK, true);
  }

  // ── 第 2/3 屏：正文是 canvas 上的位图，分组留着当页码点的落位。
  // （canvas 挂在 daGrp 上而不是分页组里，切页时不必动它，
  //  脏区也才可能只落在贴过字的那几条带上。）

  // ── 第 4 屏 通知
  p = pgGrp[PAGE_NOTICE];
  setText(mkText(p, 12, 46 - BOARD_TOP, 150, UI_F_TITLE, UI_INK, false), "NOTICE");
  ntBadge = mkBadgePill(p, 228, 52 - BOARD_TOP, &ntBadgeText);
  ntAllClear = mkText(p, 12, 90 - BOARD_TOP, 216, UI_F_BODY, UI_MUTED, false);
  setText(ntAllClear, "All clear");
  for (int i = 0; i < 3; i++) {
    int y = 80 + i * 56;
    ntTag[i] = mkText(p, 12, y - BOARD_TOP, 190, UI_F_LABEL, UI_ACCENT, false);
    ntDot[i] = mkDisc(p, 230, y + 5 - BOARD_TOP, 3, UI_ALERT, 0);
    ntTitle[i] = mkText(p, 12, y + 12 - BOARD_TOP, 196, UI_F_BODY, UI_INK, false);
    setVisible(ntTag[i], false);
    setVisible(ntTitle[i], false);
    setVisible(ntDot[i], false);
    if (i < 2) {
      ntRule[i] = mkLine(p, 0, y + 44 - BOARD_TOP, SW, UI_RULE_SOFT);
      setVisible(ntRule[i], false);
    }
  }

  // 页脚
  mkLine(daGrp, 0, 252, SW, UI_RULE);
  ftClock = mkText(daGrp, 12, 258, 90, UI_F_BODY, UI_INK, false);
  ftSync = mkText(daGrp, 128, 264, 100, UI_F_LABEL, UI_MUTED, true);
  ftZone = mkText(daGrp, 12, 274, 216, UI_F_LABEL, UI_FAINT, false);
  ftBoot = mkText(daGrp, 12, 290, 216, UI_F_LABEL, UI_FAINT, false);
  ftTick1 = mkLine(daGrp, 0, ZONE_CHECKIN_END - 1, 10, UI_RULE);
  ftTick2 = mkLine(daGrp, 0, ZONE_NEXT_END - 1, 10, UI_RULE);
  mkLine(daGrp, 0, 306, SW, UI_ACCENT);
}

static void buildMessage(void) {
  msGrp = mkGroup(lv_screen_active(), SW, SH, 0, 0);
  // 这层要盖住底下任何东西，所以它得有实底。
  lv_obj_set_style_bg_color(msGrp, lv_color_hex(UI_PAPER), 0);
  lv_obj_set_style_bg_opa(msGrp, LV_OPA_COVER, 0);

  setText(mkText(msGrp, 12, 12, 90, UI_F_BODY, UI_INK, false), "KFLOW");
  mkLine(msGrp, 0, 38, SW, UI_RULE);
  msTitle = mkText(msGrp, 12, 70, 216, UI_F_TITLE, UI_INK, false);
  msLine1 = mkText(msGrp, 12, 118, 216, UI_F_BODY, UI_MUTED, false);
  msLine2 = mkText(msGrp, 12, 142, 216, UI_F_BODY, UI_MUTED, false);

  // OTA 进度条。默认藏着：screenMessage 那套文案没有进度条。
  msBarBg = lv_obj_create(msGrp);
  lv_obj_remove_style_all(msBarBg);
  lv_obj_set_size(msBarBg, 216, 8);
  lv_obj_set_pos(msBarBg, 12, 190);
  lv_obj_set_style_bg_color(msBarBg, lv_color_hex(UI_RULE), 0);
  lv_obj_set_style_bg_opa(msBarBg, LV_OPA_COVER, 0);
  lv_obj_set_style_radius(msBarBg, 4, 0);
  msBar = lv_obj_create(msBarBg);
  lv_obj_remove_style_all(msBar);
  lv_obj_set_size(msBar, 0, 8);
  lv_obj_set_pos(msBar, 0, 0);
  lv_obj_set_style_bg_color(msBar, lv_color_hex(UI_ACCENT), 0);
  lv_obj_set_style_bg_opa(msBar, LV_OPA_COVER, 0);
  lv_obj_set_style_radius(msBar, 4, 0);
  setVisible(msBarBg, false);

  setVisible(msGrp, false);
}

static void tsHideCb(lv_timer_t *t) {
  (void)t;
  setVisible(tsGrp, false);
  // 不在这里 delete 自己：repeat_count 归 0 之后 LVGL 会连这个 timer 一起收掉
  // （auto_delete 默认开），手动再删一次就是 double free。
  tsTimer = nullptr;
}

static void buildToast(void) {
  // 最后建：toast 必须压在页面上，而这里的 z 序就是兄弟顺序。
  tsGrp = mkGroup(lv_screen_active(), 220, 78, 10, 124);
  lv_obj_set_style_bg_color(tsGrp, lv_color_hex(UI_PAPER), 0);
  lv_obj_set_style_bg_opa(tsGrp, LV_OPA_COVER, 0);
  lv_obj_set_style_border_width(tsGrp, 2, 0);  // 旧固件画了两圈 1px，这里等宽
  lv_obj_set_style_border_color(tsGrp, lv_color_hex(UI_INK), 0);
  lv_obj_set_style_border_opa(tsGrp, LV_OPA_COVER, 0);
  tsLine1 = mkText(tsGrp, 10, 12, 196, UI_F_TITLE, UI_INK, false);
  tsLine2 = mkText(tsGrp, 10, 48, 196, UI_F_BODY, UI_MUTED, false);
  setVisible(tsGrp, false);
}

// ---------------------------------------------------------------- 初始化

void uiBegin(void) {
  lv_init();
  lv_tick_set_cb(tickCb);

  // 跨距必须在 lv_init() 之后算：lv_draw_buf_width_to_stride() 不是纯函数，
  // 它经由 lv_init 里才装好的 handler 表来算。在那之前调用直接返回 0，
  // 于是 draw_buf 的行跨距是 0——症状是一屏雪花，不是报错。
  texStride = lv_draw_buf_width_to_stride(SW, LV_COLOR_FORMAT_RGB565) / 2;

  size_t bufBytes = (size_t)SW * BUF_LINES * sizeof(uint16_t);
  drawBuf1 = (uint8_t *)heap_caps_malloc(bufBytes, MALLOC_CAP_SPIRAM);
  drawBuf2 = (uint8_t *)heap_caps_malloc(bufBytes, MALLOC_CAP_SPIRAM);
  boardPx = (uint16_t *)heap_caps_malloc((size_t)texStride * BOARD_H * 2, MALLOC_CAP_SPIRAM);
  padPx = (uint16_t *)heap_caps_malloc((size_t)texStride * 4 * 2, MALLOC_CAP_SPIRAM);
  if (!drawBuf1 || !drawBuf2 || !boardPx || !padPx) {
    Serial.printf("[ui] PSRAM 缓冲分配失败 buf=%p/%p board=%p pad=%p\n", drawBuf1, drawBuf2,
                  boardPx, padPx);
    return;
  }

  lv_display_t *disp = lv_display_create(SW, SH);
  lv_display_set_color_format(disp, LV_COLOR_FORMAT_RGB565);
  lv_display_set_buffers(disp, drawBuf1, drawBuf2, (uint32_t)bufBytes,
                         LV_DISPLAY_RENDER_MODE_PARTIAL);
  lv_display_set_flush_cb(disp, flushCb);

  lv_obj_t *scrn = lv_screen_active();
  lv_obj_set_style_bg_color(scrn, lv_color_hex(UI_PAPER), 0);
  lv_obj_set_style_bg_opa(scrn, LV_OPA_COVER, 0);
  lv_obj_set_style_pad_all(scrn, 0, 0);

  // 补条内容：立绘最后一行重复 4 次。呼吸最多到 3px，第 4 行用不上，
  // 但它让这个缓冲的高度是个整数，跟旧固件的补行逻辑一样好数。
  const uint16_t *lastRow = xiaok_splash + (size_t)XIAOK_SPLASH_W * (XIAOK_SPLASH_H - 1);
  for (int r = 0; r < 4; r++)
    memcpy(padPx + (size_t)r * texStride, lastRow, sizeof(uint16_t) * SW);
  // 位图纹理先整片刷成纸色：canvas 没有"背景"这个概念，未初始化的 PSRAM 是随机值。
  for (uint32_t i = 0; i < texStride * (uint32_t)BOARD_H; i++) boardPx[i] = BOARD_PAPER;

  buildSplash();
  buildData();
  buildMessage();
  buildToast();

  setVisible(daGrp, false);
  sUiReady = true;
  // 9.6 只有 LVGL_VERSION_MAJOR/MINOR/PATCH 三个宏和对应函数，没有 *_STRING。
  // 版本号要打进日志：以后现场出问题，第一句就该能看出烧的是哪一版 LVGL。
  Serial.printf("[ui] lvgl %d.%d.%d stride=%u partial=%ld lines, tex=%u B\n",
                lv_version_major(), lv_version_minor(), lv_version_patch(),
                (unsigned)texStride, (long)BUF_LINES, (unsigned)(texStride * BOARD_H * 2));
}

void uiTick(void) {
  if (sUiReady) lv_timer_handler();
}

void uiPump(void) {
  // OTA 下载那种长流程里调：让帧继续走，屏幕才动得起。
  if (!sUiReady) return;
  lv_timer_handler();
  delay(2);
}

void uiSetVersion(const char *version) {
  sVersion = version;
  setText(spVersion, version);
}

// ---------------------------------------------------------------- 模式

void uiShowSplash(void) {
  setVisible(msGrp, false);
  setVisible(daGrp, false);
  setVisible(tsGrp, false);
  setVisible(spGrp, true);
  uiRenderSplash();
}

void uiShowData(void) {
  setVisible(msGrp, false);
  setVisible(spGrp, false);
  setVisible(tsGrp, false);
  setVisible(daGrp, true);
  uiRenderData();
}

void uiShowMessage(const char *title, const char *line1, const char *line2) {
  setText(msTitle, title ? title : "");
  setText(msLine1, line1 ? fitText(line1, 216, UI_F_BODY) : "");
  lv_obj_set_style_text_color(msLine1, lv_color_hex(UI_MUTED), 0);
  setVisible(msLine2, line2 && line2[0]);
  setText(msLine2, line2 ? fitText(line2, 216, UI_F_BODY) : "");
  setVisible(msBarBg, false);
  setVisible(spGrp, false);
  setVisible(daGrp, false);
  setVisible(tsGrp, false);
  setVisible(msGrp, true);
}

void uiHideMessage(void) {
  setVisible(msGrp, false);
  // 只负责掀开这层。回到哪一屏由主程序决定，紧接着该调
  // uiShowSplash() 或 uiShowData()——这里自己猜模式，就会和主程序打架。
}

bool uiMessageShown(void) { return msGrp && !lv_obj_has_flag(msGrp, LV_OBJ_FLAG_HIDDEN); }

// ---------------------------------------------------------------- 渲染

static void renderHome(void) {
  setNum(hmBalance, snap.balance);
  String streak = "streak " + String(snap.streak) + "d";
  setText(hmStreak, streak.c_str());

  char buf[24];
  if (snap.balanceDelta > 0) {
    snprintf(buf, sizeof(buf), "+%d K", snap.balanceDelta);
    setText(hmDelta, buf);
    lv_obj_set_style_text_color(hmDelta, lv_color_hex(UI_ACCENT), 0);
    setVisible(hmDelta, true);
  } else if (snap.balanceDelta < 0) {
    snprintf(buf, sizeof(buf), "%d K", snap.balanceDelta);
    setText(hmDelta, buf);
    lv_obj_set_style_text_color(hmDelta, lv_color_hex(UI_ALERT), 0);
    setVisible(hmDelta, true);
  } else {
    // 没变就整条藏掉：常驻一个 "+0 K" 会把"刚才涨没涨"这个信号变成噪音。
    setVisible(hmDelta, false);
  }

  if (snap.checkinKnown) {
    if (snap.checkinDone) {
      setText(hmCheckin, "CHECKED IN");
      lv_obj_set_style_text_color(hmCheckin, lv_color_hex(UI_ACCENT), 0);
    } else if (snap.checkinReward > 0) {
      snprintf(buf, sizeof(buf), "CHECK IN +%d", snap.checkinReward);
      setText(hmCheckin, buf);
      lv_obj_set_style_text_color(hmCheckin, lv_color_hex(UI_MUTED), 0);
    } else {
      setText(hmCheckin, "CHECK IN");
      lv_obj_set_style_text_color(hmCheckin, lv_color_hex(UI_MUTED), 0);
    }
    setVisible(hmCheckin, true);
  } else {
    // 不知道就不写。缓存里没有签到这一项，跨天会撒谎。
    setVisible(hmCheckin, false);
  }

  setNum(hmStatVal[0], snap.unread);
  setNum(hmStatVal[1], snap.badges);
  setNum(hmStatVal[2], snap.topics);

  if (snap.lastLabel.length()) {
    setVisible(hmAllClear, false);
    setText(hmLastLabel, snap.lastLabel.c_str());
    setVisible(hmLastLabel, true);
    const char *title = snap.lastTitle.c_str();
    // 设备侧字库只有 ASCII：中文标题降级成占位，屏幕上不出现方块。
    // 中文的正确去处是 canvas 位图，不是这一行。
    setText(hmLastTitle,
            isAscii(title) ? fitText(title, 216, UI_F_BODY) : "(see kflow web)");
    setVisible(hmLastTitle, true);
  } else {
    setVisible(hmLastLabel, false);
    setVisible(hmLastTitle, false);
    setVisible(hmAllClear, true);
  }
}

static void renderStats(void) {
  if (snap.rank > 0) {
    char buf[32];
    snprintf(buf, sizeof(buf), "RANK %d/%d", snap.rank, snap.rankTotal);
    setText(stRank, buf);
    setVisible(stRank, true);
  } else {
    // 没上榜就整行藏起来。写 "0/0" 比空着更容易被读成"数据坏了"。
    setVisible(stRank, false);
  }
  int values[5] = {snap.topics, snap.replies, snap.likes, snap.activeDays, snap.badges};
  for (int i = 0; i < 5; i++) setNum(stRowVal[i], values[i]);
}

static void renderNotice(void) {
  updateBadge(ntBadge, ntBadgeText, 228, 52 - BOARD_TOP, snap.unread);
  bool empty = snap.itemCount == 0;
  setVisible(ntAllClear, empty);
  for (int i = 0; i < 3; i++) {
    bool has = !empty && i < snap.itemCount;
    setVisible(ntTag[i], has);
    setVisible(ntTitle[i], has);
    setVisible(ntDot[i], has && !snap.items[i].isRead);
    if (i < 2) setVisible(ntRule[i], has && i < snap.itemCount - 1);
    if (!has) continue;
    setText(ntTag[i], snap.items[i].label.c_str());
    const char *title = snap.items[i].title.c_str();
    // 一屏三条，标题必须是 ASCII 才写得上屏；否则老实说明去网页看。
    setText(ntTitle[i], isAscii(title) ? fitText(title, 196, UI_F_BODY) : "(open kflow web)");
  }
}

void uiRenderData(void) {
  if (!sUiReady) return;
  updateBadge(hdBadge, hdBadgeText, 104, 12, snap.unread);

  if (hdDotLit != view.page) {
    for (int i = 0; i < PAGE_COUNT; i++) {
      bool lit = i == view.page;
      // 实心=当前页，空心圈=其它。五颗都设一遍没问题（LVGL 对同值样式会短路），
      // 但只有真正换位的两颗会产生脏区。
      lv_obj_set_style_bg_opa(hdDots[i], lit ? LV_OPA_COVER : LV_OPA_TRANSP, 0);
      lv_obj_set_style_border_width(hdDots[i], lit ? 0 : 1, 0);
    }
    hdDotLit = view.page;
  }

  for (int i = 0; i < PAGE_COUNT; i++) setVisible(pgGrp[i], i == view.page);

  bool boardPage = view.page == PAGE_MURMUR || view.page == PAGE_TOPIC;
  setVisible(daBoard, boardPage);
  if (!boardPage) {
    setVisible(daBoardHint, false);
    setVisible(daBoardSub, false);
  }

  if (view.page == PAGE_HOME) renderHome();
  else if (view.page == PAGE_STATS) renderStats();
  else if (view.page == PAGE_NOTICE) renderNotice();

  uiRenderFooter();
}

void uiRenderFooter(void) {
  if (!sUiReady) return;
  setText(ftClock, clockText(true));

  // server_time 是 UTC 的 ISO 串。直接截 11..16 会把 UTC 的 09:43 画上去，
  // 而旁边那颗时钟走的是本地 17:44——两个时间差 8 小时摆在一起，
  // 看着像同步出了问题。所以这里取本地时刻。
  const char *syncAt = hhmmLocal(view.lastSyncEpoch);
  char tag[32];
  if (view.offline)
    snprintf(tag, sizeof(tag), "OFFLINE");
  else if (view.fromCache)
    snprintf(tag, sizeof(tag), "cached %s", syncAt);
  else
    snprintf(tag, sizeof(tag), "sync %s", syncAt);
  setText(ftSync, tag);
  lv_obj_set_style_text_color(ftSync, lv_color_hex(view.offline ? UI_INK : UI_MUTED), 0);

  // 没校准过就不画那两条分带刻度，也不写分带提示：坐标层不可用时点哪儿都是
  // 同一次"翻页"，画上三条带等于骗人。
  setVisible(ftTick1, view.calValid);
  setVisible(ftTick2, view.calValid);
  if (view.calValid) {
    setText(ftZone, "tap: check-in / next / sync");
    setVisible(ftZone, true);
    setText(ftBoot, "BOOT: back  hold: rebind");
    setVisible(ftBoot, true);
  } else {
    setText(ftZone, "tap: next");
    setVisible(ftZone, true);
    setVisible(ftBoot, false);
  }
}

void uiRenderSplash(void) {
  if (!sUiReady) return;
  setText(spClock, clockText(false));
  const char *hint;
  if (view.wifiFailed) {
    // 只有真试过并失败才写 no wifi。刚上电那十几秒是"还没连上"，不是"连不上"。
    hint = "no wifi";
  } else if (view.hasToken) {
    hint = "tap: open";
  } else {
    hint = "tap: pair";
  }
  setText(spHint, hint);
  setVisible(spTouchDot, view.touchSeen);
  setVisible(spCalHint, !view.calValid);
  updateBadge(spBadge, spBadgeText, SPLASH_BADGE_RIGHT, SPLASH_BADGE_Y, snap.unread);
}

void uiRenderBadge(void) {
  if (!sUiReady) return;
  updateBadge(spBadge, spBadgeText, SPLASH_BADGE_RIGHT, SPLASH_BADGE_Y, snap.unread);
  updateBadge(hdBadge, hdBadgeText, 104, 12, snap.unread);
}

void uiClockTick(void) {
  if (!sUiReady) return;
  // 首屏只到分钟，数据页到秒：各自的标签只脏自己那一行。
  if (view.mode == MODE_SPLASH)
    setText(spClock, clockText(false));
  else
    setText(ftClock, clockText(true));
}

void uiToast(const char *line1, const char *line2, uint32_t color, uint32_t holdMs) {
  if (!sUiReady) return;
  setText(tsLine1, line1 ? fitText(line1, 196, UI_F_TITLE) : "");
  lv_obj_set_style_text_color(tsLine1, lv_color_hex(color), 0);
  setVisible(tsLine2, line2 && line2[0]);
  setText(tsLine2, line2 ? fitText(line2, 196, UI_F_BODY) : "");
  lv_obj_set_style_border_color(tsGrp, lv_color_hex(color), 0);
  setVisible(tsGrp, true);
  // 旧固件是 toastBox + delay(1300) + renderPage()：那 1.3 秒里屏幕是冻住的，
  // 呼吸和时钟全停。换成一次性 lv_timer 之后，主循环不必等，
  // 重新签到一次也只是取消上一个定时器。
  if (tsTimer) {
    lv_timer_delete(tsTimer);
    tsTimer = nullptr;
  }
  tsTimer = lv_timer_create(tsHideCb, holdMs ? holdMs : 1300, nullptr);
  lv_timer_set_repeat_count(tsTimer, 1);
}

// ---------------------------------------------------------------- 呼吸与眨眼

void uiBreath(int dy) {
  if (!sUiReady) return;
  if (dy < 0) dy = 0;
  if (dy > 3) dy = 3;
  // 只挪图层。眼睛是它的子对象，跟着走，不需要任何坐标补偿。
  // 图层越出屏幕顶部的那几行会被裁掉——裁掉的正好是旧固件
  // pushImage(src + W*dy) 丢弃的那几行，两者逐像素等价。
  lv_obj_set_y(spLayer, -dy);
}

void uiBlink(bool closed) {
  if (!sUiReady) return;
  lv_image_set_src(spEyeL, closed ? &dscEyeLClosed : &dscEyeLOpen);
  lv_image_set_src(spEyeR, closed ? &dscEyeRClosed : &dscEyeROpen);
}

// ---------------------------------------------------------------- 中文位图

uint32_t uiBoardPaint(const uint8_t *buf, uint32_t len) {
  if (!sUiReady || !boardPx || len < 2) return 0;

  // 先把上一次贴过的区域刷回纸色：不清的话，换一条更短的碎碎念就会留下
  // 上一行的残字。区域只到贴过字为止，所以脏区扩不到整屏。
  lv_area_t dirty;
  memset(&dirty, 0, sizeof(dirty));
  if (sBoardPrevValid) {
    dirty = sBoardPrev;
    int32_t y1 = dirty.y1 - BOARD_TOP;
    int32_t y2 = dirty.y2 - BOARD_TOP;
    if (y1 < 0) y1 = 0;
    if (y2 >= BOARD_H) y2 = BOARD_H - 1;
    for (int32_t y = y1; y <= y2; y++) {
      for (int32_t x = dirty.x1; x <= dirty.x2; x++)
        boardPx[(size_t)y * texStride + x] = BOARD_PAPER;
    }
  }

  uint16_t count = 0;
  memcpy(&count, buf, 2);
  uint32_t off = 2;
  uint32_t ink = 0;
  bool any = false;

  for (uint16_t i = 0; i < count; i++) {
    if (off + BOARD_HEADER_BYTES > len) break;
    uint16_t x, y, w, h, stride, color;
    memcpy(&x, buf + off + 0, 2);
    memcpy(&y, buf + off + 2, 2);
    memcpy(&w, buf + off + 4, 2);
    memcpy(&h, buf + off + 6, 2);
    memcpy(&stride, buf + off + 8, 2);
    memcpy(&color, buf + off + 10, 2);
    off += BOARD_HEADER_BYTES;
    uint32_t bytes = (uint32_t)stride * (uint32_t)h;
    if (!stride || !w || !h || off + bytes > len) break;
    // 结构对不上就整块丢掉：屏幕上少一块字，总比画出一块斜的、串行的好。
    if ((uint32_t)x + w > (uint32_t)SW || (uint32_t)y + h > (uint32_t)(BOARD_TOP + BOARD_H) ||
        (int32_t)y < BOARD_TOP) {
      off += bytes;
      continue;
    }

    const uint8_t *src = buf + off;
    for (uint32_t row = 0; row < h; row++) {
      const uint8_t *rb = src + (size_t)row * stride;
      uint16_t *dst = boardPx + (size_t)(y + row - BOARD_TOP) * texStride + x;
      for (uint32_t col = 0; col < w; col++) {
        if (rb[col >> 3] & (0x80 >> (col & 7))) {
          dst[col] = color;
          ink++;
        }
      }
    }
    off += bytes;

    lv_area_t b;
    b.x1 = x;
    b.y1 = y;
    b.x2 = x + w - 1;
    b.y2 = y + h - 1;
    if (!any) {
      dirty = b;
      any = true;
    } else {
      // 用 union 而不是逐块 invalidate：块与块之间的空隙本来就落在纸色区里，
      // 合成一个矩形只多算几行，却省下每块一次的 flush 边界。
      if (b.x1 < dirty.x1) dirty.x1 = b.x1;
      if (b.y1 < dirty.y1) dirty.y1 = b.y1;
      if (b.x2 > dirty.x2) dirty.x2 = b.x2;
      if (b.y2 > dirty.y2) dirty.y2 = b.y2;
    }
  }

  if (!any) {
    if (sBoardPrevValid) lv_obj_invalidate_area(daBoard, &sBoardPrev);
    sBoardPrevValid = false;
    return 0;
  }

  // lv_obj_invalidate_area 收的是屏幕坐标；纹理行还要减掉 BOARD_TOP。
  // 既然有内容要贴，就把 canvas 掀回来：uiBoardHint() 之前可能把它藏了。
  // "谁贴谁揭开"比让主程序记着"上一次是不是在显示提示"可靠——那个状态一旦漏
  // 同步，症状是位图明明画上了却看不见，日志一切正常，最难查。
  setVisible(daBoard, true);
  setVisible(daBoardHint, false);
  setVisible(daBoardSub, false);
  sBoardPrev = dirty;
  sBoardPrevValid = true;
  lv_obj_invalidate_area(daBoard, &dirty);
  return ink;
}

void uiBoardClear(void) {
  if (sBoardPrevValid) lv_obj_invalidate_area(daBoard, &sBoardPrev);
  sBoardPrevValid = false;
}

void uiBoardHint(const char *text, const char *sub) {
  if (!sUiReady) return;
  setVisible(daBoard, false);
  setVisible(daBoardHint, text && text[0]);
  setText(daBoardHint, text ? text : "");
  setVisible(daBoardSub, sub && sub[0]);
  setText(daBoardSub, sub ? sub : "");
}

// ---------------------------------------------------------------- OTA

void uiOtaScreen(const char *version) {
  if (!sUiReady) return;
  setText(msTitle, "UPDATING");
  setText(msLine1, version ? version : "");
  lv_obj_set_style_text_color(msLine1, lv_color_hex(UI_INK), 0);
  setText(msLine2, "don't power off");
  setVisible(msLine2, true);
  lv_obj_set_width(msBar, 0);
  setVisible(msBarBg, true);
  setVisible(spGrp, false);
  setVisible(daGrp, false);
  setVisible(tsGrp, false);
  setVisible(msGrp, true);
}

void uiOtaProgress(int pct, const char *detail) {
  if (!sUiReady || !msBar) return;
  if (pct < 0) pct = 0;
  if (pct > 100) pct = 100;
  lv_obj_set_width(msBar, (int32_t)((long)216 * pct / 100));
  if (detail) setText(msLine2, detail);
}

void uiOtaMessage(const char *line1, const char *line2, uint32_t color) {
  if (!sUiReady) return;
  setVisible(msBarBg, false);
  setText(msTitle, "UPDATE");
  setText(msLine1, line1 ? fitText(line1, 216, UI_F_BODY) : "");
  lv_obj_set_style_text_color(msLine1, lv_color_hex(color), 0);
  setText(msLine2, line2 ? fitText(line2, 216, UI_F_BODY) : "");
  lv_obj_set_style_text_color(msLine2, lv_color_hex(UI_MUTED), 0);
  setVisible(msGrp, true);
}

// ---------------------------------------------------------------- 遥测

void uiStats(UiStats *out) {
  if (!out) return;
  out->flushes = sFlushes;
  out->pixels = sPixels;
  out->avgUs = sFlushes ? (uint32_t)(sUs / sFlushes) : 0;
  out->maxUs = sMaxUs;
  out->flushTotal = sFlushTotal;
}

void uiStatsReset(void) {
  sFlushes = 0;
  sPixels = 0;
  sUs = 0;
  sMaxUs = 0;
}

void uiExternalDrawDone(void) {
  // 校准页那种绕过 LVGL 直接画面板的操作结束后叫一声：
  // LVGL 不知道"已经画好的内容"被覆盖过，不主动 invalidate 就会一直显示直绘的
  // 残留，直到某次无关的刷新才局部纠正过来——那种 bug 的复现路径没人说得清。
  if (!sUiReady) return;
  lv_obj_invalidate(lv_screen_active());
}
