"""Deterministic sizing limits shared by research profiles, not a broker ledger."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal as D

ZERO = D('0')
MAX_TRADE_RISK = D('0.01')
DAILY_LOSS_LIMIT = D('0.02')
_TIERS = (
    (D('3.0'), MAX_TRADE_RISK),
    (D('2.5'), D('0.0075')),
    (D('2.0'), D('0.005')),
    (D('1.5'), D('0.0025')),
    (D('1.0'), D('0.00125')),
)


def risk_fraction(net_reward_risk: D) -> D:
    """Return the fraction of equity to risk; R:R is not a win probability."""
    if not net_reward_risk.is_finite():
        raise ValueError('net reward/risk must be finite')
    return next((fraction for floor, fraction in _TIERS if net_reward_risk >= floor), ZERO)


@dataclass
class DailyRisk:
    utc_date: date
    starting_equity: D
    loss_used: D = ZERO

    def __post_init__(self):
        if (not self.starting_equity.is_finite() or not self.loss_used.is_finite()
                or self.loss_used < ZERO):
            raise ValueError('invalid daily risk state')

    @property
    def limit(self) -> D:
        return max(ZERO, self.starting_equity) * DAILY_LOSS_LIMIT

    @property
    def remaining(self) -> D:
        return max(ZERO, self.limit - self.loss_used)

    def budget(self, equity: D, net_reward_risk: D, *, reserved: D = ZERO) -> D:
        if not equity.is_finite() or not reserved.is_finite() or reserved < ZERO:
            raise ValueError('invalid risk equity or reservation')
        per_trade = max(ZERO, equity) * risk_fraction(net_reward_risk)
        return min(per_trade, max(ZERO, self.remaining - reserved))

    def record(self, net: D) -> None:
        if not net.is_finite():
            raise ValueError('trade result must be finite')
        if net < ZERO:
            self.loss_used -= net

    def roll(self, utc_date: date, equity: D) -> 'DailyRisk':
        if utc_date < self.utc_date:
            raise ValueError('daily risk cannot roll backward')
        return self if utc_date == self.utc_date else DailyRisk(utc_date, equity)
