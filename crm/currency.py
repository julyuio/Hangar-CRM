from decimal import Decimal, ROUND_HALF_UP, localcontext

from .models import ExchangeRate


def pipeline_total(deals, reporting_currency):
    amounts = list(deals.values_list("currency", "value"))
    currencies = {currency for currency, _ in amounts}
    missing = {currency for currency in currencies if not currency}
    required = {currency for currency in currencies if currency and currency != reporting_currency}
    if required:
        required.add(reporting_currency)
    required.discard("EUR")
    rates = {"EUR": Decimal("1")}
    rates.update(ExchangeRate.objects.filter(currency__in=required).values_list("currency", "eur_per_unit"))
    missing.update(required - rates.keys())
    if missing:
        return None, sorted(missing)
    with localcontext() as context:
        context.prec = 60
        total = sum((
            value if currency == reporting_currency else value * rates[currency] / rates[reporting_currency]
            for currency, value in amounts
        ), Decimal("0"))
        return total.quantize(Decimal("1"), rounding=ROUND_HALF_UP), []
