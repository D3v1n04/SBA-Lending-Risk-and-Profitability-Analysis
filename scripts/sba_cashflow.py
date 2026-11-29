"""Reproduce the Excel risk-adjusted cash-flow conventions."""

from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class Assumptions:
    principal: float = 100_000
    loan_rate: float = 0.10
    term_months: int = 120
    horizon_months: int = 36
    debt_share: float = 0.80
    funding_rate: float = 0.05
    equity_return: float = 0.12
    servicing_rate: float = 0.01
    tax_rate: float = 0.26
    recovery_delay: int = 6
    recovery_share: float = 0.80
    sale_price: float = 1.00


def simulate(curve, assumptions=Assumptions()):
    """Return monthly cash flows and summary metrics.

    Risk rates are mutually exclusive fractions of beginning active share.
    Charge-offs precede payment; early repayments follow payment.
    Pending recoveries have no terminal cash value.
    """
    a = assumptions
    values = vars(a)
    if not all(isfinite(v) for v in values.values()):
        raise ValueError("All assumptions must be finite.")
    if a.principal <= 0 or a.equity_return <= -1:
        raise ValueError("Invalid principal or equity return.")
    for name in ("debt_share", "tax_rate", "recovery_share"):
        if not 0 <= values[name] <= 1:
            raise ValueError(f"{name} must be between zero and one.")
    for name in ("loan_rate", "funding_rate", "servicing_rate", "sale_price"):
        if values[name] < 0:
            raise ValueError(f"{name} cannot be negative.")
    for name in ("term_months", "horizon_months", "recovery_delay"):
        if not isinstance(values[name], int):
            raise ValueError(f"{name} must be an integer.")
    if not 1 <= a.horizon_months <= 36:
        raise ValueError("The available risk curves cover months 1–36.")
    if a.term_months < a.horizon_months or a.recovery_delay < 0:
        raise ValueError("Require term >= horizon and recovery delay >= 0.")

    curve = sorted(curve, key=lambda row: row["month_number"])
    if [r["month_number"] for r in curve] != list(
        range(1, a.horizon_months + 1)
    ):
        raise ValueError("Require exactly one risk row per modeled month.")

    rate = a.loan_rate / 12
    payment = (
        a.principal / a.term_months if rate == 0
        else a.principal * rate / (1 - (1 + rate) ** -a.term_months)
    )
    contract = a.principal
    active = 1.0
    unresolved = 0.0
    debt = a.principal * a.debt_share
    initial_equity = -a.principal * (1 - a.debt_share)
    entries, rows = [], []

    for risk_row in curve:
        month = risk_row["month_number"]
        chargeoff = risk_row["blended_approval_weighted_chargeoff_rate"]
        early = risk_row["blended_approval_weighted_early_repayment_rate"]
        if (
            chargeoff is None or early is None
            or not isfinite(chargeoff) or not isfinite(early)
            or min(chargeoff, early) < 0
            or chargeoff + early > 1 + 1e-12
        ):
            raise ValueError(f"Invalid competing rates in month {month}.")

        interest = contract * rate
        principal = min(payment, contract + interest) - interest
        contract_end = max(0.0, contract - principal)

        charged_share = active * chargeoff
        early_share = active * early if month < a.term_months else 0.0
        maturity_share = (
            active - charged_share - early_share
            if month >= a.term_months else 0.0
        )
        active_end = active - charged_share - early_share - maturity_share
        beginning_principal = contract * active
        entering_recovery = contract * charged_share
        interest_received = interest * (active - charged_share)
        principal_received = principal * (active - charged_share)
        early_principal = contract_end * early_share
        active_principal_end = contract_end * active_end

        entries.append(entering_recovery)
        due_index = month - 1 - a.recovery_delay
        resolved = entries[due_index] if due_index >= 0 else 0.0
        recovery_cash = resolved * a.recovery_share
        loss = resolved * (1 - a.recovery_share)
        unresolved_end = unresolved + entering_recovery - resolved

        terminal = month == a.horizon_months
        sale = active_principal_end * a.sale_price if terminal else 0.0
        sale_gain = sale - active_principal_end if terminal else 0.0
        funding = debt * a.funding_rate / 12
        repayment = debt if terminal else min(
            debt,
            (principal_received + early_principal) * a.debt_share
            + recovery_cash,
        )
        debt_end = debt - repayment
        servicing = (beginning_principal + unresolved) * a.servicing_rate / 12
        pretax = interest_received - funding - servicing - loss + sale_gain
        taxes = max(0.0, pretax) * a.tax_rate
        after_tax = pretax - taxes
        equity_cf = (
            interest_received + principal_received + early_principal
            + recovery_cash + sale - funding - repayment - servicing - taxes
        )

        active_check = (
            beginning_principal - entering_recovery - principal_received
            - early_principal - active_principal_end
        )
        rows.append({
            "month": month,
            "active_principal": active_principal_end,
            "entering_recovery": entering_recovery,
            "recovery_cash": recovery_cash,
            "principal_loss": loss,
            "unresolved_principal": unresolved_end,
            "sale_proceeds": sale,
            "funding_interest": funding,
            "debt_repayment": repayment,
            "ending_debt": debt_end,
            "servicing_cost": servicing,
            "taxes": taxes,
            "after_tax_profit": after_tax,
            "equity_cash_flow": equity_cf,
            "present_value": equity_cf * (1 + a.equity_return) ** (-month / 12),
            "active_principal_check": active_check,
        })
        contract, active = contract_end, active_end
        unresolved, debt = unresolved_end, debt_end

    reconciliation = (
        initial_equity
        + sum(r["equity_cash_flow"] - r["after_tax_profit"] for r in rows)
        + unresolved - debt
    )
    max_active_error = max(abs(r["active_principal_check"]) for r in rows)
    if max(abs(reconciliation), max_active_error, abs(debt)) > 1e-7:
        raise ArithmeticError("Cash-flow accounting failed to reconcile.")

    return rows, {
        "npv": initial_equity + sum(r["present_value"] for r in rows),
        "pending_principal": unresolved,
        "assumed_future_recovery": unresolved * a.recovery_share,
        "ending_debt": debt,
        "cash_reconciliation": reconciliation,
        "max_active_principal_error": max_active_error,
    }
