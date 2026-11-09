# SeaWind Pilot

오륙도(984) 풍속 데이터로 "드론 비행 대기 vs 통선 전환"을 비용 기반으로 의사결정하는 모델과 Streamlit 데모.

## 실행 방법

```bash
source .venv/bin/activate
streamlit run app.py
```

## 모델 재현

```bash
python3 seawind_model.py "데이터폴더/MARINE_LH_984_MI_*.csv" --thr 10 --train_end 2022-12-31 --calib_end 2023-12-31 --out out10
python3 seawind_model.py "데이터폴더/MARINE_LH_984_MI_*.csv" --thr 12 --train_end 2022-12-31 --calib_end 2023-12-31 --out out12
```

## 실험 결과 (계절 특징 제외)

`doy_sin`, `doy_cos`(계절 특징)를 뺀 경우(`--drop doy_sin,doy_cos`), 10 m/s 기준 확률 기반 정책의 주문당 비용은 13.358 → 13.365(만원)로, Brier 점수는 0.1632 → 0.1645로 소폭 악화되었다.

## 주의

기준 풍속과 비용은 가정값이며, 실제 운항 가능 판정이 아니다.

## 새 기획: 상황기반 배송 의사결정 시스템 (SeaWind Pilot MVP)

부산항에서 선박이 고장났을 때 "드론으로 부품을 보낼지, 보트 정비팀을 보낼지, 예인할지, 드론+예인을
병행할지"를 통항 영향 해소 시간·자체 복구 시간·비용지수 기준으로 비교·추천하는 시연 MVP다. 위의
기존 모델(out10/out12, `seawind_model.py`, `app.py`)은 그대로 두고, 그 결과(`out10_v2/test_predictions.csv`)
를 2 m/s 구간별 조회표(p_h)로 요약해 가져다 쓴다. 자세한 배경은 `DEVLOG.md` 참고.

### 여는 법

별도 서버나 빌드 없이 바로 열린다(외부 CDN 없음, 전부 오프라인 단일 HTML).

```bash
open vessel_support/index.html   # 또는 브라우저로 파일을 직접 드래그
```

### 재생성 방법

`engine.js`/`config.js`/`data/ph_table_thr10.json`을 고치면 다시 빌드해야 한다.

```bash
python3 scripts/build_ph_table.py --thr 10   # data/ph_table_thr10.json·csv 재생성
python3 scripts/build_ph_table.py --thr 12   # data/ph_table_thr12.csv(Q&A 민감도용)만 재생성
node vessel_support/build.js                 # index.html에 인라인 재생성
```

### 테스트

설치 없이 Node 내장 테스트 러너로 실행한다(Node 18+).

```bash
node --test vessel_support/engine.test.js
```

### p_h의 의미

"현재 풍속이 기준(10 m/s)을 초과했을 때, 지금부터 H시간(1,2,3,4,6) 안에 30분 연속 비행창이 열릴
확률"을 2024 테스트 기간 예측(p_lgb, 2023년 구간으로 보정)으로 2 m/s 구간별 요약한 값이다. 구간
평균이라 모델이 실제로 쓰는 돌풍·추세 등 다른 입력 정보는 사라진다. 자세한 생성 로직과 병합/단조성
보정 내역은 `data/ph_table_build_log.txt`에 있다.

### 데이터 출처

기상청 오륙도 등표(984) 1분 자료. 이용 조건은 기상자료개방포털 약관을 확인한 뒤 이 섹션에 기입할
예정이며(현재 저장소 어디에도 라이선스 명시가 없음을 확인함), 그 전까지는 재배포·2차 가공 가능
여부를 가정하지 않는다.
