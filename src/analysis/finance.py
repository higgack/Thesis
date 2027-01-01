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
출처·기준일·통화·단위는 필수. 실제값과 전망은 직접 확인해야 합니다.
/finance dcf|risk|audit <JSON>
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


def run(kind: str, data: dict) -> dict:
    if not isinstance(data, dict):
        raise ValueError("입력은 JSON 객체여야 합니다")
    handlers = {"dcf": dcf, "risk": risk, "audit": audit}
    if kind not in handlers:
        raise ValueError("종류는 dcf, risk, audit 중 하나입니다")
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
    lines += ["", "오류·한계"]
    lines += ["⚠ " + x for x in result.get("issues", []) + result["warnings"]]
    return "\n".join(lines)
