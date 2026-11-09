/*
 * engine.js 노드 테스트. 설치 없이 `node --test vessel_support/engine.test.js`로 실행.
 * node:test/node:assert는 Node 18+ 내장이라 추가 설치가 필요 없다.
 * 1단계 산출물(data/ph_table_thr10.json)과 독립적으로, 작은 fixture 표로 엔진 로직만 검증한다.
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const engine = require("./engine.js");
const fs = require("node:fs");
const path = require("node:path");
const CONFIG_REAL = require("./config.js");
const PH_TABLE_REAL = JSON.parse(
  fs.readFileSync(path.join(__dirname, "..", "data", "ph_table_thr10.json"), "utf8")
);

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

// index.template.html의 PRESET_COMMON/A/B/C와 동일한 값(화면 프리셋 버튼이 쓰는 값).
// 기본값·프리셋 자체는 바꾸지 않는다는 요구사항을 고정해 둔다 — 아래 "13) 프리셋 불변" 테스트가
// 지키는 기준선이다.
const PRESET_COMMON_REAL = {
  partWeightKg: 2, currentWindSpeed: 9, hMaxHours: 6,
  droneTimeHours: 1, boatTimeHours: 4, tugTimeHours: 10, tugToDroneCostRatio: 3, trafficImpactRange: 1,
  droneApprovalZoneOk: true, tugAvailabilityKnown: true, emergency: false, pFix: 0.9,
};
const PRESET_A_REAL = Object.assign({}, PRESET_COMMON_REAL, { onboardRepairPossible: true });
const PRESET_B_REAL = Object.assign({}, PRESET_COMMON_REAL, { onboardRepairPossible: false });
const PRESET_C_REAL = Object.assign({}, PRESET_A_REAL, { currentWindSpeed: 11, boatTimeHours: 8 });

function evaluateReal(preset, overrides) {
  return engine.evaluate(Object.assign({}, preset, overrides, { phTable: PH_TABLE_REAL, config: CONFIG_REAL }));
}

test("13) 관점별 승자: 관제(통항영향해소 최소) vs 선사(자체복구 최소)는 각자 독립으로 계산된다", () => {
  // 프리셋 C 자체(풍속11)는 두 관점이 갈리지 않는다(둘 다 drone_tug) — 관제 관점은 기존과
  // 동일해야 하므로 프리셋 불변(13b) 테스트와 값이 일치해야 한다.
  const atC = evaluateReal(PRESET_C_REAL);
  assert.equal(atC.winner.id, "drone_tug");
  assert.equal(atC.winnerCarrier.id, "drone_tug");
  assert.equal(atC.viewpointsDiffer, false);

  // 프리셋 C에서 풍속만 10으로 낮추면(기준 10m/s 이하 = 즉시 출발) 갈린다: 관제는 drone_tug
  // (해소 1.55h), 선사는 drone_first(자체복구 1.80h < drone_tug의 1.90h, 차이가 5% 허용오차
  // 밖이라 동률 처리 안 됨) — 두 관점이 같은 plans·같은 5% 규칙을 쓰지만 지표가 달라 갈리는
  // 실제 사례다.
  const nearC = evaluateReal(PRESET_C_REAL, { currentWindSpeed: 10 });
  assert.equal(nearC.winner.id, "drone_tug");
  assert.equal(nearC.winnerCarrier.id, "drone_first");
  assert.equal(nearC.viewpointsDiffer, true);
  assert.ok(Math.abs(nearC.winner.trafficResolveHours - 1.55) < 0.01);
  assert.ok(Math.abs(nearC.winnerCarrier.selfRecoveryHours - 1.80) < 0.01);
});

test("14) 유인 접근 위험 ON -> 보트·예인·병행 3개 제외(드론 우선은 유지, 대체 수단 없는 버전)", () => {
  const result = evaluateReal(PRESET_C_REAL, { mannedApproachRisk: true });
  const p = plansById(result.plans);
  assert.equal(p.boat_team.excluded, true);
  assert.match(p.boat_team.reason, /유인 접근 위험/);
  assert.equal(p.tug.excluded, true);
  assert.match(p.tug.reason, /유인 접근 위험/);
  assert.equal(p.drone_tug.excluded, true);
  assert.match(p.drone_tug.reason, /유인 접근 위험/);
  assert.equal(p.drone_first.excluded, false);
  // 대체 수단(보트) 없는 버전이 쓰였는지: noFallback 플래그 + 성공 시 시간만(기대값 혼합 아님).
  assert.equal(result.winner.id, "drone_first");
  assert.equal(p.drone_first.noFallback, true);
  assert.equal(result.winner.trafficResolveHours, result.winner.selfRecoveryHours);
  assert.ok(result.winner.successProb > 0 && result.winner.successProb < 1);
  assert.ok(Math.abs(result.winner.successProb - result.winner.pOpenSuccess * PRESET_C_REAL.pFix) < 1e-9);
  // 버그 수정 확인: 더 이상 보트 시간(8h)이 섞인 값(예: 과거 버그의 6.67h)이 아니다.
  assert.notEqual(Math.round(result.winner.selfRecoveryHours * 100), 667);
  assert.ok(result.reasonLines.some((l) => l.includes("성공 확률")));
  assert.ok(result.reasonLines.some((l) => l.includes("대체 수단 없음")));
});

test("17) 유인 접근 위험 ON: 보트 시간을 4h/20h로 바꿔도 드론 우선 출력(대기 한도/성공 시간/성공 확률)이 동일", () => {
  const r4 = evaluateReal(PRESET_C_REAL, { mannedApproachRisk: true, boatTimeHours: 4 });
  const r20 = evaluateReal(PRESET_C_REAL, { mannedApproachRisk: true, boatTimeHours: 20 });
  const r8 = evaluateReal(PRESET_C_REAL, { mannedApproachRisk: true }); // 프리셋 C 원래 값(8h)
  [r4, r20, r8].forEach((r) => assert.equal(r.winner.id, "drone_first"));
  assert.equal(r4.winner.capHours, r8.winner.capHours);
  assert.equal(r20.winner.capHours, r8.winner.capHours);
  assert.equal(r4.winner.selfRecoveryHours, r8.winner.selfRecoveryHours);
  assert.equal(r20.winner.selfRecoveryHours, r8.winner.selfRecoveryHours);
  assert.equal(r4.winner.successProb, r8.winner.successProb);
  assert.equal(r20.winner.successProb, r8.winner.successProb);
  assert.equal(r4.winner.pOpenSuccess, r8.winner.pOpenSuccess);
});

test("15) 유인 접근 위험 ON + 드론 승인구역 밖 -> 후보 0개, 비교 중단 + 운영자 판단 필요", () => {
  const result = evaluateReal(PRESET_C_REAL, { mannedApproachRisk: true, droneApprovalZoneOk: false });
  const p = plansById(result.plans);
  assert.equal(p.drone_first.excluded, true);
  assert.equal(p.drone_tug.excluded, true);
  assert.equal(p.boat_team.excluded, true);
  assert.equal(p.tug.excluded, true);
  assert.equal(result.winner, null);
  assert.equal(result.winnerCarrier, null);
  assert.equal(result.viewpointsDiffer, false);
  assert.ok(result.reasonLines.some((l) => l.includes("운영자 판단 필요")));
  assert.ok(result.reasonLines.some((l) => l.includes("0개")));
});

test("16) 기본값에서 프리셋 A/B/C의 승자·통항영향해소는 변하지 않는다(실데이터 p_h 표 기준)", () => {
  const resultA = evaluateReal(PRESET_A_REAL);
  assert.equal(resultA.winner.id, "drone_first");
  assert.ok(Math.abs(resultA.winner.trafficResolveHours - 1.40) < 0.01);

  const resultB = evaluateReal(PRESET_B_REAL);
  assert.equal(resultB.winner.id, "boat_team");
  assert.ok(Math.abs(resultB.winner.trafficResolveHours - 4.00) < 0.01);

  const resultC = evaluateReal(PRESET_C_REAL);
  assert.equal(resultC.winner.id, "drone_tug");
  assert.ok(Math.abs(resultC.winner.trafficResolveHours - 4.40) < 0.01);
});
