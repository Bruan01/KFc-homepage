#ifndef LV_CONF_H
#define LV_CONF_H

/*
 * KFlow 桌面终端 v2 · LVGL 配置
 *
 * 从探针（firmware/kflow_lvgl/lv_conf.h）长出来的，只列与本项目决策有关的项，
 * 其余走 LVGL 9.6 的内置默认值（lv_conf_internal.h 会为未定义的宏补默认，
 * 不必抄整份模板）。
 *
 * 为什么放这里而不是库目录：lv_conf_internal.h 先用 __has_include("lv_conf.h")
 * 探测，命中就自动打开 LV_CONF_INCLUDE_SIMPLE。arduino-cli 会把 sketch 目录
 * 加进编译单元的 include 路径（见 build.options.json 的 additionalFiles），
 * 所以文件放在 sketch 根目录即可，不需要额外的 -D 编译参数。
 */

/* ---- 像素格式 ---- */
/* 必须 16：ILI9341 是 RGB565，非 16 会让 flush 里多一次逐像素转换。 */
#define LV_COLOR_DEPTH 16

/* ---- 内存 ---- */
/*
 * 用标准库 malloc，而不是 LVGL 自带的静态池。
 * 自带池会在 .bss 里静态占掉 LV_MEM_SIZE（默认 64KB），而这台设备同时要养
 * Wi-Fi + mbedTLS + TFT，内部 RAM 本就不宽裕；改成 malloc 之后，大块绘制缓冲
 * 由我们自己用 heap_caps_malloc(MALLOC_CAP_SPIRAM) 显式放 PSRAM，
 * 谁在快内存、谁在慢内存这件事是可控的，而不是交给一个池子。
 */
#define LV_USE_STDLIB_MALLOC LV_STDLIB_CLIB
#define LV_USE_STDLIB_STRING LV_STDLIB_CLIB
#define LV_USE_STDLIB_SPRINTF LV_STDLIB_CLIB

/* ---- 线程模型 ---- */
/*
 * 单线程。lv_* 只能在调用 lv_timer_handler() 的那个上下文（loopTask）里碰，
 * 取数在另一个任务里跑，两边靠队列交裸字节。这条是架构约束，不是配置偏好。
 */
#define LV_USE_OS LV_OS_NONE

/* ---- 字体 ---- */
/*
 * 只有 ASCII。中文继续走服务端 PIL 位图（apps/terminal/textboard.py），
 * 这条不许因为"LVGL 自带 CJK 字体"就改：9.6 里那个
 * lv_font_source_han_sans_sc_16_cjk 是按一段固定 --symbols 文本裁出来的
 * 约 1448 字字形集，不是通用字库，站点正文一换词就是豆腐块。
 *
 * 字号按旧固件的 TFT_eSPI 字库对齐，映射表在 ui_lvgl.h 里，改这里要一起改：
 *   font 1（8px 标签）  -> 12
 *   font 2（11px 正文） -> 14
 *   font 4（21px 标题） -> 20
 *   font 7（48px 大数字）-> 40
 * 每多一个字号大约吃掉 10~25KB flash，所以只开这四个加一个默认。
 */
#define LV_FONT_MONTSERRAT_12 1
#define LV_FONT_MONTSERRAT_14 1
#define LV_FONT_MONTSERRAT_16 1
#define LV_FONT_MONTSERRAT_20 1
#define LV_FONT_MONTSERRAT_40 1
#define LV_FONT_DEFAULT &lv_font_montserrat_14

/* ---- 用到的对象 ---- */
#define LV_USE_LABEL 1
#define LV_USE_CANVAS 1
#define LV_USE_IMAGE 1

/* ---- 明确关掉 ---- */
#define LV_USE_LOG 0          /* 日志走自己的 Serial，不接 LVGL 的 log hook */
#define LV_USE_PERF_MONITOR 0 /* 它会在右下角画 FPS 层，正好污染要测的脏区面积 */
#define LV_USE_OBJ_PROPERTY 0

/*
 * 绘制缓冲对齐。不用 DMA（TFT_eSPI 自己拥有 SPI 总线，flush 走 CPU 推），
 * 所以 4 字节对齐够了；将来若改成 pushImageDMA，这里必须跟着改成 cache line 对齐。
 */
#define LV_DRAW_BUF_ALIGN 4

#endif /* LV_CONF_H */
