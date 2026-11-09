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
  pBoatSuccess: 1.0,
  windThreshold: 10,
  waitCapCandidates: [0.5, 1, 2, 3, 4, 6],
  recommendTolerancePct: 0.05,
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

test("5) 병행 계획: 예인은 드론과 무관하게 처음부터 병행(겹치는 시간 비합산)", () => {
  // tugTimeHours=10, tugPrepFraction=0.3, tugConnectFraction=0.5 -> tugResolve=3+3.5=6.5, tugRecover=10
  const config = BASE_CONFIG;

  // (a) 드론 성공이 예인보다 빠름(droneTimeHours=2 < tugResolve=6.5): 해소=복구=드론 시간 그대로.
  const inputsA = baseInputs({ config, pFix: 1, droneTimeHours: 2, tugTimeHours: 10 });
  const planA = engine.planDroneTug(inputsA, { pSuccess: 1, eWait: 0 });
  assert.equal(planA.selfRecoveryHours, 2);
  assert.equal(planA.trafficResolveHours, 2);

  // (b) 드론 성공이 예인보다 느림(droneTimeHours=8 > tugResolve=6.5): 해소는 예인이 먼저 끝낸
  // 시점(6.5)을 쓰고, 자체복구는 그래도 드론이 고친 시점(8) 그대로 -- 둘을 더하지 않는다.
  const inputsB = baseInputs({ config, pFix: 1, droneTimeHours: 8, tugTimeHours: 10 });
  const planB = engine.planDroneTug(inputsB, { pSuccess: 1, eWait: 0 });
  assert.equal(planB.selfRecoveryHours, 8);
  assert.equal(planB.trafficResolveHours, 6.5);

  // (c) 드론이 실패(pFix=0)하면 예인 혼자 쓴 값(10/6.5) 그대로다. droneTimeHours를 아무리
  // 키워도(100) 그 시간이 예인 타임라인에 추가로 더해지지 않아야 한다(비합산의 핵심).
  const inputsC = baseInputs({ config, pFix: 0, droneTimeHours: 100, tugTimeHours: 10 });
  const planC = engine.planDroneTug(inputsC, { pSuccess: 1, eWait: 0 });
  assert.equal(planC.selfRecoveryHours, 10);
  assert.equal(planC.trafficResolveHours, 6.5);
});

test("6) 구간선형보간 + 대기 한도 최적화(후보 중 최소 해소, 허용 최대 대기 이하만, 0h 없음)", () => {
  const row = FIXTURE_TABLE.rows[0]; // [10,12), H2=0.4, H3=0.5
  const points = engine.pOpenPoints(row);
  const pAt2_5 = engine.interpLinear(points, 2.5);
  assert.ok(Math.abs(pAt2_5 - 0.45) < 1e-9, `expected 0.45 got ${pAt2_5}`);

  // (a) 허용 최대 대기=2 -> 후보 {0.5,1,2}만 평가해야 하고, 그중 기대 해소가 최소인 것을 고른다.
  const inputsA = baseInputs({ currentWindSpeed: 11, hMaxHours: 2, droneTimeHours: 1, boatTimeHours: 4 });
  const optA = engine.findOptimalWaitCap(inputsA);
  assert.ok([0.5, 1, 2].includes(optA.capHours), `candidate ${optA.capHours} out of allowed range`);
  const resolves = [0.5, 1, 2].map((h) => {
    const pSuccess = engine.pOpenAt(points, h, h);
    const eWait = engine.expectedWaitGivenSuccess(points, h, pSuccess);
    return { h, resolve: engine.droneFirstResolve(inputsA, pSuccess, eWait, h, inputsA.pFix) };
  });
  const minResolve = Math.min(...resolves.map((r) => r.resolve));
  const expectedBest = resolves.find((r) => Math.abs(r.resolve - minResolve) < 1e-9).h;
  assert.equal(optA.capHours, expectedBest);

  // (b) 허용 최대 대기를 낮추면(=1) 후보 2,3,4,6은 절대 선택되지 않는다.
  const inputsB = baseInputs({ currentWindSpeed: 11, hMaxHours: 1 });
  const optB = engine.findOptimalWaitCap(inputsB);
  assert.ok([0.5, 1].includes(optB.capHours));

  // (c) 0h는 후보 자체에 없다 -> capHours는 항상 0보다 크다(허용 최대 대기가 충분할 때).
  assert.ok(optA.capHours > 0);
  assert.ok(optB.capHours > 0);

  // (d) 허용 최대 대기가 최소 후보(0.5h)보다 작으면 대기 불가(= 즉시 보트와 동일)로 처리된다.
  const inputsNone = baseInputs({ currentWindSpeed: 11, hMaxHours: 0.3 });
  const optNone = engine.findOptimalWaitCap(inputsNone);
  assert.equal(optNone.capHours, 0);
  assert.equal(optNone.pSuccess, 0);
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

test("11) 병행의 최적 대기 한도는 드론 우선과 독립적으로 선택된다(풍속13, 보트8h)", () => {
  // 버그: planDroneTug가 드론 우선 기준(droneFirstResolve)으로 고른 대기한도를 재사용하고
  // 있었다. 드론 우선과 병행은 실패 분기의 귀결이 다르므로(보트 전환 vs 이미 병행 중인 예인)
  // 최적 대기한도도 다를 수 있어야 한다 - 이 상황에서는 실제로 다르다(0.5h vs 6h).
  const inputs = baseInputs({ currentWindSpeed: 13, boatTimeHours: 8, hMaxHours: 6 });
  const wmDroneFirst = engine.waitModel(inputs, engine.droneFirstResolve);
  const wmDroneTug = engine.waitModel(inputs, engine.droneTugResolve);
  assert.notEqual(wmDroneFirst.optimalCapHours, wmDroneTug.optimalCapHours);

  const result = engine.evaluate(inputs);
  assert.equal(result.waitModels.drone_first.optimalCapHours, wmDroneFirst.optimalCapHours);
  assert.equal(result.waitModels.drone_tug.optimalCapHours, wmDroneTug.optimalCapHours);
});

test("12) 병행의 최적 대기 한도는 허용 상한 이하 후보 중 최대값이다(동률이면 짧은 쪽)", () => {
  // droneTugResolve()는 capHours가 커질수록(=pSuccess가 커질수록) 해소시간이 줄거나 그대로다
  // (실패해도 예인이 이미 진행 중이라 더 손해볼 게 없다) - 그래서 손해가 없는 한 가장 긴
  // 후보(=허용 최대 대기)를 고르는 게 최적이어야 한다. 허용 최대 대기를 후보 값들로 바꿔가며
  // 매번 "그 상한과 같은 후보"가 선택되는지 직접 확인한다(효과가 포화돼 동률이 나는 경우는
  // 후보 목록 중 가장 작은 후보로 개별 확인).
  const candidates = [1, 2, 3, 4, 6];
  candidates.forEach((cap) => {
    const inputs = baseInputs({ currentWindSpeed: 11, boatTimeHours: 8, hMaxHours: cap });
    const wm = engine.waitModel(inputs, engine.droneTugResolve);
    assert.equal(wm.optimalCapHours, cap, `hMaxHours=${cap}인데 선택된 capHours=${wm.optimalCapHours}`);
  });

  // 포화(동률) 구간 확인: pFix=0(드론이 아예 실패)이면 capHours가 어떤 값이든 resolve가
  // tugResolveHours로 전부 동일하다 - 이때는 동률 규칙에 따라 가장 짧은 후보(0.5h)를 골라야 한다.
  const saturated = baseInputs({ currentWindSpeed: 11, boatTimeHours: 8, hMaxHours: 6, pFix: 0 });
  const wmSaturated = engine.waitModel(saturated, engine.droneTugResolve);
  assert.equal(wmSaturated.optimalCapHours, 0.5);
});

test("10) 기상 확률(p_h) 입력이 추천을 바꾼다(프리셋 C형 상황: 전부 0으로 두면 drone_tug->tug)", () => {
  const scenario = baseInputs({
    currentWindSpeed: 11, boatTimeHours: 8, pFix: 0.9, droneTimeHours: 1, tugTimeHours: 10,
    tugToDroneCostRatio: 3, hMaxHours: 6,
  });
  const withRealTable = engine.evaluate(scenario);
  assert.equal(withRealTable.winner.id, "drone_tug");

  const zeroTable = JSON.parse(JSON.stringify(FIXTURE_TABLE));
  zeroTable.rows.forEach((r) => Object.keys(r.H).forEach((h) => { r.H[h].p_mean_mono = 0; }));
  const withZeroTable = engine.evaluate(Object.assign({}, scenario, { phTable: zeroTable }));
  assert.equal(withZeroTable.winner.id, "tug");
  assert.notEqual(withRealTable.winner.id, withZeroTable.winner.id);
});
