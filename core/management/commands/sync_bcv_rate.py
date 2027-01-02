import datetime
import os
import re
import ssl
import urllib.request
from decimal import Decimal, InvalidOperation

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from core.models import Parametro, TasaCambio


def _build_ssl_context() -> ssl.SSLContext:
    insecure = os.environ.get("BCV_INSECURE_SSL", "").strip().lower() in ("1", "true", "yes")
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


def _parse_decimal_ve(raw: str) -> Decimal:
    cleaned = raw.strip()
    if "," in cleaned and "." in cleaned:
        normalized = cleaned.replace(".", "").replace(",", ".")
    elif "," in cleaned:
        normalized = cleaned.replace(",", ".")
    else:
        normalized = cleaned
    return Decimal(normalized)


def fetch_bcv_rate() -> tuple[Decimal, datetime.date | None]:
    req = urllib.request.Request(
        "https://www.bcv.org.ve/",
        headers={"User-Agent": "Mozilla/5.0 VibaWeb-BCV-Sync/1.0"},
    )
    context = _build_ssl_context()
    with urllib.request.urlopen(req, timeout=20, context=context) as resp:
        html = resp.read().decode("utf-8", errors="ignore")

    match = re.search(
        r">\s*USD\s*</span>.*?<strong[^>]*>\s*([\d.,]+)\s*</strong>",
        html,
        re.S | re.I,
    )
    if not match:
        match = re.search(
            r"USD\b[^<]{0,260}?<strong[^>]*>\s*([\d.,]+)\s*</strong>",
            html,
            re.S | re.I,
        )
    if not match:
        raise RuntimeError("No se pudo extraer la tasa USD del BCV.")

    try:
        rate = _parse_decimal_ve(match.group(1))
    except InvalidOperation as exc:
        raise RuntimeError(f"Tasa BCV invalida: {match.group(1)}") from exc

    if rate <= 0:
        raise RuntimeError(f"Tasa BCV fuera de rango: {rate}")

    fecha_valor = None
    date_match = re.search(
        r'Fecha\s+Valor:\s*<span[^>]*content=["\'](\d{4}-\d{2}-\d{2})',
        html,
        re.I,
    )
    if date_match:
        try:
            fecha_valor = datetime.date.fromisoformat(date_match.group(1))
        except ValueError:
            fecha_valor = None

    return rate, fecha_valor


class Command(BaseCommand):
    help = "Obtiene la tasa USD del BCV, la registra en TasaCambio y la promueve a Parametro 107/108."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Solo consulta e imprime la tasa sin escribir en la BD.",
        )

    def handle(self, *args, **options):
        now_ve = timezone.localtime(timezone.now())
        today = now_ve.date()
        rate, fecha_valor = fetch_bcv_rate()
        fecha_objetivo = fecha_valor or today

        self.stdout.write(
            f"[{now_ve.isoformat()}] Tasa BCV: {rate} | Fecha Valor BCV: {fecha_objetivo} (hoy: {today})"
        )
        if options["dry_run"]:
            return

        with transaction.atomic():
            tasa_obj, created = TasaCambio.objects.update_or_create(
                moneda="USD",
                fecha_vigencia=fecha_objetivo,
                defaults={
                    "fuente": "BCV",
                    "modo": "AUTO",
                    "valor": rate,
                    "es_programada": fecha_objetivo > today,
                    "activa": True,
                    "observacion": f"Sincronizado automaticamente el {now_ve.strftime('%d/%m/%Y %H:%M')}",
                },
            )

            try:
                from core.utils import promover_tasa_bcv_programada
                promover_tasa_bcv_programada()
            except Exception:
                Parametro.objects.update_or_create(
                    codigo="107",
                    defaults={
                        "valor_numerico": rate.quantize(Decimal("0.01")),
                        "activo": True,
                    },
                )
                Parametro.objects.update_or_create(
                    codigo="108",
                    defaults={
                        "valor_texto": fecha_objetivo.strftime("%Y-%m-%d"),
                        "activo": True,
                    },
                )

        accion = "creada" if created else "actualizada"
        self.stdout.write(self.style.SUCCESS(f"OK -> TasaCambio {accion}: {tasa_obj}"))
