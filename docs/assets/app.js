(() => {
  "use strict";

  let DATA_URL = "./data/promotions.json";
  const DAY_MS = 86400000;
  const MINUTE_MS = 60000;
  const REGISTRATION_CALENDAR_DURATION_MINUTES = 15;
  const INDEX_FILTERS = new Set(["today", "tomorrow", "registration", "open-now", "deadline", "post-spend"]);
  const timeState = window.CardPromotionTime;
  const catalogState = window.CardPromotionCatalog;
  const sourceHealthState = window.CardPromotionSourceHealth;
  const { escapeIcs, serializeIcs } = window.CardPromotionCalendar;
  const state = {
    data: null,
    activities: [],
    filter: "registration",
    bank: "",
    category: "",
    query: "",
    sort: "recommended",
    page: 1,
    agendaDate: "",
    catalogLoaded: false,
    catalogPromise: null,
    detailCache: new Map()
  };

  const el = {
    sourceDot: document.querySelector("#source-dot"),
    updateLabel: document.querySelector("#update-label"),
    websiteUpdateLabel: document.querySelector("#website-update-label"),
    partialUpdateLabel: document.querySelector("#partial-update-label"),
    statRegistration: document.querySelector("#stat-registration"),
    statHighReturn: document.querySelector("#stat-high-return"),
    statTotal: document.querySelector("#stat-total"),
    thresholdNote: document.querySelector("#threshold-note"),
    todayDate: document.querySelector("#today-date"),
    tomorrowDate: document.querySelector("#tomorrow-date"),
    todayCount: document.querySelector("#today-count"),
    tomorrowCount: document.querySelector("#tomorrow-count"),
    todayAgenda: document.querySelector("#today-agenda"),
    tomorrowAgenda: document.querySelector("#tomorrow-agenda"),
    quickFilters: document.querySelector("#quick-filters"),
    searchInput: document.querySelector("#search-input"),
    bankSelect: document.querySelector("#bank-select"),
    categorySelect: document.querySelector("#category-select"),
    sortSelect: document.querySelector("#sort-select"),
    resultCount: document.querySelector("#result-count"),
    activityList: document.querySelector("#activity-list"),
    pagination: document.querySelector("#pagination"),
    pagePrevious: document.querySelector("#page-previous"),
    pageNext: document.querySelector("#page-next"),
    pageStatus: document.querySelector("#page-status"),
    emptyState: document.querySelector("#empty-state"),
    clearFilters: document.querySelectorAll("[data-clear-filters]"),
    sourceHealthList: document.querySelector("#source-health-list"),
    alertsPanel: document.querySelector("#alerts-panel"),
    agendaTemplate: document.querySelector("#agenda-item-template"),
    activityTemplate: document.querySelector("#activity-card-template")
  };

  const dateFmt = new Intl.DateTimeFormat("zh-TW", {
    month: "long",
    day: "numeric",
    weekday: "short",
    timeZone: "Asia/Taipei"
  });
  const shortDateFmt = new Intl.DateTimeFormat("zh-TW", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    timeZone: "Asia/Taipei"
  });
  const timeFmt = new Intl.DateTimeFormat("zh-TW", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
    timeZone: "Asia/Taipei"
  });
  const dateTimeFmt = new Intl.DateTimeFormat("zh-TW", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
    timeZone: "Asia/Taipei"
  });

  const { parseDate, taipeiDateKey, isDeadline } = timeState;

  function addDays(key, days) {
    const date = parseDate(key);
    return taipeiDateKey(new Date(date.getTime() + days * DAY_MS));
  }

  function addMinutes(value, minutes) {
    const date = parseDate(value);
    if (!date) return value;
    return new Date(date.getTime() + minutes * MINUTE_MS).toISOString();
  }

  function resolveDataUrl(reference) {
    return new URL(reference, new URL(DATA_URL, window.location.href)).href;
  }

  function utcIcs(value) {
    return new Date(value).toISOString().replace(/[-:]/g, "").replace(/\.\d{3}Z$/, "Z");
  }

  function dateIcs(value) {
    return String(value).replaceAll("-", "");
  }

  function googleCalendarUrl({ title, start, end, details, allDay = false }) {
    const params = new URLSearchParams({
      action: "TEMPLATE",
      text: title,
      details,
      ctz: "Asia/Taipei"
    });
    if (allDay) {
      const exclusiveEnd = end ? addDays(end, 1) : addDays(start, 1);
      params.set("dates", `${dateIcs(start)}/${dateIcs(exclusiveEnd)}`);
    } else {
      params.set("dates", `${utcIcs(start)}/${utcIcs(end)}`);
    }
    return `https://calendar.google.com/calendar/render?${params}`;
  }

  function downloadIcs(config) {
    const uid = `${Date.now()}-${Math.random().toString(16).slice(2)}@card-promotion-radar`;
    const lines = [
      "BEGIN:VCALENDAR",
      "VERSION:2.0",
      "PRODID:-//Card Promotion Radar//ZH-TW",
      "CALSCALE:GREGORIAN",
      "METHOD:PUBLISH",
      "BEGIN:VEVENT",
      `UID:${uid}`,
      `DTSTAMP:${utcIcs(new Date().toISOString())}`,
      `SUMMARY:${escapeIcs(config.title)}`,
      `DESCRIPTION:${escapeIcs(config.details)}`,
      `URL:${escapeIcs(config.url || "")}`
    ];
    if (config.allDay) {
      lines.push(`DTSTART;VALUE=DATE:${dateIcs(config.start)}`);
      lines.push(`DTEND;VALUE=DATE:${dateIcs(addDays(config.end || config.start, 1))}`);
    } else {
      lines.push(`DTSTART:${utcIcs(config.start)}`);
      lines.push(`DTEND:${utcIcs(config.end)}`);
      lines.push("BEGIN:VALARM", "TRIGGER:-PT10M", "ACTION:DISPLAY", `DESCRIPTION:${escapeIcs(config.title)}`, "END:VALARM");
    }
    lines.push("END:VEVENT", "END:VCALENDAR", "");
    const blob = new Blob([serializeIcs(lines)], { type: "text/calendar;charset=utf-8" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `${config.filename || "calendar"}.ics`;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }

  function calendarConfigForWindow(activity, window) {
    const dateOnly = window.precision === "date";
    return {
      title: `[${window.kind === "deadline" || String(window.label).includes("截止") ? "登錄截止" : "登錄開放"}] ${activity.bank_name}｜${activity.title}`,
      start: window.start,
      end: dateOnly
        ? (window.end || window.start)
        : addMinutes(window.start, REGISTRATION_CALENDAR_DURATION_MINUTES),
      details: `${window.label}\n${window.source_text || ""}\n\n官方活動頁：${activity.source_url}`,
      url: activity.registration_url || activity.source_url,
      filename: `${activity.bank_name}-${activity.merchant}-登錄提醒`,
      allDay: dateOnly
    };
  }

  function registrationLinkText(activity) {
    if (activity.official_status === "registration_closed") return "查看登錄額滿公告";
    if (activity.registration_url_kind === "merchant") return "前往商家登錄";
    if (activity.registration_url_kind === "official_instructions") return "查看官方登錄方式";
    if (activity.registration_url_kind === "bank_portal") return "前往統一登錄頁";
    if (activity.registration_url_kind === "activity_specific") return "前往活動登錄";
    return "查看官方登錄方式";
  }

  function appendPortalHint(target, activity) {
    if (activity.registration_url_kind !== "bank_portal") return;
    const hint = document.createElement("p");
    hint.className = "registration-portal-hint";
    hint.textContent = `此為統一登錄頁，到站後請找「${activity.title}」。`;
    target.append(hint);
  }

  function appendTimingContracts(target, activity) {
    const messages = timeState.registrationTimingMessages(
      activity.registration_timing_contracts
    );
    const section = document.createElement("section");
    section.className = "registration-timing";
    const heading = document.createElement("strong");
    heading.textContent = "登錄與消費順序";
    const list = document.createElement("ul");
    messages.forEach((message) => {
      const item = document.createElement("li");
      item.textContent = message;
      list.append(item);
    });
    section.append(heading, list);
    target.append(section);
  }

  function calendarConfigForActivity(activity) {
    return {
      title: `${activity.bank_name}｜${activity.title}`,
      start: activity.start_date,
      end: activity.end_date || activity.start_date,
      details: `${activity.summary}\n\n官方活動頁：${activity.source_url}\n實際資格與名額以官方最新公告為準。`,
      url: activity.source_url,
      filename: `${activity.bank_name}-${activity.merchant}-活動期間`,
      allDay: true
    };
  }

  function setIcsButton(button, config) {
    button.addEventListener("click", () => downloadIcs(config));
  }

  function windowStatus(window) {
    return timeState.registrationState(window);
  }

  function renderAgendaColumn(target, dateKey, items, countTarget) {
    target.replaceChildren();
    countTarget.textContent = items.length;
    if (!items.length) {
      const empty = document.createElement("div");
      empty.className = "agenda-empty";
      empty.innerHTML = "<strong>目前沒有登錄時點</strong><p>仍可從下方查看所有需登錄活動。</p>";
      target.append(empty);
      return;
    }
    items.forEach((item) => {
      const activity = state.activities.find((value) => value.id === item.activity_id);
      if (!activity) return;
      const node = el.agendaTemplate.content.cloneNode(true);
      const article = node.querySelector(".agenda-item");
      const status = windowStatus(item);
      if (["已結束", "已截止"].includes(status)) article.classList.add("is-past");
      node.querySelector(".agenda-time strong").textContent = item.precision === "date"
        ? "時間未確認"
        : timeFmt.format(parseDate(item.start));
      node.querySelector(".agenda-time span").textContent = isDeadline(item) || status.includes("開放") ? status : `登錄開放 · ${status}`;
      node.querySelector(".agenda-bank").textContent = item.merchant && item.merchant !== item.title ? `${item.bank_name} · ${item.merchant}` : item.bank_name;
      node.querySelector("h4").textContent = item.title;
      const register = node.querySelector(".agenda-register");
      register.href = item.registration_url || item.source_url;
      register.textContent = registrationLinkText(activity);
      appendPortalHint(node.querySelector(".agenda-content"), activity);
      const config = calendarConfigForWindow(activity, item);
      const google = node.querySelector(".agenda-google");
      google.href = googleCalendarUrl(config);
      const icsButton = node.querySelector(".ics-button");
      if (config.allDay) {
        icsButton.textContent = "全天 .ics";
        icsButton.setAttribute("aria-label", "下載全天登錄日期 ICS");
      }
      setIcsButton(icsButton, config);
      target.append(node);
    });
  }

  function agendaItemsFor(dateKey) {
    const values = [];
    state.activities.forEach((activity) => {
      timeState.registrationEventsOn(activity, dateKey).forEach((window) => {
        values.push({
          ...window,
          activity_id: activity.id,
          bank_name: activity.bank_name,
          title: activity.title,
          merchant: activity.merchant,
          registration_url: activity.registration_url,
          source_url: activity.source_url
        });
      });
    });
    return values.sort((a, b) => (
      a.start.localeCompare(b.start)
      || a.bank_name.localeCompare(b.bank_name, "zh-Hant")
      || a.title.localeCompare(b.title, "zh-Hant")
    ));
  }

  function renderAgenda() {
    if (!state.verifiedRelease) return;
    const today = taipeiDateKey();
    const tomorrow = addDays(today, 1);
    state.agendaDate = today;
    el.todayDate.textContent = dateFmt.format(parseDate(today));
    el.tomorrowDate.textContent = dateFmt.format(parseDate(tomorrow));
    renderAgendaColumn(el.todayAgenda, today, agendaItemsFor(today), el.todayCount);
    renderAgendaColumn(el.tomorrowAgenda, tomorrow, agendaItemsFor(tomorrow), el.tomorrowCount);
  }

  function refreshDateSensitiveViews() {
    if (!state.data || !state.verifiedRelease) return;
    const nextKey = timeState.clockKey(state.activities);
    if (state.clockKey === nextKey) return;
    state.clockKey = nextKey;
    state.activities = state.activities.map((activity) => (
      timeState.deriveActivity(activity, state.data.thresholds)
    ));
    updateDerivedSummary();
    renderAgenda();
    renderActivities();
  }

  function updateDerivedSummary() {
    el.statTotal.textContent = state.data.catalog?.activity_count ?? state.activities.length;
    if (!state.verifiedRelease) return;
    if (!state.catalogLoaded && state.data?.catalog) {
      el.statRegistration.textContent = state.activities.filter((a) => a.registration_required && a.registration_relevant).length;
      el.statHighReturn.textContent = "—";

      return;
    }
    const current = state.activities.filter((activity) => activity.lifecycle !== "ended" || activity.registration_relevant);
    el.statRegistration.textContent = current.filter((activity) => activity.registration_required && activity.registration_relevant).length;
    el.statHighReturn.textContent = current.filter((activity) => activity.high_return).length;

  }

  function formatPeriod(activity) {
    if (activity.verification?.period_kind === "service") return "服務設定／操作說明，無固定消費活動期間";
    if (activity.verification?.spend_period === "not_applicable" && activity.verification?.period_kind === "application" && activity.start_date && activity.end_date) {
      return `申辦期間 ${shortDateFmt.format(parseDate(activity.start_date))}－${shortDateFmt.format(parseDate(activity.end_date, true))}；消費條件依核卡／申辦日計算`;
    }
    if (activity.verification?.version === 2 && activity.verification.spend_period !== "supported") {
      const label = {booking: "預訂期間", redemption: "兌換期間", program: "方案適用期間", posting: "入帳認列期間"}[activity.verification.period_kind];
      if (label && activity.verification.spend_period === "not_applicable" && activity.start_date && activity.end_date) {
        return `${label} ${shortDateFmt.format(parseDate(activity.start_date))}－${shortDateFmt.format(parseDate(activity.end_date, true))}；消費／使用日期依官方條款`;
      }
      return activity.verification.period_note || "消費期間尚未確認，請查看官方條款";
    }
    if (!activity.start_date) return activity.end_date ? `開始日期未確認－${shortDateFmt.format(parseDate(activity.end_date, true))}` : "活動日期未確認";
    if ((activity.activity_periods || []).length > 1) {
      return activity.activity_periods.map((period) => (
        `${period.label} ${shortDateFmt.format(parseDate(period.start))}－${shortDateFmt.format(parseDate(period.end, true))}`
      )).join("；");
    }
    const start = shortDateFmt.format(parseDate(activity.start_date));
    if (!activity.end_date) return `${start} 起`;
    return `${start}－${shortDateFmt.format(parseDate(activity.end_date, true))}`;
  }

  const benefitNames = {wallet_credit:"支付帳戶回饋金",upgrade:"升等優惠", waiver:"免手續費", special_price:"卡友專案價", cashback:"刷卡金／現金回饋", points:"點數／平台幣", discount:"商家折扣", gift:"贈品", lottery:"抽獎", installment:"分期優惠", voucher:"優惠券／禮券"};

  function rewardLabel(activity) {
    if (activity.verification?.version === 2 && activity.verification.reward !== "supported") {
      const benefits = (activity.verification.benefit_types || []).map(k => benefitNames[k]).filter(Boolean);
      if (benefits.length) return benefits.join("、") + "（詳見條款）";
      return ({discount: "商家折扣（見適用條件）", voucher: "商家禮券（見適用條件）", points: "點數方案（見適用條件）"})[activity.verification.benefit_kind] || "回饋條件待核對";
    }
    if (activity.reward_label) return activity.reward_label;
    const values = [];
    if (activity.max_reward_percent != null) values.push(`${activity.max_reward_percent}%`);
    if (activity.max_reward_amount_twd != null) {
      values.push(`NT$${Number(activity.max_reward_amount_twd).toLocaleString("zh-TW")}`);
    }
    return values.length ? values.join(" / ") : "依活動辦法";
  }

  function statusBadges(activity) {
    const badges = [];
    if (activity.official_status === "registration_closed") badges.push(["登錄已額滿", "is-review"]);
    else if (activity.registration_required) badges.push([activity.verification?.version === 2 && activity.verification.registration_requirement === "unknown" ? "登錄條件待確認" : "重點登錄", "is-registration"]);
    if (activity.verification?.reward === "supported") {
      for (const kind of activity.verification.benefit_types || []) {
        if (benefitNames[kind]) badges.push([benefitNames[kind], ""]);
      }
    }
    if (activity.high_return) badges.push(["高回饋", "is-high"]);
    if (activity.needs_review) badges.push(["需人工確認", "is-review"]);
    if (activity.lifecycle === "upcoming") badges.push(["即將開始", "is-upcoming"]);
    if (activity.lifecycle === "unknown" && activity.verification?.period_kind !== "service") badges.push(["日期待核對", "is-review"]);
    if (activity.lifecycle === "ended") {
      const label = {application: "申辦期已結束", booking: "預訂期已結束", redemption: "兌換期已結束", program: "方案已結束", posting: "入帳認列期已結束"}[activity.verification?.period_kind];
      badges.push([label || (activity.registration_relevant ? "消費期已結束，仍可留意登錄" : "消費期已結束"), "is-ended"]);
    }
    return badges;
  }

  function relevantWindows(activity) {
    const now = Date.now();
    const supported = timeState.supportedWindows(activity);
    const future = supported.filter((item) => {
      const boundary = parseDate(item.end, item.precision === "date") || parseDate(item.start);
      return boundary && boundary.getTime() >= now;
    });
    return (future.length ? future : supported.slice(-1)).slice(0, 3);
  }

  const termsLabels = {
    period: "活動期間",
    eligibility: "參加資格",
    offer: "優惠內容",
    method: "活動辦法",
    registration: "登錄辦法",
    installment: "分期辦法",
    quota: "名額／限量",
    notes: "注意事項",
    overview: "其他條件"
  };

  function appendTermsSections(details, sections) {
    const entries = Object.entries(sections || {}).filter(([, value]) => value);
    const content = document.createElement("div");
    content.className = "terms-content";
    if (!entries.length) {
      const empty = document.createElement("p");
      empty.textContent = "目前沒有可分段顯示的條款，請查看官方活動頁。";
      content.append(empty);
    }
    entries.forEach(([key, value]) => {
      const section = document.createElement("section");
      const heading = document.createElement("h4");
      heading.textContent = termsLabels[key] || key;
      const paragraph = document.createElement("p");
      paragraph.textContent = value;
      section.append(heading, paragraph);
      content.append(section);
    });
    details.append(content);
  }

  function appendTermsDetails(cardBody, activity) {
    const inlineSections = activity.terms_sections || {};
    if (!activity.detail_ref && !Object.keys(inlineSections).length) return;
    const details = document.createElement("details");
    details.className = "terms-details";
    const summary = document.createElement("summary");
    summary.textContent = timeState.hasFieldEvidence(activity) ? "查看活動條件與原文依據" : "查看當次擷取的條款";
    details.append(summary);
    details.addEventListener("toggle", async () => {
      if (!details.open || details.dataset.rendered === "true") return;
      details.dataset.rendered = "true";
      if (Object.keys(inlineSections).length) {
        appendTermsSections(details, inlineSections);
        return;
      }
      const loading = document.createElement("p");
      loading.className = "terms-loading";
      loading.textContent = "正在載入活動條款…";
      details.append(loading);
      try {
        let detail = state.detailCache.get(activity.id);
        if (!detail) {
          const response = await fetch(resolveDataUrl(activity.detail_ref), { cache: "no-store" });
          if (!response.ok) throw new Error(`HTTP ${response.status}`);
          detail = await response.json();
          if (detail.activity_id !== activity.id || detail.schema_version !== state.data.schema_version
              || detail.bank_id !== activity.bank_id || detail.source_url !== activity.source_url || detail.title !== activity.title) throw new Error("活動版本不符");
          state.detailCache.set(activity.id, detail);
        }
        loading.remove();
        const audit = detail.offer_v2?.issuer_review;
        if (audit) {
          const section = document.createElement("details");
          const heading = document.createElement("summary");
          heading.textContent = "逐筆核對來源（" + audit.sources.length + "）";
          section.append(heading);
          const roles = {issuer_archive:"銀行留存明細", activity:"活動頁", source_document:"明細來源", issuer_listing:"銀行清單", issuer_api:"銀行活動 API", attachment:"附件", linked_page:"活動頁連結", linked_terms:"主辦方條款", api_url:"銀行 API", page_url:"活動網址"};
          for (const [index, source] of audit.sources.entries()) {
            const paragraph = document.createElement("p");
            const link = document.createElement("a");
            link.textContent = (index + 1) + ". " + (roles[source.role] || "來源") + (source.label ? " · " + source.label : "");
            link.href = source.url;
            const state = source.format === "archive" ? "留存於 " + source.checked_at.slice(0, 10) : source.format === "access_notice" ? "存取提示頁" : source.format === "no_readable_text" ? "缺少可讀文字" : source.status === 200 ? (source.pages ? "PDF 共 " + source.pages + " 頁" : "已取得回應") : source.status ? "HTTP " + source.status : "連線失敗";
            paragraph.append(link, "　" + state);
            section.append(paragraph);
          }
          const labels = {card:"適用卡別",channel:"適用通路",spend_period:"消費期間", registration:"登錄條件", reward:"優惠形式", title:"活動名稱"};
          for (const [field, excerpts] of Object.entries(audit.observations)) {
            for (const excerpt of excerpts) {
              const paragraph = document.createElement("p");
              paragraph.textContent = labels[field] + "（來源 " + (excerpt.source + 1) + "）　" + excerpt.quote;
              section.append(paragraph);
            }
          }
          details.append(section);
        }
        if (!timeState.hasFieldEvidence(activity)) {
          const paragraph = document.createElement("p");
          paragraph.className = "terms-content source-quote";
          paragraph.textContent = detail.terms_raw || "此快照沒有保留條款文字。請查看官方活動頁。";
          details.append(paragraph);
          return;
        }
        const clauses = detail.offer_v2?.condition_clauses || [];
        const proofs = new Map((detail.offer_v2?.evidence || []).map(p => [p.id, p.quote]));
        const fieldNames = {campaign_period:"官方優惠期間",merchant_rates:"商家與銀行回饋明細",registration_rule:"登錄規則",card:"適用卡別", channel:"適用通路", threshold:"消費門檻", reward:"回饋數值", cap:"每戶或每期上限", discount:"商家折扣", period_scope:"分項日期", registration_scope:"登錄條件", ...benefitNames};
        const sections = detail.source_extraction?.method === "reviewed_revision" ? detail.source_extraction.sections : [];
        if (sections.length) {
          for (const text of sections) {
            const block = document.createElement("details");
            const label = document.createElement("summary");
            label.textContent = text.split("\n")[0];
            const body = document.createElement("p");
            body.className = "terms-content source-quote";
            body.textContent = text;
            block.append(label, body);
            details.append(block);
          }
        }
        {
          const section = document.createElement("section");
          section.className = "terms-content";
          const heading = document.createElement("h4");
          heading.textContent = "銀行條款與對應條件";
          section.append(heading);
          for (const fact of audit?.field_clauses || []) {
            if (fact.field !== "merchant_rates") continue;
            const paragraph = document.createElement("p");
            const link = document.createElement("a");
            link.href = audit.sources[fact.source].url;
            link.textContent = "查看官方回饋明細";
            paragraph.append(fact.value + "　", link);
            section.append(paragraph);
          }
          for (const row of clauses) {
            const paragraph = document.createElement("p");
            const label = document.createElement("strong");
            label.textContent = row.fields.map(k => fieldNames[k]).join("／") + "　";
            paragraph.append(label, proofs.get(row.evidence_id));
            section.append(paragraph);
          }
          const known = new Set([...clauses.flatMap(row => row.fields), ...(audit?.confirmed_fields || [])]);
          const missing = ["card", "channel", "threshold", "cap"].filter(k => !known.has(k));
          if (missing.length) {
            const pending = document.createElement("p");
            pending.className = "data-review";
            pending.textContent = missing.map(k => fieldNames[k]).join("、") + (sections.length ? "：請逐項查看銀行分項條款。" : "：" + (activity.verification?.review_notes?.conditions || "待核對。"));
            section.append(pending);
          }
          const notes = activity.verification?.review_notes || {};
          for (const [key,label] of Object.entries({title:"標題",spend_period:"消費期間",registration:"登錄",reward:"數值回饋"})) {
            if (!notes[key]) continue;
            const reason = document.createElement("p");
            reason.textContent = label + "：" + notes[key];
            section.append(reason);
          }
          details.append(section);
        }
        const extraction = detail.source_extraction;
        if (extraction?.status_reference) {
          const reference = extraction.status_reference;
          const notice = document.createElement("p");
          notice.className = "data-review";
          notice.style.whiteSpace = "pre-wrap";
          notice.textContent = `業者額滿公告：${reference.quote}`;
          const link = document.createElement("a");
          link.href = reference.url;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          link.textContent = "查看業者官方公告 ↗";
          details.append(notice, link);
        }

        if (extraction?.method === "structured_external" && extraction.attachments?.length) {
          const attachments = document.createElement("p");
          extraction.attachments.forEach((source) => {
            const link = document.createElement("a");
            link.href = source.url;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            link.textContent = `官方條款 PDF：${source.name}`;
            attachments.append(link);
          });
          details.append(attachments);
        }
        if (["image_ocr", "api_image_ocr"].includes(extraction?.method)) {
          const notice = document.createElement("p");
          notice.className = "data-review";
          notice.textContent = "以下為圖片辨識文字，可能有辨識誤差；重要資格、金額與日期請核對銀行原圖。";
          details.append(notice);
          const originals = document.createElement("p");
          extraction.documents.forEach((documentSource, index) => {
            const link = document.createElement("a");
            link.href = documentSource.url;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            link.textContent = `查看銀行原圖 ${index + 1} `;
            originals.append(link);
          });
          details.append(originals);
        }
        appendTermsSections(details, detail.terms_sections);
        if (extraction?.text && activity.parent_activity_id && extraction.text !== detail.terms_raw) {
          const context = document.createElement("details");
          const title = document.createElement("summary");
          title.textContent = "完整活動頁條款（含其他方案）";
          const note = document.createElement("p");
          note.textContent = "以下包含其他方案及共通限制；各自門檻、卡別與登錄條件不可混用。";
          const text = document.createElement("p");
          text.style.whiteSpace = "pre-wrap";
          text.textContent = extraction.text;
          context.append(title, note, text);
          details.append(context);
        }
        if (detail.source_alternate_evidence?.length) {
          const alternate = document.createElement("details");
          const heading = document.createElement("summary");
          heading.textContent = "其他官方刊載頁與完整條款";
          const note = document.createElement("p");
          note.textContent = "相同累積方案已合併提醒；各刊載頁仍可能包含其他優惠，門檻、日期與登錄條件不可混用。";
          alternate.append(heading, note);
          detail.source_alternate_evidence.forEach((source) => {
            const link = document.createElement("a");
            link.className = "alternate-source-link";
            link.href = source.source_url;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            link.textContent = "查看原官方刊載頁 ↗";
            const context = document.createElement("details");
            const title = document.createElement("summary");
            title.textContent = "原刊載頁完整條款（含其他方案）";
            const text = document.createElement("p");
            text.style.whiteSpace = "pre-wrap";
            text.textContent = source.source_extraction?.text || source.terms_raw;
            context.append(title, text);
            alternate.append(link, context);
          });
          details.append(alternate);
        }
        if (detail.offer_v2?.evidence?.length) {
          const section = document.createElement("section");
          section.className = "terms-content";
          const heading = document.createElement("h4");
          heading.textContent = ["image_ocr", "api_image_ocr"].includes(extraction?.method) ? "已辨識文字中的欄位依據（請核對原圖）"
            : extraction?.method === "structured_external" ? "官方結構化資料中的欄位依據" : "時間、回饋與資格的官方原文依據";
          section.append(heading);
          const fields = {spend_period: "消費期間", registration: "登錄時間", reward: "回饋", reward_condition: "回饋條件摘錄", eligibility: "適用資格", registration_requirement: "登錄要求", registration_destination: "登錄方式"};
          for (const proof of detail.offer_v2.evidence) {
            if (proof.field === "offer_condition") continue;
            const paragraph = document.createElement("p");
            const label = document.createElement("strong");
            label.textContent = `${fields[proof.field] || "條款"}　`;
            paragraph.append(label, proof.quote);
            if (proof.url) {
              const link = document.createElement("a");
              link.href = proof.url;
              link.target = "_blank";
              link.rel = "noopener noreferrer";
              link.textContent = " 查看來源 ↗";
              paragraph.append(link);
            }
            section.append(paragraph);
          }
          details.append(section);
        }
      } catch (error) {
        const retry = document.createElement("button");
        retry.type = "button";
        retry.textContent = "重試";
        loading.replaceChildren("活動條款暫時無法載入。", retry);
        retry.addEventListener("click", () => {
          loading.remove();
          delete details.dataset.rendered;
          details.dispatchEvent(new Event("toggle"));
        });
        console.error(error);
      }
    });
    cardBody.append(details);
  }

  function appendReviewAndTiers(cardBody, activity) {
    const reviewShownInRegistration = (
      activity.registration_required
      && !(activity.registration_windows || []).length
    );
    if (activity.needs_review && !reviewShownInRegistration) {
      const review = document.createElement("p");
      review.className = "data-review";
      review.textContent = activity.review_message || "本頁含多個活動，請至官方頁確認對應的登錄時間。";
      cardBody.append(review);
    }
    if (!(activity.reward_tiers || []).length) return;
    const table = document.createElement("table");
    table.className = "reward-tiers";
    table.innerHTML = "<caption>分階回饋門檻</caption><thead><tr><th>消費門檻</th><th>回饋</th><th>分期加碼</th><th>名額</th></tr></thead>";
    const body = document.createElement("tbody");
    activity.reward_tiers.forEach((tier) => {
      const row = document.createElement("tr");
      [
        `NT$${Number(tier.spend_amount_twd).toLocaleString("zh-TW")}`,
        `NT$${Number(tier.reward_amount_twd).toLocaleString("zh-TW")}`,
        `NT$${Number(tier.installment_reward_amount_twd).toLocaleString("zh-TW")}`,
        `${Number(tier.quota).toLocaleString("zh-TW")} 名`
      ].forEach((value) => {
        const cell = document.createElement("td");
        cell.textContent = value;
        row.append(cell);
      });
      body.append(row);
    });
    table.append(body);
    cardBody.append(table);
  }

  function renderActivity(activity) {
    const node = el.activityTemplate.content.cloneNode(true);
    const card = node.querySelector(".activity-card");
    card.dataset.bank = activity.bank_id;
    card.dataset.offerId = activity.id;
    node.querySelector(".bank-badge strong").textContent = activity.bank_name;
    const badgeBox = node.querySelector(".status-badges");
    if (activity.verification?.title === "listing_only") badgeBox.append("清單名稱待核對 ");
    const verified = timeState.hasFieldEvidence(activity);
    (verified ? statusBadges(activity) : [["歷史清單", "is-review"]]).forEach(([text, className]) => {
      const badge = document.createElement("span");
      badge.className = `status-badge ${className}`;
      badge.textContent = text;
      badgeBox.append(badge);
    });
    const merchant = node.querySelector(".merchant-name");
    merchant.hidden = !activity.merchant || activity.title.includes(activity.merchant);
    merchant.textContent = activity.merchant;
    node.querySelector(".card-body h3").textContent = activity.title;
    const summary = node.querySelector(".summary");
    summary.hidden = !verified || !activity.summary || activity.summary === activity.title;
    summary.textContent = summary.hidden ? "" : activity.summary;
    const official = node.querySelector(".official-link");
    official.href = activity.verification?.external_detail_url || activity.source_url;
    if (activity.verification?.external_detail_url) official.textContent = `${activity.verification.external_detail_label || "Mastercard 官方明細"} ↗`;
    if (!verified) {
      node.querySelector(".meta-list").hidden = true;
      node.querySelector(".registration-box").hidden = true;
      node.querySelector(".activity-google").hidden = true;
      node.querySelector(".activity-ics").hidden = true;
      appendTermsDetails(node.querySelector(".card-body"), activity);
      return node;
    }
    if (activity.verification?.version === 2) {
      const freshness = document.createElement("p");
      freshness.className = "data-review";
      const checked = parseDate(activity.verification.detail_checked_at);
      const coverage = activity.verification.detail_text_coverage;
      const label = ["image_only", "listing_only"].includes(coverage) ? "來源頁最後讀取" : "條款最後讀取";
      freshness.textContent = checked ? `${label}：${dateTimeFmt.format(checked)}` : `${label}時間未確認`;
      if (coverage === "image_only") freshness.textContent += " · 圖片條款尚未辨識";
      if (coverage === "listing_only") freshness.textContent += " · 僅有清單資訊，明細未驗證";
      if (coverage === "ocr_reviewed") freshness.textContent += " · 圖片文字已辨識，原圖及來源雜湊已保留";
      const threshold = 7 * DAY_MS;
      if (!checked || Date.now() - checked.getTime() > threshold) freshness.textContent += " · 資料可能過期，請查官網";
      node.querySelector(".card-body").append(freshness);
    }
    node.querySelector(".activity-period").textContent = formatPeriod(activity);
    node.querySelector(".reward-value").textContent = rewardLabel(activity);

    const registrationBox = node.querySelector(".registration-box");
    if (!activity.registration_required) {
      registrationBox.hidden = true;
      if (activity.verification?.registration_requirement === "unknown") {
        const note = document.createElement("p");
        note.className = "data-review";
        note.textContent = "是否需要登錄、登錄時間待核對";
        registrationBox.before(note);
      }
    } else {
      const registrationLink = node.querySelector(".registration-link");
      registrationLink.href = activity.registration_url || activity.source_url;
      registrationLink.textContent = registrationLinkText(activity);
      appendPortalHint(registrationBox, activity);
      appendTimingContracts(registrationBox, activity);
      const windowsBox = node.querySelector(".registration-windows");
      const windows = relevantWindows(activity);
      windows.forEach((window) => {
        const item = document.createElement("div");
        item.className = "registration-window";
        const text = document.createElement("p");
        const start = parseDate(window.start);
        const end = parseDate(window.end, true);
        const dateOnly = window.precision === "date";
        const sameDay = end && taipeiDateKey(start) === taipeiDateKey(end);
        const deadline = isDeadline(window);
        const timing = deadline ? `登錄截止 · ${windowStatus(window)}` : dateOnly
          ? (end && !sameDay ? `至 ${shortDateFmt.format(end)}（時間未確認）` : "（時間未確認）")
          : (!end
            ? "起（截止時間未確認）"
            : `至 ${sameDay ? "" : shortDateFmt.format(end) + " "}${timeFmt.format(end)} · ${windowStatus(window)}`);
        const startLabel = dateOnly
          ? shortDateFmt.format(start)
          : `${shortDateFmt.format(start)} ${timeFmt.format(start)}`;
        text.innerHTML = `<strong>${startLabel}</strong><span>${timing}</span>`;
        const buttons = document.createElement("div");
        buttons.className = "registration-buttons";
        const config = calendarConfigForWindow(activity, window);
        const google = document.createElement("a");
        google.href = googleCalendarUrl(config);
        google.target = "_blank";
        google.rel = "noopener noreferrer";
        google.textContent = "G";
        google.title = "加入 Google Calendar";
        google.setAttribute("aria-label", `將「${activity.title}」登錄提醒加入 Google Calendar`);
        const ics = document.createElement("button");
        ics.type = "button";
        ics.textContent = dateOnly ? "日" : "10";
        ics.title = dateOnly ? "下載全天登錄期間 .ics（官方未提供時間）" : "下載含 10 分鐘提醒的 .ics";
        ics.setAttribute(
          "aria-label",
          dateOnly
            ? `下載「${activity.title}」全天登錄期間 ICS，官方未提供時間`
            : `下載「${activity.title}」含 10 分鐘提醒的 ICS`
        );
        setIcsButton(ics, config);
        buttons.append(google, ics);
        item.append(text, buttons);
        windowsBox.append(item);
      });
      if (!windows.length) {
        const review = node.querySelector(".registration-review");
        review.textContent = activity.review_message
          || "官方註明需登錄，但尚未取得可確認的登錄時點；請先查看原始活動頁。";
        review.hidden = false;
      }
    }

    const cardBody = node.querySelector(".card-body");
    appendReviewAndTiers(cardBody, activity);
    appendTermsDetails(cardBody, activity);

    if (timeState.canExportSpendPeriod(activity)) {
      const activityConfig = calendarConfigForActivity(activity);
      node.querySelector(".activity-google").href = googleCalendarUrl(activityConfig);
      setIcsButton(node.querySelector(".activity-ics"), activityConfig);
    } else {
      node.querySelector(".activity-google").hidden = true;
      node.querySelector(".activity-ics").hidden = true;
    }
    return node;
  }

  function activityHasRegistrationOn(activity, dateKey) {
    return timeState.registrationEventsOn(activity, dateKey).length > 0;
  }

  function daysUntil(value) {
    const today = parseDate(taipeiDateKey());
    const date = parseDate(value, true);
    return date ? Math.floor((date - today) / DAY_MS) : Number.POSITIVE_INFINITY;
  }

  function matchesQuickFilter(activity) {
    if (state.filter === "all") return true;
    const today = taipeiDateKey();
    const tomorrow = addDays(today, 1);
    switch (state.filter) {
      case "priority": return activity.featured && (activity.lifecycle !== "ended" || activity.registration_relevant);
      case "today": return activityHasRegistrationOn(activity, today);
      case "tomorrow": return activityHasRegistrationOn(activity, tomorrow);
      case "review": return activity.needs_review;
      case "registration": return activity.registration_required && activity.registration_relevant;
      case "open-now": return timeState.hasOpenPeriod(activity);
      case "deadline": return timeState.registrationEventsOn(activity, today).some(isDeadline);
      case "post-spend": return activity.verification?.spend_period === "supported" && activity.lifecycle === "ended" && activity.registration_relevant;
      case "high-return": return activity.high_return && activity.lifecycle !== "ended";
      case "upcoming": return activity.lifecycle === "upcoming";
      case "ending": return activity.lifecycle === "active" && daysUntil(activity.end_date) <= 7;
      case "all": return true;
      default: return true;
    }
  }

  function registrationSortValue(activity) {
    const now = Date.now();
    const upcoming = timeState.supportedWindows(activity)
      .map((item) => parseDate(item.start).getTime())
      .filter((value) => value >= now)
      .sort((a, b) => a - b);
    return upcoming[0] ?? Number.POSITIVE_INFINITY;
  }

  function sortActivities(values) {
    const sorted = [...values];
    if (!state.verifiedRelease) return sorted;
    sorted.sort((a, b) => {
      if (state.sort === "registration") return registrationSortValue(a) - registrationSortValue(b);
      if (state.sort === "ending") return (parseDate(a.end_date, true)?.getTime() ?? Infinity) - (parseDate(b.end_date, true)?.getTime() ?? Infinity);
      if (["reward-percent", "reward-amount"].includes(state.sort)) {
        const field = state.sort === "reward-percent" ? "max_reward_percent" : "max_reward_amount_twd";
        const aValue = a[field] ?? -1;
        const bValue = b[field] ?? -1;
        return bValue - aValue;
      }
      const aScore = (a.registration_required ? 4 : 0) + (a.high_return ? 2 : 0) + (a.lifecycle === "upcoming" ? 1 : 0);
      const bScore = (b.registration_required ? 4 : 0) + (b.high_return ? 2 : 0) + (b.lifecycle === "upcoming" ? 1 : 0);
      return bScore - aScore || registrationSortValue(a) - registrationSortValue(b);
    });
    return sorted;
  }

  function renderActivities() {
    const query = state.query.toLocaleLowerCase("zh-Hant");
    const values = sortActivities(state.activities.filter((activity) => {
      if (!matchesQuickFilter(activity)) return false;
      if (state.bank && activity.bank_id !== state.bank) return false;
      if (state.category && !activity.categories.includes(state.category)) return false;
      if (query) {
        const haystack = [activity.bank_name, activity.title, activity.merchant, activity.summary, ...activity.tags]
          .join(" ").toLocaleLowerCase("zh-Hant");
        if (!haystack.includes(query)) return false;
      }
      return true;
    }));
    const page = catalogState.paginate(values, state.filter, state.page);
    if (state.page !== page.page) {
      state.page = page.page;
      syncUrl("replace");
    }
    el.activityList.replaceChildren();
    page.items.forEach((activity) => el.activityList.append(renderActivity(activity)));
    el.activityList.setAttribute("aria-busy", "false");
    el.resultCount.textContent = page.paginated
      ? `${values.length} 筆活動 · 第 ${page.page}/${page.pageCount} 頁`
      : `${values.length} 筆活動`;
    el.pagination.hidden = !page.paginated;
    el.pagePrevious.disabled = page.page <= 1;
    el.pageNext.disabled = page.page >= page.pageCount;
    el.pageStatus.textContent = `第 ${page.page} 頁，共 ${page.pageCount} 頁`;
    el.emptyState.hidden = values.length > 0;
  }

  function syncUrl(method = "push") {
    const url = `${window.location.pathname}${catalogState.search(state)}${window.location.hash}`;
    window.history[method === "replace" ? "replaceState" : "pushState"]({}, "", url);
  }

  function restoreStateFromUrl() {
    Object.assign(state, catalogState.read(window.location.search));
    if (state.data && !state.verifiedRelease) {
      state.filter = "all";
      state.sort = "recommended";
    }
  }

  function applyStateToControls() {
    el.searchInput.value = state.query;
    el.bankSelect.value = state.bank;
    el.categorySelect.value = state.category;
    el.sortSelect.value = state.sort;
    if (el.bankSelect.value !== state.bank) state.bank = "";
    if (el.categorySelect.value !== state.category) state.category = "";
    if (el.sortSelect.value !== state.sort) state.sort = "recommended";
    el.quickFilters.querySelectorAll("button").forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.filter === state.filter));
    });
  }

  function stateNeedsFullCatalog() {
    return !INDEX_FILTERS.has(state.filter);
  }

  async function loadFullCatalog() {
    if (state.catalogLoaded) return;
    if (state.catalogPromise) return state.catalogPromise;
    const files = Object.entries(state.data?.catalog?.bank_files || {});
    if (!files.length) {
      state.catalogLoaded = true;
      return;
    }
    state.catalogPromise = Promise.all(files.map(async ([bankId, reference]) => {
      const response = await fetch(resolveDataUrl(reference), { cache: "no-store" });
      if (!response.ok) throw new Error(`HTTP ${response.status}: ${reference}`);
      const bank = await response.json();
      if (bank.generated_at !== state.data.generated_at || bank.schema_version !== state.data.schema_version) throw new Error("銀行資料版本不符");
      if (bank.bank_id !== bankId || !Array.isArray(bank.activities) || bank.activity_count !== bank.activities.length
          || bank.activities.some((activity) => activity.bank_id !== bankId)) throw new Error("銀行目錄不完整");
      return bank;
    })).then((banks) => {
      const activities = banks.flatMap((bank) => bank.activities || []);
      if (activities.length !== state.data.catalog.activity_count || new Set(activities.map((item) => item.id)).size !== activities.length) throw new Error("活動筆數不符");
      state.activities = activities.map((activity) => (
        timeState.deriveActivity(activity, state.data.thresholds)
      ));
      state.catalogLoaded = true;
      state.catalogPromise = null;
      updateDerivedSummary();
    }).catch((error) => {
      state.catalogPromise = null;
      throw error;
    });
    return state.catalogPromise;
  }

  async function ensureCatalogForState() {
    if (!stateNeedsFullCatalog()) return;
    el.activityList.setAttribute("aria-busy", "true");
    el.resultCount.textContent = "正在載入完整活動目錄…";
    await loadFullCatalog();
  }

  async function commitCatalogState({ scroll = false } = {}) {
    syncUrl("push");
    try {
      await ensureCatalogForState();
      renderActivities();
    } catch (error) {
      el.activityList.setAttribute("aria-busy", "false");
      el.activityList.replaceChildren();
      el.emptyState.hidden = true;
      el.pagination.hidden = true;
      el.resultCount.textContent = "完整活動目錄載入失敗，請重試";
      const retry = document.createElement("button");
      retry.className = "ghost-button";
      retry.textContent = "重新載入目錄";
      retry.addEventListener("click", () => commitCatalogState());
      el.activityList.append(retry);
      console.error(error);
    }
    if (scroll) document.querySelector("#catalog-title").scrollIntoView({ block: "start" });
  }

  function populateFilters() {
    const banks = (state.data.sources || []).map((item) => [item.id, item.bank_name]);
    banks.forEach(([id, name]) => el.bankSelect.add(new Option(name, id)));
    const categories = state.data.catalog?.categories
      || [...new Set(state.activities.flatMap((item) => item.categories))].sort();
    categories.forEach((name) => el.categorySelect.add(new Option(name, name)));
  }

  function renderHealth() {
    const health = state.data.source_health;
    const summary = sourceHealthState.deriveSourceHealth(state.data);
    el.sourceDot.className = `source-dot ${summary.allComplete ? "is-ok" : summary.anyFailed ? "is-error" : ""}`;
    const published = parseDate(summary.websiteUpdatedAt);
    const stale = !published || Date.now() - published.getTime() > 7 * DAY_MS;
    el.updateLabel.textContent = stale ? "資料已超過一週，請查官方最新公告" : summary.allComplete ? "來源讀取完成，條件請依個別方案" : "部分來源尚未完成核對";
    const websiteDate = parseDate(summary.websiteUpdatedAt);
    el.websiteUpdateLabel.textContent = `網站更新：${websiteDate ? dateTimeFmt.format(websiteDate) : "時間不明"}`;
    el.partialUpdateLabel.hidden = summary.incomplete.length === 0;
    el.partialUpdateLabel.textContent = summary.incomplete.length
      ? `部分來源更新：${summary.incomplete.map((item) => {
        const date = parseDate(item.lastUpdatedAt);
        return `${item.bankName}（最後更新 ${date ? dateTimeFmt.format(date) : "時間不明"}）`;
      }).join("、")}`
      : "";
    el.sourceHealthList.replaceChildren();
    health.forEach((item) => {
      const li = document.createElement("li");
      const dot = document.createElement("span");
      dot.className = `health-indicator is-${item.status}`;
      const name = document.createElement("strong");
      const entry = state.data.sources.find((source) => source.id === item.id)?.source_entry_url;
      if (entry) {
        const bankLink = document.createElement("a");
        bankLink.href = entry;
        bankLink.target = "_blank";
        bankLink.rel = "noopener noreferrer";
        bankLink.textContent = `${item.bank_name} ↗`;
        name.append(bankLink);
      } else {
        name.textContent = item.bank_name;
      }
      const status = document.createElement("span");
      const sourceStatus = item.status === "complete" ? "來源讀取完成" : item.status === "partial" ? "部分可讀，未完整核對" : "讀取失敗，沿用內容需覆核";
      const sourceUpdatedAt = item.checked_at;
      const sourceUpdatedDate = parseDate(sourceUpdatedAt);
      const sourceUpdateText = sourceUpdatedDate
        ? ` · 清單檢查 ${dateTimeFmt.format(sourceUpdatedDate)}`
        : (item.status === "complete" ? "" : " · 最後更新時間不明");
      const registrationCoverage = state.verifiedRelease ? ` · ${sourceHealthState.registrationCoverageText(item)}` : "";
      const validation = (state.data.bank_validation || []).find((row) => row.bank_id === item.id);
      const validationText = validation ? ` · 有回饋原文依據 ${validation.supported_reward_offers} 筆 · ${validation.review_offers} 筆需覆核` : "";
      status.textContent = `${sourceStatus} · ${item.activity_count} 筆${registrationCoverage}${sourceUpdateText}${validationText}`;
      li.append(dot, name, status);
      el.sourceHealthList.append(li);
    });
    if (state.data.alerts.length) {
      el.alertsPanel.hidden = false;
      el.alertsPanel.textContent = state.data.alerts.map((item) => `${item.bank_name}：${item.message}`).join(" ");
    }
  }

  function setQuickFilter(filter, { push = true } = {}) {
    state.filter = filter;
    state.page = 1;
    el.quickFilters.querySelectorAll("button").forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.filter === filter));
    });
    if (push) commitCatalogState();
    else renderActivities();
  }

  function clearAllFilters() {
    state.query = "";
    state.bank = "";
    state.category = "";
    state.sort = "recommended";
    state.page = 1;
    el.searchInput.value = "";
    el.bankSelect.value = "";
    el.categorySelect.value = "";
    el.sortSelect.value = "recommended";
    state.filter = "all";
    applyStateToControls();
    commitCatalogState();
  }

  function bindEvents() {
    let searchTimer = 0;
    el.quickFilters.addEventListener("click", (event) => {
      const button = event.target.closest("button[data-filter]");
      if (button) setQuickFilter(button.dataset.filter);
    });
    el.searchInput.addEventListener("input", () => {
      window.clearTimeout(searchTimer);
      searchTimer = window.setTimeout(() => {
        state.query = el.searchInput.value.trim();
        state.page = 1;
        commitCatalogState();
      }, 150);
    });
    el.bankSelect.addEventListener("change", () => {
      state.bank = el.bankSelect.value;
      state.page = 1;
      commitCatalogState();
    });
    el.categorySelect.addEventListener("change", () => {
      state.category = el.categorySelect.value;
      state.page = 1;
      commitCatalogState();
    });
    el.sortSelect.addEventListener("change", () => {
      state.sort = el.sortSelect.value;
      state.page = 1;
      commitCatalogState();
    });
    el.pagePrevious.addEventListener("click", () => {
      state.page -= 1;
      commitCatalogState({ scroll: true });
    });
    el.pageNext.addEventListener("click", () => {
      state.page += 1;
      commitCatalogState({ scroll: true });
    });
    el.clearFilters.forEach((button) => button.addEventListener("click", clearAllFilters));
    document.querySelectorAll("[data-jump-filter]").forEach((button) => {
      button.addEventListener("click", () => {
        setQuickFilter(button.dataset.jumpFilter);
        document.querySelector("#catalog-title").scrollIntoView({ behavior: "smooth", block: "start" });
      });
    });
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) refreshDateSensitiveViews();
    });
    window.addEventListener("popstate", async () => {
      restoreStateFromUrl();
      applyStateToControls();
      try {
        await ensureCatalogForState();
        renderActivities();
      } catch (error) {
        console.error(error);
      }
    });
  }

  async function init() {
    restoreStateFromUrl();
    bindEvents();
    try {
      let release = null;
      const releaseResponse = await fetch("./data/release.json", { cache: "no-store" });
      if (releaseResponse.ok) {
        release = await releaseResponse.json();
        if (release.schema_version !== 2 || !/^[a-f0-9]{20}$/.test(release.release_id)
            || release.index !== `releases/${release.release_id}/promotions.json` || !release.generated_at) throw new Error("無效的資料版本");
        DATA_URL = `./data/${release.index}`;
      } else if (releaseResponse.status !== 404) {
        throw new Error(`Release HTTP ${releaseResponse.status}`);
      }
      const response = await fetch(DATA_URL, { cache: "no-store" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      state.data = await response.json();
      state.verifiedRelease = state.data.data_model === "evidence_bound_offers_v2";
      if (Boolean(release) !== state.verifiedRelease || (release && state.data.generated_at !== release.generated_at)) throw new Error("資料發布版本不符");
      restoreStateFromUrl();
      document.querySelectorAll("[data-verified-only]").forEach((node) => { node.hidden = !state.verifiedRelease; });
      if (!state.verifiedRelease) {
        el.quickFilters.hidden = true;
        el.sortSelect.closest("label").hidden = true;
        const notice = document.querySelector("#catalog-notice");
        notice.hidden = false;
        const date = parseDate(state.data.generated_at);
        notice.textContent = `這份歷史清單整理於${date ? shortDateFmt.format(date) : "未知日期"}，收錄當時的活動名稱與條款。消費期間、登錄時點及回饋尚待核對，請從各卡片的官方頁面確認最新優惠。`;
      }
      state.activities = state.data.activities.map((activity) => (
        timeState.deriveActivity(activity, state.data.thresholds)
      ));
      updateDerivedSummary();
      el.thresholdNote.textContent = state.verifiedRelease
        ? `高回饋：回饋率 ≥ ${state.data.thresholds.percent_at_least}% 或單筆／每期最高回饋 ≥ NT$${Number(state.data.thresholds.amount_twd_at_least).toLocaleString("zh-TW")}`
        : "歷史清單 · 可查詢官方活動頁與當次擷取的條款";
      populateFilters();
      applyStateToControls();
      renderAgenda();
      renderHealth();
      await ensureCatalogForState();
      renderActivities();
      syncUrl("replace");
      window.setInterval(refreshDateSensitiveViews, 60000);
    } catch (error) {
      el.sourceDot.classList.add("is-error");
      el.updateLabel.textContent = "資料載入失敗";
      el.websiteUpdateLabel.textContent = "網站更新：無法取得";
      el.partialUpdateLabel.hidden = true;
      document.querySelectorAll("[data-verified-only]").forEach((node) => { node.hidden = true; });
      el.activityList.setAttribute("aria-busy", "false");
      el.resultCount.textContent = "無法讀取資料";
      el.activityList.replaceChildren();
      const message = document.createElement("p");
      message.className = "empty-state";
      message.textContent = "目前無法載入活動資料，請稍後重新整理。";
      el.activityList.append(message);
      console.error(error);
    }
  }

  init();
})();
