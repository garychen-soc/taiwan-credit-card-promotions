const test = require("node:test");
const assert = require("node:assert/strict");
const {
  deriveActivity,
  lifecycleFor,
  registrationTimingMessages,
  registrationRelevant,
  supportedWindows,
  registrationState,
  clockKey
} = require("../docs/assets/time-state.js");

test("late registration survives spending end while quarantined reminders stay hidden", () => {
  const activity = { start_date: "2026-11-10", end_date: "2026-11-11", registration_required: true,
    verification: {version: 2}, registration_windows: [
      {start: "2026-11-17T15:00:00+08:00", verification: "supported", precision: "datetime"},
      {start: "2026-11-18T15:00:00+08:00", verification: "needs_review", precision: "datetime"}
    ]};
  assert.equal(lifecycleFor(activity, new Date("2026-11-14T12:00:00+08:00")), "ended");
  assert.equal(registrationRelevant(activity, new Date("2026-11-14T12:00:00+08:00")), true);
  assert.equal(supportedWindows(activity).length, 1);
  assert.equal(registrationRelevant({...activity, official_status: "cancelled"}), false);
});

test("the view changes across a same-day deadline and midnight", () => {
  const activity = {verification:{version:2}, registration_windows: [{verification:"supported", start: "2026-11-17T15:00:00+08:00", label:"登錄截止", precision:"datetime", kind:"deadline"}]};
  const before = new Date("2026-11-17T14:59:00+08:00");
  const after = new Date("2026-11-17T15:01:00+08:00");
  assert.equal(registrationState(activity.registration_windows[0], before), "即將截止");
  assert.equal(registrationState(activity.registration_windows[0], after), "已截止");
  assert.notEqual(clockKey([activity], before), clockKey([activity], after));
  assert.notEqual(clockKey([], new Date("2026-11-17T23:59:00+08:00")), clockKey([], new Date("2026-11-18T00:00:00+08:00")));
});

test("a registration closure hides reminders while registered cardholders retain the spend period", () => {
  const activity = {verification:{version:2, spend_period:"supported"}, official_status: "registration_closed", start_date: "2026-11-01", end_date: "2026-12-31",
    registration_required: true, registration_windows: [{start: "2026-12-31T23:59:00+08:00", verification: "supported"}]};
  const now = new Date("2026-11-15T12:00:00+08:00");
  assert.equal(lifecycleFor(activity, now), "active");
  assert.equal(registrationRelevant(activity, now), false);
  assert.deepEqual(supportedWindows(activity), []);
});

test("lifecycle follows the current Taipei date instead of generated data", () => {
  const activity = { verification:{version:2, spend_period:"supported"}, start_date: "2026-08-03", end_date: "2026-08-10" };
  assert.equal(lifecycleFor(activity, new Date("2026-08-02T12:00:00+08:00")), "upcoming");
  assert.equal(lifecycleFor(activity, new Date("2026-08-04T12:00:00+08:00")), "active");
  assert.equal(lifecycleFor(activity, new Date("2026-08-11T00:00:00+08:00")), "ended");
});

test("high return is derived from artifact thresholds", () => {
  const activity = {
    start_date: "2026-08-01",
    end_date: "2026-08-31",
    verification: {version: 2, reward: "supported", spend_period: "supported"},
    max_reward_percent: 9,
    max_reward_amount_twd: 500,
    high_return: false,
    featured: false,
    registration_required: false
  };
  const derived = deriveActivity(
    activity,
    { percent_at_least: 10, amount_twd_at_least: 500 },
    new Date("2026-08-04T12:00:00+08:00")
  );
  assert.equal(derived.high_return, true);
  assert.equal(derived.featured, true);
  assert.equal(derived.lifecycle, "active");
});

test("unvalued point percentages do not rank as an equivalent cash return", () => {
  const item={max_reward_percent:10,max_reward_amount_twd:null,verification:{version:2,reward:"supported",reward_rate_unit:"points",point_value_confirmed:false}};
  assert.equal(deriveActivity(item, {}).high_return,false);
  assert.equal(deriveActivity({...item,verification:{...item.verification,point_value_confirmed:true}}, {}).high_return,true);
});

test("unconfirmed periods cannot expire or promote a guessed registration date", () => {
  const item={start_date:"2026-01-01",end_date:"2026-12-31",registration_required:true,
    verification:{version:2,spend_period:"unknown"},registration_windows:[]};
  assert.equal(lifecycleFor(item,new Date("2027-01-01T12:00:00+08:00")),"unknown");
  assert.equal(registrationRelevant(item,new Date("2026-11-15T12:00:00+08:00")),false);
  assert.equal(lifecycleFor({...item,official_status:"cancelled"}),"ended");
  assert.equal(registrationRelevant({...item,registration_windows:[{start:"2026-11-17T15:00:00+08:00",verification:"supported",precision:"datetime"}]},new Date("2026-11-15T12:00:00+08:00")),true);
});

test("registration timing contracts explain the user consequence", () => {
  assert.deepEqual(
    registrationTimingMessages(["register_before_spend", "per_period_reregister"]),
    [
    "先登錄再消費；登錄前消費可能不適用優惠",
      "每期需重新登錄；前一期成功不代表本期已完成"
    ]
  );
  assert.deepEqual(
    registrationTimingMessages([]),
    ["登錄與消費先後未確認；請查看官方條款"]
  );
});

test("historical catalog numbers cannot rank or trigger reminders", () => {
  const row = {max_reward_percent: 80, max_reward_amount_twd: 300000, start_date: "2026-01-01",
    end_date: "2026-12-31", registration_windows: [{start: "2026-11-30"}]};
  assert.equal(deriveActivity(row, {}).high_return, false);
  assert.equal(lifecycleFor(row), "unknown");
  assert.deepEqual(supportedWindows(row), []);
});
