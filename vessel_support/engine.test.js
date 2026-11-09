/*
 * engine.js 노드 테스트. 설치 없이 `node --test vessel_support/engine.test.js`로 실행.
 * node:test/node:assert는 Node 18+ 내장이라 추가 설치가 필요 없다.
 * 1단계 산출물(data/ph_table_thr10.json)과 독립적으로, 작은 fixture 표로 엔진 로직만 검증한다.
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const engine = require("./engine.js");

// 테스트용 고정 조회표(config.js/data와 독립). ws<10이면 즉시출발, [10,12)/[12,14) 두 행만 둔다.
const FIXTURE_TABLE = {
  thr: 10,
  rows: [
    { ws_lo: 10, ws_hi: 12, H: {
      "1": { n: 100, p_mean_mono: 0.2 }, "2": { n: 100, p_mean_mono: 0.4 },
      "3": { n: 100, p_mean_mono: 0.5 }, "4": { n: 100, p_mean_mono: 0.6 },
      "6": { n: 100, p_mean_mono: 0.8 } } },
    { ws_lo: 12, ws_hi: 14, H: {
      "1": { n: 100, p_mean_mono: 0.05 }, "2": { n: 100, p_mean_mono: 0.1 },
      "3": { n: 100, p_mean_mono: 0.15 }, "4": { n: 100, p_mean_mono: 0.2 },
      "6": { n: 100, p_mean_mono: 0.3 } } },
  ],
};

const BASE_CONFIG = {
  droneMaxPayloadKg: 5,
  boatCostRatio: 1.5,
  tugPrepFraction: 0.3,
  tugConnectFraction: 0.5,
  boatConnectFraction: 0.5,
  windThreshold: 10,
  sensitivity: { pFixDelta: 0.1, costRatioPct: 0.5, windDelta: 2 },
};

function baseInputs(overrides) {
  return Object.assign({
    emergency: false,
    partWeightKg: 2,
    onboardRepairPossible: true,
    droneApprovalZoneOk: true,
    tugAvailabilityKnown: true,
    pFix: 0.8,
    currentWindSpeed: 11,
    hMaxHours: 6,
    droneTimeHours: 1,
    boatTimeHours: 4,
    tugTimeHours: 10,
    tugToDroneCostRatio: 3,
    trafficImpactRange: 1,
    phTable: FIXTURE_TABLE,
    config: BASE_CONFIG,
  }, overrides);
}

function plansById(plans) {
  const map = {};
  plans.forEach((p) => { map[p.id] = p; });
  return map;
}

test("1) 비상상태 -> 전체 비교 중단 + 비상 대응 표시", () => {
  const result = engine.evaluate(baseInputs({ emergency: true }));
  assert.equal(result.emergency, true);
  assert.equal(result.plans.length, 0);
  assert.equal(result.winner, null);
  assert.ok(result.reasonLines.some((l) => l.includes("비상")));
});

test("2) 부품 무게 초과 -> 드론/병행만 제외, 보트/예인 유지", () => {
  const result = engine.evaluate(baseInputs({ partWeightKg: 999 }));
  const p = plansById(result.plans);
  assert.equal(p.drone_first.excluded, true);
  assert.equal(p.drone_tug.excluded, true);
  assert.equal(p.boat_team.excluded, false);
  assert.equal(p.tug.excluded, false);
  assert.match(p.drone_first.reason, /무게/);
});

test("3) 드론 승인구역 밖/접근 제한 -> 드론/병행 제외", () => {
  const result = engine.evaluate(baseInputs({ droneApprovalZoneOk: false }));
  const p = plansById(result.plans);
  assert.equal(p.drone_first.excluded, true);
  assert.equal(p.drone_tug.excluded, true);
  assert.equal(p.boat_team.excluded, false);
  assert.equal(p.tug.excluded, false);
});

test("4) 예인 가용성 미확인 -> 예인/병행 제외", () => {
  const result = engine.evaluate(baseInputs({ tugAvailabilityKnown: false }));
  const p = plansById(result.plans);
  assert.equal(p.tug.excluded, true);
  assert.equal(p.drone_tug.excluded, true);
  assert.equal(p.drone_first.excluded, false);
  assert.equal(p.boat_team.excluded, false);
});

test("4b) 선내 정비 불가 -> 드론/병행 제외(보트/예인 유지)", () => {
  const result = engine.evaluate(baseInputs({ onboardRepairPossible: false }));
  const p = plansById(result.plans);
  assert.equal(p.drone_first.excluded, true);
  assert.equal(p.drone_tug.excluded, true);
  assert.match(p.drone_first.reason, /선내 정비 불가/);
  assert.equal(p.boat_team.excluded, false);
  assert.equal(p.tug.excluded, false);
});

test("5) 병행 계획: 겹치는 시간 비합산(max 규칙)", () => {
  const config = Object.assign({}, BASE_CONFIG, { tugPrepFraction: 0.3 });
  // tugTimeHours=10 -> prep=3, postPrep=7
  const inputsA = baseInputs({ config, pFix: 0, droneTimeHours: 1, tugTimeHours: 10 });
  const wmA = { pSuccess: 1, eWait: 0 }; // tFailB = eWait+droneTimeHours = 1 < prep(3)
  const planA = engine.planDroneTug(inputsA, wmA);
  // overlapBase=max(1,3)=3 -> recover=3+7=10, 단순합(3+1+7=11)보다 작아야 함
  assert.equal(planA.selfRecoveryHours, 10);
  assert.ok(planA.selfRecoveryHours < 3 + 1 + 7);

  const inputsB = baseInputs({ config, pFix: 0, droneTimeHours: 5, tugTimeHours: 10 });
  const wmB = { pSuccess: 1, eWait: 0 }; // tFailB = 5 > prep(3)
  const planB = engine.planDroneTug(inputsB, wmB);
  // overlapBase=max(5,3)=5 -> recover=5+7=12, 단순합(3+5+7=15)보다 작아야 함
  assert.equal(planB.selfRecoveryHours, 12);
  assert.ok(planB.selfRecoveryHours < 3 + 5 + 7);
});

test("6) H_max 보간 경계: 그리드 중간값 보간 + 초과 시 대체수단 비중 증가", () => {
  const row = FIXTURE_TABLE.rows[0]; // [10,12), H2=0.4, H3=0.5
  const points = engine.pOpenPoints(row);
  const pAt2_5 = engine.interpLinear(points, 2.5);
  assert.ok(Math.abs(pAt2_5 - 0.45) < 1e-9, `expected 0.45 got ${pAt2_5}`);

  // H_max=1을 [12,14) 행(H1=0.05)에 적용 -> pSuccess=0.05로 매우 작아 '못 열림' 분기가 지배적.
  const inputs = baseInputs({ currentWindSpeed: 13, hMaxHours: 1, boatTimeHours: 4, droneTimeHours: 1 });
  const wm = engine.waitModel(inputs);
  assert.ok(wm.pSuccess <= 0.05 + 1e-9);
  const plan = engine.planDroneFirst(inputs, wm);
  // '못 열림' 분기(prob~0.95)가 지배적이므로 자체복구시간은 hMaxHours+boatTimeHours(=5)에 가까워야 함.
  assert.ok(Math.abs(plan.selfRecoveryHours - (inputs.hMaxHours + inputs.boatTimeHours)) < 0.5);
});

test("7) 보정 후에도 p_h 값이 [0,1] 범위를 벗어나지 않음(음수 없음)", () => {
  const row = FIXTURE_TABLE.rows[0];
  const points = engine.pOpenPoints(row);
  [-5, -0.001, 0, 3.3, 6, 100].forEach((h) => {
    const p = engine.interpLinear(points, h);
    assert.ok(p >= 0 && p <= 1, `h=${h} p=${p} out of range`);
  });
});

test("9) sensitivityCheck: uncertain이면 flippedBy가 비어있지 않음", () => {
  const inputs = baseInputs({ currentWindSpeed: 11, pFix: 0.6 });
  const result = engine.evaluate(inputs);
  if (result.uncertain) {
    assert.ok(result.flippedBy.length > 0);
    assert.ok(result.flippedBy.every((f) => typeof f.label === "string"));
  } else {
    assert.equal(result.flippedBy.length, 0);
  }
});

test("8) 상황 프리셋 A(드론 승) != 프리셋 B(보트 승)", () => {
  const presetA = baseInputs({
    currentWindSpeed: 9, pFix: 0.95, droneTimeHours: 0.5, boatTimeHours: 5, tugToDroneCostRatio: 4,
  });
  const presetB = baseInputs({
    currentWindSpeed: 13, hMaxHours: 1, pFix: 0.2, droneTimeHours: 2, boatTimeHours: 1.5, tugToDroneCostRatio: 6,
  });
  const resultA = engine.evaluate(presetA);
  const resultB = engine.evaluate(presetB);
  assert.equal(resultA.winner.id, "drone_first");
  assert.equal(resultB.winner.id, "boat_team");
  assert.notEqual(resultA.winner.id, resultB.winner.id);
});
