/*
 * SeaWind Pilot - 부산항 고장 선박 지원 의사결정 MVP 가정값.
 * 전부 "가정값"이며 출처는 "팀 확정 대기"다. 팀 값이 오면 이 객체만 교체하면 된다.
 * 표기는 전부 p_h로 통일한다(화면·문서에서 p_lgb 등 내부 산출명 노출하지 않음).
 */
var SEAWIND_CONFIG = {
  // 드론이 실을 수 있는 부품 무게 한도(kg). 가정값, 출처: 팀 확정 대기.
  droneMaxPayloadKg: 5,

  // 보트 정비팀 비용지수(드론 출동=1 기준 상대값). 가정값, 출처: 팀 확정 대기.
  boatCostRatio: 1.5,

  // 예인 준비 단계가 예인 총시간 중 차지하는 비율(병행 계획에서 드론과 겹치는 부분).
  // 가정값, 출처: 팀 확정 대기.
  tugPrepFraction: 0.3,

  // 예인 "준비 이후" 시간 중 이동+접현/연결까지가 차지하는 비율(나머지는 작업).
  // 가정값, 출처: 팀 확정 대기.
  tugConnectFraction: 0.5,

  // 보트 정비팀 총시간 중 접현까지가 차지하는 비율(나머지는 정비 작업).
  // 가정값, 출처: 팀 확정 대기.
  boatConnectFraction: 0.5,

  // p_h 조회표(data/ph_table_thr10.json) 기준 풍속. 엔진 기본값은 10 m/s 고정.
  windThreshold: 10,

  // 민감도 검사에서 각 변수를 한 번씩(±)만 바꿔보는 폭.
  sensitivity: { pFixDelta: 0.1, costRatioPct: 0.5, windDelta: 2 },
};

if (typeof module !== "undefined" && module.exports) {
  module.exports = SEAWIND_CONFIG;
}
