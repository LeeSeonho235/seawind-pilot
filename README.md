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
