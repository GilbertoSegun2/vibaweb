import datetime
import os
import re
import ssl
import urllib.request
from decimal import Decimal, InvalidOperation
from html import unescape
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.models import Parametro, TasaCambio

BCV_URL = "https://www.bcv.org.ve/"
TZ_VE = ZoneInfo("America/Caracas")

MESES_ES = {
    "enero": 1,
    "febrero": 2,
    "marzo": 3,
    "abril": 4,
    "mayo": 5,
    "junio": 6,
    "julio": 7,
    "agosto": 8,
    "septiembre": 9,
    "setiembre": 9,
    "octubre": 10,
    "noviembre": 11,
    "diciembre": 12,
}


def _build_ssl_context() -> ssl.SSLContext:
    insecure = os.environ.get("BCV_INSECURE_SSL", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    if insecure:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx

    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _parse_bcv_decimal(raw: str) -> Decimal:
    cleaned = raw.strip().replace(" ", "")
    if "," in cleaned and "." in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    return Decimal(cleaned)


def _extract_fecha_valor(text: str) -> datetime.date | None:
    match = re.search(
        r"Fecha\s+Valor[:\s]+(?:[A-Za-zÁÉÍÓÚáéíóú]+,\s*)?(\d{1,2})\s+([A-Za-zÁÉÍÓÚáéíóú]+)\s+(\d{4})",
        text,
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    dia = int(match.group(1))
    mes = MESES_ES.get(match.group(2).strip().lower())
    anio = int(match.group(3))
    if not mes:
        return None
    try:
        return datetime.date(anio, mes, dia)
    except ValueError:
        return None


def fetch_bcv_rate() -> tuple[Decimal, datetime.date | None]:
    req = urllib.request.Request(
        BCV_URL,
        headers={
            "User-Agent": "Mozilla/5.0 VibaWeb-BCV-Sync/1.0",
            "Accept": "text/html,application/xhtml+xml",
        },
    )
    context = _build_ssl_context()
    with urllib.request.urlopen(req, timeout=20, context=context) as resp:
        raw_html = resp.read().decode("utf-8", errors="replace")

    text = re.sub(r"<[^>]+>", " ", unescape(raw_html))
    text = re.sub(r"\s+", " ", text)

    match = re.search(r"\bUSD\b\s+([0-9]{1,3}(?:[.,][0-9]{3})*(?:[.,][0-9]+)?)", text)
    if not match:
        match = re.search(
            r"Tipo\s+de\s+Cambio.*?USD[^0-9]*([0-9]{1,3}(?:[.,][0-9]{3})*(?:[.,][0-9]+)?)",
            text,
            flags=re.IGNORECASE,
        )
    if not match:
        raise RuntimeError("No se pudo extraer la tasa USD del BCV.")

    try:
        rate = _parse_bcv_decimal(match.group(1))
    except InvalidOperation as exc:
        raise RuntimeError(f"Tasa BCV invalida: {match.group(1)}") from exc

    if rate <= Decimal("0") or rate > Decimal("1000000"):
        raise RuntimeError(f"Tasa BCV fuera de rango: {rate}")

    fecha_valor = _extract_fecha_valor(text)
    return rate, fecha_valor


class Command(BaseCommand):
    help = (
        "Obtiene la tasa USD vigente en el BCV, la registra en TasaCambio "
        "y actualiza de inmediato los Parametros 107 y 108."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Consulta y muestra la tasa sin guardar cambios en la base de datos.",
        )
        parser.add_argument(
            "--fecha-param-108",
            choices=["today", "valor"],
            default="today",
            help="Define si el Parametro 108 guarda la fecha de ejecucion (today) o la Fecha Valor del BCV (valor).",
        )

    def handle(self, *args, **options):
        now_ve = datetime.datetime.now(TZ_VE)
        today = now_ve.date()

        try:
            rate, fecha_valor = fetch_bcv_rate()
        except Exception as exc:
            raise CommandError(f"Error consultando BCV: {exc}") from exc

        fecha_objetivo = fecha_valor or today
        fecha_108 = fecha_objetivo if options["fecha_param_108"] == "valor" else today
        rate_107 = rate.quantize(Decimal("0.01"))

        summary = (
            f"[{now_ve.isoformat()}] USD={rate} (107={rate_107}) | "
            f"FechaValor={fecha_objetivo} | 108={fecha_108.strftime('%Y-%m-%d')}"
        )

        if options["dry_run"]:
            self.stdout.write(f"DRY-RUN OK: {summary}")
            return

        with transaction.atomic():
            tasa_obj, created = TasaCambio.objects.update_or_create(
                moneda="USD",
                fecha_vigencia=fecha_objetivo,
                defaults={
                    "fuente": "BCV",
                    "modo": "AUTO",
                    "valor": rate,
                    "es_programada": False,
                    "activa": True,
                    "observacion": (
                        f"Sincronizado automaticamente el {now_ve.strftime('%d/%m/%Y %H:%M')} "
                        f"(fecha_valor={fecha_objetivo.isoformat()})"
                    ),
                },
            )

            Parametro.objects.update_or_create(
                codigo="107",
                defaults={
                    "valor_numerico": rate_107,
                    "activo": True,
                },
            )
            Parametro.objects.update_or_create(
                codigo="108",
                defaults={
                    "valor_texto": fecha_108.strftime("%Y-%m-%d"),
                    "activo": True,
                },
            )

        estado_tasa = "creada" if created else "actualizada"
        self.stdout.write(f"OK ({estado_tasa} id={tasa_obj.pk}): {summary}")
