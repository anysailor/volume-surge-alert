"""
KRX 거래량 급증 종목 스캐너
- 기준: 당일 KRX 정규장(15:30 마감) 직후 거래량 >= 직전 5거래일 평균 거래량 x 2
- 대상: 코스피 + 코스닥 (코넥스 제외), 시가총액 1,000억원 이상, 당일 거래대금 200억원 이상
- 결과: results/latest.json, results/YYYYMMDD.json 저장 (Claude 예약 작업이 읽어 알림 발송)
- 스냅샷: snapshots/YYYYMMDD.csv 에 당일 15:30 기준 거래량·거래대금 저장
  -> 2026.9.14 이후 KRX 애프터마켓(16~20시) 거래량이 일별 확정치에 섞이므로,
     자체 스냅샷이 쌓이면 "15:30 기준 vs 15:30 기준"으로 같은 조건 비교
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
from pykrx import stock

KST = timezone(timedelta(hours=9))
RATIO = float(os.environ.get("SURGE_RATIO", "2.0"))
MIN_MCAP = int(os.environ.get("MIN_MCAP", str(100_000_000_000)))  # 1,000억원
MIN_VALUE = int(os.environ.get("MIN_TRADING_VALUE", str(20_000_000_000)))  # 200억원
LOOKBACK = int(os.environ.get("LOOKBACK_DAYS", "5"))
MARKETS = ["KOSPI", "KOSDAQ"]
MARKET_KR = {"KOSPI": "코스피", "KOSDAQ": "코스닥"}

ROOT = Path(__file__).resolve().parent
RESULTS = ROOT / "results"
SNAPSHOTS = ROOT / "snapshots"
RESULTS.mkdir(exist_ok=True)
SNAPSHOTS.mkdir(exist_ok=True)


def fetch_cap(date: str) -> pd.DataFrame:
    """해당 일자 코스피+코스닥 전종목 종가/시가총액/거래량/거래대금. 휴장일이면 빈 DataFrame."""
    frames = []
    for m in MARKETS:
        for attempt in range(3):
            try:
                df = stock.get_market_cap_by_ticker(date, market=m)
                break
            except Exception as e:  # 네트워크/스크래핑 일시 오류 재시도
                print(f"[warn] {date} {m} 조회 실패({attempt+1}/3): {e}")
                time.sleep(5)
        else:
            raise RuntimeError(f"{date} {m} 시가총액 조회 3회 실패")
        if df is None or df.empty:
            continue
        df = df.copy()
        df["시장"] = m
        frames.append(df)
        time.sleep(1)
    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames)
    out = out[~out.index.duplicated()]
    if out["거래량"].sum() == 0:
        return pd.DataFrame()
    return out


def fetch_change(date: str) -> pd.Series:
    parts = []
    for m in MARKETS:
        try:
            df = stock.get_market_ohlcv_by_ticker(date, market=m)
            if df is not None and not df.empty:
                parts.append(df["등락률"])
        except Exception as e:
            print(f"[warn] 등락률 조회 실패 {m}: {e}")
        time.sleep(1)
    if not parts:
        return pd.Series(dtype=float)
    s = pd.concat(parts)
    return s[~s.index.duplicated()]


def fetch_sector(date: str) -> pd.DataFrame:
    """종목명·업종명. 실패해도 스캔은 계속."""
    parts = []
    for m in MARKETS:
        try:
            df = stock.get_market_sector_classifications(date, m)
            if df is not None and not df.empty:
                parts.append(df[["종목명", "업종명"]])
        except Exception as e:
            print(f"[warn] 업종 조회 실패 {m}: {e}")
        time.sleep(1)
    if not parts:
        return pd.DataFrame(columns=["종목명", "업종명"])
    s = pd.concat(parts)
    return s[~s.index.duplicated()]


def previous_days(today: str, n: int):
    """직전 n거래일의 종가·거래량·거래대금.
    거래량·거래대금은 자체 스냅샷(15:30 기준)이 있으면 그 값을 우선 사용."""
    days = []  # (date, df[종가, 거래량, 거래대금], source)
    d = datetime.strptime(today, "%Y%m%d")
    tries = 0
    while len(days) < n and tries < 20:
        d -= timedelta(days=1)
        tries += 1
        ds = d.strftime("%Y%m%d")
        df = fetch_cap(ds)
        if df.empty:
            continue  # 휴장일
        df = df[["종가", "거래량", "거래대금"]].copy()
        source = "krx_final"
        snap = SNAPSHOTS / f"{ds}.csv"
        if snap.exists():
            s = pd.read_csv(snap, dtype={"티커": str}).set_index("티커")
            for col in ("거래량", "거래대금"):
                if col in s.columns:
                    df[col] = s[col].reindex(df.index).fillna(df[col])
            source = "snapshot_1530"
        days.append((ds, df, source))
    if len(days) < n:
        raise RuntimeError(f"직전 {n}거래일 데이터를 찾지 못함 (찾은 일수 {len(days)})")
    return days


def write_result(payload: dict, today: str):
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    (RESULTS / f"{today}.json").write_text(text, encoding="utf-8")
    (RESULTS / "latest.json").write_text(text, encoding="utf-8")


def to_int(x):
    try:
        return int(round(float(x)))
    except (TypeError, ValueError):
        return None


def main():
    now = datetime.now(KST)
    today = os.environ.get("TARGET_DATE") or now.strftime("%Y%m%d")
    base = {
        "date": today,
        "run_at_kst": now.strftime("%Y-%m-%d %H:%M"),
        "criteria": {
            "ratio": RATIO,
            "lookback_trading_days": LOOKBACK,
            "min_market_cap_krw": MIN_MCAP,
            "min_trading_value_krw": MIN_VALUE,
            "markets": MARKETS,
            "basis": "KRX 단독, 정규장 마감(15:30) 직후 스냅샷",
        },
    }

    auto = not os.environ.get("TARGET_DATE")  # 예약 실행(기준일 미지정)
    if auto:
        # 1) 장 마감 전 실행(예: 전날 예약분이 늦게 실행된 경우)은 아무것도 쓰지 않고 종료
        #    -> latest.json을 '휴장'으로 덮어써 알림 작업이 오판하는 문제 방지
        if (now.hour, now.minute) < (15, 30):
            print(f"[skip] 장 마감 전 실행({now:%H:%M} KST) — 결과 파일을 쓰지 않음")
            return
        # 2) 같은 날 여러 예약(15:35/16:05/16:35) 중 이미 성공한 결과가 있으면 건너뜀
        #    (늦은 실행이 애프터마켓 거래량으로 스냅샷을 덮어쓰는 것도 방지)
        done = RESULTS / f"{today}.json"
        if done.exists():
            try:
                if json.loads(done.read_text(encoding="utf-8")).get("status") == "ok":
                    print(f"[skip] {today} 결과가 이미 있음(status=ok)")
                    return
            except Exception:
                pass

    cur = fetch_cap(today)
    if cur.empty:
        if datetime.strptime(today, "%Y%m%d").weekday() >= 5:
            base.update(status="holiday", message="주말 휴장", hits=[])
        else:
            # 평일인데 데이터가 비어 있으면 KRX 미갱신일 수도, 평일 휴장일 수도 있음
            base.update(status="no_data",
                        message="평일인데 당일 데이터 없음 (KRX 데이터 미갱신 또는 평일 휴장일)",
                        hits=[])
        write_result(base, today)
        print(f"{base['status']} — 종료")
        return

    # 당일 15:30 기준 스냅샷 저장 (이후 기준선으로 재사용)
    cur[["거래량", "거래대금"]].rename_axis("티커").reset_index().to_csv(
        SNAPSHOTS / f"{today}.csv", index=False
    )

    days = previous_days(today, LOOKBACK)
    vol = pd.concat([d[1]["거래량"] for d in days], axis=1)
    val = pd.concat([d[1]["거래대금"] for d in days], axis=1)
    cls = pd.concat([d[1]["종가"] for d in days], axis=1)
    prev_value = days[0][1]["거래대금"]  # 직전 거래일

    df = cur.join(vol.mean(axis=1).rename("평균거래량"), how="inner")
    df = df.join(val.mean(axis=1).rename("평균거래대금"))
    df = df.join(cls.mean(axis=1).rename("평균종가"))
    df = df.join(prev_value.rename("전일거래대금"))
    df = df[(df["시가총액"] >= MIN_MCAP) & (df["평균거래량"] > 0)]
    df["배수"] = df["거래량"] / df["평균거래량"]
    surge = df[df["배수"] >= RATIO]
    hits = surge[surge["거래대금"] >= MIN_VALUE].sort_values("배수", ascending=False)

    chg = fetch_change(today)
    sector = fetch_sector(today)
    rows = []
    for tk, r in hits.iterrows():
        name = sector["종목명"].get(tk) if tk in sector.index else None
        if not name:
            try:
                name = stock.get_market_ticker_name(tk)
            except Exception:
                name = tk
        rows.append({
            "ticker": tk,
            "name": name,
            "market": MARKET_KR.get(r["시장"], r["시장"]),
            "sector": sector["업종명"].get(tk) if tk in sector.index else None,
            "close": to_int(r["종가"]),
            "change_pct": round(float(chg[tk]), 2) if tk in chg.index else None,
            "avg_close_5d": to_int(r["평균종가"]),
            "trading_value_krw": to_int(r["거래대금"]),
            "avg_trading_value_5d_krw": to_int(r["평균거래대금"]),
            "prev_trading_value_krw": to_int(r["전일거래대금"]),
            "ratio": round(float(r["배수"]), 2),
            "volume": to_int(r["거래량"]),
            "avg_volume_5d": to_int(r["평균거래량"]),
            "market_cap_krw": to_int(r["시가총액"]),
        })

    base.update(
        status="ok",
        universe_count=int(len(df)),
        surge_count=int(len(surge)),
        excluded_low_value_count=int(len(surge) - len(hits)),
        hit_count=len(rows),
        baseline_days=[{"date": d, "source": s} for d, _, s in days],
        hits=rows,
    )
    write_result(base, today)
    print(f"완료: 대상 {len(df)}종목, 2배 이상 {len(surge)}종목, 거래대금 기준 통과 {len(rows)}종목")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        now = datetime.now(KST)
        today = os.environ.get("TARGET_DATE") or now.strftime("%Y%m%d")
        write_result({
            "date": today,
            "run_at_kst": now.strftime("%Y-%m-%d %H:%M"),
            "status": "error",
            "message": str(e)[:500],
            "hits": [],
        }, today)
        print(f"[error] {e}")
        sys.exit(1)
