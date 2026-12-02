from decimal import Decimal, ROUND_HALF_UP
from django import template

register = template.Library()
DOS_DECIMALES = Decimal("0.01")


@register.filter
def a_bs(monto_usd, tasa):
    """Convierte un monto USD a Bs. redondeado a 2 decimales."""
    if monto_usd in (None, "") or tasa in (None, ""):
        return Decimal("0.00")
    try:
        m = Decimal(str(monto_usd))
        t = Decimal(str(tasa))
        if t <= 0:
            return Decimal("0.00")
        return (m * t).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
    except Exception:
        return Decimal("0.00")


@register.filter
def fmt_bs(valor):
    """Formatea un número a 2 decimales con punto de miles y coma decimal (ej: 150.425,10)."""
    if valor in (None, ""):
        return "0,00"
    try:
        s = str(valor).strip()
        if "," in s and "." not in s:
            s = s.replace(",", ".")
        dec = Decimal(s).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
        signo = "-" if dec < 0 else ""
        # "29713.60" -> "29,713.60" -> "29.713,60"
        formateado = f"{abs(dec):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        return f"{signo}{formateado}"
    except Exception:
        return "0,00"
