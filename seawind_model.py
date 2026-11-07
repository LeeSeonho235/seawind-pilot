"""SeaWind Pilot - 비행창 확률 모델 + 정책 시뮬레이션.

사용:
  python3 seawind_model.py "데이터폴더/MARINE_LH_984_MI_*.csv" --thr 12 --out out12

입력: 기상청 오륙도(984) 1분 CSV (cp949). 여러 해를 한 번에 넣으면 된다.
출력(out 폴더): metrics.csv, policy.csv, reliability.png, model.joblib, test_predictions.csv, summary.txt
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
ap.add_argument("--out", default="out")
ap.add_argument("--drop", default="", help="학습에서 뺄 특징(쉼표). 예: doy_sin,doy_cos")
a = ap.parse_args()
os.makedirs(a.out, exist_ok=True)
HOURS = [int(x) for x in a.hours.split(",")]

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
    d = pd.DataFrame(Fv[pos], columns=FEATS)
    d["H"], d["y"], d["tgt"], d["t"], d["pos"] = H, y.astype(int), tgt, df.index[pos], pos
    rows.append(d)
D = pd.concat(rows, ignore_index=True)
D = D.dropna(subset=["ws", "ws_mean10", "ws_mean60"]).reset_index(drop=True)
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
pstar = (la - bo) / (la - dr)
wait_cost = np.where(yte == 1, dr, la)
wait_dec = {  # 정책별 '기다린다' 결정 여부
    "항상 대기": np.ones(len(te), bool),
    "항상 통선": np.zeros(len(te), bool),
    "남은 시간 H만 보는 규칙(기후빈도≥P*)": p_clim >= pstar,
    "단일 예측값(풍속 예보)": fc <= a.thr,
    "현재값 유지(LR-a: 풍속·돌풍·H) 확률≥P*": p_lr_a >= pstar,
    "현재값 유지(LR-b: 표준화 31특징) 확률≥P*": p_lr_b >= pstar,
    "확률 기반(P≥P*)": p_lgb >= pstar,
    "(참고) 정답 아는 경우": yte == 1,
}
pol = {k: np.where(w, wait_cost, bo) for k, w in wait_dec.items()}
late_flag = {k: w & (yte == 0) for k, w in wait_dec.items()}
boat_flag = {k: (~w) | (w & (yte == 0)) for k, w in wait_dec.items()}
days = te.t.dt.date.to_numpy()
ud = np.unique(days)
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
    lo, hi = boot(pol["확률 기반(P≥P*)"], pol[k])
    Pol.loc[Pol.policy == k, "prob_minus_this_CI95"] = f"[{lo:.2f}, {hi:.2f}]"
Pol = Pol.round(3)
print(f"\n[정책 비교] 비용단위=만원, P*={pstar:.3f}, 시험 주문 {len(te)}건, 시험 일수 {len(ud)}")
print(Pol.to_string(index=False))
print("  (CI는 '확률 기반 − 해당 정책' 주문당 비용 차이의 95% 구간. 0보다 작고 0을 안 넘으면 확률 기반이 더 쌈)")
Pol.to_csv(f"{a.out}/policy.csv", index=False, encoding="utf-8-sig")

# 비용 가정 민감도: 늦은 전환 비용을 바꿔도 결론이 유지되는가
sens = []
for L in (20, 25, 30, 40, 60):
    ps = (L - bo) / (L - dr)
    wc = np.where(yte == 1, dr, L)
    sens.append(dict(late_cost=L, Pstar=round(ps, 3), always_wait=wc.mean(), always_boat=bo,
                     H_rule=np.where(p_clim >= ps, wc, bo).mean(), single=np.where(fc <= a.thr, wc, bo).mean(),
                     LR_a=np.where(p_lr_a >= ps, wc, bo).mean(), LR_b=np.where(p_lr_b >= ps, wc, bo).mean(),
                     prob=np.where(p_lgb >= ps, wc, bo).mean()))
S_ = pd.DataFrame(sens).round(3)
print("\n[민감도: 늦은 전환 비용]"); print(S_.to_string(index=False))
S_.to_csv(f"{a.out}/sensitivity.csv", index=False, encoding="utf-8-sig")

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
          feats=X, thr=a.thr, pstar=pstar, costs=dict(drone=dr, boat=bo, late=la)), f"{a.out}/model.joblib")
out = te[["t", "H", "ws", "gust", "y"]].copy()
out["p_lgb"], out["p_clim"], out["p_lr_a"], out["p_lr_b"], out["fc_ws"] = p_lgb, p_clim, p_lr_a, p_lr_b, fc
out.to_csv(f"{a.out}/test_predictions.csv", index=False, encoding="utf-8-sig")
json.dump(dict(thr=a.thr, pstar=pstar, train_end=str(tr_end), calib_end=str(ca_end), n_train=len(tr), n_calib=len(ca), n_test=len(te),
               test_days=int(len(ud)), files=len(files)), open(f"{a.out}/meta.json", "w"), ensure_ascii=False, indent=1)
print("\nsaved ->", a.out)
