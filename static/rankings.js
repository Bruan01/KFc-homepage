/* KFlow rankings page: site, external, creators, and model boards. */
(() => {
  const state = {
    sitePeriod: "weekly", externalSource: "all", modelBoard: "overall",
    provider: "llm-stats", arenaBoard: "text", arenaPage: 1, arenaItems: [],
  };
  let accountStatus;
  let modelRequest;
  let arenaRequest;

  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (key === "className") node.className = value;
      else if (key === "textContent") node.textContent = value;
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value);
    }
    for (const child of children) {
      if (child == null) continue;
      node.append(typeof child === "string" ? document.createTextNode(child) : child);
    }
    return node;
  }


  function iconEl(name, size) {
    return window.kflowIcons ? window.kflowIcons.el(name, size) : document.createElement("span");
  }
  function showToast(msg, type = "info") {
    const toast = document.querySelector("#forum-toast");
    if (!toast) return;
    toast.textContent = msg;
    toast.className = `forum-toast show ${type}`;
    clearTimeout(toast._t);
    toast._t = setTimeout(() => (toast.className = "forum-toast"), 3200);
  }

  async function apiFetch(url, opts = {}) {
    return fetch(url, { credentials: "same-origin", headers: { "Content-Type": "application/json", ...opts.headers }, ...opts });
  }

  function formatNum(n) {
    n = Number(n) || 0;
    if (n >= 1000) return (n / 1000).toFixed(1).replace(/\.0$/, "") + "k";
    return String(n);
  }

  function csrf() {
    return document.cookie.match(/csrftoken=([^;]+)/)?.[1] || "";
  }

  const SOURCE_LABEL = { kaiyuanbang: "开源榜" };

  function empty(text) {
    return el("li", { className: "rankings-empty", textContent: text });
  }

  async function loadSite() {
    const list = document.querySelector("#siteList");
    list.replaceChildren(empty("加载中…"));
    try {
      const res = await apiFetch(`/api/rankings/site?period=${state.sitePeriod}&limit=50`);
      const data = await res.json();
      list.replaceChildren();
      const items = data.items || [];
      if (!items.length) {
        if (state.sitePeriod !== "all") {
          // selected window has no works yet — fall back to the all-time board
          state.sitePeriod = "all";
          document.querySelectorAll("#sitePeriods .subtab").forEach((b) =>
            b.classList.toggle("active", b.dataset.period === "all"));
          list.replaceChildren(empty("近期暂无新作品，已为你切换到总榜…"));
          return loadSite();
        }
        list.append(empty("还没有作品上榜。去社区发第一帖，你就是第一名。"));
        return;
      }
      for (const t of items) {
        const li = el("li");
        if (t.cover) {
          li.append(el("img", { className: "rank-cover", src: t.cover, alt: "", loading: "lazy" }));
        }
        const main = el("div", { className: "rank-main" });
        main.append(el("a", { className: "rank-title", href: `/forum?topic=${t.id}`, textContent: t.title }));
        main.append(el("span", { className: "rank-desc", textContent: `@${t.author} · ${t.category}` }));
        li.append(main);
        const metrics = el("div", { className: "rank-metrics" });
        metrics.append(el("span", { className: "metric-hot" }, iconEl("flame", 12), ` ${formatNum(t.hot_score)}`));
        metrics.append(el("span", { className: "rank-m" }, iconEl("heart", 12), ` ${formatNum(t.likes)}`));
        metrics.append(el("span", { className: "rank-m" }, iconEl("bubble", 12), ` ${formatNum(t.replies)}`));
        metrics.append(el("span", { className: "rank-m" }, iconEl("eye", 12), ` ${formatNum(t.views)}`));
        li.append(metrics);
        list.append(li);
      }
    } catch {
      list.replaceChildren(empty("榜单加载失败，请稍后重试"));
    }
  }

  const TREND_LABEL = { hot: "爆发", rising: "上升", steady: "平稳", cooling: "降温", fresh: "新上榜" };

  async function loadTrends() {
    const host = document.querySelector("#trendsCard");
    if (!host) return;
    try {
      const res = await apiFetch("/api/rankings/trends?days=7");
      const data = await res.json();
      host.replaceChildren();
      if (!data.tags?.length) {
        host.style.display = "none";
        return;
      }
      host.append(el("div", { className: "trend-hot-head" }, iconEl("flame", 14), " 热点趋势（近 7 天标签热度增量）"));
      const tagRow = el("div", { className: "trend-hot-tags" });
      for (const t of data.tags.slice(0, 8)) {
        const deltaText = t.delta > 0 ? `+${formatNum(t.delta)}` : formatNum(t.delta);
        tagRow.append(el("span", { className: "trend-hot-tag" },
          `# ${t.tag}`,
          el("span", { className: "delta", textContent: deltaText }),
        ));
      }
      host.append(tagRow);
      if (data.prediction) {
        host.append(el("p", { className: "trend-prediction", textContent: data.prediction }));
      }
      host.style.display = "";
    } catch {
      host.style.display = "none";
    }
  }

  async function loadExternal() {
    const list = document.querySelector("#externalList");
    // Switch the OL into the kaiyuanbang-style card layout.
    list.className = "kb-repo-list";
    list.replaceChildren(kbEmpty("加载中…"));
    try {
      const res = await apiFetch(`/api/rankings/external?source=${state.externalSource}&limit=50`);
      const data = await res.json();
      list.replaceChildren();
      const items = data.items || [];
      const sourceStatus = {};
      for (const s of data.sources || []) sourceStatus[s.source] = s;
      if (data.updated_at) {
        document.querySelector("#externalUpdated").textContent =
          `数据更新于 ${new Date(data.updated_at).toLocaleString("zh-CN")} · 抓取任务每日运行 · 点击标题查看概括与剖析`;
      }
      if (!items.length) {
        list.append(kbEmpty(emptyReason(state.externalSource, sourceStatus)));
        return;
      }
      items.forEach((p, i) => list.append(renderKbCard(p, i + 1)));
    } catch {
      list.replaceChildren(kbEmpty("榜单加载失败，请稍后重试"));
    }
  }

  function kbEmpty(text) {
    return el("li", { className: "kb-empty", textContent: text });
  }

  function kbAvatar(p, idx) {
    const wrap = el("div", { className: "kb-avatar" });
    const initial =
      (p.title || p.author || "?").trim().slice(0, 1).toUpperCase();
    wrap.textContent = initial;
    return wrap;
  }

  function kbStats(p) {
    const stats = el("div", { className: "kb-stats" });
    const stars = Number(p.stars || 0);
    const forks = Number(p.forks || 0);
    const growth = Number(p.growth_30d || 0);
    stats.append(
      kbStat(iconEl("star", 13), formatInt(stars), "Stars"),
    );
    stats.append(
      kbStat(iconEl("fork", 13), formatInt(forks), "Forks"),
    );
    const growthCls = growth > 0 ? "kb-stat-up" : "";
    stats.append(
      kbStat(
        el("span", { textContent: growth > 0 ? "↗" : "—" }),
        formatInt(Math.abs(growth)),
        "30 日增长",
        growthCls,
      ),
    );
    return stats;
  }

  function kbStat(icon, value, label, valueCls = "") {
    return el(
      "div",
      { className: "kb-stat" },
      el(
        "span",
        { className: "kb-stat-value " + valueCls },
        icon,
        el("span", { textContent: value }),
      ),
      el("span", { className: "kb-stat-label", textContent: label }),
    );
  }

  function renderKbCard(p, idx) {
    const card = el("article", { className: "kb-repo" });

    // 排名
    const rankCls = `kb-rank${idx <= 3 ? ` kb-rank-${idx}` : ""}`;
    card.append(el("div", { className: rankCls, textContent: String(idx) }));

    // 头像
    card.append(kbAvatar(p, idx));

    // 主内容
    const main = el("div", { className: "kb-main" });
    const title = el("a", {
      className: "kb-title",
      href: `/rankings/project/${p.id}`,
      textContent: p.title || p.author || "未命名项目",
    });
    main.append(title);

    // owner/repo
    if (p.author) {
      main.append(el("div", { className: "kb-owner" }, el("bdi", { textContent: p.author })));
    }

    // 描述
    const descText = p.summary || p.description || "";
    if (descText) {
      main.append(el("p", { className: "kb-desc", textContent: descText }));
    }

    // 标签栏：来源 / 主题 / 语言 / 本地解读 / 趋势徽章
    const meta = el("div", { className: "kb-meta" });
    if (p.source) {
      meta.append(el("span", { className: "kb-pill kb-pill-source", textContent: SOURCE_LABEL[p.source] || p.source }));
    }
    if (p.topic) {
      meta.append(el("span", { className: "kb-pill kb-pill-topic", textContent: p.topic }));
    }
    if (p.language) {
      meta.append(el("span", { className: "kb-pill kb-pill-lang", textContent: p.language }));
    }
    if (p.analyzed) {
      meta.append(el("span", { className: "kb-pill kb-pill-ready", textContent: "本地解读" }));
    } else {
      meta.append(el("span", { className: "kb-pill", textContent: "暂无解读" }));
    }
    if (p.trend && TREND_LABEL[p.trend]) {
      meta.append(el("span", { className: `rank-trend-badge trend-${p.trend}`, textContent: TREND_LABEL[p.trend] }));
    }
    for (const tag of (p.tags || []).slice(0, 3)) {
      meta.append(el("span", { className: "kb-pill", textContent: `# ${tag}` }));
    }
    main.append(meta);
    card.append(main);

    // 右侧统计
    card.append(kbStats(p));

    // 创意赞
    const voteBtn = el("button", {
      className: "kb-vote" + (p.voted ? " voted" : ""),
      type: "button",
      textContent: p.voted ? `已赞 ${p.votes}` : `创意赞 ${p.votes || 0}`,
      onclick: () => handleVote(p, voteBtn),
    });
    card.append(voteBtn);

    // 让整个卡片都可点击（除了按钮）
    card.addEventListener("click", (e) => {
      if (e.target.closest("a, button")) return;
      window.location.href = `/rankings/project/${p.id}`;
    });

    return card;
  }

  function formatInt(n) {
    n = Number(n) || 0;
    return n.toLocaleString("en-US");
  }

  function emptyReason(source, statusMap) {
    if (source === "all") {
      return "暂无数据。全网榜由抓取任务每日自动更新，首次运行前为空。";
    }
    const status = statusMap[source];
    if (!status || status.status === "never") {
      return "该数据源还没有运行过抓取任务（抓取任务每日自动运行，也可在服务器手动执行 manage.py crawl_external）。";
    }
    if (status.status === "failed") {
      return `该数据源上次抓取失败：${status.message || "未知原因"}。会保留上次成功数据，失败时为空说明从未成功过。`;
    }
    if (status.message && /未配置|跳过/.test(status.message)) {
      return `该数据源已跳过：${status.message}`;
    }
    if (status.status === "success" && status.count === 0) {
      return "该数据源抓取成功但没有返回条目，可能接口结构变化或内容为空。";
    }
    return "该数据源暂无上榜数据。";
  }

  async function handleVote(project, btn) {
    if (!(await accountStatus)) {
      showToast("请先登录后再投票", "warn");
      return;
    }
    if (btn.classList.contains("voted")) return;
    try {
      const res = await apiFetch(`/api/rankings/external/${project.id}/vote`, {
        method: "POST",
        headers: { "X-CSRFToken": csrf() },
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showToast(data.error || "投票失败", "error");
        return;
      }
      btn.classList.add("voted");
      btn.textContent = `已赞 ${data.votes}`;
      showToast("已为该项目投出创意赞", "success");
      if (data.newBadges?.length && window.kflowCelebrate) window.kflowCelebrate.badges(data.newBadges);
    } catch {
      showToast("网络错误，请重试", "error");
    }
  }

  async function loadCreators() {
    const list = document.querySelector("#creatorList");
    list.replaceChildren(empty("加载中…"));
    try {
      const res = await apiFetch("/api/rankings/creators?limit=50");
      const data = await res.json();
      list.replaceChildren();
      const items = data.items || [];
      if (!items.length) {
        list.append(empty("还没有创作者上榜。发帖、点赞、评论即可积累贡献分。"));
        return;
      }
      for (const u of items) {
        const li = el("li");
        const avatar = el("span", { className: "rank-creator", textContent: (u.display_name || "?").slice(0, 1).toUpperCase() });
        if (u.avatar_url) {
          const img = el("img", { src: u.avatar_url, alt: "" });
          avatar.replaceChildren(img);
        }
        li.append(avatar);
        const main = el("div", { className: "rank-main" });
        main.append(el("a", { className: "rank-title", href: `/forum/user/${encodeURIComponent(u.username)}`, textContent: u.display_name }));
        main.append(el("span", { className: "rank-desc", textContent: `@${u.username} · ${u.topic_count} 个作品` }));
        li.append(main);
        const metrics = el("div", { className: "rank-metrics" });
        metrics.append(el("span", { textContent: `LV${u.reputation_level}` }));
        metrics.append(el("span", { className: "metric-hot", textContent: `${formatNum(u.contribution_score)} 贡献分` }));
        li.append(metrics);
        list.append(li);
      }
    } catch {
      list.replaceChildren(empty("榜单加载失败，请稍后重试"));
    }
  }

  function modelMetric(label, value) {
    return el("div", {},
      el("dt", { textContent: label }),
      el("dd", { textContent: value }),
    );
  }

  function modelScore(value, suffix = "") {
    return Number.isFinite(value) ? value.toFixed(1) + suffix : "—";
  }

  function modelPrice(input, output) {
    const format = (value) => Number.isFinite(value)
      ? value.toLocaleString("en-US", { maximumFractionDigits: 8 }) : "—";
    return input == null && output == null ? "—" : `${format(input)} / ${format(output)}`;
  }

  const modelColumns = {
    overall: {
      score: "综合评分",
      metrics: [
        ["推理指数", (item) => modelScore(item.reasoning_score)],
        ["编程指数", (item) => modelScore(item.coding_score)],
        ["上下文", (item) => item.context_tokens == null ? "—" : formatInt(item.context_tokens)],
        ["输入 / 输出（美元 / 百万 token）", (item) => modelPrice(item.input_price, item.output_price)],
      ],
    },
    coding: {
      score: "编程评分",
      metrics: [
        ["SWE-bench Verified", (item) => modelScore(item.swe_bench, "%")],
        ["LiveCodeBench", (item) => modelScore(item.live_code_bench, "%")],
      ],
    },
  };

  function modelIcon(item, iconUrl = item.icon_url) {
    const initial = Array.from((item.organization || item.name).trim())[0]?.toUpperCase() || "—";
    const icon = el("span", { className: "model-rank-icon", "aria-hidden": "true", textContent: initial });
    if (iconUrl) {
      icon.classList.add("has-image");
      icon.replaceChildren(el("img", {
        alt: "", width: "18", height: "18", loading: "lazy", decoding: "async", referrerpolicy: "no-referrer",
        onerror: () => {
          icon.classList.remove("has-image");
          icon.textContent = initial;
        },
        src: iconUrl,
      }));
    }
    return icon;
  }

  function renderModelRow(item, columns) {
    const rankClass = item.rank <= 3 ? ` rank-number-${item.rank}` : "";
    const details = columns.metrics.map(([label, format]) => modelMetric(label, format(item)));
    return el("li", {},
      el("span", { className: "model-rank-number" + rankClass, textContent: String(item.rank) }),
      el("div", { className: "model-rank-identity" },
        modelIcon(item),
        el("div", { className: "rank-main" },
          el("a", { className: "rank-title", href: item.url, textContent: item.name, target: "_blank", rel: "noopener noreferrer" }),
          el("span", { className: "rank-desc", textContent: item.organization || "—" }),
        ),
      ),
      el("dl", { className: "model-rank-score" }, modelMetric(columns.score, modelScore(item.score))),
      el("dl", { className: "model-rank-details" }, ...details),
    );
  }

  async function loadModelRankings(board) {
    modelRequest?.abort();
    const request = new AbortController();
    modelRequest = request;
    state.modelBoard = board;
    document.querySelectorAll("#modelBoards .subtab").forEach((button) => {
      const selected = button.dataset.board === board;
      button.classList.toggle("active", selected);
      button.setAttribute("aria-pressed", String(selected));
    });
    const status = document.querySelector("#modelStatus");
    const list = document.querySelector("#modelList");
    const source = document.querySelector("#modelSource");
    const table = document.querySelector("#modelTable");
    table.hidden = true;
    source.href = "https://llm-stats.com/";
    status.textContent = "加载中…";
    list.replaceChildren();
    try {
      const response = await apiFetch(`/api/rankings/models?board=${board}`, { signal: request.signal });
      if (!response.ok) throw new Error("model rankings request failed");
      const data = await response.json();
      if (request.signal.aborted) return;

      source.href = data.source_url;
      if (!data.items.length) {
        status.textContent = data.update_failed ? "榜单暂未抓取成功" : "首次更新后显示榜单";
        return;
      }
      const updated = new Date(data.updated_at).toLocaleString("zh-CN", {
        year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
      });
      status.textContent = data.update_failed
        ? `本次更新失败，当前显示 ${updated} 的榜单`
        : `更新于 ${updated}`;
      const columns = modelColumns[board];
      document.querySelector("#modelColumns").replaceChildren(
        el("span", { textContent: "名次" }),
        el("span", { textContent: "模型 / 厂商" }),
        el("span", { className: "model-rank-score", textContent: columns.score }),
        el("div", { className: "model-rank-details" },
          ...columns.metrics.map(([label]) => el("span", { textContent: label }))),
      );
      list.replaceChildren(...data.items.map((item) => renderModelRow(item, columns)));
      table.dataset.board = board;
      table.hidden = false;
    } catch {
      if (!request.signal.aborted) status.textContent = "榜单加载失败，请稍后重试";
    }
  }

  const arenaGroups = [
    ["Agent", [
      ["agent", "Agent 综合榜", "评估模型在真实任务中完成工作、使用工具和遵循指令的表现。"],
      ["alignment", "对齐指数", "衡量 Agent 在真实会话中的擅自行动、虚假归因和谎报完成情况。"],
    ]],
    ["对话评测", [
      ["text", "文本对话", "基于用户双盲投票，比较模型的对话能力。此榜采用风格控制评分。"],
      ["vision", "视觉多模态", "比较模型对图片和视觉信息的理解能力。此榜采用风格控制评分。"],
      ["search", "搜索增强", "比较模型搜索网页并结合外部资料回答问题的能力。"],
      ["document", "文档理解", "比较模型从长文档中提取、理解和归纳信息的能力。"],
    ]],
    ["代码", [
      ["webdev", "前端开发", "比较模型将文字需求实现为可运行网页的能力。"],
      ["image-to-webdev", "图生网页", "比较模型根据截图或设计稿生成可运行网页的能力。"],
    ]],
    ["图像", [
      ["text-to-image", "文生图", "比较模型根据文字提示生成图像的表现。"],
      ["image-edit", "图像编辑", "比较模型按指令修改已有图像的表现。"],
    ]],
    ["视频", [
      ["text-to-video", "文生视频", "比较模型根据文字提示生成视频的表现。"],
      ["image-to-video", "图生视频", "比较模型将静态图片转化为视频的表现。"],
      ["video-edit", "视频编辑", "比较模型按指令修改已有视频的表现。"],
    ]],
  ];
  const arenaBoards = new Map(arenaGroups.flatMap(([, boards]) =>
    boards.map(([board, label, description]) => [board, { label, description }])));
  const arenaOrganizationIcons = {
    "openai": "openai",
    "google": "google-color",
    "anthropic": "claude-color",
    "alibaba": "alibaba-color",
    "xai": "grok",
    "meta": "meta-color",
    "deepseek": "deepseek-color",
    "mistral": "mistral-color",
    "bytedance": "bytedance-color",
    "zai": "zai",
    "minimax": "minimax-color",
    "moonshot": "kimi-color",
    "tencent": "tencent-color",
    "xiaomi": "xiaomimimo",
    "bfl": "flux",
    "nvidia": "nvidia-color",
    "stepfun": "stepfun-color",
    "kling": "kling-color",
    "allenai": "ai2-color",
    "ibm": "ibm",
    "microsoft": "microsoft-color",
    "microsoft-ai": "microsoft-color",
    "reve": "reve",
    "luma-ai": "luma-color",
    "cohere": "cohere-color",
    "baidu": "baidu-color",
    "recraft": "recraft",
    "upstage": "upstage-color",
    "ideogram": "ideogram",
    "krea": "krea",
    "runway": "runway",
    "reflection": "reflection-color",
    "inception-ai": "inception",
    "shengshu": "vidu-color",
    "ant-group": "antgroup-color",
    "llava": "llava-color",
    "perplexity": "perplexity-color",
    "poolside": "poolside-color",
    "pixverse": "pixverse-color",
    "lightricks": "lightricks",
    "pika": "pika",
    "zeroone-ai": "zeroone-color",
    "kwaikat": "kwaikat",
    "arcee-ai": "arcee-color",
    "stability-ai": "stability-color",
  };
  const arenaFamilyIcons = [
    ["openai", "sora", "sora-color"],
    ["google", "gemini", "gemini-color"],
    ["alibaba", "qwen", "qwen-color"],
    ["bytedance", "doubao", "doubao-color"],
    ["tencent", "hunyuan", "hunyuan-color"],
    ["amazon", "amazon nova", "nova-color"],
    ["amazon", "nova", "nova-color"],
  ];
  const arenaPageSize = 20;
  const arenaNumber = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 });
  const get = (id) => document.getElementById(id);

  function setRankingsUrl(tab) {
    const url = new URL(location.href);
    url.searchParams.set("tab", tab);
    if (tab === "models" && state.provider === "arena") {
      url.searchParams.set("provider", "arena");
      url.searchParams.set("arena_board", state.arenaBoard);
      url.searchParams.delete("board");
    } else {
      url.searchParams.delete("provider");
      url.searchParams.delete("arena_board");
      if (tab === "models" && state.modelBoard === "coding") url.searchParams.set("board", "coding");
      else url.searchParams.delete("board");
    }
    history.replaceState(history.state, "", url);
  }

  function arenaIconUrl(item) {
    const organization = item.organization.trim().toLowerCase();
    const name = item.name.toLowerCase();
    const family = arenaFamilyIcons.find(([provider, prefix]) => provider === organization && name.startsWith(prefix));
    const icon = family?.[2] ?? (Object.hasOwn(arenaOrganizationIcons, organization) ? arenaOrganizationIcons[organization] : "");
    return icon ? `/static/model-icons/${icon}.svg` : "";
  }

  function renderArenaRow(item) {
    const organization = item.organization || "";
    const rankClass = item.rank <= 3 ? " rank-number-" + item.rank : "";
    const bounds = item.lower != null && item.upper != null
      ? el("small", {
        className: "arena-confidence",
        title: "评分置信区间",
      }, arenaNumber.format(item.lower) + "–" + arenaNumber.format(item.upper))
      : null;
    const row = el("tr", { className: item.rank === 1 ? "arena-leading" : "" },
      el("td", {}, el("span", { className: "model-rank-number" + rankClass }, String(item.rank))),
      el("th", { scope: "row" }, el("div", { className: "arena-model" },
        modelIcon(item, arenaIconUrl(item)),
        el("div", {}, el("span", { className: "arena-name" }, item.name),
          el("small", {}, [organization, item.license].filter(Boolean).join(" · "))),
      )),
      el("td", { className: "arena-score" }, el("strong", {}, arenaNumber.format(item.score)), bounds),
      el("td", { className: "arena-sample" }, arenaNumber.format(item.count)),
    );
    return row;
  }

  function renderArenaPage() {
    const query = get("arenaSearch").value.trim().toLowerCase();
    const items = state.arenaItems.filter((item) =>
      item.name.toLowerCase().includes(query) || item.organization.toLowerCase().includes(query));
    const totalPages = Math.max(1, Math.ceil(items.length / arenaPageSize));
    state.arenaPage = Math.min(state.arenaPage, totalPages);
    const offset = (state.arenaPage - 1) * arenaPageSize;
    get("arenaRows").replaceChildren(...items.slice(offset, offset + arenaPageSize).map(renderArenaRow));
    get("arenaCount").textContent = query
      ? `${arenaNumber.format(items.length)} / ${arenaNumber.format(state.arenaItems.length)} 个模型`
      : `${arenaNumber.format(items.length)} 个模型`;
    get("arenaEmpty").hidden = Boolean(items.length);
    get("arenaTable").hidden = !items.length;
    get("arenaPagination").hidden = totalPages < 2;
    get("arenaPage").textContent = `第 ${state.arenaPage} / ${totalPages} 页`;
    get("arenaPrev").disabled = state.arenaPage === 1;
    get("arenaNext").disabled = state.arenaPage === totalPages;
  }

  async function loadArenaBoard(board) {
    arenaRequest?.abort();
    const request = new AbortController();
    arenaRequest = request;
    const metadata = arenaBoards.get(board);
    const external = board === "alignment";
    state.arenaBoard = board;
    state.arenaPage = 1;
    state.arenaItems = [];
    get("arenaSearch").value = "";
    get("arenaSelect").value = board;
    get("arenaNav").querySelectorAll("[data-board]").forEach((link) => {
      if (link.dataset.board === board) link.setAttribute("aria-current", "true");
      else link.removeAttribute("aria-current");
    });
    get("arenaTitle").textContent = metadata.label;
    get("arenaDescription").textContent = metadata.description;
    get("arenaSource").href = "https://arena.ai/leaderboard";
    get("arenaSource").hidden = external;
    get("arenaResults").hidden = true;
    get("arenaAlignment").hidden = !external;
    get("arenaCredit").hidden = external;
    const status = get("arenaStatus");
    status.textContent = external ? "此榜由 Arena 官网提供。" : "正在加载榜单…";
    if (external) return;
    try {
      const response = await apiFetch(`/api/rankings/models/arena?board=${encodeURIComponent(board)}`, {
        signal: request.signal,
      });
      if (!response.ok) throw new Error("Arena rankings request failed");
      const data = await response.json();
      if (request.signal.aborted) return;
      get("arenaSource").href = data.source_url;
      if (!data.items.length) {
        status.textContent = data.update_failed ? "同步暂未成功，可通过 Arena 原榜查看。" : "首次同步后显示榜单。";
        return;
      }
      status.replaceChildren(
        "官方发布于 ",
        el("time", { datetime: data.published_at }, data.published_at),
        data.update_failed ? " · 本次同步失败，正在显示上次成功数据" : "",
      );
      const agent = board === "agent";
      get("arenaScoreLabel").textContent = agent ? "Agent 指数" : "Arena 评分";
      get("arenaCountLabel").textContent = agent ? "会话数" : "投票数";
      state.arenaItems = data.items;
      renderArenaPage();
      get("arenaResults").hidden = false;
    } catch {
      if (!request.signal.aborted) status.textContent = "榜单加载失败，可通过 Arena 原榜查看。";
    }
  }

  function initializeArena() {
    for (const [group, boards] of arenaGroups) {
      const links = el("div", { className: "arena-nav-group", role: "group", "aria-label": group },
        el("span", { className: "arena-nav-heading", "aria-hidden": "true" }, group));
      const options = el("optgroup", { label: group });
      for (const [board, label] of boards) {
        const link = el("a", { href: `?tab=models&provider=arena&arena_board=${board}`, "data-board": board }, label);
        if (board === "alignment") link.append(iconEl("external", 13));
        link.addEventListener("click", (event) => {
          if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          loadArenaBoard(board);
          setRankingsUrl("models");
        });
        links.append(link);
        options.append(el("option", { value: board }, label));
      }
      get("arenaNav").append(links);
      get("arenaSelect").append(options);
    }
    get("arenaSelect").addEventListener("change", (event) => {
      loadArenaBoard(event.target.value);
      setRankingsUrl("models");
    });
    get("arenaSearch").addEventListener("input", () => {
      state.arenaPage = 1;
      renderArenaPage();
    });
    get("arenaPrev").addEventListener("click", () => {
      state.arenaPage -= 1;
      renderArenaPage();
      if (get("arenaPrev").disabled) get("arenaNext").focus();
    });
    get("arenaNext").addEventListener("click", () => {
      state.arenaPage += 1;
      renderArenaPage();
      if (get("arenaNext").disabled) get("arenaPrev").focus();
    });
  }

  function switchModelProvider(provider) {
    const arena = provider === "arena";
    state.provider = provider;
    get("llmStatsRanks").hidden = arena;
    get("arenaRanks").hidden = !arena;
    get("modelIntroDetail").textContent = arena
      ? "查看文本、代码、图像与视频等 Arena 评测榜单。"
      : "每日更新，各榜展示前 30 名。";
    get("modelProviders").querySelectorAll("button").forEach((button) =>
      button.setAttribute("aria-pressed", String(button.dataset.provider === provider)));
    if (arena) {
      modelRequest?.abort();
      loadArenaBoard(state.arenaBoard);
    } else {
      arenaRequest?.abort();
      loadModelRankings(state.modelBoard);
    }
  }

  function switchTab(tab, tabs) {
    document.querySelector("#communityRankingsIntro").hidden = tab === "models";
    document.querySelector("#modelRankingsIntro").hidden = tab !== "models";
    tabs.forEach((button) => {
      const selected = button.dataset.tab === tab;
      button.classList.toggle("active", selected);
      button.setAttribute("aria-selected", String(selected));
      button.tabIndex = selected ? 0 : -1;
      document.getElementById(button.getAttribute("aria-controls")).hidden = !selected;
    });
    if (tab === "site") loadSite();
    if (tab === "external") { loadExternal(); loadTrends(); }
    if (tab === "creators") loadCreators();
    if (tab === "models") switchModelProvider(state.provider);
  }

  document.addEventListener("DOMContentLoaded", () => {
    const tabs = [...document.querySelectorAll(".rankings-tabs .view-tab")];
    tabs.forEach((btn, index) => {
      btn.addEventListener("click", () => {
        switchTab(btn.dataset.tab, tabs);
        setRankingsUrl(btn.dataset.tab);
      });
      btn.addEventListener("keydown", (event) => {
        const destinations = {
          ArrowLeft: (index + tabs.length - 1) % tabs.length,
          ArrowRight: (index + 1) % tabs.length,
          Home: 0,
          End: tabs.length - 1,
        };
        if (!(event.key in destinations)) return;
        event.preventDefault();
        const next = tabs[destinations[event.key]];
        next.focus();
        switchTab(next.dataset.tab, tabs);
        setRankingsUrl(next.dataset.tab);
      });
    });
    document.querySelectorAll("#sitePeriods .subtab").forEach((btn) =>
      btn.addEventListener("click", () => {
        document.querySelectorAll("#sitePeriods .subtab").forEach((b) => b.classList.toggle("active", b === btn));
        state.sitePeriod = btn.dataset.period;
        loadSite();
      }));
    document.querySelectorAll("#externalSources .subtab").forEach((btn) =>
      btn.addEventListener("click", () => {
        document.querySelectorAll("#externalSources .subtab").forEach((b) => b.classList.toggle("active", b === btn));
        state.externalSource = btn.dataset.source;
        loadExternal();
      }));
    document.querySelectorAll("#modelBoards .subtab").forEach((btn) =>
      btn.addEventListener("click", () => {
        loadModelRankings(btn.dataset.board);
        setRankingsUrl("models");
      }));
    get("modelProviders").querySelectorAll("button").forEach((button) =>
      button.addEventListener("click", () => {
        if (state.provider === button.dataset.provider) return;
        switchModelProvider(button.dataset.provider);
        setRankingsUrl("models");
      }));
    initializeArena();

    // sync the default period with whichever pill is marked active in HTML
    const activePeriod = document.querySelector("#sitePeriods .subtab.active");
    if (activePeriod) state.sitePeriod = activePeriod.dataset.period;

    const params = new URLSearchParams(location.search);
    const tab = params.get("tab");
    if (params.get("board") === "coding") state.modelBoard = "coding";
    if (params.get("provider") === "arena") state.provider = "arena";
    if (arenaBoards.has(params.get("arena_board"))) state.arenaBoard = params.get("arena_board");
    accountStatus = apiFetch("/api/account/me")
      .then((response) => response.json())
      .then((data) => Boolean(data.loggedIn))
      .catch(() => false);
    switchTab(tabs.some((btn) => btn.dataset.tab === tab) ? tab : "site", tabs);
  });
})();
