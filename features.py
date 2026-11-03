"""SeaWind Pilot - 특징(F) 계산 공통 모듈.

seawind_model.py(학습)와 app.py(Streamlit)가 같은 함수를 import 해서 쓴다.
계산 로직은 seawind_model.py 원본과 동일하며, 변경하지 않았다.
"""
import numpy as np
import pandas as pd

RUN = 31  # 30분 연속 = 1분 관측 31개(양 끝 포함)


def load_minutely(files, col="풍속(m/s)", thr=12.0):
    """CSV 파일들을 읽어 1분 간격으로 재색인한 DataFrame과 초과/양호 플래그를 만든다."""
    df = pd.concat([pd.read_csv(f, encoding="cp949") for f in files])
    df["t"] = pd.to_datetime(df["일시"])
    df = df.drop_duplicates("t").set_index("t").sort_index()
    idx = pd.date_range(df.index.min().floor("min"), df.index.max().ceil("min"), freq="min")
    df = df.reindex(idx)
    ws = df[col].to_numpy(float)
    valid = ~np.isnan(ws)
    exc = valid & (ws > thr)
    good = valid & (ws <= thr)
    return df, valid, exc, good


def compute_features(df, col="풍속(m/s)", thr=12.0, exc=None, valid=None):
    """df(1분 간격 재색인된 DataFrame)로부터 특징 DataFrame F를 계산한다.

    exc/valid를 넘기지 않으면 col과 thr로부터 다시 계산한다(둘 다 넘기면 재사용).
    """
    n = len(df)
    ws = df[col].to_numpy(float)
    if valid is None:
        valid = ~np.isnan(ws)
    if exc is None:
        exc = valid & (ws > thr)

    S = lambda c: df[c].astype(float) if c in df else pd.Series(np.nan, index=df.index)
    wsS, gust, pres, temp, hum, wd = S(col), S("최대순간풍속(m/s)"), S("해면기압(hPa)"), S("기온(°C)"), S("습도(%)"), S("풍향(deg)")
    F = pd.DataFrame(index=df.index)
    F["ws"] = wsS
    F["gust"] = gust
    F["gust_ratio"] = gust / wsS.clip(lower=0.5)
    for w in (10, 30, 60, 180, 360):
        F[f"ws_mean{w}"] = wsS.rolling(w, min_periods=max(3, w // 2)).mean()
    for w in (10, 60, 360):
        F[f"ws_max{w}"] = wsS.rolling(w, min_periods=max(3, w // 2)).max()
    F["ws_std30"] = wsS.rolling(30, min_periods=15).std()
    F["ws_trend30"] = F["ws_mean10"] - F["ws_mean10"].shift(30)
    F["ws_trend120"] = F["ws_mean10"] - F["ws_mean10"].shift(120)
    F["gust_max60"] = gust.rolling(60, min_periods=30).max()
    e = pd.Series(exc.astype(float), index=df.index).where(valid)
    F["exc_share60"] = e.rolling(60, min_periods=30).mean()
    F["exc_share360"] = e.rolling(360, min_periods=180).mean()
    ar = np.arange(n)
    last_ne = np.maximum.accumulate(np.where(~exc, ar, -1))
    F["exc_run"] = ar - last_ne                      # 지금까지 연속으로 기준 초과한 분
    last_exc = np.maximum.accumulate(np.where(exc, ar, -1))
    F["since_exc"] = ar - last_exc                   # 마지막 초과 이후 분(0이면 지금)
    F["pres"] = pres
    F["pres_d1h"] = pres - pres.shift(60)
    F["pres_d3h"] = pres - pres.shift(180)
    F["temp"] = temp
    F["hum"] = hum
    r = np.deg2rad(wd)
    F["wd_sin"], F["wd_cos"] = np.sin(r), np.cos(r)
    hod = df.index.hour + df.index.minute / 60
    F["hod_sin"], F["hod_cos"] = np.sin(2 * np.pi * hod / 24), np.cos(2 * np.pi * hod / 24)
    doy = df.index.dayofyear
    F["doy_sin"], F["doy_cos"] = np.sin(2 * np.pi * doy / 366), np.cos(2 * np.pi * doy / 366)
    return F


def ws10_forward_mean(df, col="풍속(m/s)"):
    """단일 예측값(회귀) 타깃 계산에 쓰는, t까지의 10분 평균 풍속."""
    wsS = df[col].astype(float) if col in df else pd.Series(np.nan, index=df.index)
    return wsS.rolling(10, min_periods=5).mean().to_numpy(float)


def label_arrays(valid, exc):
    """seawind_model.py의 y(30분 비행창 개장 여부) 라벨 계산에 쓰는 누적합 배열.

    good = valid & (ws<=thr) = valid & ~exc (exc = valid & (ws>thr))이므로 valid/exc만으로 계산한다.
    """
    n = len(valid)
    good = valid & ~exc
    cg = np.concatenate([[0], np.cumsum(good)])
    cm = np.concatenate([[0], np.cumsum(~valid)])
    ok = np.zeros(n, bool)
    ok[: n - RUN + 1] = (cg[RUN:] - cg[: n - RUN + 1]) == RUN
    co = np.concatenate([[0], np.cumsum(ok)])
    return cm, co


def label_at(cm, co, pos, H, n):
    """pos 시점에서 H시간 뒤까지 30분 연속 양호 구간(비행창)이 있었는지.

    반환: (y: bool | None, data_complete: bool). pos+H*60 이 데이터 범위를 넘으면 (None, False).
    """
    W = H * 60
    if pos + W >= n:
        return None, False
    complete = bool((cm[pos + W + 1] - cm[pos]) == 0)
    y = bool((co[pos + W - RUN + 2] - co[pos]) > 0)
    return y, complete
