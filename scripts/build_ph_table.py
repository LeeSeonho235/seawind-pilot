"""p_h 조회표 생성 - SeaWind Pilot 새 기획(상황기반 배송 의사결정)용.

의미: "현재 풍속이 기준(thr)을 초과했을 때, 지금부터 H시간 안에 30분 연속 비행창이 열릴 확률
(2024 테스트 기간, 2023년 구간으로 보정한 LightGBM 예측 p_lgb)을 풍속 2m/s 구간별로 요약한
조회표"이다. 구간 평균이므로 모델이 실제로 쓰는 다른 입력(돌풍, 추세 등)은 사라진다.

입력: out{thr}_v2/test_predictions.csv (encoding=utf-8-sig, 컬럼 t,H,ws,gust,y,p_lgb,...).
thr=10이 엔진 기본값. thr=12는 Q&A용 민감도 표만 생성하고 엔진 기본값에는 쓰지 않는다.
두 thr의 데이터는 합치지 않는다.

출력(data/): ph_table_thr{thr}.csv(모든 thr), ph_table_thr10.json(thr=10만),
ph_table_build_log.txt(누적 로그), ph_table_hashes.txt(현재 data/ 산출물 전체 재계산).

기존 out*/ 폴더는 읽기만 하고 절대 쓰지 않는다.
"""
import argparse
import hashlib
import json
import os
from datetime import datetime, timezone

import numpy as np
import pandas as pd

HOURS = [1, 2, 3, 4, 6]
MIN_N = 20
BIN_WIDTH = 2.0

ap = argparse.ArgumentParser()
ap.add_argument("--thr", type=int, default=10, choices=[10, 12])
ap.add_argument("--in", dest="infile", default=None,
                help="기본값: out{thr}_v2/test_predictions.csv")
ap.add_argument("--out", default="data")
a = ap.parse_args()

THR = a.thr
INFILE = a.infile or f"out{THR}_v2/test_predictions.csv"
OUTDIR = a.out
os.makedirs(OUTDIR, exist_ok=True)

log_lines = []


def log(s=""):
    print(s)
    log_lines.append(str(s))


log(f"===== p_h 조회표 생성 (thr={THR}) =====")
log(f"입력: {INFILE} (encoding=utf-8-sig)")
df = pd.read_csv(INFILE, encoding="utf-8-sig")
df["t"] = pd.to_datetime(df["t"])
n_total = len(df)
ws_min, ws_max = df["ws"].min(), df["ws"].max()
log(f"행수={n_total}, ws 범위=[{ws_min:.1f}, {ws_max:.1f}], H 분포={df['H'].value_counts().sort_index().to_dict()}")

# ---------- 원시 2m/s 구간 ----------
edges = list(np.arange(THR, np.ceil(ws_max / BIN_WIDTH) * BIN_WIDTH + BIN_WIDTH, BIN_WIDTH))
if edges[-1] <= ws_max:
    edges.append(edges[-1] + BIN_WIDTH)
n_raw_bins = len(edges) - 1
df["raw_bin"] = np.clip(np.searchsorted(edges, df["ws"].to_numpy(), side="right") - 1, 0, n_raw_bins - 1)
log(f"원시 ws 구간 경계: {edges}")

# 원시 구간별, H별 셀 통계
cell = (df.groupby(["raw_bin", "H"])
          .agg(n=("p_lgb", "size"), p_mean_raw=("p_lgb", "mean"), open_rate=("y", "mean"))
          .reset_index())


def cell_lookup(raw_bin, H):
    row = cell[(cell.raw_bin == raw_bin) & (cell.H == H)]
    if len(row) == 0:
        return dict(n=0, p_mean_raw=np.nan, open_rate=np.nan)
    r = row.iloc[0]
    return dict(n=int(r.n), p_mean_raw=float(r.p_mean_raw), open_rate=float(r.open_rate))


# ---------- 병합(D1): ws 증가 방향 누적, 5개 H 중 최소 표본수 >= MIN_N 될 때까지 ----------
groups = []  # 각 원소: list of raw_bin indices
cur = []
for rb in range(n_raw_bins):
    cur.append(rb)
    acc_n = {H: sum(cell_lookup(rb2, H)["n"] for rb2 in cur) for H in HOURS}
    if min(acc_n.values()) >= MIN_N:
        groups.append(cur)
        cur = []
if cur:
    if groups:
        groups[-1] = groups[-1] + cur
    else:
        groups.append(cur)
log(f"원시 {n_raw_bins}개 구간 -> 병합 후 {len(groups)}개 행")

# ---------- 행별 집계 + 단조성 보정 ----------
rows = []
merge_log = []
for g in groups:
    ws_lo, ws_hi = edges[g[0]], edges[g[-1] + 1]
    merged_from = [f"{edges[rb]:.0f}-{edges[rb+1]:.0f}" for rb in g]
    if len(g) > 1:
        merge_log.append(f"  [{ws_lo:.0f},{ws_hi:.0f}) <- {merged_from}")
    row = dict(ws_lo=float(ws_lo), ws_hi=float(ws_hi), merged_from=",".join(merged_from))
    p_mono_prev = None
    h_data = {}
    for H in HOURS:
        acc_n = sum(cell_lookup(rb, H)["n"] for rb in g)
        if acc_n > 0:
            tot_p = sum(cell_lookup(rb, H)["n"] * cell_lookup(rb, H)["p_mean_raw"] for rb in g)
            tot_y = sum(cell_lookup(rb, H)["n"] * cell_lookup(rb, H)["open_rate"] for rb in g)
            p_raw = tot_p / acc_n
            open_rate = tot_y / acc_n
        else:
            p_raw, open_rate = np.nan, np.nan
        p_mono = p_raw if p_mono_prev is None else max(p_mono_prev, p_raw)
        adjusted = bool(p_mono_prev is not None and not np.isnan(p_raw) and p_mono != p_raw)
        p_mono_prev = p_mono if not np.isnan(p_mono) else p_mono_prev
        low_conf = bool(acc_n < MIN_N)
        h_data[H] = dict(n=int(acc_n), p_mean_raw=round(float(p_raw), 4) if acc_n else None,
                          p_mean_mono=round(float(p_mono), 4) if acc_n else None,
                          adjusted=adjusted, open_rate=round(float(open_rate), 4) if acc_n else None,
                          low_confidence=low_conf)
    row["H"] = h_data
    rows.append(row)

if merge_log:
    log("병합 내역(원시 구간 2개 이상 합쳐진 행):")
    for line in merge_log:
        log(line)
else:
    log("병합 내역: 없음(모든 원시 구간이 처음부터 n>=20)")

# ---------- 보고: 예측평균 vs 실제비율 차이 ----------
log("\n[행별] 예측평균(p_mean_mono) vs 실제개장비율(open_rate) 차이")
for row in rows:
    diffs = []
    for H in HOURS:
        d = row["H"][H]
        if d["n"] > 0:
            diffs.append(abs(d["p_mean_mono"] - d["open_rate"]))
    if diffs:
        log(f"  [{row['ws_lo']:.0f},{row['ws_hi']:.0f}) 평균|차이|={np.mean(diffs):.4f} (H별: "
            + ", ".join(f"H{H}={abs(row['H'][H]['p_mean_mono']-row['H'][H]['open_rate']):.3f}"
                        for H in HOURS if row['H'][H]['n'] > 0) + ")")
log("주의: 위 차이는 보정(calibration)에 쓰인 2023년 구간이 아니라 전부 2024 테스트 기간 값이므로 "
    "순환 검증(같은 데이터로 보정하고 평가)이 아니다.")

metrics_path = f"out{THR}_v2/metrics.csv"
if os.path.exists(metrics_path):
    m = pd.read_csv(metrics_path, encoding="utf-8-sig")
    lgb_row = m[m["model"].str.contains("LightGBM\\+보정", regex=True)]
    if len(lgb_row):
        bss = float(lgb_row.iloc[0]["skill_vs_clim"])
        log(f"\n모델 품질(참고, {metrics_path}에서 읽음): 기후빈도 대비 BSS(Brier Skill Score) = {bss:.4f}")

low_conf_rows = sum(1 for row in rows for H in HOURS if row["H"][H]["low_confidence"])
adjusted_cells = sum(1 for row in rows for H in HOURS if row["H"][H]["adjusted"])
log(f"\n요약: 행수={len(rows)}, 저신뢰 셀(n<{MIN_N})={low_conf_rows}, 단조성 보정된 셀={adjusted_cells}")

# ---------- 출력 ----------
if THR == 10:
    out_json = dict(thr=THR, source=INFILE, generated_at=datetime.now(timezone.utc).isoformat(),
                     min_n=MIN_N, bin_width=BIN_WIDTH, hours=HOURS,
                     rows=[dict(ws_lo=r["ws_lo"], ws_hi=r["ws_hi"], merged_from=r["merged_from"],
                                H={str(H): r["H"][H] for H in HOURS}) for r in rows])
    json_path = os.path.join(OUTDIR, f"ph_table_thr{THR}.json")
    json.dump(out_json, open(json_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    log(f"\nsaved -> {json_path}")

csv_rows = []
for r in rows:
    for H in HOURS:
        d = r["H"][H]
        csv_rows.append(dict(ws_lo=r["ws_lo"], ws_hi=r["ws_hi"], merged_from=r["merged_from"], H=H,
                              n=d["n"], p_mean_raw=d["p_mean_raw"], p_mean_mono=d["p_mean_mono"],
                              adjusted=d["adjusted"], open_rate=d["open_rate"],
                              low_confidence=d["low_confidence"]))
csv_path = os.path.join(OUTDIR, f"ph_table_thr{THR}.csv")
pd.DataFrame(csv_rows).to_csv(csv_path, index=False, encoding="utf-8-sig")
log(f"saved -> {csv_path}")

# ---------- 로그 저장(누적: thr10/thr12 두 번 실행해도 보존) ----------
log_path = os.path.join(OUTDIR, "ph_table_build_log.txt")
mode = "a" if os.path.exists(log_path) else "w"
with open(log_path, mode, encoding="utf-8") as f:
    if mode == "a":
        f.write("\n")
    f.write("\n".join(log_lines) + "\n")
print(f"saved -> {log_path} (mode={mode})")

# ---------- 해시(현재 data/ph_table_* 산출물 전체 재계산) ----------
hash_path = os.path.join(OUTDIR, "ph_table_hashes.txt")
targets = sorted(fn for fn in os.listdir(OUTDIR)
                  if fn.startswith("ph_table_") and fn not in ("ph_table_hashes.txt", "ph_table_build_log.txt"))
with open(hash_path, "w", encoding="utf-8") as f:
    for fn in targets:
        h = hashlib.sha256(open(os.path.join(OUTDIR, fn), "rb").read()).hexdigest()
        f.write(f"{h}  {fn}\n")
print(f"saved -> {hash_path} ({len(targets)} files)")
