/* BlackBird dashboard — dependency-free UI.
   All server data is rendered with text nodes; no HTML injection. */
(function () {
  "use strict";

  var state = {
    data: null,
    session: null,
    lastFocus: null,
    timer: null,
    busy: false
  };

  var NS = "http://www.w3.org/2000/svg";
  var faNum = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 2 });
  var faInt = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 0 });

  var LABELS = {
    healthy: "سالم", threat_level: "سطح تهدید", inspected: "بازرسی‌شده",
    blocked: "مسدود", quarantined: "قرنطینه", requests: "درخواست",
    authed: "احرازشده", cf_verified: "تأیید Cloudflare", active_sessions: "نشست فعال",
    members_configured: "عضو تعریف‌شده", quarantined_ips: "IP قرنطینه",
    nonmember: "غیرعضو", denied_role: "رد نقش", google_enabled: "ورود گوگل",
    enabled: "فعال", verified: "تأییدشده", failed: "ناموفق", pending: "در انتظار",
    approved: "تأییدشده", rejected: "رد‌شده", active: "فعال", retired: "بازنشسته",
    mode: "حالت", symbol: "نماد", feed: "فید", broker: "کارگزار",
    has_keys: "کلید API", count: "تعداد", total: "کل", sources: "منابع",
    score: "امتیاز", mature: "بالغ", entries: "رویداد", ok: "یکپارچگی",
    alive: "زنده", load: "بار", status: "وضعیت", role: "نقش",
    equity: "سرمایه", balance: "موجودی", risk_per_trade: "ریسک هر معامله",
    daily_loss_limit: "سقف ضرر روز", total_loss_limit: "سقف دراوداون",
    alert_count: "هشدارها", findings: "یافته‌ها", updates: "به‌روزرسانی‌ها",
    decisions: "تصمیم‌ها", channels: "کانال‌ها", informants: "مخبران",
    pending_changes: "تغییرات در انتظار", critical_count: "موارد بحرانی",
    cycles: "چرخه", steps: "گام", ideas: "ایده", accepted: "پذیرفته"
  };

  var STEP = {
    done: "پایان چرخه", order: "سفارش اجرا شد", veto: "وتوی دلفین",
    decision: "تصمیم فرمانده", proposal: "پیشنهاد کاشف", halt: "توقف موتور",
    stale: "داده کهنه", cooldown: "کول‌داون", max_trades: "سقف معاملات",
    daily_loss_halt: "توقف ضرر روزانه", kill_switch: "Kill Switch", no_proposal: "بدون پیشنهاد"
  };

  var KIND = {
    observe: "مشاهده", proposal: "پیشنهاد", council: "شورا", veto: "وتو",
    decision: "تصمیم", order: "سفارش", audit: "ممیزی", outcome: "نتیجه",
    halt: "توقف", resume: "ادامه", stale: "داده کهنه", cooldown: "کول‌داون",
    cooldown_start: "شروع کول‌داون", max_trades: "سقف معاملات",
    daily_loss_halt: "توقف روزانه", kill_switch: "Kill Switch",
    no_proposal: "بدون پیشنهاد", no_order: "بدون سفارش", witness: "شاهد",
    learn_context: "یادگیری", resume_denied: "ادامه رد شد"
  };

  function $(id) { return document.getElementById(id); }

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) {
        var value = attrs[key];
        if (value === null || value === undefined || value === false) return;
        if (key === "class") node.className = value;
        else if (key === "text") node.textContent = value;
        else if (key === "dataset") {
          Object.keys(value).forEach(function (k) { node.dataset[k] = value[k]; });
        } else if (key === "on") {
          Object.keys(value).forEach(function (evt) { node.addEventListener(evt, value[evt]); });
        } else if (value === true) node.setAttribute(key, "");
        else node.setAttribute(key, value);
      });
    }
    (children || []).forEach(function (child) {
      if (child === null || child === undefined) return;
      node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
    });
    return node;
  }

  function icon(name, cls) {
    var svg = document.createElementNS(NS, "svg");
    svg.setAttribute("aria-hidden", "true");
    if (cls) svg.setAttribute("class", cls);
    var use = document.createElementNS(NS, "use");
    use.setAttribute("href", "#" + name);
    svg.appendChild(use);
    return svg;
  }

  function fa(value) { return faNum.format(Number(value) || 0); }
  function int(value) { return faInt.format(Number(value) || 0); }
  function pct(value) { return fa(Number(value) * 100) + "٪"; }
  function usdt(value) { return fa(value) + " USDT"; }
  function time(ts) {
    if (!ts) return "—";
    try {
      return new Date(ts * 1000).toLocaleTimeString("fa-IR", {
        hour: "2-digit", minute: "2-digit", second: "2-digit"
      });
    } catch (err) { return "—"; }
  }
  function label(key) { return LABELS[key] || String(key).replace(/_/g, " "); }
  function stepLabel(step) { return STEP[step] || String(step || "—"); }
  function kindLabel(kind) { return KIND[kind] || String(kind || "—"); }

  function setText(id, value) {
    var node = $(id);
    if (node) node.textContent = value;
  }

  function toast(message, bad) {
    var node = $("toast");
    if (!node) return;
    node.textContent = message;
    node.classList.toggle("is-bad", !!bad);
    node.classList.add("is-open");
    window.clearTimeout(toast._t);
    toast._t = window.setTimeout(function () { node.classList.remove("is-open"); }, 3800);
  }

  function kvRow(key, value) {
    return el("div", { class: "kv-row" }, [
      el("span", { class: "kv-key", text: key }),
      typeof value === "string" ? el("span", { class: "kv-val", text: value }) : el("span", { class: "kv-val" }, [value])
    ]);
  }

  function renderKV(root, pairs) {
    if (!root) return;
    root.replaceChildren();
    if (!pairs.length) {
      root.appendChild(el("p", { class: "small", text: "داده‌ای برای نمایش نیست." }));
      return;
    }
    pairs.forEach(function (pair) { root.appendChild(kvRow(pair[0], pair[1])); });
  }

  function scalars(obj, limit) {
    var out = [];
    if (!obj || typeof obj !== "object") return out;
    Object.keys(obj).some(function (key) {
      if (out.length >= (limit || 6)) return true;
      var value = obj[key];
      if (value === null || value === undefined) return false;
      if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") {
        out.push([label(key), typeof value === "boolean" ? (value ? "بله" : "خیر") : String(value)]);
      } else if (Array.isArray(value)) {
        out.push([label(key), int(value.length) + " مورد"]);
      } else if (typeof value === "object") {
        var inner = Object.keys(value).filter(function (k) {
          var v = value[k];
          return v !== null && v !== undefined && ["string", "number", "boolean"].indexOf(typeof v) !== -1;
        }).slice(0, 3);
        if (inner.length) {
          out.push([label(key), inner.map(function (k) { return label(k) + ": " + value[k]; }).join(" · ")]);
        }
      }
      return false;
    });
    return out;
  }

  function meterClass(node, ratio) {
    if (!node) return;
    node.classList.toggle("is-warn", ratio >= 0.6 && ratio < 0.85);
    node.classList.toggle("is-bad", ratio >= 0.85);
  }

  function setMeter(fillId, widthPct, wrapId) {
    var fill = $(fillId);
    if (fill) fill.style.width = Math.max(0, Math.min(100, widthPct)) + "%";
    var wrap = wrapId ? $(wrapId) : null;
    if (wrap) meterClass(wrap, widthPct / 100);
  }

  /* ---------------- rendering ---------------- */

  function render(data) {
    var account = data.account || {};
    var risk = data.risk || {};
    var usage = risk.usage || {};
    var limits = risk.limits || {};
    var cycle = data.cycle || null;
    var user = data.user || {};

    // hero
    setText("heroEquity", "");
    var eq = $("heroEquity");
    if (eq) {
      eq.replaceChildren(document.createTextNode(fa(account.equity)));
      eq.appendChild(el("span", { class: "unit", text: "USDT" }));
    }
    var start = Number(account.start_of_day || 0);
    var equity = Number(account.equity || 0);
    var delta = start > 0 ? (equity - start) / start : 0;
    var deltaNode = $("heroDelta");
    if (deltaNode) {
      deltaNode.className = "hero-delta " + (delta >= 0 ? "delta-up" : "delta-down");
      deltaNode.textContent = (delta >= 0 ? "▲ " : "▼ ") + pct(Math.abs(delta)) + " از آغاز روز";
    }
    setText("heroRiskText", pct(usage.daily_loss_pct || 0) + " از " + pct(limits.daily_loss_pct || 0));
    setMeter("heroRiskFill", ((usage.daily_loss_pct || 0) / (limits.daily_loss_pct || 1)) * 100, "heroRiskMeter");

    setText("heroStep", cycle ? stepLabel(cycle.step) : "چرخه‌ای اجرا نشده");
    var haltPill = $("heroHalt");
    if (haltPill) {
      haltPill.className = "pill " + (account.halted ? "pill-bad" : "pill-ok");
      haltPill.textContent = account.halted ? "موتور متوقف است" : "موتور فعال است";
    }

    // kpi
    setText("kpiDay", pct(usage.daily_loss_pct || 0));
    setText("kpiDayFoot", "سقف " + pct(limits.daily_loss_pct || 0) + " · باقی‌مانده " + pct(usage.headroom_daily_pct || 0));
    setText("kpiDd", pct(usage.drawdown_pct || 0));
    setText("kpiDdFoot", "Kill Switch در " + pct(limits.drawdown_pct || 0));
    setText("kpiTrades", int(usage.trades_today || 0));
    setText("kpiTradesFoot", "سقف روزانه " + int(limits.max_trades_per_day || 0));
    setText("kpiState", account.halted ? "متوقف" : "فعال");
    var stateFoot = account.halted
      ? "برای ادامه، بررسی مدیر لازم است"
      : (usage.cooldown_remaining_sec > 0
        ? "کول‌داون: " + int(usage.cooldown_remaining_sec) + " ثانیه"
        : "آمادهٔ چرخهٔ بعدی");
    setText("kpiStateFoot", stateFoot);

    // strip
    var status = $("stripStatus");
    if (status) {
      status.className = "pill pill-live " + (account.halted ? "pill-bad" : "pill-ok");
      status.replaceChildren(el("span", { class: "dot" }),
        document.createTextNode(account.halted ? "متوقف" : "فعال"));
    }
    var feed = data.market || {};
    var feedSource = feed.source || "unknown";
    var feedPrice = feed.feed_price != null ? feed.feed_price : feed.price;
    var feedUpdated = feed.feed_updated_at;
    var ageSec = feedUpdated ? Math.max(0, Math.round((Date.now()/1000) - Number(feedUpdated))) : null;
    var stale = feed.stale || (feedSource === "synthetic") || (ageSec !== null && ageSec > 3 * 60);
    var feedText = "منبع: " + feedSource + (feedPrice != null ? " · " + Number(feedPrice).toFixed(2) : "") +
      (ageSec !== null ? " · " + ageSec + "s پیش" : "");
    if (stale) feedText = "⚠ " + feedText;
    setText("stripMode", "حالت: " + (data.provenance && data.provenance.mode === "live" ? "زنده" : "Paper"));
    setText("stripData", feedText);
    setText("stripUpdated", "آخرین به‌روزرسانی: " + time(data.generated_at));
    setText("footProvenance", "Paper · موتور قاعده‌محور · داده شبیه‌سازی‌شده");

    // user + admin actions
    if (user.email) {
      setText("railName", user.name || user.email);
      setText("railRole", user.role_label || user.role || "کاربر");
      var avatar = $("railAvatar");
      if (avatar) {
        if (user.picture) {
          var img = el("img", { class: "avatar", src: user.picture, alt: "", width: "34", height: "34", referrerpolicy: "no-referrer" });
          avatar.replaceWith(img);
          img.id = "railAvatar";
        } else {
          avatar.textContent = (user.name || user.email).slice(0, 1);
        }
      }
    }
    var haltBtn = $("haltBtn");
    if (haltBtn) {
      haltBtn.hidden = !user.is_admin;
      haltBtn.className = account.halted ? "btn btn-primary" : "btn btn-danger";
      haltBtn.replaceChildren(
        icon(account.halted ? "i-play" : "i-pause"),
        document.createTextNode(account.halted ? "ادامه عملیات" : "توقف اضطراری")
      );
      haltBtn.dataset.action = account.halted ? "resume" : "halt";
    }

    // cycle
    var cycleBody = $("cycleBody");
    if (cycleBody) {
      cycleBody.replaceChildren();
      if (!cycle) {
        cycleBody.appendChild(el("div", { class: "empty", text: "هنوز چرخه‌ای اجرا نشده است. «اجرای چرخه» را بزنید." }));
      } else {
        var acceptance = el("span", {
          class: "pill " + (cycle.approved ? "pill-ok" : "pill-warn"),
          text: cycle.approved ? "تأیید شد" : "تأیید نشد"
        });
        cycleBody.appendChild(el("div", { class: "list" }, [
          el("div", { class: "row" }, [
            el("span", { class: "icon-badge blue" }, [icon("i-pulse")]),
            el("span", { class: "row-main" }, [
              el("span", { class: "row-title", text: cycle.proposal ? "پیشنهاد " + cycle.proposal.scout : "بدون پیشنهاد" }),
              el("span", { class: "row-sub", text: cycle.reason || "—" })
            ]),
            cycle.proposal ? el("span", { class: "row-value", text: (cycle.proposal.side === "BUY" ? "خرید" : "فروش") + " · " + pct(cycle.proposal.confidence || 0) }) : null
          ]),
          cycle.order ? el("div", { class: "row" }, [
            el("span", { class: "icon-badge green" }, [icon("i-chart")]),
            el("span", { class: "row-main" }, [
              el("span", { class: "row-title", text: "سفارش اجراشده" }),
              el("span", { class: "row-sub", text: "مقدار " + fa(cycle.order.qty) + " · قیمت " + fa(cycle.order.price) })
            ]),
            acceptance
          ]) : el("div", { class: "row" }, [
            el("span", { class: "icon-badge amber" }, [icon("i-shield")]),
            el("span", { class: "row-main" }, [
              el("span", { class: "row-title", text: "بدون سفارش" }),
              el("span", { class: "row-sub", text: "وتو: " + int(cycle.vetoes || 0) })
            ]),
            acceptance
          ])
        ]));
        setText("cycleSub", "گام: " + stepLabel(cycle.step));
      }
    }

    // market
    var market = data.market || {};
    renderKV($("marketBody"), [
      ["نماد", market.symbol || "—"],
      ["قیمت", fa(market.price) + " USDT"],
      ["VWAP", fa(market.vwap) + " USDT"],
      ["روند", market.trend === "up" ? "صعودی" : market.trend === "down" ? "نزولی" : "رِنج"],
      ["منبع", market.source === "synthetic-paper" ? "شبیه‌سازی (Paper)" : String(market.source || "—")]
    ]);
    setText("marketSub", "داده‌ی شبیه‌سازی‌شده — ادعای بازار زنده نیست");
    var stale = $("marketStale");
    if (stale) {
      stale.className = "pill " + (market.stale ? "pill-warn" : "pill-ok");
      stale.textContent = market.stale ? "داده کهنه" : "تازه";
    }

    // journal
    var journal = data.journal || {};
    setText("journalOk", "");
    var journalOk = $("journalOk");
    if (journalOk) {
      journalOk.className = "pill " + (journal.ok ? "pill-ok" : "pill-bad");
      journalOk.textContent = journal.ok ? "زنجیره سالم" : "زنجیره نامعتبر";
    }
    renderJournal($("journalBody"), (journal.recent || []).slice(-6).reverse(), 6);
    renderJournal($("journalFull"), (journal.recent || []).slice().reverse(), 40);

    // risk
    var dayRatio = (usage.daily_loss_pct || 0) / (limits.daily_loss_pct || 1);
    var ddRatio = (usage.drawdown_pct || 0) / (limits.drawdown_pct || 1);
    setText("meterDayUsed", pct(usage.daily_loss_pct || 0));
    setText("meterDayLimit", "سقف " + pct(limits.daily_loss_pct || 0));
    setMeter("meterDayFill", dayRatio * 100, "meterDay");
    setText("meterDdUsed", pct(usage.drawdown_pct || 0));
    setText("meterDdLimit", "سقف " + pct(limits.drawdown_pct || 0));
    setMeter("meterDdFill", ddRatio * 100, "meterDd");
    ["riskDayPill", "riskDdPill"].forEach(function (id) {
      var node = $(id);
      if (node) { node.className = "pill"; node.textContent = "در حد مجاز"; }
    });
    var dayPill = $("riskDayPill");
    if (dayPill) {
      dayPill.className = "pill " + (dayRatio >= 0.85 ? "pill-bad" : dayRatio >= 0.6 ? "pill-warn" : "pill-ok");
      dayPill.textContent = dayRatio >= 0.85 ? "نزدیک توقف" : dayRatio >= 0.6 ? "هشدار" : "سالم";
    }
    var ddPill = $("riskDdPill");
    if (ddPill) {
      ddPill.className = "pill " + (ddRatio >= 0.85 ? "pill-bad" : ddRatio >= 0.6 ? "pill-warn" : "pill-ok");
      ddPill.textContent = ddRatio >= 0.85 ? "نزدیک Kill Switch" : ddRatio >= 0.6 ? "هشدار" : "سالم";
    }
    var streak = $("riskStreakPill");
    if (streak) {
      streak.className = "pill " + ((usage.consecutive_losses || 0) >= (limits.max_consecutive_losses || 4) ? "pill-bad" : "pill");
      streak.textContent = usage.cooldown_remaining_sec > 0 ? "کول‌داون" : "عادی";
    }
    renderKV($("riskStreakBody"), [
      ["باخت متوالی", int(usage.consecutive_losses || 0) + " از " + int(limits.max_consecutive_losses || 0)],
      ["کول‌داون", usage.cooldown_remaining_sec > 0 ? int(usage.cooldown_remaining_sec) + " ثانیه" : "ندارد"],
      ["معاملات امروز", int(usage.trades_today || 0) + " از " + int(limits.max_trades_per_day || 0)]
    ]);
    renderRiskTable(limits, usage);

    // org
    var sections = data.sections || {};
    renderCores(sections.cores);
    renderKV($("ministryBody"), scalars(sections.ministry, 6));
    renderKV($("resourcesBody"), scalars(sections.resources, 6));
    renderKV($("mediaBody"), scalars(sections.media, 6));
    var legalPairs = scalars(sections.legal, 3).concat(scalars(sections.architect, 3));
    renderKV($("legalBody"), legalPairs);
    if ($("architectBody")) $("architectBody").replaceChildren();
    renderStrategies(data.strategies);

    // security
    var security = sections.security || {};
    var shield = security.shield || {};
    var shieldStatus = shield.status || {};
    var ids = (shield.ids && (shield.ids.stats || shield.ids)) || {};
    var healthPill = $("shieldPill");
    if (healthPill) {
      var healthy = shieldStatus.healthy !== false;
      healthPill.className = "pill " + (healthy ? "pill-ok" : "pill-bad");
      healthPill.textContent = healthy ? "سالم" : "هشدار";
    }
    var secPairs = [];
    secPairs.push(["سطح تهدید", String(shieldStatus.threat_level || "—")]);
    if (ids && typeof ids === "object") {
      if (ids.inspected !== undefined) secPairs.push(["بازرسی", int(ids.inspected)]);
      if (ids.blocked !== undefined) secPairs.push(["مسدودشده", int(ids.blocked)]);
      if (ids.quarantined !== undefined) secPairs.push(["قرنطینه", int(ids.quarantined)]);
    }
    if (security.watch) secPairs = secPairs.concat(scalars(security.watch, 2));
    renderKV($("securityBody"), secPairs);

    var access = sections.access;
    var session = state.session || {};
    var accPairs = [
      ["ورود گوگل", session.google_enabled ? "فعال" : "پیکربندی نشده"],
      ["اعضای تعریف‌شده", int(session.members_configured || 0)],
      ["نشست فعال", access ? int(access.active_sessions || 0) : "—"],
      ["نقش شما", user.role_label || "—"]
    ];
    if (access && access.stats) {
      accPairs.push(["درخواست‌های مسدود", int(access.stats.blocked || 0)]);
    }
    renderKV($("accessBody"), accPairs);

    var notify = sections.notify || {};
    var notifyPill = $("notifyPill");
    if (notifyPill) {
      notifyPill.className = "pill pill-warn";
      notifyPill.textContent = "تست‌نشده";
    }
    var notifyPairs = [];
    if (notify.channel) notifyPairs = notifyPairs.concat(scalars(notify.channel, 3));
    if (notify.informants) notifyPairs = notifyPairs.concat(scalars(notify.informants, 3));
    renderKV($("notifyBody"), notifyPairs);

    var cfgPairs = [];
    if (data.provenance) {
      cfgPairs.push(["حالت اجرا", data.provenance.mode === "live" ? "زنده" : "Paper"]);
      cfgPairs.push(["موتور", "قاعده‌محور (بدون AI در مسیر اجرا)"]);
      cfgPairs.push(["داده بازار", "شبیه‌سازی"]);
    }
    renderKV($("configBody"), cfgPairs);

    // errors
    var errorsPill = $("errorsPill");
    if (errorsPill) {
      var hasErrors = Array.isArray(data.errors) && data.errors.length > 0;
      errorsPill.hidden = !hasErrors;
      errorsPill.textContent = hasErrors ? "هشدار: " + int(data.errors.length) + " بخش بارگذاری نشد" : "";
    }

    renderPaper(data.paper || {});
    state.data = data;
    applySearch();
  }

  function renderJournal(root, entries, limit) {
    if (!root) return;
    root.replaceChildren();
    if (!entries || !entries.length) {
      root.appendChild(el("div", { class: "empty", text: "رویدادی ثبت نشده است." }));
      return;
    }
    entries.slice(-limit).forEach(function (entry) {
      var summary = "";
      if (entry.payload) {
        summary = typeof entry.payload === "string" ? entry.payload : JSON.stringify(entry.payload);
        if (summary.length > 90) summary = summary.slice(0, 90) + "…";
      }
      root.appendChild(el("button", {
        class: "row searchable",
        type: "button",
        on: { click: function () { openJournalEntry(entry); } }
      }, [
        el("span", { class: "icon-badge" }, [icon("i-pulse")]),
        el("span", { class: "row-main" }, [
          el("span", { class: "row-title" }, [
            document.createTextNode(kindLabel(entry.kind)),
            el("span", { class: "mono caption", text: "#" + int(entry.index) })
          ]),
          el("span", { class: "row-sub", text: summary || "—" })
        ]),
        el("span", { class: "row-value mono caption", text: String(entry.hash || "").slice(0, 10) }),
        icon("i-left", "row-chevron")
      ]));
    });
  }

  function renderPaper(paper) {
    paper = paper || {};
    var sub = $("paperSub");
    if (sub) {
      var src = paper.feed_source || "unknown";
      var age = paper.feed_updated_at ? Math.max(0, Math.round((Date.now()/1000) - Number(paper.feed_updated_at))) : null;
      sub.textContent = "منبع: " + src + (age !== null ? " · " + age + "s پیش" : "") +
        (paper.runner_error ? " · خطا: " + paper.runner_error : "");
    }
    var status = $("paperStatus");
    if (status) {
      var src2 = paper.feed_source || "";
      status.className = "pill " + (src2 === "synthetic" ? "pill-warn" : "pill-ok");
      status.textContent = src2 === "synthetic" ? "سنتتیک" : "زنده";
    }
    var body = $("paperBody");
    if (body) {
      var pairs = [];
      pairs.push(["سرمایه", usdt(paper.equity)]);
      pairs.push(["سود/زیان تحقق‌یافته", usdt(paper.realized_pnl)]);
      pairs.push(["سود/زیان تحقق‌نیافته", usdt(paper.unrealized_pnl)]);
      pairs.push(["کل سود/زیان", usdt(paper.total_pnl)]);
      pairs.push(["پوزیشن باز", paper.position ? (paper.size + " @ " + paper.entry_price) : "ندارد"]);
      pairs.push(["معاملات", int(paper.trades || 0) + " (برد " + int(paper.wins || 0) + ")"]);
      pairs.push(["نرخ برد", (Number(paper.win_rate || 0) * 100).toFixed(1) + "%"]);
      pairs.push(["کارمزد", usdt(paper.fees)]);
      renderKV(body, pairs);
    }
    // sparkline from equity history if available
    var canvas = $("paperSpark");
    if (canvas && canvas.getContext) {
      var ctx = canvas.getContext("2d");
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      var pts = state.paperEquityHistory = state.paperEquityHistory || [];
      pts.push(Number(paper.equity || 0));
      if (pts.length > 60) pts.shift();
      if (pts.length >= 2) {
        var min = Math.min.apply(null, pts);
        var max = Math.max.apply(null, pts);
        var range = (max - min) || 1;
        ctx.strokeStyle = "#4f8cff";
        ctx.lineWidth = 2;
        ctx.beginPath();
        pts.forEach(function (v, i) {
          var x = (i / (pts.length - 1)) * (canvas.width - 4) + 2;
          var y = canvas.height - 4 - ((v - min) / range) * (canvas.height - 8);
          if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        });
        ctx.stroke();
      }
    }
  }

  function renderRiskTable(limits, usage) {
    var body = $("riskTableBody");
    if (!body) return;
    body.replaceChildren();
    var rows = [
      ["سقف ضرر روزانه", pct(limits.daily_loss_pct || 0), (usage.daily_loss_pct || 0) / (limits.daily_loss_pct || 1)],
      ["Kill Switch (دراوداون)", pct(limits.drawdown_pct || 0), (usage.drawdown_pct || 0) / (limits.drawdown_pct || 1)],
      ["سقف معاملات روز", int(limits.max_trades_per_day || 0), (usage.trades_today || 0) / (limits.max_trades_per_day || 1)],
      ["باخت متوالی مجاز", int(limits.max_consecutive_losses || 0), (usage.consecutive_losses || 0) / (limits.max_consecutive_losses || 1)],
      ["کول‌داون پس از باخت", int(limits.cooldown_sec || 0) + " ثانیه", 0],
      ["ریسک هر معامله", pct(limits.risk_per_trade || 0), 0],
      ["سقف هر پوزیشن", pct(limits.max_position_fraction || 0), 0],
      ["سقف هر نماد", pct(limits.max_symbol_exposure_pct || 0), 0],
      ["سقف خالص", pct(limits.max_net_exposure_pct || 0), 0],
      ["حداقل اندازهٔ سفارش", "$" + fa(limits.min_notional_usd || 0), 0]
    ];
    rows.forEach(function (row) {
      var statusText = "فعال";
      var cls = "pill pill-ok";
      if (row[2] >= 0.85) { statusText = "در آستانه"; cls = "pill pill-bad"; }
      else if (row[2] >= 0.6) { statusText = "هشدار"; cls = "pill pill-warn"; }
      body.appendChild(el("tr", null, [
        el("td", { text: row[0] }),
        el("td", { class: "num", text: row[1] }),
        el("td", null, [el("span", { class: cls, text: statusText })])
      ]));
    });
  }

  function renderCores(cores) {
    var root = $("coresBody");
    if (!root) return;
    root.replaceChildren();
    if (!cores) {
      root.appendChild(el("div", { class: "empty", text: "وضعیت هسته‌ها در دسترس نیست." }));
      return;
    }
    [["alpha", "هستهٔ آلفا — بدن"], ["beta", "هستهٔ بتا — ذهن"], ["gamma", "هستهٔ گاما — ایمنی"]].forEach(function (pair) {
      var data = cores[pair[0]] || {};
      var alive = data.alive !== false && data.status !== "stopped";
      root.appendChild(el("button", {
        class: "card card-hover searchable",
        type: "button",
        style: null,
        on: { click: function () { openDrawer({ title: pair[1], sub: "وضعیت خام هسته", json: data }); } }
      }, [
        el("div", { class: "card-head" }, [
          el("div", null, [
            el("h3", { class: "card-title", text: pair[1] }),
            el("p", { class: "card-sub", text: "مستقل · تصمیم مشترک" })
          ]),
          el("span", { class: "pill " + (alive ? "pill-ok" : "pill-bad"), text: alive ? "فعال" : "متوقف" })
        ]),
        el("div", { class: "kv" }, scalars(data, 3).map(function (r) { return kvRow(r[0], r[1]); }))
      ]));
    });
  }

  function renderStrategies(strategies) {
    var root = $("strategyBody");
    if (!root) return;
    root.replaceChildren();
    var items = [];
    if (Array.isArray(strategies)) items = strategies;
    else if (strategies && Array.isArray(strategies.active)) items = strategies.active;
    else if (strategies && Array.isArray(strategies.strategies)) items = strategies.strategies;
    setText("strategySub", strategies && strategies.count !== undefined
      ? int(strategies.count) + " استراتژی در بانک"
      : (items.length ? int(items.length) + " استراتژی" : "بانک استراتژی"));
    if (!items.length) {
      root.appendChild(el("div", { class: "empty", text: "استراتژی فعالی برای نمایش نیست." }));
      return;
    }
    items.slice(0, 5).forEach(function (item) {
      var name = item.name || item.id || "استراتژی";
      var status = item.status || "active";
      root.appendChild(el("button", {
        class: "row searchable",
        type: "button",
        on: { click: function () { openDrawer({ title: name, sub: "استراتژی", json: item }); } }
      }, [
        el("span", { class: "icon-badge blue" }, [icon("i-layers")]),
        el("span", { class: "row-main" }, [
          el("span", { class: "row-title", text: name }),
          el("span", { class: "row-sub", text: (item.kind || "—") + " · رژیم " + (item.regime || "any") })
        ]),
        el("span", { class: "pill " + (status === "active" ? "pill-ok" : "pill"), text: status === "active" ? "فعال" : "بازنشسته" }),
        icon("i-left", "row-chevron")
      ]));
    });
  }

  /* ---------------- drawer ---------------- */

  function openDrawer(opts) {
    var drawer = $("drawer");
    var scrim = $("scrim");
    if (!drawer || !scrim) return;
    state.lastFocus = document.activeElement;
    setText("drawerTitle", opts.title || "جزئیات");
    setText("drawerSub", opts.sub || "");
    var body = $("drawerBody");
    body.replaceChildren();

    (opts.pairs || []).forEach(function (pair) {
      body.appendChild(el("div", { class: "drawer-section" }, [
        el("h4", { text: pair[0] }),
        el("p", { class: "body", text: String(pair[1]) })
      ]));
    });

    if (opts.json !== undefined && opts.json !== null) {
      body.appendChild(el("div", { class: "drawer-section" }, [
        el("h4", { text: "داده خام" }),
        el("pre", { class: "code", text: JSON.stringify(opts.json, null, 2) })
      ]));
    }

    if (opts.actions && opts.actions.length) {
      var row = el("div", { class: "chip-row" });
      opts.actions.forEach(function (action) {
        row.appendChild(el("button", {
          class: "btn " + (action.primary ? "btn-primary" : "btn-sm"),
          type: "button",
          on: {
            click: function () {
              closeDrawer();
              if (typeof action.run === "function") action.run();
            }
          }
        }, [action.label]));
      });
      body.appendChild(row);
    }

    drawer.classList.add("is-open");
    drawer.setAttribute("aria-hidden", "false");
    scrim.hidden = false;
    requestAnimationFrame(function () { scrim.classList.add("is-open"); });
    document.documentElement.style.overflow = "hidden";
    $("drawerClose").focus();
  }

  function closeDrawer() {
    var drawer = $("drawer");
    var scrim = $("scrim");
    if (!drawer || !scrim) return;
    drawer.classList.remove("is-open");
    drawer.setAttribute("aria-hidden", "true");
    scrim.classList.remove("is-open");
    window.setTimeout(function () { scrim.hidden = true; }, 320);
    document.documentElement.style.overflow = "";
    if (state.lastFocus && typeof state.lastFocus.focus === "function") state.lastFocus.focus();
  }

  function openJournalEntry(entry) {
    var payload = entry.payload;
    try { if (typeof payload === "string") payload = JSON.parse(payload); } catch (err) { /* keep raw */ }
    openDrawer({
      title: kindLabel(entry.kind),
      sub: "رویداد #" + int(entry.index) + " · هش " + String(entry.hash || ""),
      json: payload
    });
  }

  function drawerFor(kind) {
    var data = state.data || {};
    var risk = data.risk || {};
    var limits = risk.limits || {};
    var usage = risk.usage || {};
    var user = data.user || {};

    if (kind === "risk-day") {
      openDrawer({
        title: "ضرر روزانه", sub: "خط پایهٔ روز تا سرمایهٔ جاری",
        pairs: [
          ["مصرف‌شده", pct(usage.daily_loss_pct || 0)],
          ["سقف", pct(limits.daily_loss_pct || 0)],
          ["باقی‌مانده", pct(usage.headroom_daily_pct || 0)],
          ["توصیه", "با رسیدن به سقف، موتور تا آغاز روز بعد وارد معامله نمی‌شود."]
        ]
      });
      return;
    }
    if (kind === "risk-dd") {
      openDrawer({
        title: "دراوداون", sub: "فاصلهٔ سرمایه از بالاترین سقف",
        pairs: [
          ["دراوداون جاری", pct(usage.drawdown_pct || 0)],
          ["حد کشنده", pct(limits.drawdown_pct || 0)],
          ["باقی‌مانده", pct(usage.headroom_drawdown_pct || 0)],
          ["سیاست", "پس از Kill Switch، ادامهٔ عملیات نیازمند بررسی و تأیید مدیر است."]
        ]
      });
      return;
    }
    if (kind === "risk-trades") {
      openDrawer({
        title: "انضباط معاملات",
        pairs: [
          ["معاملات امروز", int(usage.trades_today || 0) + " از " + int(limits.max_trades_per_day || 0)],
          ["باخت متوالی", int(usage.consecutive_losses || 0) + " از " + int(limits.max_consecutive_losses || 0)],
          ["کول‌داون", usage.cooldown_remaining_sec > 0 ? int(usage.cooldown_remaining_sec) + " ثانیه" : "ندارد"],
          ["ریسک هر معامله", pct(limits.risk_per_trade || 0)]
        ]
      });
      return;
    }
    if (kind === "risk-state") {
      openDrawer({
        title: "وضعیت موتور",
        pairs: [
          ["حالت", data.account && data.account.halted ? "متوقف" : "فعال"],
          ["سرمایه", usdt(data.account && data.account.equity)],
          ["سقف سرمایه", usdt(data.account && data.account.peak)],
          ["آخرین چرخه", data.cycle ? stepLabel(data.cycle.step) : "اجرا نشده"]
        ],
        actions: user.is_admin ? [{
          label: "توقف اضطراری", primary: true,
          run: function () { control("halt"); }
        }] : []
      });
      return;
    }
    if (kind === "risk-all") {
      openDrawer({
        title: "همهٔ حدود", sub: "قانون اساسی، بخش ۷",
        json: limits
      });
      return;
    }
    if (kind === "cycle") {
      openDrawer({ title: "آخرین چرخه", sub: "تصمیم و سفارش", json: data.cycle });
      return;
    }
    if (kind === "journal") {
      openDrawer({ title: "ژورنال", sub: "۴۰ رویداد اخیر", json: data.journal });
      return;
    }
    if (kind === "ministry") { openDrawer({ title: "وزارت‌ها", json: data.sections && data.sections.ministry }); return; }
    if (kind === "resources") { openDrawer({ title: "منابع و هوش", json: data.sections && data.sections.resources }); return; }
    if (kind === "media") { openDrawer({ title: "رسانه", json: data.sections && data.sections.media }); return; }
    if (kind === "legal") {
      openDrawer({
        title: "حقوق و معماری",
        json: { legal: data.sections && data.sections.legal, architect: data.sections && data.sections.architect }
      });
      return;
    }
    if (kind === "access") { openDrawer({ title: "دسترسی", json: data.sections && data.sections.access }); return; }
    if (kind === "strategies") { openDrawer({ title: "بانک استراتژی", json: data.strategies }); return; }
    if (kind === "vars") { openVars(); return; }
  }

  function openVars() {
    var vars = (state.data && state.data.vars) || [];
    var wrap = el("div", { class: "drawer-section" }, [el("h4", { text: "متغیرهای محیطی" })]);
    var table = el("table", { class: "data" }, [
      el("thead", null, [el("tr", null, [
        el("th", { text: "کلید" }), el("th", { text: "مقدار" })
      ])])
    ]);
    var tbody = el("tbody");
    vars.forEach(function (item) {
      tbody.appendChild(el("tr", null, [
        el("td", { class: "mono", text: item.key }),
        el("td", { class: "mono", text: String(item.value) })
      ]));
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
    var drawer = $("drawer");
    var scrim = $("scrim");
    state.lastFocus = document.activeElement;
    setText("drawerTitle", "پیکربندی");
    setText("drawerSub", "رازها ماسک شده‌اند");
    var body = $("drawerBody");
    body.replaceChildren(wrap);
    drawer.classList.add("is-open");
    drawer.setAttribute("aria-hidden", "false");
    scrim.hidden = false;
    requestAnimationFrame(function () { scrim.classList.add("is-open"); });
    document.documentElement.style.overflow = "hidden";
    $("drawerClose").focus();
  }

  /* ---------------- data ---------------- */

  function handleFail(res) {
    if (res.status === 401) {
      window.location.assign("/");
      return true;
    }
    return false;
  }

  function load() {
    return fetch("/api/overview", {
      headers: { "Accept": "application/json" },
      cache: "no-store",
      credentials: "same-origin"
    }).then(function (res) {
      if (handleFail(res)) return null;
      if (!res.ok) throw new Error("HTTP " + res.status);
      return res.json();
    }).then(function (data) {
      if (data) render(data);
    }).catch(function () {
      toast("بارگذاری وضعیت ناموفق بود. اتصال را بررسی کنید.", true);
    });
  }

  function loadSession() {
    return fetch("/api/session", {
      headers: { "Accept": "application/json" },
      cache: "no-store",
      credentials: "same-origin"
    }).then(function (res) { return res.json(); })
      .then(function (data) { state.session = data; })
      .catch(function () { state.session = {}; });
  }

  function post(path, payload) {
    return fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify(payload || {})
    }).then(function (res) {
      if (handleFail(res)) return null;
      return res.json().then(function (data) {
        if (!res.ok || data.ok === false) {
          throw new Error(data.error || "درخواست ناموفق بود");
        }
        return data;
      });
    });
  }

  function runCycle() {
    if (state.busy) return;
    state.busy = true;
    var btn = $("runBtn");
    if (btn) btn.disabled = true;
    post("/api/cycle", {}).then(function (data) {
      if (data) {
        render(data);
        toast("چرخه اجرا شد.");
      }
    }).catch(function (err) {
      toast(err.message || "اجرای چرخه ناموفق بود.", true);
    }).finally(function () {
      state.busy = false;
      if (btn) btn.disabled = false;
    });
  }

  function control(action) {
    post("/api/control", { action: action }).then(function (data) {
      if (data) {
        toast(action === "halt" ? "موتور متوقف شد." : "عملیات ادامه یافت.");
        return load();
      }
    }).catch(function (err) {
      toast(err.message || "عملیات ناموفق بود.", true);
    });
  }

  function logout() {
    post("/api/auth/logout", {}).finally(function () { window.location.assign("/"); });
  }

  /* ---------------- search & nav ---------------- */

  function applySearch() {
    var input = $("searchInput");
    var query = (input && input.value || "").trim().toLowerCase();
    var items = document.querySelectorAll(".searchable");
    var visible = 0;
    items.forEach(function (node) {
      if (!query) { node.hidden = false; return; }
      var match = (node.textContent || "").toLowerCase().indexOf(query) !== -1;
      node.hidden = !match;
      if (match) visible += 1;
    });
    var sections = document.querySelectorAll(".section");
    sections.forEach(function (section) {
      if (!query) { section.hidden = false; return; }
      var hasVisible = section.querySelector(".searchable:not([hidden])");
      var matchSelf = (section.textContent || "").toLowerCase().indexOf(query) !== -1;
      section.hidden = !hasVisible && !matchSelf;
    });
    var empty = $("searchEmpty");
    if (!query) { if (empty) empty.remove(); return; }
    if (!visible && !empty) {
      var note = el("div", { class: "empty", id: "searchEmpty", text: "نتیجه‌ای برای «" + query + "» پیدا نشد." });
      var anchor = $("overview");
      if (anchor && anchor.parentNode) anchor.parentNode.insertBefore(note, anchor);
    }
  }

  function setupNav() {
    var links = document.querySelectorAll(".rail-link[data-nav]");
    var sections = ["overview", "risk", "org", "security"].map(function (id) { return $(id); }).filter(Boolean);
    var titles = { overview: "نمای کلی", risk: "ریسک و انضباط", org: "سازمان", security: "امنیت" };

    if ("IntersectionObserver" in window) {
      var observer = new IntersectionObserver(function (entries) {
        entries.forEach(function (entry) {
          if (!entry.isIntersecting) return;
          var id = entry.target.id;
          links.forEach(function (link) {
            if (link.dataset.nav === id) link.setAttribute("aria-current", "page");
            else link.removeAttribute("aria-current");
          });
          setText("pageTitle", titles[id] || "نمای کلی");
        });
      }, { rootMargin: "-42% 0px -52% 0px", threshold: 0 });
      sections.forEach(function (section) { observer.observe(section); });
    }

    var command = $("commandBar");
    window.addEventListener("scroll", function () {
      if (command) command.classList.toggle("is-stuck", window.scrollY > 6);
    }, { passive: true });
  }

  function setupShortcuts() {
    document.addEventListener("keydown", function (event) {
      var key = event.key.toLowerCase();
      if ((event.metaKey || event.ctrlKey) && key === "k") {
        event.preventDefault();
        var input = $("searchInput");
        if (input) { input.focus(); input.select(); }
      }
      if (key === "escape") {
        if ($("drawer").classList.contains("is-open")) closeDrawer();
        var input = $("searchInput");
        if (document.activeElement === input && input.value) { input.value = ""; applySearch(); }
      }
      if (key === "enter" && document.activeElement === $("searchInput")) {
        var first = document.querySelector(".section:not([hidden]) .searchable:not([hidden])");
        if (first) { event.preventDefault(); first.click(); }
      }
    });
  }

  function boot() {
    setupShortcuts();
    setupNav();
    loadSession().then(load);

    var run = $("runBtn");
    if (run) run.addEventListener("click", runCycle);
    var halt = $("haltBtn");
    if (halt) halt.addEventListener("click", function () {
      control(halt.dataset.action === "resume" ? "resume" : "halt");
    });
    var logoutBtn = $("logoutBtn");
    if (logoutBtn) logoutBtn.addEventListener("click", logout);

    var search = $("searchInput");
    if (search) search.addEventListener("input", applySearch);

    var close = $("drawerClose");
    if (close) close.addEventListener("click", closeDrawer);
    var scrim = $("scrim");
    if (scrim) scrim.addEventListener("click", closeDrawer);

    document.addEventListener("click", function (event) {
      var trigger = event.target.closest("[data-drawer]");
      if (trigger) {
        event.preventDefault();
        drawerFor(trigger.dataset.drawer);
        return;
      }
      var nav = event.target.closest(".rail-link[data-nav]");
      if (nav) {
        event.preventDefault();
        var target = $(nav.dataset.nav);
        if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
        return;
      }
      var errors = event.target.closest("#errorsPill");
      if (errors) {
        var list = (state.data && state.data.errors) || [];
        openDrawer({
          title: "بخش‌های ناقص",
          sub: "این بخش‌ها در این بارگذاری خطا دادند",
          json: list
        });
      }
    });

    state.timer = window.setInterval(function () {
      if (!document.hidden) load();
    }, 5000);
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) load();
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
