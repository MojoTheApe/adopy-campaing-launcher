"""Builder bidding contract: campaign COST_CAP with one target for its ad sets."""
from decimal import Decimal, InvalidOperation, localcontext

HIGHEST_VOLUME = "LOWEST_COST_WITHOUT_CAP"
TARGET_CPA = "COST_CAP"


def parse_bid(strategy=None, amount=None):
    """Return canonical API strategy and a decimal string; never retain an unused cap."""
    strategy = str(strategy or HIGHEST_VOLUME).strip()
    if strategy not in (HIGHEST_VOLUME, TARGET_CPA):
        raise ValueError("Choose Highest volume or Target CPA for Bid strategy")
    if strategy == HIGHEST_VOLUME:
        return strategy, ""
    raw = str(amount).strip()
    if len(raw) > 64:
        raise ValueError("Target CPA has too many digits")
    try:
        value = Decimal(raw)
    except (InvalidOperation, ValueError):
        raise ValueError("Target CPA must be a positive finite amount") from None
    if not value.is_finite() or value <= 0 or value > Decimal("1000000000"):
        raise ValueError("Target CPA must be positive and no greater than 1,000,000,000")
    if abs(value.as_tuple().exponent) > 64:
        raise ValueError("Target CPA has too many decimal places")
    text = format(value, "f")
    return strategy, text.rstrip("0").rstrip(".") if "." in text else text


def cpa_minor(amount, currency, zero_decimal):
    """Reject unrepresentable amounts instead of silently rounding the chosen target."""
    _, text = parse_bid(TARGET_CPA, amount)
    if not currency:
        raise ValueError("Account currency is required to set Target CPA")
    with localcontext() as context:
        context.prec = 80
        units = Decimal(text) * (1 if currency.upper() in zero_decimal else 100)
    if units != units.to_integral_value():
        raise ValueError(f"Target CPA has too many decimal places for {currency}")
    return int(units)
