import logging
import re
import threading
import unicodedata
import requests

from .utils import obtener_parametro

logger = logging.getLogger(__name__)

URL_INTERCONECTADOS = "https://www.interconectados.net/api2/"

_CARACTERES_SMS_PERMITIDOS = re.compile(
    r"[^A-Za-z0-9_ ,\.Ññ\?@/\!;:\*\+=]"
)


def _sanitizar_texto_sms(texto, max_len=160):
    """
    Convierte tildes a letras sin acento conservando Ñ/ñ, filtra la lista
    blanca oficial de Interconectados.net, colapsa puntos dobles y limita
    el mensaje a 160 caracteres para evitar Err.Texto.
    """
    raw = str(texto or "")
    # Proteger Ñ/ñ antes de descomponer tildes con NFKD
    raw = raw.replace("Ñ", "\x00N_MAY\x00").replace("ñ", "\x00n_min\x00")

    normalizado = unicodedata.normalize("NFKD", raw)
    sin_acentos = "".join(c for c in normalizado if not unicodedata.combining(c))

    limpio = (
        sin_acentos.replace("\x00N_MAY\x00", "Ñ")
        .replace("\x00n_min\x00", "ñ")
    )
    limpio = _CARACTERES_SMS_PERMITIDOS.sub(" ", limpio)
    limpio = re.sub(r"\s+", " ", limpio).strip()
    limpio = re.sub(r"\.\.+", ".", limpio)

    if len(limpio) > max_len:
        limpio = limpio[:max_len].rstrip(" ,;:-")
    return limpio


def _normalizar_telefono_venezolano(telefono, codigos_operadoras):
    """
    Normaliza y valida un teléfono móvil venezolano para Interconectados.net.
    Sin prefijo 58; formato local de 11 dígitos: 04XXXXXXXXX.
    """
    if not telefono:
        return None

    limpio = re.sub(r"\D", "", str(telefono))

    if limpio.startswith("58"):
        if len(limpio) == 13 and limpio[2] == "0":
            limpio = limpio[2:]
        elif len(limpio) == 12:
            limpio = "0" + limpio[2:]

    if len(limpio) != 11:
        return None

    prefijo = limpio[:4]
    codigos = {c.strip() for c in str(codigos_operadoras or "").split(",") if c.strip()}
    return limpio if prefijo in codigos else None


def _construir_mensaje(plantilla_sms, empresa_nombre, dominio, transaccion, boletos):
    nombre = (empresa_nombre or "Viba-Web").strip()
    dom = (dominio or "").strip()
    codigo = getattr(transaccion, "codigo", "")
    total_usd = getattr(transaccion, "monto_total_usd", "")
    cantidad = len(boletos)

    if plantilla_sms:
        try:
            mensaje = plantilla_sms.format(
                empresa=nombre,
                dominio=dom,
                codigo=codigo,
                cantidad=cantidad,
                total_usd=total_usd,
            )
            return _sanitizar_texto_sms(mensaje, max_len=160)
        except Exception:
            pass

    extra_dominio = f" {dom}" if dom else ""
    fallback = (
        f"{nombre}: Compra aprobada Ref {codigo} por {cantidad} boleto(s). "
        f"Presentese 1h antes.{extra_dominio}"
    )
    return _sanitizar_texto_sms(fallback, max_len=160)


def _peticion_sms_silenciosa(telefono_normalizado, mensaje, user, password):
    if not user or not password:
        logger.warning("Credenciales SMS (parámetros 211/212) incompletas; se omite envío.")
        return

    try:
        payload = {
            "user": user,
            "password": password,
            "phonenumber": telefono_normalizado,
            "text": mensaje,
        }
        resp = requests.post(
            URL_INTERCONECTADOS,
            data=payload,
            timeout=15,
        )
        if resp.status_code >= 400:
            logger.warning("SMS no aceptado (%s) para %s", resp.status_code, telefono_normalizado)
    except Exception as exc:
        logger.warning("Fallo silencioso al enviar SMS a %s: %s", telefono_normalizado, exc)


def enviar_sms_compra(transaccion_id):
    """
    Dispara el envío de SMS de confirmación en un hilo aparte sin bloquear la UI.
    Diseñada para invocarse dentro de transaction.on_commit(...).
    """
    def _worker():
        try:
            from .models import Transaccion

            activo = obtener_parametro("210", default=False)
            if not activo:
                return

            user = str(obtener_parametro("211", default="") or "").strip()
            password = str(obtener_parametro("212", default="") or "").strip()
            plantilla_sms = str(obtener_parametro("213", default="") or "").strip()
            codigos_op = obtener_parametro("214", default="0412,0414,0416,0424,0426,0422")
            empresa_nombre = obtener_parametro("1", default="")
            dominio = obtener_parametro("6", default="")

            tx = (
                Transaccion.objects.select_related("cliente__user", "viaje__ruta")
                .prefetch_related("boletos")
                .filter(pk=transaccion_id)
                .first()
            )
            if not tx:
                return

            boletos = list(tx.boletos.all())
            candidatos = []
            for b in boletos:
                candidatos.extend([getattr(b, "pasajero_whatsapp", None), b.pasajero_telefono])
            if tx.cliente:
                candidatos.extend([getattr(tx.cliente, "whatsapp", None), tx.cliente.telefono])

            telefono_ok = None
            for raw in candidatos:
                normalizado = _normalizar_telefono_venezolano(raw, codigos_op)
                if normalizado:
                    telefono_ok = normalizado
                    break

            if not telefono_ok:
                return

            mensaje = _construir_mensaje(plantilla_sms, empresa_nombre, dominio, tx, boletos)
            _peticion_sms_silenciosa(telefono_ok, mensaje, user, password)
        except Exception as exc:
            logger.warning("Error silencioso en worker SMS (%s): %s", transaccion_id, exc)

    try:
        threading.Thread(target=_worker, daemon=True).start()
    except Exception as exc:
        logger.warning("No se pudo iniciar hilo SMS (%s): %s", transaccion_id, exc)
