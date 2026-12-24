"""Sale-only statistics and read-only listing evaluation.

All prices are whole units of in-game currency. Ratios and time assumptions are
labeled; no function retrieves orders, decides execution, or writes externally.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
from math import log
from statistics import median
from typing import Any

UTC = timezone.utc
MAX_MONEY = (1 << 53) - 1
WINDOWS = {"24h": 1, "7d": 7, "14d": 14, "30d": 30, "90d": 90}
STRATEGIES: dict[str, dict[str, Any]] = {
    "conservative": {
        "min_discount_pct": 20, "min_net_profit": 10000, "min_roi_pct": 10,
        "min_sales": 12, "min_liquidity": 0.5, "min_confidence": 65,
        "max_history_age_hours": 96, "allow_risk": False,
    },
    "balanced": {
        "min_discount_pct": 12, "min_sales": 5, "min_liquidity": 0.2,
        "min_confidence": 45, "max_history_age_hours": 168, "allow_risk": False,
    },
    "aggressive": {
        "min_discount_pct": 8, "min_sales": 4, "min_liquidity": 0.1,
        "min_confidence": 35, "max_history_age_hours": 240, "allow_risk": True,
    },
    "rare": {
        "min_discount_pct": 15, "min_sales": 5, "min_liquidity": 0,
        "min_confidence": 40, "alert_rare": True, "allow_risk": True,
    },
    "anomaly": {
        "min_discount_pct": 45, "anomaly_discount_pct": 60,
        "min_sales": 8, "min_confidence": 55, "allow_risk": False,
    },
    "custom": {},
}
_BASE = {
    "min_discount_pct": 10, "min_net_profit": 0, "min_roi_pct": 0,
    "min_sales": 5, "min_liquidity": 0, "min_confidence": 35,
    "max_history_age_hours": 168, "max_listing_age_seconds": 1800,
    "anomaly_discount_pct": 50, "market_shift_pct": 20,
    "min_price_drop_pct": 2, "allow_risk": False, "alert_rare": False,
}
_AGGREGATE_KINDS = {"aggregate", "aggregated", "daily", "daily_aggregate", "day", "summary"}
_NON_SALE_KINDS = {"listing", "ask", "offer", "quote", "median", "estimate", "snapshot"}
_INACTIVE_STATES = {"expired", "removed", "sold", "inactive", "cancelled", "canceled", "unavailable"}


def utc_time(value: datetime | str | float | int | None = None) -> datetime:
    """Parse a UTC instant, rejecting ambiguous timezone-free timestamps."""
    if value is None:
        return datetime.now(UTC)
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        dt = datetime.fromtimestamp(value, tz=UTC)
    else:
        raise ValueError("Expected a timezone-aware ISO timestamp")
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Timestamp must have a timezone")
    return dt.astimezone(UTC)


def json_time(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def whole(value: Any, *, minimum: int = 0, maximum: int = MAX_MONEY) -> int:
    if isinstance(value, bool):
        raise ValueError("Expected a whole number")
    if isinstance(value, str) and value.isascii() and value.isdigit():
        value = int(value)
    if not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"Expected a whole number in {minimum}..{maximum}")
    return value


def decimal_number(value: Any, *, default: Decimal | None = None) -> Decimal:
    try:
        if value is None or isinstance(value, bool):
            raise ValueError("Expected a number")
        result = Decimal(str(value))
        if not result.is_finite():
            raise ValueError("Expected a finite number")
        return result
    except (InvalidOperation, ValueError, TypeError):
        if default is not None:
            return default
        raise ValueError("Expected a finite number") from None


def fee_for(gross: int, fee_bps: int, fee_cap: int | None = None) -> int:
    """Fee rounded up to a whole currency unit; fee rate is user-configured."""
    fee = (gross * whole(fee_bps, maximum=10000) + 9999) // 10000
    return fee if fee_cap is None else min(fee, whole(fee_cap))


def floor_money(value: int | float | Decimal) -> int:
    return int(decimal_number(value).to_integral_value(rounding=ROUND_FLOOR))


def _round(value: Decimal | float | int, places: int = 2) -> float:
    return round(float(value), places)


def _percent(numerator: Decimal | int | float, denominator: Decimal | int | float) -> float | None:
    return _round(decimal_number(numerator) * 100 / decimal_number(denominator)) if denominator else None


def _quantile(prices: list[int], p: Decimal) -> Decimal:
    index = Decimal(len(prices) - 1) * p
    low = int(index)
    frac = index - low
    return Decimal(prices[low]) + (prices[min(low + 1, len(prices) - 1)] - prices[low]) * frac


def _metric(value: Decimal | None) -> int | float | None:
    if value is None:
        return None
    return int(value) if value == value.to_integral_value() else _round(value)


def _outliers(prices: list[int]) -> tuple[list[int], int]:
    if len(prices) < 8:
        return prices, 0
    logs = [log(price) for price in prices]
    mid = median(logs)
    mad = median(abs(price - mid) for price in logs)
    # A broad minimum bound avoids clipping ordinary differences when a few
    # common rounded prices give a zero/tiny median absolute deviation.
    band = max(log(2), 5 * 1.4826 * mad)
    kept = [price for price, value in zip(prices, logs) if abs(value - mid) <= band]
    return (kept, len(prices) - len(kept)) if kept else (prices, 0)


def _variant(value: Any) -> str:
    return str(value or "").strip().casefold()


def _id_match(a: Any, b: Any) -> bool:
    return str(a or "").strip().casefold() == str(b or "").strip().casefold()


def _stats(rows: list[tuple[datetime, int, int, int | None]], days: int) -> dict[str, Any]:
    prices = sorted(price for _, price, _, _ in rows)
    count = len(prices)
    if not count:
        return dict(median=None, mean=None, min=None, max=None, sales_count=0,
                    units=0, volume=0, rate_per_day=0.0, volatility_pct=None,
                    outlier_count=0, robust_median=None, conservative_price=None)
    clean, outlier_count = _outliers(prices)
    mid = _quantile(prices, Decimal(".5"))
    q25 = _quantile(prices, Decimal(".25"))
    q75 = _quantile(prices, Decimal(".75"))
    return dict(
        median=_metric(mid), mean=_metric(Decimal(sum(prices)) / count),
        min=prices[0], max=prices[-1], sales_count=count,
        units=sum(qty for _, _, qty, _ in rows),
        volume=sum(price * qty for _, price, qty, _ in rows),
        rate_per_day=_round(Decimal(count) / days, 4),
        volatility_pct=_percent(q75 - q25, mid),
        outlier_count=outlier_count,
        robust_median=_metric(_quantile(clean, Decimal(".5"))),
        conservative_price=floor_money(_quantile(clean, Decimal(".25"))),
    )


def analyze_sales(
    sales: Iterable[Mapping[str, Any]], *,
    now: datetime | str | float | None = None,
    listing_price: int | None = None,
    fee_bps: int | None = None,
    fee_cap: int | None = None,
    variant: str | None = None,
    server: str | None = None,
    item_id: str | None = None,
) -> dict[str, Any]:
    """Summarize individual confirmed sales, prices per unit, never asking prices.

    Each record has price, sold_at, optional quantity, variant, source/id and
    listed_at (only for the same confirmed sale). Aggregate/bucket rows are
    excluded. Pass a variant (incl. '') to avoid mixing configurations.
    """
    at = utc_time(now)
    entries: list[tuple[datetime, int, int, int | None]] = []
    seen: set[tuple[str, str, str]] = set()
    variants: set[str] = set()
    invalid = aggregated = rejected = duplicates = 0
    cutoff = at - timedelta(days=90)
    variant_key = _variant(variant) if variant is not None else None
    for row in sales:
        if not isinstance(row, Mapping):
            invalid += 1
            continue
        if server is not None and not _id_match(row.get("server"), server):
            continue
        if item_id is not None and not _id_match(row.get("item_id"), item_id):
            continue
        name = _variant(row.get("variant"))
        if variant_key is not None and name != variant_key:
            continue
        kind = str(row.get("kind") or row.get("data_kind") or row.get("record_type") or "sale").casefold()
        if kind in _AGGREGATE_KINDS or row.get("is_aggregate") or row.get("aggregated"):
            aggregated += 1
            continue
        if kind in _NON_SALE_KINDS or row.get("confirmed") is False:
            rejected += 1
            continue
        try:
            price = whole(row.get("price"), minimum=1)
            qty = whole(row.get("quantity", 1), minimum=1)
            if row.get("sold_at") is None:
                raise ValueError("Missing sold_at")
            sold = utc_time(row["sold_at"])
            if sold > at:
                raise ValueError("Future sale")
        except (ValueError, OverflowError, OSError):
            invalid += 1
            continue
        if sold < cutoff:
            continue
        sale_id = row.get("sale_id") or row.get("external_id") or row.get("id")
        if sale_id is not None:
            key = str(row.get("server") or "").casefold(), str(row.get("source") or ""), str(sale_id)
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
        duration = None
        if row.get("listed_at") is not None:
            try:
                listed = utc_time(row["listed_at"])
                if listed <= sold:
                    duration = int((sold - listed).total_seconds())
            except (ValueError, OverflowError, OSError):
                pass
        variants.add(name)
        entries.append((sold, price, qty, duration))
    windows = {period: [row for row in entries if row[0] >= at - timedelta(days=days)]
               for period, days in WINDOWS.items()}
    # Windows are nested. Equal cardinalities imply equal sets, so reuse
    # expensive percentile/outlier calculations (but not the daily rate).
    by_count: dict[int, dict[str, Any]] = {}
    periods = {}
    for period, days in WINDOWS.items():
        count = len(windows[period])
        if count not in by_count:
            by_count[count] = _stats(windows[period], days)
        periods[period] = {**by_count[count], "rate_per_day": _round(Decimal(count) / days, 4)}
    prior_week = [row for row in windows["14d"] if row[0] < at - timedelta(days=7)]
    prior_week_stats = _stats(prior_week, 7)
    reference_period = "30d" if periods["30d"]["sales_count"] >= 5 else (
        "90d" if periods["90d"]["sales_count"] > periods["30d"]["sales_count"] else "30d")
    ref = periods[reference_period]
    newest = max((row[0] for row in entries), default=None)
    age_hours = _round((at - newest).total_seconds() / 3600, 4) if newest is not None else None
    week_rate, month_rate = periods["7d"]["rate_per_day"], periods["30d"]["rate_per_day"]
    history_rate = prior_week_stats["rate_per_day"]
    falling = periods["14d"]["sales_count"] >= 8 and len(prior_week) >= 5 and week_rate < history_rate * 0.35
    durations = [d for _, _, _, d in windows["90d"] if d is not None]
    time_to_sale = int(median(durations)) if len(durations) >= 5 else None
    reference_median = ref["median"]
    confidence = 0
    volatility = ref["volatility_pct"]
    count = ref["sales_count"]
    if count and age_hours is not None:
        confidence = round(
            min(45, 12 * log(1 + count))
            + 25 * max(0, 1 - age_hours / 336)
            + min(15, week_rate * 12)
            + max(0, 15 - (volatility or 0) * .25)
        )
        confidence -= min(20, ref["outlier_count"] * 7)
        if falling:
            confidence -= 18
        if count < 5:
            confidence = min(34, confidence)
        if len(variants) > 1:
            confidence = min(25, confidence)
        if age_hours > 168:
            confidence = min(30, confidence)
    confidence = max(0, min(100, confidence))
    trend_pct = None
    if periods["7d"]["sales_count"] >= 5 and prior_week_stats["sales_count"] >= 5:
        a, b = periods["7d"]["median"], prior_week_stats["median"]
        if a is not None and b:
            trend_pct = _percent(decimal_number(a) - decimal_number(b), b)
    result = {
        "as_of": json_time(at), "periods": periods,
        "median": reference_median, "robust_median": ref["robust_median"],
        "mean": ref["mean"], "min": ref["min"], "max": ref["max"],
        "volume": ref["volume"], "sales_count": count, "reference_period": reference_period,
        "conservative_price": ref["conservative_price"],
        "volatility_pct": volatility, "trend_pct": trend_pct,
        "trend_basis": {"latest_7d_median": periods["7d"]["median"],
                        "latest_7d_count": periods["7d"]["sales_count"],
                        "previous_7d_median": prior_week_stats["median"],
                        "previous_7d_count": prior_week_stats["sales_count"]},
        "most_recent_sale_at": json_time(newest) if newest else None,
        "history_age_hours": age_hours, "stale": age_hours is None or age_hours > 168,
        "confidence": confidence, "confidence_score": confidence,
        "data_kind": "confirmed_sales", "price_basis": "unit_price_per_transaction", "mixed_variants": len(variants) > 1,
        "variant": variant, "server": server, "item_id": item_id,
        "outlier_count": ref["outlier_count"], "excluded_rows": {
            "invalid": invalid, "aggregate": aggregated, "not_a_sale": rejected, "duplicates": duplicates,
        },
        "liquidity": {
            "sales_per_day_7d": week_rate, "sales_per_day_30d": month_rate,
            "previous_7d_sales_per_day": history_rate,
            "level": "high" if week_rate >= 3 else "medium" if week_rate >= .5
                     else "low" if week_rate else "none",
            "rapid_drop": falling, "observed_median_sale_seconds": time_to_sale,
            "duration_sample_count": len(durations),
            "time_basis": "confirmed_listing_to_sale" if time_to_sale is not None else None,
        },
    }
    if listing_price is not None:
        result.update(price_estimate(listing_price, result, fee_bps=fee_bps, fee_cap=fee_cap))
    return result


def price_estimate(
    listing_price: int, stats: Mapping[str, Any], *, fee_bps: int | None = None,
    fee_cap: int | None = None, buy_fee_bps: int = 0, min_net_profit: int = 0, min_roi_pct: Any = 0,
    min_discount_pct: Any = 0, max_purchase_price: int | None = None,
) -> dict[str, Any]:
    ask = whole(listing_price, minimum=1)
    if fee_bps is not None:
        fee_bps = whole(fee_bps, maximum=10000)
    if fee_cap is not None:
        fee_cap = whole(fee_cap)
    buy_fee_bps = whole(buy_fee_bps, maximum=10000)
    buy_fee = fee_for(ask, buy_fee_bps)
    purchase_cost = ask + buy_fee
    central = stats.get("robust_median")
    if central is None:
        central = stats.get("median")
    central_rounded = floor_money(central) if central is not None else None
    raw_median = stats.get("median")
    conservative = stats.get("conservative_price")
    conservative_rounded = floor_money(conservative) if conservative is not None else None
    gross = central_rounded - ask if central_rounded is not None else None

    def net(resale: int | None) -> int | None:
        return (resale - fee_for(resale, fee_bps, fee_cap) - purchase_cost
                if resale is not None and fee_bps is not None else None)

    central_net, conservative_net = net(central_rounded), net(conservative_rounded)
    max_price = None
    if conservative_rounded is not None and fee_bps is not None and raw_median is not None:
        net_sale = conservative_rounded - fee_for(conservative_rounded, fee_bps, fee_cap)
        max_cost = min(net_sale - min_net_profit,
                       floor_money(Decimal(net_sale) / (1 + decimal_number(min_roi_pct) / 100)))
        max_price = max(0, max_cost * 10000 // (10000 + buy_fee_bps))
        max_price = min(max_price, max(0, floor_money(decimal_number(raw_median) *
                                                       (1 - decimal_number(min_discount_pct) / 100))))
        if max_purchase_price is not None:
            max_price = min(max_price, max_purchase_price)
    return {
        "listing_price": ask,
        "discount_pct": _percent(decimal_number(raw_median) - ask, raw_median) if raw_median else None,
        "gross_profit": gross, "net_profit": central_net,
        "conservative_net_profit": conservative_net,
        "roi_pct": _percent(central_net, purchase_cost) if central_net is not None else None,
        "conservative_roi_pct": _percent(conservative_net, purchase_cost) if conservative_net is not None else None,
        "estimated_resale": central_rounded, "conservative_resale": conservative_rounded,
        "purchase_fee": buy_fee, "buy_fee_bps": buy_fee_bps, "fee_bps": fee_bps,
        "fee_cap": fee_cap, "fee_known": fee_bps is not None,
        "estimated_sale_fee": (fee_for(central_rounded, fee_bps, fee_cap)
                               if fee_bps is not None and central_rounded is not None else None),
        "recommended_max_purchase_price": max_price,
    }


_ALIASES = {
    "min_discount_pct": ("min_discount", "discount_pct", "minimum_discount"),
    "min_net_profit": ("min_profit", "min_profit_amount", "minimum_profit"),
    "min_roi_pct": ("min_roi", "min_return_pct"),
    "max_purchase_price": ("max_price", "max_buy_price", "purchase_ceiling"),
    "min_sales": ("min_sales_count", "minimum_sales"),
    "min_liquidity": ("min_sales_per_day", "minimum_liquidity"),
    "max_history_age_hours": ("max_age_hours", "max_stats_age_hours"),
    "max_listing_age_seconds": ("max_observation_age_seconds",),
    "target_price": ("target", "max_target_price"),
    "fee_bps": ("sell_fee_bps", "commission_bps", "sale_fee_bps"),
    "fee_cap": ("sell_fee_cap", "commission_cap", "sale_fee_cap"),
    "alert_rare": ("rare", "allow_rare"),
}


def strategy_settings(strategy: Mapping[str, Any] | None = None) -> dict[str, Any]:
    supplied = dict(strategy or {})
    out = dict(_BASE)
    preset = str(supplied.get("preset") or supplied.get("profile") or "custom").casefold()
    out.update(STRATEGIES.get(preset, {}))
    for canonical, alternates in _ALIASES.items():
        if canonical not in supplied:
            for alias in alternates:
                if alias in supplied:
                    supplied[canonical] = supplied[alias]
                    break
    if "allow_risk" not in supplied and str(supplied.get("risk") or "").casefold() in {"high", "aggressive"}:
        supplied["allow_risk"] = True
    out.update({k: v for k, v in supplied.items() if v is not None})
    return out


def _strategy_number(cfg: Mapping[str, Any], key: str, minimum: int = 0,
                     maximum: int | None = None) -> float:
    number = decimal_number(cfg[key])
    if number < minimum or (maximum is not None and number > maximum) or number > MAX_MONEY:
        raise ValueError(f"Invalid strategy field: {key}")
    return float(number)


def evaluate_listing(
    listing: Mapping[str, Any], stats: Mapping[str, Any],
    strategy: Mapping[str, Any] | None = None, *,
    previous_price: int | None = None, now: datetime | str | float | None = None,
) -> dict[str, Any] | None:
    """Return a qualified event or None. Stale/inactive offers never qualify.

    A target/explicit rare event may fire without market evidence, but is then
    marked informational, with no high priority or virtual automatic purchase.
    """
    cfg = strategy_settings(strategy)
    at = utc_time(now)
    raw_price = listing.get("price")
    if raw_price is None or listing.get("observed_at") is None:
        return None
    status = str(listing.get("status") or "").casefold()
    if listing.get("available") is False or status in _INACTIVE_STATES:
        return None
    try:
        ask = whole(raw_price, minimum=1)
        observed = utc_time(listing["observed_at"])
    except (ValueError, OverflowError, OSError):
        return None
    observed_age = (at - observed).total_seconds()
    if not 0 <= observed_age <= _strategy_number(cfg, "max_listing_age_seconds"):
        return None
    for key in ("server", "item_id"):
        if stats.get(key) is not None and not _id_match(stats[key], listing.get(key)):
            return None
    if stats.get("variant") is not None and _variant(stats["variant"]) != _variant(listing.get("variant")):
        return None
    listing_id = listing.get("id", listing.get("listing_id"))
    categories = cfg.get("categories") or []
    excluded = cfg.get("excluded_items") or cfg.get("exceptions") or []
    if categories and not any(_id_match(listing.get("category"), category) for category in categories):
        return None
    if any(_id_match(listing.get("item_id"), item) for item in excluded):
        return None
    max_price = whole(cfg["max_purchase_price"], minimum=1) if "max_purchase_price" in cfg else None
    if max_price is not None and ask > max_price:
        return None
    min_discount = _strategy_number(cfg, "min_discount_pct", maximum=100)
    min_profit = whole(cfg["min_net_profit"])
    min_roi = _strategy_number(cfg, "min_roi_pct")
    estimate = price_estimate(
        ask, stats, fee_bps=cfg.get("fee_bps"), fee_cap=cfg.get("fee_cap"),
        buy_fee_bps=cfg.get("buy_fee_bps", 0),
        min_net_profit=min_profit, min_roi_pct=min_roi, min_discount_pct=min_discount,
        max_purchase_price=max_price,
    )
    liquidity = stats.get("liquidity") or {}
    warnings = []
    latest = stats.get("most_recent_sale_at")
    try:
        history_age = (at - utc_time(latest)).total_seconds() / 3600 if latest else None
    except (ValueError, OverflowError, OSError):
        history_age = None
    if history_age is None or not 0 <= history_age <= _strategy_number(cfg, "max_history_age_hours"):
        warnings.append("stale_history" if latest else "missing_history")
    if stats.get("sales_count", 0) < whole(cfg["min_sales"]):
        warnings.append("insufficient_sales")
    if stats.get("confidence", 0) < _strategy_number(cfg, "min_confidence", maximum=100):
        warnings.append("low_confidence")
    if stats.get("mixed_variants"):
        warnings.append("mixed_variants")
    if liquidity.get("sales_per_day_7d", 0) < _strategy_number(cfg, "min_liquidity"):
        warnings.append("low_liquidity")
    if liquidity.get("rapid_drop") and not cfg["allow_risk"]:
        warnings.append("liquidity_drop")
    if stats.get("volatility_pct") is not None and stats["volatility_pct"] >= 65 and not cfg["allow_risk"]:
        warnings.append("high_volatility")
    valid_market = not warnings and estimate["discount_pct"] is not None
    verified_available = listing.get("available") is True and status in {"", "active", "available"}
    if not verified_available:
        warnings.append("unverified_availability")
    if not estimate["fee_known"]:
        warnings.append("unknown_commission")
    if (min_profit or min_roi) and not estimate["fee_known"]:
        valid_market = False
    profit_ok = not min_profit or (estimate["conservative_net_profit"] is not None
                                   and estimate["conservative_net_profit"] >= min_profit)
    roi_ok = not min_roi or (estimate["conservative_roi_pct"] is not None
                             and estimate["conservative_roi_pct"] >= min_roi)
    if estimate["conservative_net_profit"] is not None and estimate["conservative_net_profit"] < 0:
        profit_ok = False
    anomaly = valid_market and estimate["discount_pct"] >= _strategy_number(cfg, "anomaly_discount_pct", maximum=100)
    below = (valid_market and estimate["discount_pct"] >= min_discount and profit_ok and roi_ok
             and (not cfg.get("anomalous_only") or anomaly))
    prev = whole(previous_price, minimum=1) if previous_price is not None else None
    drop_pct = _percent(prev - ask, prev) if prev else None
    new_or_drop = prev is None or ask < prev
    if not new_or_drop:
        return None
    drop = drop_pct is not None and drop_pct >= _strategy_number(cfg, "min_price_drop_pct", maximum=100)
    target = whole(cfg["target_price"], minimum=1) if "target_price" in cfg else None
    target_hit = target is not None and ask <= target and (prev is None or prev > target)
    rarity = (listing.get("rare") is True or
              any(_id_match(listing.get("item_id"), item) for item in cfg.get("rare_items", [])))
    rare = bool(cfg["alert_rare"] and rarity and prev is None)
    market_move = stats.get("trend_pct")
    market_shift = valid_market and market_move is not None and abs(market_move) >= _strategy_number(cfg, "market_shift_pct")
    events = []
    if below:
        if prev is None:
            events.append("new_below_market")
        if drop:
            events.append("price_drop")
        if anomaly:
            events.append("anomaly")
    if target_hit:
        events.append("target_price")
    if rare:
        events.append("rare_available")
    if market_shift and prev is None:
        events.append("market_shift")
    if not events:
        return None
    supported = bool(below and valid_market)
    priority = ("high" if "anomaly" in events and supported and estimate["fee_known"] and verified_available
                and stats.get("confidence", 0) >= 65 and observed_age <= 300
                else "normal" if supported else "informational")
    return {
        **estimate, "listing_id": listing_id, "item_id": listing.get("item_id"),
        "server": listing.get("server"), "variant": listing.get("variant", ""),
        "source": listing.get("source"), "observed_at": json_time(observed),
        "detected_at": json_time(at), "observation_age_seconds": int(observed_age),
        "previous_price": prev, "price_drop_pct": drop_pct, "type": events[0],
        "event_type": events[0], "event_types": events, "priority": priority,
        "confidence": stats.get("confidence", 0), "opportunity": supported,
        "availability_verified": verified_available,
        "eligible_for_virtual_purchase": (supported and verified_available and estimate["fee_known"]
                                          and estimate["conservative_net_profit"] is not None
                                          and estimate["conservative_net_profit"] > 0),
        "market_median": stats.get("median"), "market_trend_pct": market_move,
        "liquidity": liquidity, "warnings": warnings,
    }


def evaluate_market_shift(
    stats: Mapping[str, Any], strategy: Mapping[str, Any] | None = None, *,
    now: datetime | str | float | None = None,
) -> dict[str, Any] | None:
    """Evaluate a confirmed-sale trend without assuming a live offer exists.

    The caller can deduplicate by server, item, variant, direction and window
    when persisting the event. No fictional listing ID or price is returned.
    """
    at = utc_time(now)
    cfg = strategy_settings(strategy)
    basis = stats.get("trend_basis") or {}
    trend = stats.get("trend_pct")
    latest = stats.get("most_recent_sale_at")
    if (trend is None or not latest or stats.get("mixed_variants")
            or basis.get("latest_7d_count", 0) < 5 or basis.get("previous_7d_count", 0) < 5
            or stats.get("confidence", 0) < _strategy_number(cfg, "min_confidence", maximum=100)):
        return None
    age = (at - utc_time(latest)).total_seconds() / 3600
    if not 0 <= age <= _strategy_number(cfg, "max_history_age_hours"):
        return None
    if abs(trend) < _strategy_number(cfg, "market_shift_pct") or trend == 0:
        return None
    return {
        "type": "market_shift", "event_type": "market_shift", "priority": "informational",
        "detected_at": json_time(at), "sale_data_through": latest,
        "server": stats.get("server"), "item_id": stats.get("item_id"), "variant": stats.get("variant"),
        "market_trend_pct": trend, "direction": "up" if trend > 0 else "down",
        "market_median": basis["latest_7d_median"],
        "previous_market_median": basis["previous_7d_median"],
        "basis": "median_individual_sales_7d_vs_previous_7d", "confidence": stats["confidence"],
        "eligible_for_virtual_purchase": False, "opportunity": False,
    }


def market_stats(sales: Iterable[Mapping[str, Any]], **kwargs: Any) -> dict[str, Any]:
    return analyze_sales(sales, **kwargs)


def assess_listing(listing: Mapping[str, Any], sales: Iterable[Mapping[str, Any]],
                   strategy: Mapping[str, Any] | None = None, *,
                   previous: Mapping[str, Any] | None = None,
                   now: datetime | str | float | None = None) -> dict[str, Any] | None:
    at = utc_time(now)
    stats = analyze_sales(sales, now=at, variant=listing.get("variant", ""))
    return evaluate_listing(listing, stats, strategy, previous_price=previous.get("price") if previous else None,
                            now=at)
