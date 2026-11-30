(function attachTimeState(root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.CardPromotionTime = api;
}(typeof globalThis === "object" ? globalThis : this, () => {
  "use strict";

  const taipeiDay = new Intl.DateTimeFormat("en-CA", {
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      timeZone: "Asia/Taipei"
    });

  function taipeiDateKey(date = new Date()) {
    return taipeiDay.format(date);
  }

  function parseDate(value, endOfDay = false) {
    if (typeof value !== "string" || !value) return null;
    const dateOnly = /^\d{4}-\d{2}-\d{2}$/.test(value);
    if (!dateOnly && !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})$/.test(value)) return null;
    const result = new Date(dateOnly ? `${value}T${endOfDay ? "23:59:59.999" : "00:00:00"}+08:00` : value);
    if (!Number.isFinite(result.getTime())) return null;
    return dateOnly && taipeiDateKey(result) !== value ? null : result;
  }

  function hasFieldEvidence(activity) {
    return activity.verification?.version === 2;
  }

  function lifecycleFor(activity, now = new Date()) {
    if (!hasFieldEvidence(activity)) return "unknown";
    if (["ended_by_official", "cancelled"].includes(activity.official_status)) return "ended";
    if (activity.verification.spend_period === "unknown" || activity.verification.period_kind === "service") return "unknown";
    const today = taipeiDateKey(now);
    if (activity.end_date && activity.end_date < today) return "ended";
    if (activity.start_date && activity.start_date > today) return "upcoming";
    return activity.start_date && activity.end_date ? "active" : "unknown";
  }

  function canExportSpendPeriod(activity) {
    return hasFieldEvidence(activity) && activity.verification.spend_period === "supported"
      && !["ended_by_official", "cancelled"].includes(activity.official_status)
      && Boolean(parseDate(activity.start_date) && parseDate(activity.end_date))
      && activity.start_date <= activity.end_date && (activity.activity_periods || []).length <= 1;
  }

  function highReturnFor(activity, thresholds) {
    if (!hasFieldEvidence(activity) || activity.verification.reward !== "supported") return false;
    const percent = Number(thresholds?.percent_at_least ?? 10);
    const amount = Number(thresholds?.amount_twd_at_least ?? 500);
    return (
      (activity.max_reward_percent != null && Number(activity.max_reward_percent) >= percent
        && !(activity.verification.reward_rate_unit === "points" && !activity.verification.point_value_confirmed))
      || (activity.max_reward_amount_twd != null && Number(activity.max_reward_amount_twd) >= amount)
    );
  }

  function deriveActivity(activity, thresholds, now = new Date()) {
    const highReturn = highReturnFor(activity, thresholds);
    return {
      ...activity,
      lifecycle: lifecycleFor(activity, now),
      registration_relevant: registrationRelevant(activity, now),
      high_return: highReturn,
      featured: hasFieldEvidence(activity) && Boolean(activity.featured || activity.registration_required || highReturn)
    };
  }

  function supportedWindows(activity) {
    if (!hasFieldEvidence(activity) || ["ended_by_official", "cancelled", "registration_closed"].includes(activity.official_status)) return [];
    return (activity.registration_windows || []).filter((item) => item.verification === "supported"
      && Boolean(parseDate(item.start)) && (!item.end || Boolean(parseDate(item.end))));
  }

  function isDeadline(item) {
    return item.kind === "deadline" || String(item.label).includes("截止") && !item.kind;
  }

  function registrationEventsOn(activity, dateKey) {
    const events = new Map();
    const add = (window) => {
      if (taipeiDateKey(parseDate(window.start)) === dateKey) events.set(`${window.kind}|${window.start}`, window);
    };
    for (const window of supportedWindows(activity)) {
      add(window);
      if (!isDeadline(window) && window.end) {
        add({...window, start: window.end, end: null, kind: "deadline", label: "登錄截止"});
      }
    }
    return [...events.values()];
  }

  function registrationRelevant(activity, now = new Date()) {
    if (!hasFieldEvidence(activity) || ["ended_by_official", "cancelled", "registration_closed"].includes(activity.official_status)) return false;
    const windows = supportedWindows(activity);
    if (windows.some((item) => parseDate(item.end || item.start, item.precision === "date") >= now)) return true;
    // A single open-ended launch does not supply a deadline. The offer may
    // still require registration, but only the bank can confirm availability.
    const onlyClosed = windows.length && windows.every((item) => item.end || isDeadline(item));
    return !onlyClosed && activity.verification.registration_requirement === "required"
      && activity.verification.spend_period === "supported" && Boolean(activity.end_date && activity.end_date >= taipeiDateKey(now));
  }

  function registrationState(item, now = new Date()) {
    const start = parseDate(item.start);
    const end = parseDate(item.end, true);
    const today = taipeiDateKey(now);
    if (item.precision === "date") {
      if (isDeadline(item)) return item.start < today ? "已截止" : "截止日期，時間未確認";
      if (end && end < now) return "已結束";
      return "時間未確認";
    }
    if (isDeadline(item)) return start <= now ? "已截止" : "即將截止";
    if (end && end < now) return "已結束";
    if (start <= now) return end ? "登錄期間內，名額請查官網" : "已到開放時間，截止與名額請查官網";
    return "即將開放";
  }

  function hasOpenPeriod(activity, now = new Date()) {
    return supportedWindows(activity).some((item) => !isDeadline(item) && item.end
      && item.precision === "datetime" && parseDate(item.start) <= now && parseDate(item.end) >= now);
  }

  function clockKey(activities, now = new Date()) {
    return taipeiDateKey(now) + activities.flatMap((activity) => supportedWindows(activity)
      .map((window) => registrationState(window, now))).join("|");
  }

  const registrationTimingLabels = {
    register_before_spend: "先登錄再消費；登錄前消費可能不適用優惠",
    retroactive_ok: "可先消費再登錄；仍須在官方截止前完成",
    registration_closes_early: "登錄早於活動結束截止；不要等到活動最後一天",
    per_period_reregister: "每期需重新登錄；前一期成功不代表本期已完成",
    unknown: "登錄與消費先後未確認；請查看官方條款"
  };

  function registrationTimingMessages(contracts) {
    const values = Array.isArray(contracts) && contracts.length ? contracts : ["unknown"];
    return [...new Set(values)]
      .map((value) => registrationTimingLabels[value])
      .filter(Boolean);
  }

  return {
    canExportSpendPeriod,
    deriveActivity,
    hasFieldEvidence,
    parseDate,
    registrationEventsOn,
    isDeadline,
    highReturnFor,
    lifecycleFor,
    registrationTimingMessages,
    registrationRelevant,
    supportedWindows,
    registrationState,
    hasOpenPeriod,
    clockKey,
    taipeiDateKey
  };
}));
