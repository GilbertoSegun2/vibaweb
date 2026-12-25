"""
Comando para actualizar la tasa BCV.

Modos:
  --manual VALOR           Establece la tasa manualmente (ej: 36.50).
                           Guarda en TasaCambio con modo='MANUAL' y promueve
                           según la regla de las 16:00.
  --activar-programada     Solo promueve desde TasaCambio a Parametro 107/108.
                           No consulta el BCV. Pensado para Cron 00:01.
  --forzar-auto            Ignora el modo MANUAL del param 109 y ejecuta el
                           scraping del BCV igual.

Reglas:
  - Param 109 (modo): 'AUTO' o 'MANUAL' en valor_texto.
    Si 109 == 'MANUAL' y no se pasa --forzar-auto ni --manual, solo se
    promueve desde TasaCambio y se sale.
  - Hora >= 16:00 (America/Caracas): la tasa del BCV es para MAÑANA
    (fecha_vigencia = hoy + 1, es_programada=True). NO pisa 107/108 de hoy.
  - Hora <  16:00: la tasa es para HOY (fecha_vigencia = hoy, es_programada=False)
    y sincroniza 107/108 de inmediato.
  - Errores reales (HTTP != 200, selector ausente, fallo de red) lanzan
    CommandError para que Railway marque el job en rojo.
"""
import re
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

import requests
from bs4 import BeautifulSoup
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from core.models import Parametro, TasaCambio
from core.utils import promover_tasa_bcv_programada


URL_BCV = "https://www.bcv.org.ve/"
HEADERS_BCV = {
    'User-Agent': (
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
        'AppleWebKit/537.36 (KHTML, like Gecko) '
        'Chrome/120.0.0.0 Safari/537.36'
    )
}


class Command(BaseCommand):
    help = 'Actualiza la tasa BCV del día (o programa la de mañana si es >= 16:00).'

    def add_arguments(self, parser):
        parser.add_argument(
            '--manual', type=str, default=None,
            help='Establece la tasa manualmente (ej: 36.50). Ignora el scraping.',
        )
        parser.add_argument(
            '--activar-programada', action='store_true',
            help='Solo promueve la tasa ya guardada en TasaCambio a Parametro 107/108. '
                 'No consulta el BCV. Ideal para Cron 00:01.',
        )
        parser.add_argument(
            '--forzar-auto', action='store_true',
            help='Ignora el modo MANUAL del param 109 y ejecuta el scraping igual.',
        )

    # ------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------
    def _modo_actual(self):
        """Lee el modo actual del param 109 (AUTO/MANUAL)."""
        p = Parametro.objects.filter(codigo='109').first()
        if not p:
            return 'AUTO'
        # ⭐ El modo vive en valor_texto. Ignoramos cualquier valor_numerico
        # heredado (p. ej. el viejo 949,22 de la colisión).
        modo = (p.valor_texto or '').strip().upper()
        return modo if modo in ('AUTO', 'MANUAL') else 'AUTO'

    def _leer_bcv(self):
        """Scrapea la tasa del BCV. Lanza CommandError si falla."""
        self.stdout.write('Consultando tasa del BCV...')
        try:
            response = requests.get(
                URL_BCV, headers=HEADERS_BCV, verify=False, timeout=15,
            )
        except requests.exceptions.RequestException as e:
            raise CommandError(f'Error de conexión con el BCV: {e}')

        if response.status_code != 200:
            raise CommandError(f'El BCV respondió HTTP {response.status_code}')

        soup = BeautifulSoup(response.text, 'html.parser')
        valor_el = soup.select_one('div#dolar strong')
        if not valor_el:
            raise CommandError(
                'No se encontró el selector div#dolar strong en la página del BCV. '
                'Puede haber cambiado el HTML. Verifica manualmente.'
            )

        texto = valor_el.text.strip()
        limpio = texto.replace(',', '.')
        if not re.match(r'^\d+\.?\d*$', limpio):
            raise CommandError(f'Valor del BCV no es numérico: {texto!r}')

        try:
            return Decimal(limpio)
        except InvalidOperation:
            raise CommandError(f'No se pudo convertir el valor del BCV: {texto!r}')

    def _guardar_en_tasa_cambio(self, valor_dec, modo, observacion=''):
        """
        Persiste una tasa en TasaCambio con la fecha de vigencia correcta:
        - Hora >= 16:00 → fecha_vigencia = mañana, es_programada=True
        - Hora <  16:00 → fecha_vigencia = hoy,    es_programada=False
        Devuelve (tasa_obj, es_programada).
        """
        ahora_ve = timezone.localtime(timezone.now())
        hoy = ahora_ve.date()

        if ahora_ve.hour >= 16:
            fecha_vigencia = hoy + timedelta(days=1)
            es_programada = True
        else:
            fecha_vigencia = hoy
            es_programada = False

        # Desmarcar programadas anteriores del mismo día/fecha para que no
        # compitan con la nueva
        TasaCambio.objects.filter(
            moneda='USD', activa=True,
            fecha_vigencia=fecha_vigencia,
            es_programada=True,
        ).update(es_programada=False)

        tasa_obj = TasaCambio.objects.create(
            moneda='USD',
            fuente='BCV',
            modo=modo,
            valor=valor_dec,
            fecha_vigencia=fecha_vigencia,
            es_programada=es_programada,
            activa=True,
            observacion=observacion,
        )
        return tasa_obj, es_programada

    # ------------------------------------------------------------
    # handle
    # ------------------------------------------------------------
    def handle(self, *args, **options):
        # --- 1. Activación pura (Cron 00:01) ---
        if options['activar_programada']:
            promo = promover_tasa_bcv_programada()
            if not promo:
                self.stdout.write(self.style.WARNING(
                    'No hay tasa en TasaCambio con fecha_vigencia <= hoy. '
                    'No se promovió nada.'
                ))
                return
            self.stdout.write(self.style.SUCCESS(
                f'OK Tasa promovida a 107/108: {promo.valor} '
                f'(vigencia {promo.fecha_vigencia})'
            ))
            return

        # --- 2. Modo MANUAL sin --forzar-auto ni --manual: solo promueve y sale ---
        modo = self._modo_actual()
        if (
            modo == 'MANUAL'
            and not options['manual']
            and not options['forzar_auto']
        ):
            self.stdout.write(
                'Modo 109 = MANUAL. Solo se promueve lo guardado en TasaCambio.'
            )
            promo = promover_tasa_bcv_programada()
            if promo:
                self.stdout.write(self.style.SUCCESS(
                    f'OK Promovida: {promo.valor} (vigencia {promo.fecha_vigencia})'
                ))
            else:
                self.stdout.write(self.style.WARNING(
                    'No hay tasa válida para promover. Carga una con --manual VALOR.'
                ))
            return

        # --- 3. Manual explícito ---
        if options['manual']:
            try:
                valor_dec = Decimal(str(options['manual']).replace(',', '.'))
            except InvalidOperation:
                raise CommandError(f'Valor manual inválido: {options["manual"]!r}')

            if valor_dec <= 0:
                raise CommandError('El valor manual debe ser > 0.')

            tasa_obj, es_prog = self._guardar_en_tasa_cambio(
                valor_dec, modo='MANUAL', observacion='Carga manual vía CLI',
            )
            if es_prog:
                self.stdout.write(self.style.SUCCESS(
                    f'OK Tasa MANUAL programada para {tasa_obj.fecha_vigencia}: {valor_dec}'
                ))
            else:
                promover_tasa_bcv_programada()
                self.stdout.write(self.style.SUCCESS(
                    f'OK Tasa MANUAL vigente para hoy ({tasa_obj.fecha_vigencia}): {valor_dec}'
                ))
            return

        # --- 4. Scraping BCV (AUTO o --forzar-auto) ---
        valor_dec = self._leer_bcv()
        tasa_obj, es_prog = self._guardar_en_tasa_cambio(valor_dec, modo='AUTO')

        if es_prog:
            self.stdout.write(self.style.SUCCESS(
                f'OK Tasa BCV programada para {tasa_obj.fecha_vigencia}: {valor_dec} '
                f'(se activará a las 00:00)'
            ))
        else:
            promover_tasa_bcv_programada()
            self.stdout.write(self.style.SUCCESS(
                f'OK Tasa BCV vigente para hoy ({tasa_obj.fecha_vigencia}): {valor_dec}'
            ))
