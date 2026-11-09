/*
 * SeaWind Pilot - 부산항 고장 선박 지원 의사결정 엔진 (시연 MVP).
 *
 * 입력 풍속이 기준(10 m/s, p_h 조회표와 동일)을 넘었을 때 "드론 우선", "보트 정비팀",
 * "예인", "드론+예인 병행" 4개 계획을 비교해 추천한다. 모든 계산은 기대값(expected value)
 * 근사이며, 모의 데모용 가정값을 많이 포함한다(화면 고지문 참고).
 *
 * 브라우저 <script>와 node require 양쪽에서 쓰도록 UMD 없이 파일 끝에서 분기한다.
 */

var HOURS = [1, 2, 3, 4, 6];

/** p_h 조회표(data/ph_table_thr10.json의 rows)에서 현재 풍속이 속한 행을 찾는다. */
function findPhRow(phTable, ws) {
  var rows = phTable.rows;
  for (var i = 0; i < rows.length; i++) {
    var r = rows[i];
    if (ws >= r.ws_lo && ws < r.ws_hi) return r;
  }
  // 범위 밖(10 m/s 미만 또는 표 최대치 이상)이면 가장 가까운 행으로 clamp.
  return ws < rows[0].ws_lo ? rows[0] : rows[rows.length - 1];
}

/** 행의 H별 p_mean_mono를 (0,0),(1,p1),(2,p2),(3,p3),(4,p4),(6,p6) 점으로 변환한다. */
function pOpenPoints(row) {
  var pts = [{ h: 0, p: 0 }];
  for (var i = 0; i < HOURS.length; i++) {
    var H = HOURS[i];
    var cell = row.H[String(H)];
    pts.push({ h: H, p: cell && cell.n > 0 ? cell.p_mean_mono : pts[pts.length - 1].p });
  }
  return pts;
}

/** 구간선형보간. h는 [0, 마지막 포인트] 밖이면 clamp. */
function interpLinear(points, h) {
  if (h <= points[0].h) return points[0].p;
  var last = points[points.length - 1];
  if (h >= last.h) return last.p;
  for (var i = 0; i < points.length - 1; i++) {
    var a = points[i], b = points[i + 1];
    if (h >= a.h && h <= b.h) {
      var t = (h - a.h) / (b.h - a.h);
      return a.p + t * (b.p - a.p);
    }
  }
  return last.p;
}

/** F(h) = pOpen(h), hMaxHours에서 clamp. pSuccess = F(hMaxHours). */
function pOpenAt(points, h, hMaxHours) {
  return interpLinear(points, Math.min(h, hMaxHours));
}

/**
 * 성공(= hMaxHours 안에 열림) 조건부 기대 대기시간.
 * points 구간을 선형으로 보고, 각 구간을 밀도 f=(p1-p0)/(h1-h0)로 취급해
 * ∫ h*f dh 를 구간별로 적분(닫힌형: f*(h1^2-h0^2)/2), hMaxHours에서 자른다.
 */
function expectedWaitGivenSuccess(points, hMaxHours, pSuccess) {
  if (pSuccess <= 0) return null; // 성공 분기 확률이 0에 가까워 기대 대기시간은 의미 없음
  var numerator = 0;
  for (var i = 0; i < points.length - 1; i++) {
    var a = points[i], b = points[i + 1];
    if (a.h >= hMaxHours) break;
    var h1 = Math.min(b.h, hMaxHours);
    if (h1 <= a.h) continue;
    var f = (b.p - a.p) / (b.h - a.h);
    numerator += f * (h1 * h1 - a.h * a.h) / 2;
  }
  return numerator / pSuccess;
}

/**
 * 드론 "실패"(= 그 대기 한도 안에 못 열림) 분기의 기대 통항영향해소시간을 계산한다(드론 우선
 * 계획 전용 — 실패하면 보트로 전환). findOptimalWaitCap()이 드론 우선의 후보별 비교에 쓰는
 * 식과 planDroneFirst()가 실제 계획을 만들 때 쓰는 식이 둘로 갈라지지 않도록 공유한다.
 * 드론+예인 병행은 실패해도 보트가 아니라 "이미 병행 중인 예인"으로 가므로 이 식을 쓰면 안
 * 된다 — droneTugResolve()를 대신 쓴다(각 계획은 자기 자신의 통항영향해소를 최소화하는 대기
 * 한도를 따로 고른다. 드론 우선과 병행이 "같은 대기 한도"를 공유해야 한다는 근거는 없다).
 */
function droneFirstResolve(inputs, pSuccess, eWait, capHours, pFix) {
  var droneRecoverSuccess = (eWait || 0) + inputs.droneTimeHours;
  return pSuccess * pFix * droneRecoverSuccess
    + pSuccess * (1 - pFix) * (droneRecoverSuccess + inputs.boatTimeHours)
    + (1 - pSuccess) * (capHours + inputs.boatTimeHours);
}

/** 예인 단독의 "통항영향해소"(준비+이동+접현까지). planTug()/droneTugResolve()가 공유한다. */
function tugResolveHours(inputs) {
  var tugPrep = inputs.tugTimeHours * inputs.config.tugPrepFraction;
  var tugPost = inputs.tugTimeHours * (1 - inputs.config.tugPrepFraction);
  return tugPrep + tugPost * inputs.config.tugConnectFraction;
}

/**
 * 드론+예인 병행 계획 자신의 기대 통항영향해소시간(대기 한도 capHours의 함수). 예인은 드론의
 * 성공/실패와 무관하게 처음부터 병행 중이므로, 드론이 실패해도 "보트시간"이 아니라 이미 진행
 * 중인 예인의 접현완료(tugResolveHours)로 간다 — droneFirstResolve()와 분기 구조가 다르다.
 * findOptimalWaitCap()이 병행 전용 후보 비교에 쓰는 식과 planDroneTug()가 실제 계획을 만들 때
 * 쓰는 식이 같아야 하므로 여기서 공유한다.
 */
function droneTugResolve(inputs, pSuccess, eWait, capHours, pFix) {
  var droneRecoverSuccess = (eWait || 0) + inputs.droneTimeHours;
  var tugResolve = tugResolveHours(inputs);
  return pSuccess * pFix * Math.min(droneRecoverSuccess, tugResolve)
    + (pSuccess * (1 - pFix) + (1 - pSuccess)) * tugResolve;
}

/**
 * 대기 한도 최적화: config.waitCapCandidates(사전 고정, 0h 제외 — 0h는 "바로 보트"와 같아
 * 후보에 안 넣는다) 중 "허용 최대 대기"(inputs.hMaxHours) 이하인 것만 보고, resolveFn이 계산한
 * 기대 통항영향해소가 최소인 한도를 고른다(동률이면 짧은 쪽). resolveFn은 계획마다 다르다
 * (드론 우선=droneFirstResolve, 드론+예인 병행=droneTugResolve) — 한 계획 기준으로 고른 한도를
 * 다른 계획이 그대로 재사용하면 안 된다(각자 자기 자신의 통항영향해소를 최소화해야 한다).
 * 0.5h는 p_h 조회표의 실제 격자점(H=1,2,3,4,6)이 아니라 (0,0)과 H=1 사이의 선형보간
 * 추정값이다(그 구간만, 격자점은 보간 없음).
 */
function findOptimalWaitCap(inputs, resolveFn) {
  resolveFn = resolveFn || droneFirstResolve;
  var row = findPhRow(inputs.phTable, inputs.currentWindSpeed);
  var points = pOpenPoints(row);
  var candidates = inputs.config.waitCapCandidates.filter(function (h) {
    return h > 0 && h <= inputs.hMaxHours;
  });
  if (!candidates.length) {
    // 허용 최대 대기가 가장 작은 후보(0.5h)보다도 작으면 대기 자체가 불가능 -> 보트와 동일.
    return { capHours: 0, pSuccess: 0, eWait: null, interpolated: false, row: row,
             note: "허용 최대 대기가 최소 후보(0.5h)보다 작아 대기 불가(= 즉시 보트와 동일)" };
  }
  var best = null;
  candidates.forEach(function (h) {
    var pSuccess = pOpenAt(points, h, h);
    var eWait = expectedWaitGivenSuccess(points, h, pSuccess);
    var resolve = resolveFn(inputs, pSuccess, eWait, h, inputs.pFix);
    if (!best || resolve < best.resolve - 1e-9
        || (Math.abs(resolve - best.resolve) < 1e-9 && h < best.capHours)) {
      best = { capHours: h, pSuccess: pSuccess, eWait: eWait, resolve: resolve };
    }
  });
  return { capHours: best.capHours, pSuccess: best.pSuccess, eWait: best.eWait,
           interpolated: best.capHours === 0.5, row: row };
}

/**
 * 설명용 근사: "capHours 안에 열릴 확률(pSuccess)이 얼마면 드론 우선이 보트 정비팀을 이길까"를
 * 역산한다. 실제 p_h 곡선 모양은 모르는 채로 던지는 가상의 질문이라, (0,0)~(capHours,pSuccess)
 * 균등 선형(기대 대기시간=capHours/2)이라고 가정한다 — 엔진이 실제로 쓰는 보간과 같은 방식이라
 * capHours가 p_h 격자점(1,2,3,4,6)일 때는 실제 모델과도 맞아떨어진다. "이기려면"은 추천 규칙의
 * 동률 허용오차(tol)까지 반영해, 보트/(1+tol) 밑으로 내려가는 지점을 찾는다(= 비용이 더 싼
 * 보트와의 동률 비교에서도 이기는 지점). 이분법으로 풀며, 그런 pSuccess가 없으면(보트가 항상
 * 이기거나 항상 짐) null을 돌려준다.
 */
function requiredPSuccessForDroneWin(inputs, capHours) {
  var tol = inputs.config.recommendTolerancePct;
  var boatResolve = inputs.boatTimeHours; // planBoatTeam()과 동일(해소=복구=보트시간)
  var target = boatResolve / (1 + tol);
  function resolveAt(pSuccess) {
    var eWait = capHours / 2; // 균등 선형 가정
    return droneFirstResolve(inputs, pSuccess, eWait, capHours, inputs.pFix);
  }
  var at0 = resolveAt(0), at1 = resolveAt(1);
  if (at1 >= target) return null; // pSuccess=1이어도 못 이김
  if (at0 <= target) return 0; // pSuccess=0에서도 이미 이김(사실상 거의 없음)
  var lo = 0, hi = 1;
  for (var i = 0; i < 40; i++) {
    var mid = (lo + hi) / 2;
    if (resolveAt(mid) > target) lo = mid; else hi = mid;
  }
  return hi;
}

/**
 * 입력에서 현재 풍속/허용 최대 대기 기준 pSuccess, EWait, 최적 대기한도를 계산한다. resolveFn을
 * 받아 그 계획 자신의 기대 통항영향해소를 최소화하는 한도를 고른다(기본값 droneFirstResolve) —
 * 드론 우선과 드론+예인 병행은 각자 다른 resolveFn으로 따로 호출해야 한다(evaluate() 참고).
 */
function waitModel(inputs, resolveFn) {
  var windThreshold = inputs.config.windThreshold;
  if (inputs.currentWindSpeed <= windThreshold) {
    return { droneImmediate: true, pSuccess: 1, eWait: 0, optimalCapHours: 0, interpolated: false,
             note: "단순화: 돌풍·30분 지속 조건을 무시하고 기준(" + windThreshold + "m/s) 이하면 즉시 출발 가능으로 가정" };
  }
  var opt = findOptimalWaitCap(inputs, resolveFn);
  return { droneImmediate: false, pSuccess: opt.pSuccess, eWait: opt.eWait,
           optimalCapHours: opt.capHours, interpolated: opt.interpolated, phRow: opt.row, note: opt.note };
}

/**
 * 유인 접근 위험 ON일 때 드론 우선의 대기 한도. 대체 수단(보트/예인)이 없으므로 "이 한도 안에
 * 못 열리면 실패 시 자체복구가 더 길어진다"는 손익 비교 자체가 성립하지 않는다(실패해도 갈 곳이
 * 없다) — 그래서 findOptimalWaitCap처럼 resolveFn으로 최적화하지 않고, 기다릴수록 성공확률만
 * 오르고 내려갈 일이 없다는 점만 써서 허용 최대 대기(hMaxHours) 이하 최대 후보를 그대로 쓴다.
 */
function findMaxWaitCap(inputs) {
  var row = findPhRow(inputs.phTable, inputs.currentWindSpeed);
  var points = pOpenPoints(row);
  var candidates = inputs.config.waitCapCandidates.filter(function (h) {
    return h > 0 && h <= inputs.hMaxHours;
  });
  if (!candidates.length) {
    return { capHours: 0, pSuccess: 0, eWait: null, interpolated: false, row: row,
             note: "허용 최대 대기가 최소 후보(0.5h)보다 작아 대기 불가(대체 수단 없음 - 운영자 판단 필요)" };
  }
  var capHours = Math.max.apply(null, candidates);
  var pSuccess = pOpenAt(points, capHours, capHours);
  var eWait = expectedWaitGivenSuccess(points, capHours, pSuccess);
  return { capHours: capHours, pSuccess: pSuccess, eWait: eWait, interpolated: capHours === 0.5, row: row };
}

/** waitModel()의 유인 접근 위험 전용 버전(findMaxWaitCap 사용). 반환 모양은 waitModel()과 같다. */
function waitModelNoFallback(inputs) {
  var windThreshold = inputs.config.windThreshold;
  if (inputs.currentWindSpeed <= windThreshold) {
    return { droneImmediate: true, pSuccess: 1, eWait: 0, optimalCapHours: 0, interpolated: false,
             note: "단순화: 돌풍·30분 지속 조건을 무시하고 기준(" + windThreshold + "m/s) 이하면 즉시 출발 가능으로 가정" };
  }
  var opt = findMaxWaitCap(inputs);
  return { droneImmediate: false, pSuccess: opt.pSuccess, eWait: opt.eWait,
           optimalCapHours: opt.capHours, interpolated: opt.interpolated, phRow: opt.row, note: opt.note };
}

/** mannedApproachRisk(유인 접근 위험) 여부에 따라 드론 우선이 쓸 대기 모델을 고른다. */
function waitModelForDroneFirst(inputs) {
  return inputs.mannedApproachRisk ? waitModelNoFallback(inputs) : waitModel(inputs, droneFirstResolve);
}

/**
 * 계획1: 드론 우선(즉시 또는 대기 후). 보트는 선박을 옮기지 않으므로 통항영향해소=자체복구
 * (수리 완료 시각)이다. 드론이 실패해 보트로 전환하는 분기도 보트 자체복구 시각까지를 해소로 본다.
 */
function planDroneFirst(inputs, wm) {
  var eWait = wm.eWait || 0;
  var pSuccess = wm.pSuccess;
  var pFix = inputs.pFix;
  // droneImmediate면 대기 자체가 없으니 capHours=0(실패분기 prob도 1-pSuccess=0이라 안 쓰임).
  var capHours = wm.droneImmediate ? 0 : wm.optimalCapHours;
  var droneRecoverSuccess = eWait + inputs.droneTimeHours;
  var branches = [
    { prob: pSuccess * pFix, recover: droneRecoverSuccess, resolve: droneRecoverSuccess },
    { prob: pSuccess * (1 - pFix),
      recover: droneRecoverSuccess + inputs.boatTimeHours, resolve: droneRecoverSuccess + inputs.boatTimeHours },
    { prob: 1 - pSuccess,
      recover: capHours + inputs.boatTimeHours, resolve: capHours + inputs.boatTimeHours },
  ];
  return summarizePlan("drone_first", "드론 우선(즉시 또는 대기 후)", branches,
    branches[0].prob, 1 + inputs.config.boatCostRatio);
}

/**
 * 계획1의 유인 접근 위험 전용 버전: 실패 시 갈 수 있는 대체 수단(보트/예인)이 없으므로 기대값에
 * 실패 분기를 섞지 않는다 — selfRecoveryHours/trafficResolveHours는 "성공했을 때"의 시간만
 * 담고, 성공확률(successProb = 개장확률 pOpenSuccess × p_fix)과 실패확률을 별도 필드로 둔다.
 * boatTimeHours/예인 관련 값은 전혀 쓰지 않는다(보트 시간을 바꿔도 이 계획의 출력은 불변해야
 * 한다 - 테스트 참고).
 */
function planDroneFirstNoFallback(inputs, wm) {
  var eWait = wm.eWait || 0;
  var pOpenSuccess = wm.pSuccess;
  var pFix = inputs.pFix;
  var capHours = wm.droneImmediate ? 0 : wm.optimalCapHours;
  var successTime = eWait + inputs.droneTimeHours;
  var successProb = pOpenSuccess * pFix;
  return {
    id: "drone_first", label: "드론 우선(즉시 또는 대기 후)", excluded: false, reason: null,
    noFallback: true, capHours: capHours, pOpenSuccess: pOpenSuccess,
    successProb: successProb, failureProb: 1 - successProb,
    selfRecoveryHours: successTime, trafficResolveHours: successTime,
    costIndex: 1, probCheckSum: 1,
  };
}

/**
 * 계획2: 보트 정비팀(단독). 날씨 무관(단순화)로 결정적 시간. 보트는 선박을 옮기지 않으므로
 * 통항영향해소=자체복구(수리 완료 시각), 중간에 "접현만으로 해소"되는 지점은 없다.
 * 보트 정비 성공확률(p_boat)은 엔진에 없고 config.pBoatSuccess=1.0(항상 성공)으로 가정한다.
 */
function planBoatTeam(inputs) {
  var recover = inputs.boatTimeHours;
  var resolve = inputs.boatTimeHours;
  return summarizePlan("boat_team", "보트 정비팀", [{ prob: 1, recover: recover, resolve: resolve }],
    0, inputs.config.boatCostRatio, /*flatCost*/ inputs.config.boatCostRatio);
}

/**
 * 계획3: 예인(단독). 예인은 수리 전에도 선박을 이동시켜 통항영향을 해소할 수 있는 유일한
 * 수단이다: 통항영향해소=준비+이동+접현(연결)까지, 자체복구(=입항완료)=전체(준비+이동+접현+작업).
 */
function planTug(inputs) {
  var recover = inputs.tugTimeHours;
  var resolve = tugResolveHours(inputs);
  return summarizePlan("tug", "예인", [{ prob: 1, recover: recover, resolve: resolve }],
    0, inputs.tugToDroneCostRatio, /*flatCost*/ inputs.tugToDroneCostRatio);
}

/**
 * 계획4: 드론 + 예인 병행. 예인은 드론의 성공·실패와 무관하게 처음부터(t=0) 병행 진행한다
 * (겹치는 시간 비합산: 드론 실패를 "기다렸다가" 예인을 추가로 더하지 않는다 — 예인은 애초에
 * 드론과 상관없이 자기 속도로 진행 중이었다).
 *  - 드론 성공: 통항영향해소 = 드론 수리성공 시각과 예인 이동완료(접현까지) 시각 중 빠른 쪽,
 *    자체복구 = 드론 수리성공 시각(드론이 고쳤으므로 예인은 더 이상 의미 없음).
 *  - 드론 실패("예인 대기": 보트를 추가로 투입하지 않고, 처음부터 병행 중이던 예인이 그대로
 *    완료될 때까지 기다린다): 통항영향해소=예인 이동완료 시각, 자체복구(=입항완료)=예인 전체
 *    완료 시각. 둘 다 드론이 실패하기까지 걸린 시간(T_fail)과 무관하다(이미 병행 중이었으므로).
 *
 * wm은 이 계획 자신의 대기한도 최적화 결과여야 한다(waitModel(inputs, droneTugResolve)) — 드론
 * 우선용 wm(waitModel(inputs, droneFirstResolve))을 재사용하면 안 된다. 두 계획은 실패 분기의
 * 귀결이 다르므로(보트로 전환 vs 이미 병행 중인 예인 완료) 최적 대기한도도 서로 다를 수 있다.
 */
function planDroneTug(inputs, wm) {
  var eWait = wm.eWait || 0;
  var pSuccess = wm.pSuccess;
  var pFix = inputs.pFix;
  var tugResolve = tugResolveHours(inputs); // 예인 이동완료(접현)
  var tugRecover = inputs.tugTimeHours; // 예인 전체 완료(입항)
  var droneRecoverSuccess = eWait + inputs.droneTimeHours;

  var branches = [
    { prob: pSuccess * pFix, recover: droneRecoverSuccess,
      resolve: Math.min(droneRecoverSuccess, tugResolve) },
    { prob: pSuccess * (1 - pFix) + (1 - pSuccess), recover: tugRecover, resolve: tugResolve },
  ];
  // 비용지수: 드론 성공 분기(branches[0])는 "1"(드론 비용)만 들어간다 — 이 분기에서는 병행
  // 중이던 예인을 취소하게 되는데, 그 취소료는 반영되어 있지 않다(가정, README/DEVLOG 참고).
  return summarizePlan("drone_tug", "드론 + 예인 병행", branches,
    branches[0].prob, 1 + inputs.tugToDroneCostRatio);
}

/**
 * 분기들의 기대값을 합쳐 계획 결과를 만든다.
 * flatCost가 주어지면(보트/예인 단독) costIndex는 그 값 그대로, 아니면
 * costIndex = P(성공)*1 + P(실패)*failureMultiplier 로 계산한다.
 */
function summarizePlan(id, label, branches, pSuccessOnly, failureMultiplier, flatCost) {
  var recover = 0, resolve = 0, probSum = 0;
  for (var i = 0; i < branches.length; i++) {
    recover += branches[i].prob * branches[i].recover;
    resolve += branches[i].prob * branches[i].resolve;
    probSum += branches[i].prob;
  }
  var costIndex = flatCost !== undefined ? flatCost
    : pSuccessOnly * 1 + (1 - pSuccessOnly) * failureMultiplier;
  return { id: id, label: label, excluded: false, reason: null,
           selfRecoveryHours: recover, trafficResolveHours: resolve, costIndex: costIndex,
           probCheckSum: probSum };
}

/**
 * 제외 규칙 적용. emergency면 전체 비교 중단을 알리는 특수 결과를 돌려준다.
 * mannedApproachRisk(유인 접근 위험, 기본 OFF): ON이면 사람이 배에 올라야 하는 수단(보트
 * 정비팀·예인·드론+예인 병행)을 전부 제외한다 — 안전 항로 안/밖 등 단계적인 실제 위험을 켜고
 * 끄는 토글로 단순화한 것이다. 이 경우 수리 전 통항영향해소 수단(예인)이 없으므로, 남는 계획이
 * 드론 우선뿐이면 그 통항영향해소=드론 수리 완료 시각(원래도 resolve===recover였던 값 그대로).
 */
function applyExclusions(inputs, plans) {
  var weightExceeded = inputs.partWeightKg > inputs.config.droneMaxPayloadKg;
  var zoneBlocked = !inputs.droneApprovalZoneOk;
  var tugUnknown = !inputs.tugAvailabilityKnown;
  var noOnboardRepair = !inputs.onboardRepairPossible;
  var mannedRisk = !!inputs.mannedApproachRisk;
  plans.forEach(function (p) {
    var reasons = [];
    if ((p.id === "drone_first" || p.id === "drone_tug") && weightExceeded) reasons.push("부품 무게 초과");
    if ((p.id === "drone_first" || p.id === "drone_tug") && zoneBlocked) reasons.push("드론 승인구역 밖/접근 제한");
    if ((p.id === "drone_first" || p.id === "drone_tug") && noOnboardRepair) reasons.push("선내 정비 불가");
    if ((p.id === "tug" || p.id === "drone_tug") && tugUnknown) reasons.push("예인 가용성 미확인");
    if ((p.id === "boat_team" || p.id === "tug" || p.id === "drone_tug") && mannedRisk) reasons.push("유인 접근 위험");
    if (reasons.length) { p.excluded = true; p.reason = reasons.join("; "); }
  });
  return plans;
}

/**
 * D3: metricKey(기본 trafficResolveHours = 관제 관점) 최소 -> tolerancePct 이내 동률이면
 * 비용지수 최소로 재선택. tolerancePct는 "운영자가 바꿀 수 있는 허용오차"로, 보통
 * config.recommendTolerancePct(기본값 팀 설정 0.05=5%)에서 온다. 명시적으로 안 주면 0.05로
 * fallback한다. metricKey에 "selfRecoveryHours"를 주면 선사 관점(자체복구 최소)이 되며, 동률
 * 규칙(5% 허용오차 -> 비용지수)은 두 관점에 동일하게 적용한다.
 */
function recommend(plans, tolerancePct, metricKey) {
  var tol = typeof tolerancePct === "number" ? tolerancePct : 0.05;
  var key = metricKey || "trafficResolveHours";
  var active = plans.filter(function (p) { return !p.excluded; });
  if (active.length === 0) return null;
  var minMetric = Math.min.apply(null, active.map(function (p) { return p[key]; }));
  var tied = active.filter(function (p) { return p[key] <= minMetric * (1 + tol); });
  tied.sort(function (a, b) { return a.costIndex - b.costIndex; });
  return tied[0];
}

/**
 * 추천 근거 3~4줄. winner가 없을 때 두 경우를 구분한다: emergency(plans가 원래 빈 배열로
 * 들어옴)와, 제외 규칙(유인 접근 위험 + 드론 승인구역 밖 등 중첩)으로 네 계획이 전부 제외돼
 * 남는 후보가 0개인 경우(plans는 채워져 있지만 전부 excluded) — 후자는 "운영자 판단 필요".
 */
function buildReasonLines(plans, winner, uncertain, tolerancePct) {
  if (!winner) {
    if (!plans || plans.length === 0) return ["비상 대응 상태라 계획 비교를 중단했습니다."];
    return ["남는 후보가 0개라 계획 비교를 중단했습니다 — 운영자 판단 필요.",
      "제외: " + plans.map(function (p) { return p.label + "(" + p.reason + ")"; }).join(", ")];
  }
  var excluded = plans.filter(function (p) { return p.excluded; });
  // 유인 접근 위험 ON -> 대체 수단 없는 드론 우선이 유일한 후보. 기대값(성공+실패 혼합)이 아니라
  // "성공 시 시간"과 "성공 확률"을 따로 보여주고, 실패 분기는 대체 수단이 없다고 명시한다.
  if (winner.noFallback) {
    var lines0 = [];
    lines0.push("추천: " + winner.label + " — 유인 접근 위험으로 유일 후보"
      + "(성공 확률 " + Math.round(winner.successProb * 100) + "%)");
    lines0.push("성공 시(개장확률 " + Math.round(winner.pOpenSuccess * 100) + "% × p_fix 기준) 해소=복구 "
      + winner.selfRecoveryHours.toFixed(2) + "h");
    lines0.push("실패 시(확률 " + Math.round(winner.failureProb * 100)
      + "%) 유인 접근 위험으로 보트·예인 등 대체 수단 없음 — 운영자 판단 필요.");
    if (excluded.length) {
      lines0.push("제외: " + excluded.map(function (p) { return p.label + "(" + p.reason + ")"; }).join(", "));
    }
    return lines0;
  }
  var tol = typeof tolerancePct === "number" ? tolerancePct : 0.05;
  var lines = [];
  lines.push("추천: " + winner.label + " (통항영향해소 " + winner.trafficResolveHours.toFixed(2)
    + "h 최소" + (plans.some(function (p) { return !p.excluded && p.id !== winner.id && p.trafficResolveHours <= winner.trafficResolveHours * (1 + tol); })
      ? ", 동률권(허용오차 " + Math.round(tol * 100) + "%) 중 비용지수(" + winner.costIndex.toFixed(2) + ") 최소" : "") + ")");
  lines.push("자체복구 " + winner.selfRecoveryHours.toFixed(2) + "h, 통항영향해소 "
    + winner.trafficResolveHours.toFixed(2) + "h, 의사결정비용(상대지수) " + winner.costIndex.toFixed(2) + "(드론 출동=1 기준)");
  if (excluded.length) {
    lines.push("제외: " + excluded.map(function (p) { return p.label + "(" + p.reason + ")"; }).join(", "));
  }
  if (uncertain) {
    lines.push("결정 불확실성 높음 — p_fix·비용비율·현재풍속 중 하나만 바뀌어도 추천이 달라집니다. "
      + "기준(10 m/s) 근처는 원래 판단이 어려운 구간이라는 뜻이니 추가 진단이 필요합니다.");
  }
  return lines;
}

/**
 * 네 계획을 전부 만든다. wmDroneFirst/wmDroneTug는 각자 자기 자신의 대기한도 최적화 결과여야
 * 한다(evaluate()/sensitivityCheck() 모두 waitModelForDroneFirst()/waitModel()을 따로 호출해
 * 넘긴다) — 한쪽 wm을 다른 쪽에 재사용하면 안 된다. mannedApproachRisk(유인 접근 위험) ON이면
 * 드론 우선도 대체 수단(보트) 없는 버전(planDroneFirstNoFallback)을 쓴다 — wmDroneFirst는
 * 호출자가 waitModelForDroneFirst()로 같은 조건에 맞춰 미리 계산해 넘겨야 한다.
 */
function buildAllPlans(inputs, wmDroneFirst, wmDroneTug) {
  var droneFirstPlan = inputs.mannedApproachRisk
    ? planDroneFirstNoFallback(inputs, wmDroneFirst)
    : planDroneFirst(inputs, wmDroneFirst);
  return applyExclusions(inputs, [
    droneFirstPlan,
    planBoatTeam(inputs),
    planTug(inputs),
    planDroneTug(inputs, wmDroneTug),
  ]);
}

/**
 * 민감도: pFix/비용비율/현재풍속을 하나씩(±, 교차조합 없음) 바꿔 추천이 바뀌는지 본다.
 * 어떤 변수·방향이 뒤집었는지(flippedBy)도 같이 돌려줘 화면에 구체적으로 보여줄 수 있게 한다.
 * 변형마다 드론 우선·드론+예인 병행의 최적 대기한도를 각자 다시 계산한다(한쪽을 다른 쪽에
 * 재사용하지 않음 — baseline 계산과 동일한 원칙).
 */
function sensitivityCheck(inputs, baselineWinnerId) {
  var tol = inputs.config.recommendTolerancePct;
  var s = inputs.config.sensitivity;
  var variants = [
    { label: "p_fix -" + s.pFixDelta, patch: { pFix: Math.max(0, inputs.pFix - s.pFixDelta) } },
    { label: "p_fix +" + s.pFixDelta, patch: { pFix: Math.min(1, inputs.pFix + s.pFixDelta) } },
    { label: "비용비율 -" + Math.round(s.costRatioPct * 100) + "%",
      patch: { tugToDroneCostRatio: Math.max(0, inputs.tugToDroneCostRatio * (1 - s.costRatioPct)) } },
    { label: "비용비율 +" + Math.round(s.costRatioPct * 100) + "%",
      patch: { tugToDroneCostRatio: inputs.tugToDroneCostRatio * (1 + s.costRatioPct) } },
    { label: "현재풍속 -" + s.windDelta + "m/s", patch: { currentWindSpeed: Math.max(0, inputs.currentWindSpeed - s.windDelta) } },
    { label: "현재풍속 +" + s.windDelta + "m/s", patch: { currentWindSpeed: inputs.currentWindSpeed + s.windDelta } },
  ];
  var flippedBy = [];
  variants.forEach(function (v) {
    var vi = Object.assign({}, inputs, v.patch);
    if (vi.emergency) return;
    var wmDroneFirst2 = waitModelForDroneFirst(vi);
    var wmDroneTug2 = waitModel(vi, droneTugResolve);
    var plans2 = buildAllPlans(vi, wmDroneFirst2, wmDroneTug2);
    var w2 = recommend(plans2, tol);
    if (!w2 || w2.id !== baselineWinnerId) flippedBy.push({ label: v.label, newWinnerId: w2 ? w2.id : null });
  });
  return { uncertain: flippedBy.length > 0, flippedBy: flippedBy };
}

/** 하위호환용: uncertain 여부만 필요할 때. */
function sensitivityUncertain(inputs, baselineWinnerId) {
  return sensitivityCheck(inputs, baselineWinnerId).uncertain;
}

/**
 * 메인 엔트리. 드론 우선·드론+예인 병행은 각자 자기 자신의 통항영향해소를 최소화하는 대기
 * 한도를 따로 계산한다(waitModels.drone_first / waitModels.drone_tug) — 화면은 실제 승자
 * 계획의 waitModels[winner.id]를 보여줘야 한다(승자가 보트/예인이면 대기 한도 자체가 없음).
 *
 * 관점 2개: winner(관제 관점, 통항영향해소 최소 — 기존과 동일, 민감도 검사도 이 승자 기준)와
 * winnerCarrier(선사 관점, 자체복구 최소)를 같은 plans·같은 5% 동률 규칙으로 각각 독립 계산한다.
 * 둘이 다른 계획을 고르면 viewpointsDiffer=true(화면에서 "조율 필요" 표시용).
 */
function evaluate(inputs) {
  if (inputs.emergency) {
    return { emergency: true, plans: [], winner: null, winnerCarrier: null, viewpointsDiffer: false,
             uncertain: false, reasonLines: buildReasonLines([], null, false) };
  }
  var tol = inputs.config.recommendTolerancePct;
  var wmDroneFirst = waitModelForDroneFirst(inputs);
  var wmDroneTug = waitModel(inputs, droneTugResolve);
  var plans = buildAllPlans(inputs, wmDroneFirst, wmDroneTug);
  var winner = recommend(plans, tol);
  var winnerCarrier = recommend(plans, tol, "selfRecoveryHours");
  var sensitivity = winner ? sensitivityCheck(inputs, winner.id) : { uncertain: false, flippedBy: [] };
  return { emergency: false, plans: plans, winner: winner, winnerCarrier: winnerCarrier,
           viewpointsDiffer: !!(winner && winnerCarrier && winner.id !== winnerCarrier.id),
           uncertain: sensitivity.uncertain,
           flippedBy: sensitivity.flippedBy,
           reasonLines: buildReasonLines(plans, winner, sensitivity.uncertain, tol),
           waitModels: { drone_first: wmDroneFirst, drone_tug: wmDroneTug } };
}

var EXPORTS = {
  HOURS: HOURS, findPhRow: findPhRow, pOpenPoints: pOpenPoints, interpLinear: interpLinear,
  pOpenAt: pOpenAt, expectedWaitGivenSuccess: expectedWaitGivenSuccess, waitModel: waitModel,
  findOptimalWaitCap: findOptimalWaitCap, droneFirstResolve: droneFirstResolve,
  droneTugResolve: droneTugResolve, tugResolveHours: tugResolveHours,
  requiredPSuccessForDroneWin: requiredPSuccessForDroneWin,
  planDroneFirst: planDroneFirst, planBoatTeam: planBoatTeam, planTug: planTug, planDroneTug: planDroneTug,
  planDroneFirstNoFallback: planDroneFirstNoFallback, findMaxWaitCap: findMaxWaitCap,
  waitModelNoFallback: waitModelNoFallback, waitModelForDroneFirst: waitModelForDroneFirst,
  buildAllPlans: buildAllPlans, recommend: recommend, sensitivityUncertain: sensitivityUncertain,
  sensitivityCheck: sensitivityCheck, evaluate: evaluate,
};

if (typeof module !== "undefined" && module.exports) {
  module.exports = EXPORTS;
} else {
  this.SeaWindEngine = EXPORTS;
}
