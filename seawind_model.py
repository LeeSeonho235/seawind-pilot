"""SeaWind Pilot - 비행창 확률 모델 + 정책 시뮬레이션.

사용:
  python3 seawind_model.py "데이터폴더/MARINE_LH_984_MI_*.csv" --thr 12 --out out12

입력: 기상청 오륙도(984) 1분 CSV (cp949). 여러 해를 한 번에 넣으면 된다.
출력(out 폴더): metrics.csv, policy.csv, sensitivity.csv, reliability.png, model.joblib, test_predictions.csv

--delay(만원/시간, 기본 0): 대기 비용에 지연 비용을 추가한다.
  - 비행창이 열려 대기 성공: 비용 = drone + delay * (실제 대기 시간, 시간)
  - 끝까지 못 열려 늦은 전환: 비용 = late + delay * H
  delay=0이면 기존(지연비용 없음) 수식과 완전히 동일하다.

P*(= 대기와 통선이 손익 같아지는 확률 임계값) 공식 (la-bo)/(la-dr)은 delay=0에서만 정확하다.
delay>0이면 '열렸을 때 평균 대기 시간'이 필요해 H별로 다른 임계값(Pstar_H)을 쓴다. 아래
build_pstar_H()의 설명과 실행 시 로그 참고.
"""
import argparse, glob, json, os
import numpy as np, pandas as pd
import lightgbm as lgb
from joblib import dump
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from sklearn.impute import SimpleImputer
from sklearn.metrics import roc_auc_score, brier_score_loss
from features import compute_features, ws10_forward_mean, RUN

ap = argparse.ArgumentParser()
ap.add_argument("glob")
ap.add_argument("--thr", type=float, default=12.0, help="드론 운항 기준 풍속 m/s (가상값)")
ap.add_argument("--col", default="풍속(m/s)")
ap.add_argument("--hours", default="1,2,3,4,6", help="최종 전환 판단 시각까지 남은 시간(h)")
ap.add_argument("--step", type=int, default=5, help="샘플 간격(분)")
ap.add_argument("--train_end", default=None)
ap.add_argument("--calib_end", default=None)
ap.add_argument("--drone", type=float, default=3.0)
ap.add_argument("--boat", type=float, default=15.0)
ap.add_argument("--late", type=float, default=25.0)
ap.add_argument("--delay", type=float, default=0.0, help="대기 지연 비용 만원/시간 (기본 0=기존과 동일)")
ap.add_argument("--out", default="out")
ap.add_argument("--drop", default="", help="학습에서 뺄 특징(쉼표). 예: doy_sin,doy_cos")
a = ap.parse_args()
os.makedirs(a.out, exist_ok=True)
HOURS = [int(x) for x in a.hours.split(",")]
DELAY = a.delay

# ---------- 로드 ----------
files = sorted(glob.glob(a.glob))
assert files, "파일 없음"
df = pd.concat([pd.read_csv(f, encoding="cp949") for f in files])
df["t"] = pd.to_datetime(df["일시"])
df = df.drop_duplicates("t").set_index("t").sort_index()
idx = pd.date_range(df.index.min().floor("min"), df.index.max().ceil("min"), freq="min")
df = df.reindex(idx)
n = len(df)
ws = df[a.col].to_numpy(float)
valid = ~np.isnan(ws)
exc = valid & (ws > a.thr)
good = valid & (ws <= a.thr)
print(f"files={len(files)} minutes={n} valid={valid.sum()} exceed={exc.sum()} ({100*exc.sum()/valid.sum():.2f}%)")

cg = np.concatenate([[0], np.cumsum(good)])
cm = np.concatenate([[0], np.cumsum(~valid)])
ok = np.zeros(n, bool)
ok[: n - RUN + 1] = (cg[RUN:] - cg[: n - RUN + 1]) == RUN
co = np.concatenate([[0], np.cumsum(ok)])
onset_pos = np.flatnonzero(ok)  # 비행창(30분 연속 양호)이 "시작"되는 분 인덱스들

# ---------- 특징 ----------
F = compute_features(df, col=a.col, thr=a.thr, exc=exc, valid=valid)
FEATS = list(F.columns)
Fv = F.to_numpy(float)

# 단일 예측값(회귀) 타깃: t+H 시점 전후 10분 평균 풍속
ws10_fwd = ws10_forward_mean(df, col=a.col)  # 시점 t까지의 10분 평균

# ---------- 샘플 ----------
rows = []
for H in HOURS:
    W = H * 60
    pos = np.where(exc)[0]
    pos = pos[(pos % a.step == 0) & (pos + W < n)]
    pos = pos[(cm[pos + W + 1] - cm[pos]) == 0]             # 구간 내 결측 없음
    y = (co[pos + W - RUN + 2] - co[pos]) > 0               # s in [t, t+W-30]
    tgt = ws10_fwd[pos + W]
    # 실제로 비행창이 열리기까지 걸린 시간(분): pos 이후 첫 onset 중 구간 [pos, pos+W-RUN+1] 안에 있는 것
    upper = pos + W - RUN + 1
    lo_idx = np.searchsorted(onset_pos, pos, side="left")
    has_any = lo_idx < len(onset_pos)
    lo_clamped = np.minimum(lo_idx, max(len(onset_pos) - 1, 0))
    first_onset = np.where(has_any, onset_pos[lo_clamped], -1)
    within = has_any & (first_onset >= pos) & (first_onset <= upper)
    wait_min = np.where(within, (first_onset - pos).astype(float), np.nan)
    d = pd.DataFrame(Fv[pos], columns=FEATS)
    d["H"], d["y"], d["tgt"], d["t"], d["pos"], d["wait_min"] = H, y.astype(int), tgt, df.index[pos], pos, wait_min
    rows.append(d)
D = pd.concat(rows, ignore_index=True)
D = D.dropna(subset=["ws", "ws_mean10", "ws_mean60"]).reset_index(drop=True)
mismatch = int((D.y.astype(bool) != (~D.wait_min.isna())).sum())
if mismatch:
    print(f"[경고] y와 실제 대기시간 유무 불일치 {mismatch}건 (로직 점검 필요)")
D["wait_hours"] = (D["wait_min"] / 60.0).fillna(0.0)
print(f"samples={len(D)} positive_rate={D.y.mean():.3f}")
print(D.groupby("H").y.agg(["count", "mean"]).round(3).T)

# ---------- 시간순 분할 (6시간 purge) ----------
tmin, tmax = D.t.min(), D.t.max()
tr_end = pd.Timestamp(a.train_end) if a.train_end else tmin + 0.6 * (tmax - tmin)
ca_end = pd.Timestamp(a.calib_end) if a.calib_end else tmin + 0.8 * (tmax - tmin)
P = pd.Timedelta(hours=6)
tr = D[D.t <= tr_end - P]
ca = D[(D.t >= tr_end) & (D.t <= ca_end - P)]
te = D[D.t >= ca_end]
print(f"train<= {tr_end.date()} n={len(tr)} | calib<= {ca_end.date()} n={len(ca)} | test n={len(te)} "
      f"({te.t.min().date()}~{te.t.max().date()}) days={te.t.dt.date.nunique()}")
DROP = [c for c in a.drop.split(",") if c]
X = [c for c in FEATS if c not in DROP] + ["H"]
if DROP:
    print("dropped features:", DROP)

# ---------- 모델 ----------
params = dict(objective="binary", learning_rate=0.03, num_leaves=15, min_child_samples=50,
              feature_fraction=0.8, bagging_fraction=0.8, bagging_freq=1, lambda_l2=5.0, verbose=-1, seed=0)
dtr = lgb.Dataset(tr[X], tr.y)
dca = lgb.Dataset(ca[X], ca.y)
gbm = lgb.train(params, dtr, 1500, valid_sets=[dca], callbacks=[lgb.early_stopping(80, verbose=False)])
raw_ca, raw_te = gbm.predict(ca[X]), gbm.predict(te[X])
iso = IsotonicRegression(out_of_bounds="clip", y_min=0.001, y_max=0.999).fit(raw_ca, ca.y)
p_lgb = iso.predict(raw_te)

# 기준선 1: 기후 빈도 (학습 기간 H별 비율)
clim = tr.groupby("H").y.mean()
p_clim = te.H.map(clim).to_numpy()


def fit_lr_calibrated(tr_, ca_, cols, standardize=False):
    """현재값 유지(LR) 기준선을 LightGBM과 같은 조건으로: 2022까지 학습 + 2023(ca) 구간에서
    Isotonic 보정. LightGBM은 NaN을 자체 처리하지만 로지스틱 회귀는 못 받으므로 결측은
    학습 분포의 중앙값으로 채운다."""
    imputer = SimpleImputer(strategy="median").fit(tr_[cols])
    Xtr, Xca = imputer.transform(tr_[cols]), imputer.transform(ca_[cols])
    scaler = None
    if standardize:
        scaler = StandardScaler().fit(Xtr)
        Xtr, Xca = scaler.transform(Xtr), scaler.transform(Xca)
    lr = LogisticRegression(max_iter=2000).fit(Xtr, tr_.y)
    raw_ca = lr.predict_proba(Xca)[:, 1]
    iso = IsotonicRegression(out_of_bounds="clip", y_min=0.001, y_max=0.999).fit(raw_ca, ca_.y)
    return lr, iso, scaler, imputer


def predict_lr(lr, iso, scaler, imputer, df_, cols):
    Xd = imputer.transform(df_[cols])
    if scaler is not None:
        Xd = scaler.transform(Xd)
    return iso.predict(lr.predict_proba(Xd)[:, 1])


# 기준선 2(a): 현재값 유지 - 풍속·돌풍·H만 쓰는 로지스틱(기존과 동일한 특징, Isotonic 보정 추가)
lr_a, iso_a, sc_a, imp_a = fit_lr_calibrated(tr, ca, ["ws", "gust", "H"], standardize=False)
p_lr_a = predict_lr(lr_a, iso_a, sc_a, imp_a, te, ["ws", "gust", "H"])
# 기준선 2(b): 현재값 유지 - LightGBM과 같은 31개 특징(FEATS+H)을 표준화해서 쓰는 로지스틱
lr_b, iso_b, sc_b, imp_b = fit_lr_calibrated(tr, ca, X, standardize=True)
p_lr_b = predict_lr(lr_b, iso_b, sc_b, imp_b, te, X)

def ece(y, p, bins=10):
    b = np.minimum((p * bins).astype(int), bins - 1)
    return sum(abs(y[b == k].mean() - p[b == k].mean()) * (b == k).mean() for k in range(bins) if (b == k).any())

yte = te.y.to_numpy()
ref = brier_score_loss(yte, p_clim)
rep = []
for name, p in [("기후빈도", p_clim), ("현재값유지(LR-a:풍속·돌풍·H)", p_lr_a), ("현재값유지(LR-b:표준화31특징)", p_lr_b),
                ("LightGBM+보정", p_lgb), ("LightGBM(보정전)", raw_te)]:
    br = brier_score_loss(yte, p)
    rep.append(dict(model=name, brier=br, skill_vs_clim=1 - br / ref,
                    auc=roc_auc_score(yte, p) if len(set(yte)) > 1 else np.nan, ece=ece(yte, np.asarray(p))))
M = pd.DataFrame(rep).round(4)
print("\n[확률 품질 - 시험 기간]"); print(M.to_string(index=False))
M.to_csv(f"{a.out}/metrics.csv", index=False, encoding="utf-8-sig")

# H별 Brier
byH = []
for H in HOURS:
    m = (te.H == H).to_numpy()
    if m.sum() > 20 and len(set(yte[m])) > 1:
        byH.append(dict(H=H, n=int(m.sum()), pos=yte[m].mean().round(3),
                        brier_clim=brier_score_loss(yte[m], p_clim[m]), brier_lgb=brier_score_loss(yte[m], p_lgb[m]),
                        auc_lgb=roc_auc_score(yte[m], p_lgb[m])))
print("\n[H별]"); print(pd.DataFrame(byH).round(3).to_string(index=False))

# ---------- 단일 예측값 회귀 ----------
trr, car = tr.dropna(subset=["tgt"]), ca.dropna(subset=["tgt"])
reg = lgb.train(dict(objective="regression", learning_rate=0.03, num_leaves=15, min_child_samples=50,
                     feature_fraction=0.8, lambda_l2=5.0, verbose=-1, seed=0),
                lgb.Dataset(trr[X], trr.tgt), 1500, valid_sets=[lgb.Dataset(car[X], car.tgt)],
                callbacks=[lgb.early_stopping(80, verbose=False)])
fc = reg.predict(te[X])

# ---------- 정책 시뮬레이션 ----------
dr, bo, la = a.drone, a.boat, a.late


def build_pstar_H(ca_, HOURS_, dr, bo, la, delay):
    """H별 대기/통선 손익분기 확률(Pstar_H) 계산.

    delay==0: 모든 H에서 (la-bo)/(la-dr)와 동일한 상수값이 된다(기존 공식 그대로).
    delay>0: '열렸을 때 평균 대기시간' w1(H)을 보정구간(ca)에서 추정해
      E[비용|대기] = P*(dr+delay*w1(H)) + (1-P)*(la+delay*H) = bo
    를 P에 대해 풀어 H별 임계값을 쓴다(단일 스칼라 P*는 쓸 수 없음).
    """
    w1 = {}
    global_w1 = ca_.loc[ca_.y == 1, "wait_hours"].mean() if (ca_.y == 1).any() else 0.0
    for H in HOURS_:
        sub = ca_[(ca_.H == H) & (ca_.y == 1)]
        w1[H] = sub.wait_hours.mean() if len(sub) > 0 else global_w1
    pstar_H = {}
    for H in HOURS_:
        denom = (dr + delay * w1[H]) - (la + delay * H)
        if denom >= 0:
            print(f"[경고] H={H}: 지연비용이 너무 커서 대기 쪽 비용이 통선보다 작아지지 않음(denom={denom:.3f}). "
                  f"Pstar_H 방향이 역전될 수 있음.")
        pstar_H[H] = (bo - la - delay * H) / denom
    return pstar_H, w1


if DELAY > 0:
    print(f"\n[지연비용 안내] --delay={DELAY} > 0 이므로 단일 P*(=(la-bo)/(la-dr)) 대신 H별 Pstar_H를 쓴다. "
          f"Pstar_H는 보정구간(ca)에서 추정한 '열렸을 때 평균 대기시간'을 반영해 H마다 다르게 계산된다. "
          f"(delay=0이면 모든 H에서 기존 스칼라 P*와 동일)")

pstar_H, w1 = build_pstar_H(ca, HOURS, dr, bo, la, DELAY)
pstar = pstar_H[HOURS[0]]  # delay=0이면 모든 H에서 동일(기존 스칼라 P*와 같음). 로그 출력용.
pstar_arr = te.H.map(pstar_H).to_numpy()
print(f"Pstar_H={ {h: round(v,4) for h,v in pstar_H.items()} }  "
      f"(w1(H)=열렸을 때 평균 대기시간(h)={ {h: round(v,3) for h,v in w1.items()} })")
wait_cost = np.where(yte == 1, dr + DELAY * te.wait_hours.to_numpy(), la + DELAY * te.H.to_numpy())
wait_dec = {  # 정책별 '기다린다' 결정 여부
    "항상 대기": np.ones(len(te), bool),
    "항상 통선": np.zeros(len(te), bool),
    "남은 시간 H만 보는 규칙(기후빈도≥P*)": p_clim >= pstar_arr,
    "단일 예측값(풍속 예보)": fc <= a.thr,
    "현재값 유지(LR-a: 풍속·돌풍·H) 확률≥P*": p_lr_a >= pstar_arr,
    "현재값 유지(LR-b: 표준화 31특징) 확률≥P*": p_lr_b >= pstar_arr,
    "확률 기반(P≥P*)": p_lgb >= pstar_arr,
    "(참고) 정답 아는 경우": yte == 1,
}
# 확인: H규칙/LR-a/LR-b/확률기반이 모두 "같은" H별 Pstar_H(pstar_arr)로 대기 여부를 결정하는지.
# wait_dec 구성에서 네 정책이 전부 같은 pstar_arr 변수(아래)를 비교에 쓰므로 코드상 보장된다.
_shared_threshold_policies = ["남은 시간 H만 보는 규칙(기후빈도≥P*)", "현재값 유지(LR-a: 풍속·돌풍·H) 확률≥P*",
                              "현재값 유지(LR-b: 표준화 31특징) 확률≥P*", "확률 기반(P≥P*)"]
print(f"[확인] {_shared_threshold_policies} 네 정책은 모두 같은 pstar_arr(Pstar_H에서 유도, id={id(pstar_arr)})을 "
      f"'대기' 결정 기준으로 쓴다. (단일 예측값 정책은 확률이 아니라 풍속 예보 자체를 thr와 비교하므로 제외)")
pol = {k: np.where(w, wait_cost, bo) for k, w in wait_dec.items()}
late_flag = {k: w & (yte == 0) for k, w in wait_dec.items()}
boat_flag = {k: (~w) | (w & (yte == 0)) for k, w in wait_dec.items()}
days = te.t.dt.date.to_numpy()
ud = np.unique(days)
BOOT_AGAINST = "확률 기반(P≥P*)"
rng = np.random.default_rng(0)
pol_rows = []
for k, c in pol.items():
    pol_rows.append(dict(policy=k, cost_per_order=c.mean(), late_rate=late_flag[k].mean(), boat_rate=boat_flag[k].mean()))
Pol = pd.DataFrame(pol_rows)
# 일 단위 블록 부트스트랩: 확률 기반 vs 각 기준 정책 비용 차이
dayidx = {d: np.where(days == d)[0] for d in ud}
def boot(a_, b_, B=2000):
    diffs = []
    for _ in range(B):
        s = rng.choice(len(ud), len(ud))
        ii = np.concatenate([dayidx[ud[j]] for j in s])
        diffs.append(a_[ii].mean() - b_[ii].mean())
    return np.percentile(diffs, [2.5, 97.5])
for k in ["항상 대기", "항상 통선", "남은 시간 H만 보는 규칙(기후빈도≥P*)", "단일 예측값(풍속 예보)",
          "현재값 유지(LR-a: 풍속·돌풍·H) 확률≥P*", "현재값 유지(LR-b: 표준화 31특징) 확률≥P*"]:
    lo, hi = boot(pol[BOOT_AGAINST], pol[k])
    Pol.loc[Pol.policy == k, "prob_minus_this_CI95"] = f"[{lo:.2f}, {hi:.2f}]"
Pol = Pol.round(3)
print(f"\n[정책 비교] 비용단위=만원, delay={DELAY}, Pstar_H={ {h: round(v,3) for h,v in pstar_H.items()} }, "
      f"시험 주문 {len(te)}건, 시험 일수 {len(ud)}")
print(Pol.to_string(index=False))
print("  (CI는 '확률 기반 − 해당 정책' 주문당 비용 차이의 95% 구간. 0보다 작고 0을 안 넘으면 확률 기반이 더 쌈)")
Pol.to_csv(f"{a.out}/policy.csv", index=False, encoding="utf-8-sig")

# ---------- (신규) 확률 기반 vs LR-a/LR-b/H규칙 날짜단위 부트스트랩 95% CI ----------
# 위 Pol의 prob_minus_this_CI95는 문자열이라 "0을 포함하는지"를 바로 못 본다.
# 세 비교(LR-a, LR-b, H규칙)만 따로 뽑아 수치형 CI + 0 포함 여부를 csv로 남긴다.
def bootstrap_ci_table(pol_, boot_against, compare_keys, days_, B=2000, seed=1):
    ud_ = np.unique(days_)
    dayidx_ = {d: np.where(days_ == d)[0] for d in ud_}
    rng_ = np.random.default_rng(seed)
    rows_ = []
    for k in compare_keys:
        diffs = []
        for _ in range(B):
            s = rng_.choice(len(ud_), len(ud_))
            ii = np.concatenate([dayidx_[ud_[j]] for j in s])
            diffs.append(pol_[boot_against][ii].mean() - pol_[k][ii].mean())
        lo_, hi_ = np.percentile(diffs, [2.5, 97.5])
        mean_diff = pol_[boot_against].mean() - pol_[k].mean()
        rows_.append(dict(comparison=f"{boot_against} - {k}", mean_diff=mean_diff, ci_lo=lo_, ci_hi=hi_,
                          contains_zero=bool(lo_ <= 0 <= hi_)))
    return pd.DataFrame(rows_).round(4)


CI_TARGETS = ["현재값 유지(LR-a: 풍속·돌풍·H) 확률≥P*", "현재값 유지(LR-b: 표준화 31특징) 확률≥P*",
              "남은 시간 H만 보는 규칙(기후빈도≥P*)"]
CI_tbl = bootstrap_ci_table(pol, BOOT_AGAINST, CI_TARGETS, days)
print(f"\n[신규] 확률기반 vs LR-a/LR-b/H규칙 비용차이, 날짜단위 부트스트랩 95% CI (thr={a.thr})")
print(CI_tbl.to_string(index=False))
CI_tbl.to_csv(f"{a.out}/ci_vs_prob.csv", index=False, encoding="utf-8-sig")

# 비용 가정 민감도: 늦은 전환 비용 x 지연비용(delay)을 바꿔도 결론이 유지되는가
# delay=0 행은 기존 수식과 동일. delay=1,2 행을 추가해 지연비용 가정에 대한 정책 비교 결론을 확인한다.
sens = []
for delay_s in (0, 1, 2):
    for L in (20, 25, 30, 40, 60):
        pstar_H_s, _ = build_pstar_H(ca, HOURS, dr, bo, L, delay_s)
        pstar_arr_s = te.H.map(pstar_H_s).to_numpy()
        wc = np.where(yte == 1, dr + delay_s * te.wait_hours.to_numpy(), L + delay_s * te.H.to_numpy())
        row = dict(delay=delay_s, late_cost=L)
        row.update({f"Pstar_H{H}": round(pstar_H_s[H], 3) for H in HOURS})
        row.update(dict(
            always_wait=wc.mean(), always_boat=bo,
            H_rule=np.where(p_clim >= pstar_arr_s, wc, bo).mean(),
            single=np.where(fc <= a.thr, wc, bo).mean(),
            LR_a=np.where(p_lr_a >= pstar_arr_s, wc, bo).mean(),
            LR_b=np.where(p_lr_b >= pstar_arr_s, wc, bo).mean(),
            prob=np.where(p_lgb >= pstar_arr_s, wc, bo).mean(),
        ))
        sens.append(row)
S_ = pd.DataFrame(sens).round(3)
print("\n[민감도: 늦은 전환 비용 x 지연비용]"); print(S_.to_string(index=False))
S_.to_csv(f"{a.out}/sensitivity.csv", index=False, encoding="utf-8-sig")

# ---------- (신규) delay=0,1,2일 때 7개 정책 전체를 한 표로 ----------
# sensitivity.csv는 late_cost도 같이 바꾸는 그리드라 보기 번거롭다. 실제 --late(a.late) 값에서만
# delay=0,1,2를 비교하는 표를 따로 만든다. H규칙/LR-a/LR-b/확률기반은 위에서 확인한 같은 pstar_arr
# 방식(H별 Pstar_H)을 delay별로 다시 구해 쓴다.
delay_rows = []
for delay_s in (0, 1, 2):
    pstar_H_s, _ = build_pstar_H(ca, HOURS, dr, bo, la, delay_s)
    pstar_arr_s = te.H.map(pstar_H_s).to_numpy()
    wc = np.where(yte == 1, dr + delay_s * te.wait_hours.to_numpy(), la + delay_s * te.H.to_numpy())
    dec_s = {
        "항상 대기": np.ones(len(te), bool),
        "항상 통선": np.zeros(len(te), bool),
        "남은 시간 H만 보는 규칙(기후빈도≥P*)": p_clim >= pstar_arr_s,
        "단일 예측값(풍속 예보)": fc <= a.thr,
        "현재값 유지(LR-a: 풍속·돌풍·H) 확률≥P*": p_lr_a >= pstar_arr_s,
        "현재값 유지(LR-b: 표준화 31특징) 확률≥P*": p_lr_b >= pstar_arr_s,
        "확률 기반(P≥P*)": p_lgb >= pstar_arr_s,
    }
    row = dict(delay=delay_s)
    for k, w in dec_s.items():
        row[k] = np.where(w, wc, bo).mean()
    delay_rows.append(row)
Delay_tbl = pd.DataFrame(delay_rows).round(3)
print(f"\n[신규] delay=0,1,2에서 전체 정책 비용 비교(late={la}, thr={a.thr})")
print(Delay_tbl.to_string(index=False))
Delay_tbl.to_csv(f"{a.out}/delay_all_policies.csv", index=False, encoding="utf-8-sig")


def policy_table(te_, yte_, decisions, wait_cost_, bo, boot_against, B=2000, seed=0):
    """정책별 비용표 + 일단위 블록부트스트랩 CI. 메인 정책표(Pol) 만들 때 쓰던 로직을
    표본 의존성 점검(상위 10일 제외/롤링 검증)에도 그대로 재사용하기 위해 함수로 분리."""
    days_ = te_.t.dt.date.to_numpy()
    ud_ = np.unique(days_)
    pol_ = {k: np.where(w, wait_cost_, bo) for k, w in decisions.items()}
    late_flag_ = {k: w & (yte_ == 0) for k, w in decisions.items()}
    boat_flag_ = {k: (~w) | (w & (yte_ == 0)) for k, w in decisions.items()}
    rows_ = [dict(policy=k, cost_per_order=pol_[k].mean(), late_rate=late_flag_[k].mean(),
                  boat_rate=boat_flag_[k].mean()) for k in decisions]
    Pol_ = pd.DataFrame(rows_)
    if len(ud_) >= 2 and boot_against in pol_:
        rng_ = np.random.default_rng(seed)
        dayidx_ = {d: np.where(days_ == d)[0] for d in ud_}

        def boot_(x_, y_):
            diffs = []
            for _ in range(B):
                s = rng_.choice(len(ud_), len(ud_))
                ii = np.concatenate([dayidx_[ud_[j]] for j in s])
                diffs.append(x_[ii].mean() - y_[ii].mean())
            return np.percentile(diffs, [2.5, 97.5])

        for k in decisions:
            if k == boot_against:
                continue
            lo_, hi_ = boot_(pol_[boot_against], pol_[k])
            Pol_.loc[Pol_.policy == k, "prob_minus_this_CI95"] = f"[{lo_:.2f}, {hi_:.2f}]"
    return Pol_.round(3), pol_


# ---------- 표본 의존성(a-1): 상위 10일(확률 기반 정책 "비용 합" 기준) 제외 ----------
# (기존 robust_top10_excluded.csv와 같은 방식. 파일명만 _by_cost로 바꿔 보존)
day_cost = pd.Series(pol[BOOT_AGAINST], index=days).groupby(level=0).sum().sort_values(ascending=False)
top10_days_cost = set(day_cost.head(10).index)
mask_keep_cost = ~pd.Series(days).isin(top10_days_cost).to_numpy()
print(f"\n[표본 의존성 a-1: 비용 기준] '확률 기반' 비용 합이 가장 큰 상위 10일 제외: {sorted(top10_days_cost)}")
dec_keep_cost = {k: w[mask_keep_cost] for k, w in wait_dec.items()}
Pol_top10_cost, _ = policy_table(te[mask_keep_cost], yte[mask_keep_cost], dec_keep_cost, wait_cost[mask_keep_cost],
                                  bo, BOOT_AGAINST)
print(Pol_top10_cost.to_string(index=False))
Pol_top10_cost.to_csv(f"{a.out}/robust_top10_excluded_by_cost.csv", index=False, encoding="utf-8-sig")

# ---------- 표본 의존성(a-2): 상위 10일(평가 "행 수"가 가장 많은 날, 정책과 무관) 제외 ----------
day_rowcount = pd.Series(days).groupby(pd.Series(days)).size().sort_values(ascending=False)
top10_days_rowcount = set(day_rowcount.head(10).index)
mask_keep_rowcount = ~pd.Series(days).isin(top10_days_rowcount).to_numpy()
print(f"\n[표본 의존성 a-2: 행 수 기준] 평가 행 수가 가장 많은 상위 10일 제외 "
      f"(일별 건수: { {str(d): int(day_rowcount[d]) for d in sorted(top10_days_rowcount)} }): "
      f"{sorted(top10_days_rowcount)}")
dec_keep_rowcount = {k: w[mask_keep_rowcount] for k, w in wait_dec.items()}
Pol_top10_rowcount, _ = policy_table(te[mask_keep_rowcount], yte[mask_keep_rowcount], dec_keep_rowcount,
                                      wait_cost[mask_keep_rowcount], bo, BOOT_AGAINST)
print(Pol_top10_rowcount.to_string(index=False))
Pol_top10_rowcount.to_csv(f"{a.out}/robust_top10_excluded_by_rowcount.csv", index=False, encoding="utf-8-sig")

# ---------- 표본 의존성(b): 2021 학습 / 2022 보정 / 2023 시험 롤링 검증 ----------
tr2_end, ca2_end = pd.Timestamp("2021-12-31"), pd.Timestamp("2022-12-31")
tr2 = D[D.t <= tr2_end - P]
ca2 = D[(D.t >= tr2_end) & (D.t <= ca2_end - P)]
te2 = D[(D.t >= ca2_end) & (D.t < pd.Timestamp("2024-01-01"))]
print(f"\n[표본 의존성 b: 롤링 검증] train<= {tr2_end.date()} n={len(tr2)} | calib<= {ca2_end.date()} n={len(ca2)} | "
      f"test(2023) n={len(te2)}")
if len(tr2) > 0 and len(ca2) > 0 and len(te2) > 0:
    params2 = dict(objective="binary", learning_rate=0.03, num_leaves=15, min_child_samples=50,
                    feature_fraction=0.8, bagging_fraction=0.8, bagging_freq=1, lambda_l2=5.0, verbose=-1, seed=0)
    gbm2 = lgb.train(params2, lgb.Dataset(tr2[X], tr2.y), 1500, valid_sets=[lgb.Dataset(ca2[X], ca2.y)],
                      callbacks=[lgb.early_stopping(80, verbose=False)])
    raw_ca2, raw_te2 = gbm2.predict(ca2[X]), gbm2.predict(te2[X])
    iso2 = IsotonicRegression(out_of_bounds="clip", y_min=0.001, y_max=0.999).fit(raw_ca2, ca2.y)
    p_lgb2 = iso2.predict(raw_te2)

    lr_a2, iso_a2, sc_a2, imp_a2 = fit_lr_calibrated(tr2, ca2, ["ws", "gust", "H"], standardize=False)
    p_lr_a2 = predict_lr(lr_a2, iso_a2, sc_a2, imp_a2, te2, ["ws", "gust", "H"])
    lr_b2, iso_b2, sc_b2, imp_b2 = fit_lr_calibrated(tr2, ca2, X, standardize=True)
    p_lr_b2 = predict_lr(lr_b2, iso_b2, sc_b2, imp_b2, te2, X)

    clim2 = tr2.groupby("H").y.mean()
    p_clim2 = te2.H.map(clim2).to_numpy()

    trr2, car2 = tr2.dropna(subset=["tgt"]), ca2.dropna(subset=["tgt"])
    reg2 = lgb.train(dict(objective="regression", learning_rate=0.03, num_leaves=15, min_child_samples=50,
                          feature_fraction=0.8, lambda_l2=5.0, verbose=-1, seed=0),
                     lgb.Dataset(trr2[X], trr2.tgt), 1500, valid_sets=[lgb.Dataset(car2[X], car2.tgt)],
                     callbacks=[lgb.early_stopping(80, verbose=False)])
    fc2 = reg2.predict(te2[X])

    pstar_H2, _ = build_pstar_H(ca2, HOURS, dr, bo, la, DELAY)
    pstar_arr2 = te2.H.map(pstar_H2).to_numpy()
    yte2 = te2.y.to_numpy()
    wait_cost2 = np.where(yte2 == 1, dr + DELAY * te2.wait_hours.to_numpy(), la + DELAY * te2.H.to_numpy())
    dec2 = {
        "항상 대기": np.ones(len(te2), bool),
        "항상 통선": np.zeros(len(te2), bool),
        "남은 시간 H만 보는 규칙(기후빈도≥P*)": p_clim2 >= pstar_arr2,
        "단일 예측값(풍속 예보)": fc2 <= a.thr,
        "현재값 유지(LR-a: 풍속·돌풍·H) 확률≥P*": p_lr_a2 >= pstar_arr2,
        "현재값 유지(LR-b: 표준화 31특징) 확률≥P*": p_lr_b2 >= pstar_arr2,
        "확률 기반(P≥P*)": p_lgb2 >= pstar_arr2,
        "(참고) 정답 아는 경우": yte2 == 1,
    }
    Pol_roll, _ = policy_table(te2, yte2, dec2, wait_cost2, bo, BOOT_AGAINST)
    print(Pol_roll.to_string(index=False))
    Pol_roll.to_csv(f"{a.out}/robust_rolling_2023test.csv", index=False, encoding="utf-8-sig")
else:
    print("[경고] 롤링 검증용 데이터가 부족해 건너뜀")

# ---------- 신뢰도 곡선 ----------
try:
    import matplotlib; matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager as fm
    for fp in ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "/System/Library/Fonts/AppleSDGothicNeo.ttc"):
        if os.path.exists(fp):
            fm.fontManager.addfont(fp); plt.rcParams["font.family"] = fm.FontProperties(fname=fp).get_name(); break
    plt.rcParams["axes.unicode_minus"] = False
    fig, ax = plt.subplots(figsize=(5, 5))
    ax.plot([0, 1], [0, 1], "--", c="gray", lw=1)
    for nm, p, c in [("LightGBM+보정", p_lgb, "#2f6fd6"), ("현재값유지(LR-a)", p_lr_a, "#d6772f"),
                     ("현재값유지(LR-b)", p_lr_b, "#2fa65a")]:
        b = np.minimum((np.asarray(p) * 10).astype(int), 9)
        xs = [p[b == k].mean() for k in range(10) if (b == k).sum() > 10]
        ys = [yte[b == k].mean() for k in range(10) if (b == k).sum() > 10]
        ax.plot(xs, ys, "o-", label=nm, c=c)
    ax.set_xlabel("예측 확률"); ax.set_ylabel("실제 비율"); ax.set_title("신뢰도 곡선(시험 기간)"); ax.legend()
    fig.tight_layout(); fig.savefig(f"{a.out}/reliability.png", dpi=160)
except Exception as ex:
    print("plot skipped:", ex)

# ---------- 저장 ----------
imp = pd.Series(gbm.feature_importance("gain"), index=X).sort_values(ascending=False)
print("\n[중요 특징 상위 8]"); print((imp / imp.sum()).head(8).round(3).to_string())
dump(dict(gbm=gbm, iso=iso, lr_a=lr_a, iso_a=iso_a, imp_a=imp_a, lr_b=lr_b, iso_b=iso_b, scaler_b=sc_b, imp_b=imp_b,
          feats=X, thr=a.thr, pstar_H=pstar_H, w1=w1,
          costs=dict(drone=dr, boat=bo, late=la, delay=DELAY)), f"{a.out}/model.joblib")
out = te[["t", "H", "ws", "gust", "y"]].copy()
out["p_lgb"], out["p_clim"], out["p_lr_a"], out["p_lr_b"], out["fc_ws"] = p_lgb, p_clim, p_lr_a, p_lr_b, fc
out.to_csv(f"{a.out}/test_predictions.csv", index=False, encoding="utf-8-sig")
json.dump(dict(thr=a.thr, delay=DELAY, pstar_H={str(k): v for k, v in pstar_H.items()},
               train_end=str(tr_end), calib_end=str(ca_end), n_train=len(tr), n_calib=len(ca), n_test=len(te),
               test_days=int(len(ud)), files=len(files)), open(f"{a.out}/meta.json", "w"), ensure_ascii=False, indent=1)
print("\nsaved ->", a.out)
