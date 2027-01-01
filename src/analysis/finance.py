"""Offline financial calculations: explicit assumptions, no LLM or market orders.

DCF uses unlevered forecast cash flows and gross-debt capital weights. Cash is
added only in the equity bridge. Risk describes a daily rebalanced, long-only
basket, including uninvested cash at zero return, not a historical trading book.
Backtest audit checks supplied evidence; absent evidence never means verified.
"""
from __future__ import annotations

import hashlib
import json
import math
import statistics
from datetime import date, datetime

GUIDE = """금융검증 (₩0 · 외부 API/LLM/주문 없음)
DCF: 예상 비차입 FCF → 총부채 기준 WACC → 기업·주주가치와 민감도
위험: 고정 비중 일별 재조정 모형의 낙폭·변동성·과거 VaR/ES
백테스트 감사: 정보 공개·신호·체결 순서, 비용, 스냅샷, 학습/평가 분리
SEC 조회: edgartools로 명시 호출된 회사의 공시 목록만 조회
포트폴리오 최적화: PyPortfolioOpt의 Markowitz/최대샤프·최소분산
수익률 분석: QuantStats 핵심 지표 (외부 가격 수집 없음)
시계열 집계: DuckDB를 이용한 로컬 행 집계
출처·기준일·통화·단위는 필수. 실제값과 전망은 직접 확인해야 합니다.
/finance dcf|risk|audit|sec|optimize|analytics|aggregate <JSON>
대시보드 금융검증에서 입력 예시를 불러와 실제 자료로 바꿔 실행하세요.
가상 예시는 투자 판단에 쓸 수 없으며 감사 결과는 완전 검증을 뜻하지 않습니다."""


def _number(value, name: str, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name}: 유한한 숫자를 입력해 주세요")
    out = float(value)
    if not math.isfinite(out) or (minimum is not None and out < minimum):
        raise ValueError(f"{name}: 유한한 숫자, 최솟값 {minimum}")
    return out


def _rate(value, name: str) -> float:
    out = _number(value, name, minimum=0)
    if out > 1:
        raise ValueError(f"{name}: 0~1 비율로 입력해 주세요 (10% = 0.10)")
    return out


def _metadata(data: dict) -> dict:
    out = {}
    for key in ("source", "as_of", "currency", "unit"):
        value = data.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > 200:
            raise ValueError(f"{key}: 출처·기준일·통화·단위를 모두 적어 주세요")
        out[key] = value.strip()
    date.fromisoformat(out["as_of"])
    return out


def _rows(value, name: str, minimum: int = 1) -> list:
    if not isinstance(value, list) or not minimum <= len(value) <= 5000:
        raise ValueError(f"{name}: {minimum}~5000개 자료가 필요합니다")
    if any(not isinstance(row, dict) for row in value):
        raise ValueError(f"{name}: 각 행은 JSON 객체여야 합니다")
    return value


def _dated(rows: list, key: str = "date") -> list[date]:
    dates = []
    for row in rows:
        value = row.get(key)
        if not isinstance(value, str):
            raise ValueError(f"{key}: YYYY-MM-DD 날짜가 필요합니다")
        dates.append(date.fromisoformat(value))
    if dates != sorted(set(dates)):
        raise ValueError("날짜는 중복 없이 오름차순이어야 합니다")
    return dates


def _finite_result(result: dict) -> dict:
    try:
        json.dumps(result, allow_nan=False)
    except ValueError as exc:
        raise ValueError("계산 범위를 초과했습니다. 입력의 크기와 단위를 확인해 주세요") from exc
    return result


def dcf(data: dict) -> dict:
    meta = _metadata(data)
    flows = data.get("fcf")
    if not isinstance(flows, list) or not 1 <= len(flows) <= 10:
        raise ValueError("fcf: 1~10년의 예상 비차입 현금흐름 배열이 필요합니다")
    flows = [_number(x, "fcf") for x in flows]
    equity = _number(data.get("equity"), "equity", minimum=0)
    debt = _number(data.get("debt"), "debt", minimum=0)
    cash = _number(data.get("cash"), "cash", minimum=0)
    shares = _number(data.get("shares"), "shares", minimum=0)
    if equity + debt <= 0 or shares <= 0:
        raise ValueError("equity + debt와 shares는 0보다 커야 합니다")
    ke = _rate(data.get("cost_equity"), "cost_equity")
    kd = _rate(data.get("cost_debt"), "cost_debt")
    tax = _rate(data.get("tax"), "tax")
    growth = _number(data.get("terminal_growth"), "terminal_growth")
    convention = data.get("convention", "year_end")
    if convention not in ("year_end", "mid_year"):
        raise ValueError("convention: year_end 또는 mid_year")
    wacc = (equity * ke + debt * kd * (1 - tax)) / (equity + debt)
    if wacc <= growth or growth <= -1 or flows[-1] <= 0:
        raise ValueError("WACC > 영구성장률 > -1, 마지막 FCF > 0이어야 합니다")

    def valuation(discount: float, terminal_growth: float) -> tuple:
        if discount <= terminal_growth or discount <= -1:
            return None, None, None
        offset = 0.5 if convention == "mid_year" else 0
        pv = sum(f / (1 + discount) ** (i + 1 - offset)
                 for i, f in enumerate(flows))
        # Terminal value is at the end of the explicit forecast horizon.
        terminal = flows[-1] * (1 + terminal_growth) / (discount - terminal_growth)
        tv = terminal / (1 + discount) ** len(flows)
        enterprise = pv + tv
        return enterprise, (enterprise - debt + cash) / shares, tv

    enterprise, price, tv = valuation(wacc, growth)
    warnings = ["출처와 전망 가정은 사용자 입력이며 원문 대조는 미검증",
                "일반 기업용 간이 모형: 비지배지분·우선주·연금·리스 등 별도 조정 미포함",
                "은행·보험업 등의 영업가치 DCF 적용 적합성은 별도 검토"]
    if enterprise <= 0:
        warnings.append("기업가치가 0 이하: 일반적인 계속기업 DCF 해석에 부적합")
    elif tv / enterprise > 0.75:
        warnings.append("영구가치 비중이 75% 초과: 장기 가정에 민감")
    if price <= 0:
        warnings.append("주주가치가 0 이하")
    offsets = (-0.02, -0.01, 0, 0.01, 0.02)
    gs = [growth + x / 2 for x in offsets]
    sensitivity = []
    for x in offsets:
        rate = wacc + x
        cells = [valuation(rate, g)[1] if g > -1 else None for g in gs]
        sensitivity.append({"wacc": rate, "price": cells})
    return _finite_result({
        "kind": "dcf", **meta, "convention": convention,
        "wacc": wacc, "enterprise_value": enterprise,
        "net_debt": debt - cash, "equity_value": enterprise - debt + cash,
        "price_per_share": price, "pv_terminal": tv,
        "terminal_fraction": tv / enterprise if enterprise > 0 else None,
        "sensitivity_growth": gs, "sensitivity": sensitivity,
        "warnings": warnings,
    })


def _quantile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def _drawdown(values: list[float]) -> float:
    peak = values[0]
    worst = 0.0
    for value in values:
        peak = max(peak, value)
        worst = max(worst, 1 - value / peak)
    return worst


def risk(data: dict) -> dict:
    meta = _metadata(data)
    weights = data.get("weights")
    if not isinstance(weights, dict) or not weights or len(weights) > 50:
        raise ValueError("weights: 1~50개 종목의 비중 객체가 필요합니다")
    weights = {k: _rate(v, f"weights.{k}") for k, v in weights.items()}
    total = sum(weights.values())
    if total <= 0 or total > 1 + 1e-10:
        raise ValueError("비중 합계는 0 초과 1 이하 (남은 비중은 현금)여야 합니다")
    rows = _rows(data.get("prices"), "prices", 3)
    dates = _dated(rows)
    if dates[-1] > date.fromisoformat(meta["as_of"]):
        raise ValueError("기준일 이후 가격은 사용할 수 없습니다")
    prices = []
    for row in rows:
        p = row.get("close")
        if not isinstance(p, dict) or any(k not in p for k in weights):
            raise ValueError("모든 날짜에 모든 종목의 close가 필요합니다 (자동 보간 없음)")
        prices.append({k: _number(p[k], f"close.{k}", minimum=0) for k in weights})
        if any(v <= 0 for v in prices[-1].values()):
            raise ValueError("가격은 0보다 커야 합니다")
    returns = [
        sum(w * (current[k] / previous[k] - 1) for k, w in weights.items())
        for previous, current in zip(prices, prices[1:])
    ]
    curve = [1.0]
    for r in returns:
        curve.append(curve[-1] * (1 + r))
    tail = _quantile(returns, 0.05)
    warnings = ["고정 비중을 매 거래일 재조정한 모형: 배당·수수료·현금이자 별도",
                "과거 VaR/ES는 미래 손실 상한이 아닙니다",
                "자료원·수정주가·누락 거래일은 미검증"]
    if len(returns) < 30:
        warnings.append("수익률 관측 30개 미만: 위험 추정의 신뢰도가 낮음")
    return _finite_result({
        "kind": "risk", **meta, "observations": len(returns),
        "cash_weight": max(0, 1 - total), "max_weight": max(weights.values()),
        "annual_volatility_252": statistics.stdev(returns) * math.sqrt(252),
        "max_drawdown": _drawdown(curve), "return": curve[-1] - 1,
        "historical_var_95_daily": max(0, -tail),
        "historical_es_95_daily": max(0, -statistics.mean(r for r in returns if r <= tail)),
        "warnings": warnings,
    })


def _timestamp(value, name: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"{name}: 시간대가 포함된 ISO 시각이 필요합니다")
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError(f"{name}: 시간대가 필요합니다 (예: +09:00)")
    return stamp


def audit(data: dict) -> dict:
    meta = _metadata(data)
    rows = _rows(data.get("equity_curve"), "equity_curve", 2)
    dates = _dated(rows)
    if dates[-1] > date.fromisoformat(meta["as_of"]):
        raise ValueError("기준일 이후 자산 곡선은 사용할 수 없습니다")
    values = [_number(r.get("value"), "value", minimum=0) for r in rows]
    if values[0] <= 0:
        raise ValueError("첫 자산값은 0보다 커야 합니다")
    trades = data.get("trades")
    if not isinstance(trades, list) or len(trades) > 5000:
        raise ValueError("trades: 거래 배열이 필요합니다 (거래 없으면 [])")
    issues, warnings = [], []
    cost = 0.0
    for i, trade in enumerate(trades):
        if not isinstance(trade, dict):
            raise ValueError("trades: 각 거래는 객체여야 합니다")
        signal = _timestamp(trade.get("signal_at"), "signal_at")
        executed = _timestamp(trade.get("executed_at"), "executed_at")
        known = _timestamp(trade.get("available_at"), "available_at")
        if known > signal or signal >= executed:
            issues.append(f"거래 {i + 1}: 정보 공개 ≤ 신호 < 체결 위반")
        if not dates[0] <= executed.date() <= dates[-1]:
            issues.append(f"거래 {i + 1}: 체결일이 자산 곡선 밖")
        fee = _number(trade.get("fee"), "fee", minimum=0)
        slip = _number(trade.get("slippage_cost"), "slippage_cost", minimum=0)
        cost += fee + slip
    if not trades:
        warnings.append("거래 0건: 거래전략 성과의 근거로 사용할 수 없음")
    elif cost == 0:
        warnings.append("수수료·슬리피지 합계 0: 비용 가정 확인 필요")
    snapshot = data.get("snapshot")
    expected = data.get("snapshot_sha256")
    verified = False
    if snapshot is None or not isinstance(expected, str):
        warnings.append("입력 스냅샷·SHA256 없음: 재현성 미검증")
    else:
        raw = json.dumps(snapshot, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
        verified = hashlib.sha256(raw).hexdigest() == expected
        if not verified:
            issues.append("입력 스냅샷 SHA256 불일치")
    train_end, test_start = data.get("train_end"), data.get("test_start")
    evaluation_return = None
    if not train_end or not test_start:
        warnings.append("학습 종료·평가 시작일 없음: 표본 외 검증 미확인")
    else:
        train, test = date.fromisoformat(train_end), date.fromisoformat(test_start)
        if train >= test or not dates[0] <= test <= dates[-1]:
            issues.append("학습·평가 기간이 겹치거나 평가 시작일이 곡선 밖")
        else:
            first = next(i for i, day in enumerate(dates) if day >= test)
            if len(values) - first < 2 or values[first] <= 0:
                issues.append("평가 구간에 양수 시작값과 자산 관측 2개 이상 필요")
            else:
                evaluation_return = values[-1] / values[first] - 1
    warnings += ["상장폐지·당시 종목 구성·분할·배당은 미검증",
                 "자산 곡선에 입출금이 없다고 가정하며 가격·원장과의 일치 여부는 미검증",
                 "체결일은 executed_at에 적힌 현지 날짜 기준: 자산 곡선 날짜와 시간대를 맞춰야 함",
                 "SHA256은 제출된 snapshot만 확인하며 실제 실행 입력과의 일치·미래정보 사용은 미검증",
                 "보고된 비용이 자산 곡선에 차감됐는지는 별도 원장 대조 필요"]
    return _finite_result({
        "kind": "audit", **meta, "status": "FAIL" if issues else "UNVERIFIED",
        "return": values[-1] / values[0] - 1, "max_drawdown": _drawdown(values),
        "evaluation_return": evaluation_return,
        "trade_count": len(trades), "reported_cost": cost,
        "snapshot_integrity": verified, "issues": issues, "warnings": warnings,
    })


def sec(data: dict) -> dict:
    meta = _metadata(data)
    ticker = data.get("ticker")
    form = data.get("form")
    identity = data.get("identity")
    limit = data.get("limit", 5)
    if not isinstance(ticker, str) or not ticker.strip():
        raise ValueError("ticker: 조회할 종목 코드가 필요합니다")
    if not isinstance(form, str) or not form.strip():
        raise ValueError("form: 조회할 공시 양식이 필요합니다")
    if not isinstance(identity, str) or not identity.strip():
        raise ValueError("identity: SEC가 요구하는 이름과 이메일이 필요합니다")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
        raise ValueError("limit: 1~20개 공시")
    try:
        from edgar import Company, set_identity
    except ImportError as exc:
        raise ValueError("edgartools가 배포 이미지에 설치되지 않았습니다") from exc
    set_identity(identity.strip())
    company = Company(ticker.strip().upper())
    filings = company.get_filings(form=form.strip().upper())
    latest = filings.latest(limit)
    if not isinstance(latest, (list, tuple)):
        latest = [latest]
    rows = []
    for filing in latest:
        if filing is None:
            continue
        rows.append({
            "accession": getattr(filing, "accession_number", None),
            "form": getattr(filing, "form", form.strip().upper()),
            "filing_date": str(getattr(filing, "filing_date", "")),
            "report_date": str(getattr(filing, "report_date", "") or ""),
            "url": getattr(filing, "filing_url", None),
        })
    if not rows:
        raise ValueError("조회된 공시가 없습니다")
    return _finite_result({
        "kind": "sec", **meta, "ticker": ticker.strip().upper(),
        "form": form.strip().upper(), "filings": rows,
        "warnings": [
            "SEC EDGAR에 명시 호출로만 접속했다",
            "공시 목록의 원문 대조·재무 숫자 추출은 미검증",
            "identity와 요청 빈도는 SEC 이용정책을 준수해야 한다",
        ],
    })


def optimize(data: dict) -> dict:
    meta = _metadata(data)
    objective = data.get("objective", "max_sharpe")
    if objective not in ("max_sharpe", "min_volatility"):
        raise ValueError("objective: max_sharpe 또는 min_volatility")
    expected = data.get("expected_returns")
    covariance = data.get("covariance")
    if not isinstance(expected, dict) or not expected:
        raise ValueError("expected_returns: 종목별 기대수익 객체가 필요합니다")
    if not isinstance(covariance, dict):
        raise ValueError("covariance: 종목 간 공분산 객체가 필요합니다")
    try:
        import pandas as pd
        from pypfopt import EfficientFrontier
    except ImportError as exc:
        raise ValueError("PyPortfolioOpt가 배포 이미지에 설치되지 않았습니다") from exc
    names = list(expected)
    if any(k not in covariance for k in names):
        raise ValueError("covariance에 모든 기대수익 종목이 필요합니다")
    er = pd.Series({k: _number(v, f"expected_returns.{k}") for k, v in expected.items()})
    cov_rows = {}
    for row_name in names:
        row = covariance.get(row_name)
        if not isinstance(row, dict):
            raise ValueError("covariance: 각 행은 객체여야 합니다")
        cov_rows[row_name] = {
            k: _number(row.get(k), f"covariance.{row_name}.{k}")
            for k in names
        }
    cov = pd.DataFrame(cov_rows).T
    if not cov.index.tolist() == names or not cov.columns.tolist() == names:
        raise ValueError("covariance 행과 열이 expected_returns와 일치해야 합니다")
    ef = EfficientFrontier(er, cov)
    if objective == "max_sharpe":
        risk_free = _rate(data.get("risk_free_rate", 0), "risk_free_rate")
        ef.max_sharpe(risk_free_rate=risk_free)
        performance = ef.portfolio_performance(
            verbose=False, risk_free_rate=risk_free)
    else:
        ef.min_volatility()
        performance = ef.portfolio_performance(verbose=False)
    weights = ef.clean_weights()
    return _finite_result({
        "kind": "optimize", **meta, "objective": objective,
        "weights": {k: float(v) for k, v in weights.items()},
        "expected_annual_return": float(performance[0]),
        "annual_volatility": float(performance[1]),
        "sharpe_ratio": float(performance[2]),
        "warnings": [
            "과거 공분산·가정된 기대수익을 사용한 수학적 최적화",
            "거래비용·세금·유동성·추정오차·재조정 실현성은 미반영",
            "투자 권고가 아니라 제출 자료의 프로토타입 계산",
        ],
    })


def analytics(data: dict) -> dict:
    meta = _metadata(data)
    values = data.get("returns")
    if not isinstance(values, list) or not 2 <= len(values) <= 10000:
        raise ValueError("returns: 2~10000개 일별 수익률이 필요합니다")
    returns = []
    for i, value in enumerate(values):
        returns.append(_number(value, f"returns.{i}"))
    try:
        import pandas as pd
        import quantstats as qs
    except ImportError as exc:
        raise ValueError("QuantStats가 배포 이미지에 설치되지 않았습니다") from exc
    end = date.fromisoformat(meta["as_of"])
    index = pd.date_range(end=end, periods=len(returns), freq="D")
    series = pd.Series(returns, index=index, dtype="float64")
    result = {
        "kind": "analytics", **meta, "observations": len(returns),
        "sharpe": float(qs.stats.sharpe(series)),
        "sortino": float(qs.stats.sortino(series)),
        "cagr": float(qs.stats.cagr(series)),
        "volatility": float(qs.stats.volatility(series)),
        "max_drawdown": float(qs.stats.max_drawdown(series)),
        "warnings": [
            "외부 가격·Yahoo 수집을 사용하지 않고 제출된 수익률만 계산",
            "수익률 관측 주기와 무위험이자율 가정은 별도 확인 필요",
            "과거 지표는 미래 성과를 보장하지 않음",
        ],
    }
    return _finite_result(result)


def aggregate(data: dict) -> dict:
    meta = _metadata(data)
    rows = _rows(data.get("rows"), "rows", 1)
    metric = data.get("metric", "avg")
    if metric not in ("avg", "sum", "min", "max", "count"):
        raise ValueError("metric: avg, sum, min, max, count 중 하나")
    try:
        import duckdb
    except ImportError as exc:
        raise ValueError("DuckDB가 배포 이미지에 설치되지 않았습니다") from exc
    conn = duckdb.connect(database=":memory:")
    conn.execute("CREATE TABLE series(date DATE, value DOUBLE)")
    payload = []
    for i, row in enumerate(rows):
        date_text = row.get("date")
        if not isinstance(date_text, str):
            raise ValueError(f"rows.{i}.date: YYYY-MM-DD 날짜가 필요합니다")
        date.fromisoformat(date_text)
        payload.append((date_text, _number(row.get("value"), f"rows.{i}.value")))
    conn.executemany("INSERT INTO series VALUES (?, ?)", payload)
    sql = {
        "avg": "SELECT AVG(value), COUNT(*) FROM series",
        "sum": "SELECT SUM(value), COUNT(*) FROM series",
        "min": "SELECT MIN(value), COUNT(*) FROM series",
        "max": "SELECT MAX(value), COUNT(*) FROM series",
        "count": "SELECT COUNT(*), COUNT(*) FROM series",
    }[metric]
    value, count = conn.execute(sql).fetchone()
    conn.close()
    return _finite_result({
        "kind": "aggregate", **meta, "metric": metric,
        "value": float(value), "observations": int(count),
        "warnings": ["메모리 DuckDB로 제출된 행만 집계", "원본 누락·데이터 품질은 미검증"],
    })


def run(kind: str, data: dict) -> dict:
    if not isinstance(data, dict):
        raise ValueError("입력은 JSON 객체여야 합니다")
    handlers = {
        "dcf": dcf,
        "risk": risk,
        "audit": audit,
        "sec": sec,
        "optimize": optimize,
        "analytics": analytics,
        "aggregate": aggregate,
    }
    if kind not in handlers:
        raise ValueError("종류는 dcf, risk, audit, sec, optimize, analytics, aggregate 중 하나입니다")
    try:
        return handlers[kind](data)
    except (OverflowError, ZeroDivisionError) as exc:
        raise ValueError("계산 범위를 초과했습니다. 입력과 단위를 확인해 주세요") from exc


def report(result: dict) -> str:
    lines = [f"금융검증 · {result['kind']} (₩0)",
             f"출처: {result['source']}",
             f"기준: {result['as_of']} · {result['currency']} · {result['unit']}"]
    percent = {
        "wacc": "WACC", "terminal_fraction": "영구가치 비중",
        "cash_weight": "현금 비중", "max_weight": "최대 종목 비중",
        "annual_volatility_252": "연 변동성 (252거래일)",
        "max_drawdown": "최대낙폭", "return": "전체 구간 수익률",
        "evaluation_return": "평가 구간 수익률",
        "historical_var_95_daily": "과거 일별 VaR 95%",
        "historical_es_95_daily": "과거 일별 ES 95%",
    }
    amounts = {
        "enterprise_value": "기업가치", "equity_value": "주주가치",
        "net_debt": "순부채", "price_per_share": "주당가치 (통화/주)",
        "pv_terminal": "영구가치 현재가치", "reported_cost": "보고된 비용",
        "observations": "수익률 관측 수", "trade_count": "거래 수",
    }
    for key, label in {**percent, **amounts}.items():
        if key in result:
            value = result[key]
            rendered = ("미검증" if value is None else
                        f"{value:.2%}" if key in percent else f"{value:,.4f}")
            lines.append(f"{label}: {rendered}")
    if "status" in result:
        lines.append(f"감사 상태: {result['status']} (완전 검증 아님)")
        lines.append("스냅샷 무결성: " + (
            "해시 일치" if result["snapshot_integrity"] else "미확인/불일치"))
    if "sensitivity" in result:
        lines += ["", "민감도: 행=WACC / 열=영구성장률 · 주당가치",
                  "g: " + " / ".join(f"{g:.1%}" for g in result["sensitivity_growth"])]
        for row in result["sensitivity"]:
            cells = " / ".join("불가" if p is None else f"{p:.2f}" for p in row["price"])
            lines.append(f"{row['wacc']:.1%}: {cells}")
    if "filings" in result:
        lines += ["", f"SEC 공시: {result['ticker']} · {result['form']}"]
        for filing in result["filings"]:
            lines.append(
                " / ".join(str(filing[k]) for k in ("filing_date", "report_date", "form", "accession")
                           if filing.get(k)))
    if "weights" in result:
        lines += ["",
                  "최적 비중: " + " / ".join(
                      f"{name} {weight:.2%}" for name, weight in result["weights"].items())]
        for key, label in (("expected_annual_return", "예상 연수익"),
                           ("annual_volatility", "연변동성"),
                           ("sharpe_ratio", "샤프비율")):
            if key in result:
                rendered = f"{result[key]:.4f}" if key == "sharpe_ratio" else f"{result[key]:.2%}"
                lines.append(f"{label}: {rendered}")
    if "sharpe" in result:
        lines += ["",
                  f"Sharpe: {result['sharpe']:.4f}",
                  f"Sortino: {result['sortino']:.4f}",
                  f"CAGR: {result['cagr']:.2%}",
                  f"변동성: {result['volatility']:.2%}",
                  f"최대낙폭: {result['max_drawdown']:.2%}"]
    if "metric" in result:
        lines += ["", f"DuckDB 집계: {result['metric']} = {result['value']:,.4f}",
                  f"관측 수: {result['observations']}"]
    lines += ["", "오류·한계"]
    lines += ["⚠ " + x for x in result.get("issues", []) + result["warnings"]]
    return "\n".join(lines)
