"""SeaWind Pilot - 운항 의사결정 지원 Streamlit 앱.

실행: (.venv) streamlit run app.py
"""
import glob
import json
import os
from datetime import datetime

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm
import numpy as np
import pandas as pd
import streamlit as st
from joblib import load as joblib_load

import features as feats

st.set_page_config(page_title="SeaWind Pilot", layout="wide", initial_sidebar_state="expanded")

# Deploy 버튼과 메인 메뉴만 숨기고 사이드바 열기/닫기 버튼은 표시한다.
st.markdown(
    """
    <style>
    #MainMenu,
    .stAppDeployButton,
    [data-testid="stAppDeployButton"] {display: none;}
    [data-testid="stExpandSidebarButton"],
    [data-testid="stSidebarCollapseButton"],
    [data-testid="collapsedControl"] {
        display: flex !important;
        visibility: visible !important;
        opacity: 1 !important;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


def _setup_korean_font():
    for fp in ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "/System/Library/Fonts/AppleSDGothicNeo.ttc"):
        if os.path.exists(fp):
            fm.fontManager.addfont(fp)
            plt.rcParams["font.family"] = fm.FontProperties(fname=fp).get_name()
            break
    plt.rcParams["axes.unicode_minus"] = False


_setup_korean_font()

DATA_GLOB = "해양 데이터/등표/*_MI_*.csv"
OUT_DIRS = {10: "out10_v2", 12: "out12_v2"}
HOURS = [1, 2, 3, 4, 6]
H_OUT_OF_RANGE = "검증 범위 밖(H=1,2,3,4,6시간만 지원) — 판단 보류"
COL = "풍속(m/s)"
DECISIONS_CSV = "decisions.csv"
FOOTER = "기준 풍속과 비용은 가정값이며, 실제 운항 결정에는 추가 검증이 필요합니다."


# ---------------- 데이터 / 모델 로드 (캐시) ----------------
@st.cache_data(show_spinner="등표 데이터 불러오는 중...")
def load_raw():
    files = sorted(glob.glob(DATA_GLOB))
    if not files:
        return None
    df = pd.concat([pd.read_csv(f, encoding="cp949") for f in files])
    df["t"] = pd.to_datetime(df["일시"])
    df = df.drop_duplicates("t").set_index("t").sort_index()
    idx = pd.date_range(df.index.min().floor("min"), df.index.max().ceil("min"), freq="min")
    df = df.reindex(idx)
    return df


@st.cache_data(show_spinner="특징(F) 계산 중...")
def load_features(thr):
    df = load_raw()
    if df is None:
        return None
    ws = df[COL].to_numpy(float)
    valid = ~np.isnan(ws)
    exc = valid & (ws > thr)
    F = feats.compute_features(df, col=COL, thr=thr, exc=exc, valid=valid)
    cm, co = feats.label_arrays(valid, exc)
    return dict(df=df, valid=valid, exc=exc, F=F, cm=cm, co=co)


@st.cache_resource
def load_model(thr):
    path = f"{OUT_DIRS[thr]}/model.joblib"
    if not os.path.exists(path):
        return None
    return joblib_load(path)


def pstar_of(drone, boat, late):
    return (late - boat) / (late - drone)


def predict_p(model, F, pos, H):
    if H not in HOURS:
        raise ValueError(H_OUT_OF_RANGE)
    row = F.iloc[[pos]].copy()
    row["H"] = H
    X = model["feats"]
    raw = model["gbm"].predict(row[X])
    return float(model["iso"].predict(raw)[0])


def recommend(p, ps):
    return "대기(비행 시도)" if p >= ps else "통선 전환"


@st.cache_data(show_spinner=False)
def load_test_predictions(out):
    path_pred = f"{out}/test_predictions.csv"
    path_meta = f"{out}/meta.json"
    if not (os.path.exists(path_pred) and os.path.exists(path_meta)):
        return None, None
    te = pd.read_csv(path_pred, encoding="utf-8-sig")
    meta = json.load(open(path_meta))
    return te, meta


def compute_policy_table(out, drone, boat, late):
    """test_predictions.csv를 사이드바 비용으로 다시 계산 (seawind_model.py의 정책 시뮬레이션과 동일 공식)."""
    te, meta = load_test_predictions(out)
    if te is None:
        return None
    thr = meta["thr"]
    pstar = (late - boat) / (late - drone)
    yte = te["y"].to_numpy()
    wait_cost = np.where(yte == 1, drone, late)
    wait_dec = {
        "항상 대기": np.ones(len(te), bool),
        "항상 통선": np.zeros(len(te), bool),
        "남은 시간 H만 보는 규칙(기후빈도≥P*)": te["p_clim"].to_numpy() >= pstar,
        "단일 예측값(풍속 예보)": te["fc_ws"].to_numpy() <= thr,
        "현재값 유지(LR-a: 풍속·돌풍·H) 확률≥P*": te["p_lr_a"].to_numpy() >= pstar,
        "현재값 유지(LR-b: 표준화 31특징) 확률≥P*": te["p_lr_b"].to_numpy() >= pstar,
        "확률 기반(P≥P*)": te["p_lgb"].to_numpy() >= pstar,
        "(참고) 정답 아는 경우": yte == 1,
    }
    pol = {k: np.where(w, wait_cost, boat) for k, w in wait_dec.items()}
    late_flag = {k: w & (yte == 0) for k, w in wait_dec.items()}
    boat_flag = {k: (~w) | (w & (yte == 0)) for k, w in wait_dec.items()}
    rows = [dict(정책=k, **{"주문당 비용": round(pol[k].mean(), 3),
                            "늦은 전환 비율": round(late_flag[k].mean(), 3),
                            "통선 비율": round(boat_flag[k].mean(), 3)})
            for k in wait_dec]
    return pd.DataFrame(rows), pstar


def plot_policy_bars(dfpol, boat_cost):
    fig, ax = plt.subplots(figsize=(5.5, 4))
    colors = ["#2f6fd6" if name.startswith("확률 기반") else "#9aa5b1" for name in dfpol["정책"]]
    ax.bar(dfpol["정책"], dfpol["주문당 비용"], color=colors)
    ax.axhline(boat_cost, color="#b23b3b", ls="--", lw=1.2, label=f"항상 통선 기준선({boat_cost:g}만원)")
    ax.set_ylabel("주문당 비용(만원)")
    ax.set_xticks(range(len(dfpol["정책"])))
    ax.set_xticklabels(dfpol["정책"], rotation=35, ha="right", fontsize=7)
    ax.legend(fontsize=8)
    fig.tight_layout()
    return fig


def find_good_runs(good_sub, run_len):
    """good_sub(불리언 배열)에서 길이 run_len 이상 연속인 구간의 (시작idx, 끝idx)들을 찾는다."""
    runs = []
    n = len(good_sub)
    i = 0
    while i < n:
        if good_sub[i]:
            j = i
            while j < n and good_sub[j]:
                j += 1
            if (j - i) >= run_len:
                runs.append((i, j - 1))
            i = j
        else:
            i += 1
    return runs


def plot_window(df, valid, exc, col, t, H, thr):
    """t-3h ~ t+H시간 구간의 1분 풍속 시계열 + 기준선/판단시각/전환시각/비행창 구간."""
    data_min, data_max = df.index.min(), df.index.max()
    t0 = max(t - pd.Timedelta(hours=3), data_min)
    t1_event = t + pd.Timedelta(hours=int(H))
    t1 = min(t1_event, data_max)
    pos0, pos1 = df.index.get_loc(t0), df.index.get_loc(t1)

    times = df.index[pos0 : pos1 + 1]
    ws_sub = df[col].to_numpy(float)[pos0 : pos1 + 1]
    good_sub = (valid & ~exc)[pos0 : pos1 + 1]
    runs = find_good_runs(good_sub, feats.RUN)

    fig, ax = plt.subplots(figsize=(9, 3.2))
    ax.plot(times, ws_sub, color="#2f6fd6", lw=1, label="풍속(m/s)")
    ax.axhline(thr, color="gray", ls="--", lw=1, label=f"기준 풍속 {thr:g} m/s")
    ax.axvline(t, color="#d6772f", lw=1.6, label="판단 시각 t")
    if t0 <= t1_event <= t1:
        ax.axvline(t1_event, color="#b23b3b", lw=1.6, ls=":", label="전환 시각 t+H")
    for k, (s, e) in enumerate(runs):
        ax.axvspan(times[s], times[e], color="#2fa84f", alpha=0.22,
                   label="비행창(30분 연속 양호)" if k == 0 else None)
    ax.set_xlabel("시각")
    ax.set_ylabel("풍속(m/s)")
    ax.legend(loc="upper left", fontsize=8, ncol=2)
    fig.autofmt_xdate()
    fig.tight_layout()
    return fig


def reason_line(p, ps, drone, boat, late):
    wait_cost = p * drone + (1 - p) * late
    if p >= ps:
        return f"P={p:.2f} ≥ P*={ps:.3f} → 대기 기대비용 {wait_cost:.1f}만원 ≤ 통선 {boat:.1f}만원이라 대기가 유리합니다."
    return f"P={p:.2f} < P*={ps:.3f} → 대기 기대비용 {wait_cost:.1f}만원 > 통선 {boat:.1f}만원이라 통선 전환이 유리합니다."


def append_decision(row: dict):
    df = pd.DataFrame([row])
    header = not os.path.exists(DECISIONS_CSV)
    df.to_csv(DECISIONS_CSV, mode="a", index=False, header=header, encoding="utf-8-sig")


def load_decisions():
    if not os.path.exists(DECISIONS_CSV):
        return pd.DataFrame()
    return pd.read_csv(DECISIONS_CSV, encoding="utf-8-sig")


# ---------------- 사이드바 ----------------
st.sidebar.header("비용 가정 (만원/건)")
drone = st.sidebar.number_input("드론 비용 (대기 후 비행 성공)", value=3.0, step=0.5)
boat = st.sidebar.number_input("통선 비용", value=15.0, step=0.5)
late = st.sidebar.number_input("늦은 전환 비용 (대기했는데 결국 통선)", value=25.0, step=0.5)
PSTAR = pstar_of(drone, boat, late)
st.sidebar.metric("P* (대기 임계 확률)", f"{PSTAR:.3f}")
st.sidebar.caption("P* = (늦은전환 − 통선) / (늦은전환 − 드론). 비용을 바꾸면 추천이 즉시 갱신됩니다.")

st.title("SeaWind Pilot 운항 의사결정 지원")

tab1, tab2, tab3 = st.tabs(["실측 시점 불러오기", "정책 비교", "간이 입력(근사)"])

# ================= TAB 1 =================
with tab1:
    thr_main = st.selectbox("기준 풍속 임계값 (m/s)", [10, 12], index=0, key="thr_main")
    data = load_features(float(thr_main))
    model = load_model(thr_main)
    if data is None or model is None:
        st.error(f"데이터({DATA_GLOB}) 또는 {OUT_DIRS[thr_main]}/model.joblib 을 찾을 수 없습니다.")
    else:
        df, valid, exc, F, cm, co = data["df"], data["valid"], data["exc"], data["F"], data["cm"], data["co"]
        n = len(df)
        mask2024 = (df.index.year == 2024) & exc
        days2024 = sorted({d for d in df.index[mask2024].date})
        if not days2024:
            st.warning("2024년 강풍(기준 초과) 날짜가 없습니다.")
        else:
            col1, col2 = st.columns(2)
            with col1:
                day = st.selectbox("2024년 강풍 날", days2024, format_func=lambda d: d.isoformat())
            with col2:
                H = st.selectbox("판단 시점까지 남은 시간 H (시간)", HOURS, index=1)

            if H not in HOURS:
                st.warning(H_OUT_OF_RANGE)
            else:
                day_times = sorted(t for t in df.index[mask2024] if t.date() == day)
                # 너무 많으면 15분 간격으로 추려서 선택지 수를 줄인다
                thin = [t for i, t in enumerate(day_times) if i == 0 or (t - day_times[i - 1]).total_seconds() >= 900]

                show_incomplete = st.checkbox("구간 내 결측이 있는 시점도 포함(참고용)", value=False)

                options, incomplete_options = [], []
                for t in thin:
                    pos = df.index.get_loc(t)
                    p = predict_p(model, F, pos, H)
                    y, complete = feats.label_at(cm, co, pos, int(H), n)
                    rec = recommend(p, PSTAR)
                    if y is None:
                        tag = "[판정불가]"
                    else:
                        correct = (rec == "대기(비행 시도)" and y) or (rec == "통선 전환" and not y)
                        tag = "[추천과 일치]" if correct else "[추천과 다름]"
                    entry = (t, pos, p, y, complete, rec, tag)
                    if y is None or not complete:
                        incomplete_options.append(entry)
                    else:
                        options.append(entry)

                display_options = options + (incomplete_options if show_incomplete else [])

                def fmt(o):
                    t, pos, p, y, complete, rec, tag = o
                    actual = "열림" if y else ("안 열림" if y is not None else "판정불가")
                    note = "" if complete or y is None else " (결측 참고)"
                    return f"{t.strftime('%H:%M')} {tag} P={p:.2f} 추천={rec} 실제={actual}{note}"

                if not display_options:
                    st.warning("표시할 수 있는 시점이 없습니다. '결측 포함' 체크박스를 켜 보세요.")
                else:
                    choice = st.selectbox("시각 선택 (추천-결과 일치/불일치 사례 모두 포함)", display_options, format_func=fmt)
                    t, pos, p, y, complete, rec, tag = choice

                    wait_cost = p * drone + (1 - p) * late
                    boat_cost = boat

                    c1, c2, c3, c4 = st.columns(4)
                    c1.metric("예측 확률 P (30분 비행창 열릴 확률)", f"{p:.3f}")
                    c2.metric("P* (임계값)", f"{PSTAR:.3f}")
                    c3.metric("대기 기대비용(만원)", f"{wait_cost:.2f}")
                    c4.metric("통선 비용(만원)", f"{boat_cost:.2f}")

                    st.pyplot(plot_window(df, valid, exc, COL, t, H, thr_main))

                    st.subheader(f"추천: {rec}")
                    st.write(reason_line(p, PSTAR, drone, boat, late))

                    st.divider()
                    st.subheader("같은 시점의 실제 결과")
                    if y is None:
                        st.info("이 시점은 H시간 뒤 데이터가 부족해 실제 결과를 판정할 수 없습니다.")
                    else:
                        actual_txt = "30분 비행창이 열렸음 (대기 성공)" if y else "30분 비행창이 열리지 않음 (통선/지연 발생)"
                        st.write(f"**{actual_txt}**" + ("" if complete else " (구간 내 일부 결측 있음, 참고용)"))
                        correct = (rec == "대기(비행 시도)" and y) or (rec == "통선 전환" and not y)
                        if correct:
                            st.success("추천과 결과가 같은 사례입니다.")
                        else:
                            st.warning("추천과 결과가 다른 사례입니다.")
                        st.caption("확률이 P*에 가까우면 개별 결과는 달라질 수 있으며, 평균 비용으로 평가합니다.")

                    st.divider()
                    st.subheader("의사결정 기록")
                    manager = st.text_input("담당자", value="", placeholder="예: 운항관리자 김OO")
                    bcol1, bcol2 = st.columns(2)
                    approve = bcol1.button("승인", width="stretch")
                    hold = bcol2.button("보류", width="stretch")
                    if (approve or hold) and not manager.strip():
                        st.warning("담당자를 입력해 주세요.")
                    elif approve or hold:
                        append_decision(dict(
                            기록시각=datetime.now().isoformat(timespec="seconds"),
                            사건시각=t.isoformat(),
                            thr=thr_main, H=int(H),
                            P=round(p, 4), Pstar=round(PSTAR, 4),
                            드론비용=drone, 통선비용=boat, 늦은전환비용=late,
                            모델추천=rec,
                            결정=("승인" if approve else "보류"),
                            담당자=manager.strip(),
                            실제결과=("열림" if y else ("안열림" if y is not None else "판정불가")),
                        ))
                        st.success("기록되었습니다.")

                    hist = load_decisions()
                    if not hist.empty:
                        st.caption("누적 의사결정 기록")
                        st.dataframe(hist, width="stretch")

# ================= TAB 2 =================
with tab2:
    thr_pol = st.radio("기준 풍속 임계값 (m/s)", [10, 12], horizontal=True, key="thr_pol")
    out = OUT_DIRS[thr_pol]

    st.subheader("정책 비교 (사이드바 비용 기준으로 즉시 재계산)")
    result = compute_policy_table(out, drone, boat, late)
    if result is None:
        st.warning(f"{out}/test_predictions.csv 또는 meta.json 없음")
    else:
        dfpol, pstar_pol = result
        st.caption(f"P* = {pstar_pol:.3f} (드론 {drone:g} / 통선 {boat:g} / 늦은 전환 {late:g}만원 기준)")
        colA, colB = st.columns([3, 2])
        with colA:
            st.dataframe(dfpol, hide_index=True, width="stretch")
        with colB:
            st.pyplot(plot_policy_bars(dfpol, boat))

    st.subheader("확률 품질 지표")
    p_metrics = f"{out}/metrics.csv"
    if os.path.exists(p_metrics):
        st.dataframe(pd.read_csv(p_metrics, encoding="utf-8-sig"), hide_index=True, width="stretch")
    else:
        st.warning(f"{p_metrics} 없음")

    st.subheader("민감도: 늦은 전환 비용별 비용")
    p_sens = f"{out}/sensitivity.csv"
    if os.path.exists(p_sens):
        sens = pd.read_csv(p_sens, encoding="utf-8-sig")
        sens = sens.rename(columns={
            "late_cost": "늦은 전환 비용", "Pstar": "P*", "always_wait": "항상 대기",
            "always_boat": "항상 통선", "H_rule": "H 규칙", "single": "단일 예측값",
            "LR": "현재값 유지(LR)", "prob": "확률 기반",
        })
        st.dataframe(sens, hide_index=True, width="stretch")
    else:
        st.warning(f"{p_sens} 없음")

    st.subheader("신뢰도 곡선")
    p_png = f"{out}/reliability.png"
    if os.path.exists(p_png):
        st.image(p_png)
    else:
        st.warning(f"{p_png} 없음")

# ================= TAB 3 =================
with tab3:
    st.info("아래 입력은 과거 데이터를 쓰지 않는 **근사값** 계산입니다. 실측 탭과 결과가 다를 수 있습니다.")
    thr_sim = st.selectbox("기준 풍속 임계값 (m/s)", [10, 12], index=0, key="thr_sim")
    model_sim = load_model(thr_sim)
    if model_sim is None:
        st.error(f"{OUT_DIRS[thr_sim]}/model.joblib 을 찾을 수 없습니다.")
    else:
        c1, c2, c3 = st.columns(3)
        with c1:
            ws_in = st.number_input("풍속 (m/s)", value=float(thr_sim), step=0.5)
            gust_in = st.number_input("최대순간풍속 (m/s)", value=float(thr_sim) + 2.0, step=0.5)
            H_in = st.selectbox("H (시간)", HOURS, index=1, key="H_sim")
        with c2:
            pres_in = st.number_input("해면기압 (hPa)", value=1013.0, step=0.5)
            temp_in = st.number_input("기온 (°C)", value=15.0, step=0.5)
            hum_in = st.number_input("습도 (%)", value=70.0, step=1.0)
        with c3:
            wd_in = st.number_input("풍향 (deg)", value=270.0, step=5.0, min_value=0.0, max_value=360.0)
            dt_in = st.date_input("날짜(계절성 근사용)", value=datetime(2024, 9, 1))
            tm_in = st.time_input("시각(시간대 근사용)", value=datetime(2024, 9, 1, 12, 0).time())

        if H_in not in HOURS:
            st.warning(H_OUT_OF_RANGE)
        else:
            X = model_sim["feats"]
            row = {c: 0.0 for c in X}
            row["ws"] = ws_in
            row["gust"] = gust_in
            row["gust_ratio"] = gust_in / max(ws_in, 0.5)
            for w in (10, 30, 60, 180, 360):
                row[f"ws_mean{w}"] = ws_in  # 근사: 현재 풍속으로 대체
            for w in (10, 60, 360):
                row[f"ws_max{w}"] = max(ws_in, gust_in)  # 근사
            row["ws_std30"] = 0.0
            row["ws_trend30"] = 0.0
            row["ws_trend120"] = 0.0
            row["gust_max60"] = gust_in
            row["exc_share60"] = 1.0 if ws_in > thr_sim else 0.0
            row["exc_share360"] = 1.0 if ws_in > thr_sim else 0.0
            row["exc_run"] = 30.0 if ws_in > thr_sim else 0.0  # 근사
            row["since_exc"] = 0.0 if ws_in > thr_sim else 999.0  # 근사
            row["pres"] = pres_in
            row["pres_d1h"] = 0.0
            row["pres_d3h"] = 0.0
            row["temp"] = temp_in
            row["hum"] = hum_in
            r = np.deg2rad(wd_in)
            row["wd_sin"], row["wd_cos"] = np.sin(r), np.cos(r)
            hod = tm_in.hour + tm_in.minute / 60
            row["hod_sin"], row["hod_cos"] = np.sin(2 * np.pi * hod / 24), np.cos(2 * np.pi * hod / 24)
            doy = pd.Timestamp(dt_in).dayofyear
            row["doy_sin"], row["doy_cos"] = np.sin(2 * np.pi * doy / 366), np.cos(2 * np.pi * doy / 366)
            row["H"] = H_in

            rowdf = pd.DataFrame([row])[X]
            raw = model_sim["gbm"].predict(rowdf)
            p_sim = float(model_sim["iso"].predict(raw)[0])

            st.warning("**근사값**입니다 (돌풍비율·추세·초과지속시간 등 세부 특징은 단순 대입으로 추정했습니다).")
            c1, c2, c3 = st.columns(3)
            wait_cost_sim = p_sim * drone + (1 - p_sim) * late
            c1.metric("P (근사)", f"{p_sim:.3f}")
            c2.metric("P*", f"{PSTAR:.3f}")
            c3.metric("추천", recommend(p_sim, PSTAR))
            st.write(reason_line(p_sim, PSTAR, drone, boat, late))

st.divider()
st.caption(FOOTER)
