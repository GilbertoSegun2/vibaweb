"""Utilidades del sistema Viba-Web"""
from .models import Asiento, PlantillaAsiento
import mimetypes
import os
from email.mime.image import MIMEImage
from django.conf import settings
from django.contrib.staticfiles import finders
from django.core.mail import EmailMultiAlternatives
from decouple import config
from email.utils import formataddr
from decimal import Decimal, ROUND_HALF_UP



def generar_asientos_para_viaje(viaje):
    """
    Genera los asientos de un viaje basándose en la plantilla del bus.
    Incluye asientos, escaleras, baños y posiciones vacías.
    
    Retorna la cantidad de asientos reales creados.
    """
    bus = viaje.bus
    
    if not bus.plantilla:
        raise ValueError(
            f"El bus {bus.placa} no tiene una plantilla asignada. "
            f"Asígnala en el admin antes de crear viajes."
        )
    
    posiciones = PlantillaAsiento.objects.filter(
        plantilla=bus.plantilla,
    ).order_by('piso', 'fila', 'columna')
    
    if not posiciones.exists():
        raise ValueError(
            f"La plantilla {bus.plantilla.nombre} no tiene posiciones definidas."
        )
    
    asientos_creados = []
    total_asientos_reales = 0
    
    for pos in posiciones:
        asiento = Asiento(
            viaje=viaje,
            numero=pos.numero if pos.tipo == 'asiento' else '',
            fila=pos.fila,
            columna=pos.columna,
            piso=pos.piso,
            lado=pos.lado,
            tipo=pos.tipo,
            estado='disponible' if pos.tipo == 'asiento' else 'bloqueado'
        )
        asientos_creados.append(asiento)
        
        if pos.tipo == 'asiento':
            total_asientos_reales += 1
    
    Asiento.objects.bulk_create(asientos_creados)
    return total_asientos_reales
    
def obtener_parametro(codigo, default=None):
    """
    Lee un parámetro del sistema por su código.
    Devuelve el valor según su tipo (numero, texto, booleano).
    Si no existe o está inactivo, devuelve el default.
    """
    from .models import Parametro
    try:
        p = Parametro.objects.get(codigo=str(codigo), activo=True)
        if p.tipo == 'numero':
            return p.valor_numerico if p.valor_numerico is not None else default
        elif p.tipo == 'texto':
            return p.valor_texto if p.valor_texto else default
        elif p.tipo == 'booleano':
            return p.valor_booleano if p.valor_booleano is not None else default
    except Parametro.DoesNotExist:
        return default
    return default

def liberar_reservas_vencidas(viaje=None, usuario=None):
    """
    Libera asientos reservados cuyo tiempo ha expirado.
    
    - Si se pasa 'usuario': respeta al usuario actual (NO libera sus asientos).
      Libera los huérfanos y los de OTROS usuarios.
    - Si NO se pasa 'usuario': libera todos los vencidos (comportamiento global).
    """
    from django.utils import timezone
    from .models import Asiento
    
    ahora = timezone.now()
    total_liberados = 0
    
    # CASO 1: Asientos huérfanos (sin dueño) que ya expiraron
    qs_huerfanos = Asiento.objects.filter(
        estado='reservado',
        reservado_hasta__lt=ahora,
        reservado_por__isnull=True
    )
    if viaje is not None:
        qs_huerfanos = qs_huerfanos.filter(viaje=viaje)
    total_liberados += qs_huerfanos.update(estado='disponible', reservado_hasta=None, reservado_por=None)
    
    # CASO 2: Asientos de OTROS usuarios que expiraron (respetando al actual)
    qs_vencidos = Asiento.objects.filter(
        estado='reservado',
        reservado_hasta__lt=ahora,
        reservado_por__isnull=False
    )
    if viaje is not None:
        qs_vencidos = qs_vencidos.filter(viaje=viaje)
    if usuario is not None:
        # ⭐ CLAVE: Excluir al usuario actual para no interrumpirlo
        qs_vencidos = qs_vencidos.exclude(reservado_por=usuario)
    total_liberados += qs_vencidos.update(estado='disponible', reservado_hasta=None, reservado_por=None)
    
    # CASO 3: Pendientes de verificación
    qs_pendientes = Asiento.objects.filter(
        estado='pendiente_verificacion',
        reservado_hasta__lt=ahora
    )
    if viaje is not None:
        qs_pendientes = qs_pendientes.filter(viaje=viaje)
    total_liberados += qs_pendientes.update(estado='disponible', reservado_hasta=None, reservado_por=None)
    
    return total_liberados
    
def obtener_tasa_bcv():
    """
    Devuelve la tasa BCV del día (parámetro 107).
    Si no existe, es 0 o no es numérica, devuelve None.
    Acepta valores numéricos o de texto (con coma o punto decimal).
    """
    from .models import Parametro
    try:
        p = Parametro.objects.get(codigo='107', activo=True)
        
        # 1. Intentar con valor_numerico
        if p.valor_numerico is not None and p.valor_numerico > 0:
            return p.valor_numerico
        
        # 2. Si no, intentar con valor_texto (por si se guardó como texto)
        if p.valor_texto:
            try:
                # Limpiar comas y puntos (formato venezolano: 879,12 -> 879.12)
                texto_limpio = p.valor_texto.replace('.', '').replace(',', '.')
                valor = float(texto_limpio)
                if valor > 0:
                    return valor
            except (ValueError, TypeError):
                pass
                
    except Parametro.DoesNotExist:
        pass
    return None


def convertir_a_bs(monto_usd, tasa=None):
    """
    Convierte un monto en USD a Bs. según la tasa BCV.
    
    - Si no se pasa tasa, la lee del parámetro 107.
    - Redondea a 2 decimales (ROUND).
    - Devuelve None si no hay tasa configurada.
    """
    from decimal import Decimal, ROUND_HALF_UP
    if tasa is None:
        tasa = obtener_tasa_bcv()
    if tasa is None:
        return None
    monto_usd = Decimal(str(monto_usd))
    tasa = Decimal(str(tasa))
    monto_bs = monto_usd * tasa
    # Redondear a 2 decimales (ROUND_HALF_UP = redondeo tradicional)
    return monto_bs.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def formatear_precio(monto_usd):
    """
    Devuelve un diccionario con:
    - 'usd': monto en USD formateado
    - 'bs': monto en Bs. formateado (o None si no hay tasa)
    - 'tasa': la tasa aplicada (o None)
    
    Útil para usar en templates:
        {% with precios=viaje.precio_usd|formatear_precio %}
            USD {{ precios.usd }} / Bs. {{ precios.bs }}
        {% endwith %}
    """
    from decimal import Decimal
    monto_bs = convertir_a_bs(monto_usd)
    return {
        'usd': f"{Decimal(str(monto_usd)):,.2f}",
        'bs': f"{monto_bs:,.2f}" if monto_bs is not None else None,
        'tasa': obtener_tasa_bcv(),
    }
    
def generar_codigo_transaccion():
    """Genera un código único para la transacción (T-YYYYMMDD-XXXX)"""
    from django.utils import timezone
    from .models import Transaccion
    hoy = timezone.now().strftime('%Y%m%d')
    prefijo = f"T-{hoy}-"
    
    # Buscar el último código del día
    ultimo = Transaccion.objects.filter(codigo__startswith=prefijo).order_by('-codigo').first()
    
    if ultimo:
        try:
            numero = int(ultimo.codigo.split('-')[-1]) + 1
        except (ValueError, IndexError):
            numero = 1
    else:
        numero = 1
    
    return f"{prefijo}{numero:04d}"


def generar_codigo_qr():
    """Genera un código QR único para el boleto"""
    import uuid
    return uuid.uuid4().hex[:16].upper()
    
def asiento_esta_disponible_en_tramo(asiento_id, viaje_id, nuevo_orden_origen, nuevo_orden_destino):
    """
    Verifica si un asiento está disponible para un tramo específico.
    Aplica la regla de choque de tramos.
    """
    from .models import Boleto
    
    # Buscamos si hay algún boleto vendido en este asiento para este viaje
    # que choque con el tramo que queremos vender.
    choque = Boleto.objects.filter(
        viaje_id=viaje_id,
        asiento_id=asiento_id,
        estado__in=['vendido', 'pendiente_verificacion'],
        orden_origen__lt=nuevo_orden_destino,   # El viejo se sube antes de que el nuevo se baje
        orden_destino__gt=nuevo_orden_origen    # El viejo se baja después de que el nuevo se sube
    ).exists()
    
    return not choque # Si hay choque, devuelve False (Ocupado). Si no, True (Libre).
    
def verificar_y_actualizar_bcv_automatico():
    """
    Verifica la tasa BCV vigente para el día actual en Venezuela.
    - Si ya cambió el día (ej. llegó las 00:01 AM) y hay una tasa programada, la activa automáticamente.
    - Si falta la tasa del día, intenta consultar el BCV.
    """
    from django.core.management import call_command
    from django.utils import timezone
    from datetime import timedelta
    from .models import Parametro
    
    try:
        ahora_ve = timezone.localtime(timezone.now())
        hoy_str = ahora_ve.strftime('%Y-%m-%d')
        
        # 1. Verificar la fecha de la tasa vigente actual (Parámetro 108)
        param_fecha = Parametro.objects.filter(codigo='108').first()
        fecha_vigente = param_fecha.valor_texto if param_fecha else None
        
        # Si la tasa vigente NO es la de hoy (es de un día anterior)
        if not fecha_vigente or fecha_vigente != hoy_str:
            # 2. Buscar si tenemos una tasa programada para hoy (Parámetro 109 y 110)
            param_prog_f = Parametro.objects.filter(codigo='110').first()
            fecha_prog = param_prog_f.valor_texto if param_prog_f else None
            
            param_prog = Parametro.objects.filter(codigo='109', activo=True).first()
            
            if param_prog and fecha_prog == hoy_str and param_prog.valor_numerico:
                # ¡Llegó el nuevo día! Promovemos la tasa programada a tasa vigente oficial (Parámetro 107 y 108)
                param_tasa, _ = Parametro.objects.get_or_create(
                    codigo='107',
                    defaults={'descripcion': 'Tasa BCV del día (Bs. por USD)', 'tipo': 'numero', 'activo': True}
                )
                param_tasa.valor_numerico = param_prog.valor_numerico
                param_tasa.save()
                
                if not param_fecha:
                    param_fecha = Parametro.objects.create(
                        codigo='108', descripcion='Fecha a la que corresponde la tasa BCV', tipo='texto', activo=True
                    )
                param_fecha.valor_texto = hoy_str
                param_fecha.save()
                
                print(f"✅ Tasa BCV activada automáticamente para hoy ({hoy_str}): {param_prog.valor_numerico}")
            else:
                # Si no hay tasa programada para hoy, intentamos consultar al BCV
                call_command('actualizar_bcv')
                
        # 3. Si ya tenemos la tasa de hoy vigente, pero ya son las 4 PM o más de hoy,
        # asegurémonos de descargar la tasa para mañana y guardarla como programada.
        if ahora_ve.hour >= 16:
            mañana_str = (ahora_ve.date() + timedelta(days=1)).strftime('%Y-%m-%d')
            param_prog_f = Parametro.objects.filter(codigo='110').first()
            if not param_prog_f or param_prog_f.valor_texto != mañana_str:
                call_command('actualizar_bcv')
                
    except Exception as e:
        print(f"Aviso: No se pudo verificar o actualizar la tasa BCV automáticamente: {e}")
        
def generar_numero_boleto(oficina, es_continuo=False):
    """
    Genera el número de boleto con formato CÓDIGO OFICINA-SECUENCIA.
    Si es_continuo=True, la secuencia es única para toda la empresa.
    Si es_continuo=False, cada oficina tiene su propio contador.
    """
    from .models import Boleto, Oficina
    
    # Obtener el código de la oficina (ej. "001")
    codigo_oficina = oficina.codigo if oficina else "WEB"
    
    if es_continuo:
        # Buscar el último boleto de CUALQUIER oficina (secuencia continua)
        ultimo = Boleto.objects.filter(numero_boleto__isnull=False).order_by('-id').first()
        if ultimo and ultimo.numero_boleto:
            try:
                # Extraer la secuencia (después del guión)
                secuencia = int(ultimo.numero_boleto.split('-')[1]) + 1
            except (ValueError, IndexError):
                secuencia = 1
        else:
            secuencia = 1
    else:
        # Buscar el último boleto de ESA oficina específica
        ultimo = Boleto.objects.filter(
            numero_boleto__startswith=f"{codigo_oficina}-"
        ).order_by('-id').first()
        if ultimo and ultimo.numero_boleto:
            try:
                secuencia = int(ultimo.numero_boleto.split('-')[1]) + 1
            except (ValueError, IndexError):
                secuencia = 1
        else:
            secuencia = 1
    
    # Formatear con 6 dígitos
    return f"{codigo_oficina}-{secuencia:06d}"
    
    
def generar_imagen_qr_base64(codigo_qr_texto):
    """
    Genera una imagen QR en formato base64 con el tamaño definido
    en el parámetro 204 (en píxeles).
    """
    import qrcode
    from io import BytesIO
    import base64
    from .models import Parametro
    
    # Leer el tamaño del parámetro 204 (default: 300 píxeles)
    try:
        p = Parametro.objects.get(codigo='204', activo=True)
        tamaño = int(p.valor_numerico or 300)
    except Parametro.DoesNotExist:
        tamaño = 300
    
    # Calcular box_size (tamaño de cada módulo del QR)
    # Un QR de versión 1 tiene 21 módulos + 8 de borde = 29
    # Para 300px, box_size ≈ 300 / 29 ≈ 10
    box_size = max(1, tamaño // 29)
    
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=box_size,
        border=4,
    )
    qr.add_data(codigo_qr_texto)
    qr.make(fit=True)
    
    img = qr.make_image(fill_color="black", back_color="white")
    
    # Convertir a base64
    buffer = BytesIO()
    img.save(buffer, format="PNG")
    img_str = base64.b64encode(buffer.getvalue()).decode()
    
    return f"data:image/png;base64,{img_str}"
    
def enmascarar_email(email):
    """
    Transforma 'semuyvaliente@gmail.com' en 'se***te@gmail.com'
    para proteger la privacidad y seguridad del usuario.
    """
    if not email or '@' not in email:
        return email
    
    nombre_usuario, dominio = email.split('@', 1)
    
    if len(nombre_usuario) <= 2:
        usuario_oculto = nombre_usuario[0] + "*"
    else:
        inicio = nombre_usuario[:2]
        fin = nombre_usuario[-2:] if len(nombre_usuario) > 4 else ""
        asteriscos = "*" * (len(nombre_usuario) - len(inicio) - len(fin))
        if not asteriscos:
            asteriscos = "***"
        usuario_oculto = f"{inicio}{asteriscos}{fin}"
        
    return f"{usuario_oculto}@{dominio}"
    
def obtener_ruta_archivo_logo():
    """
    Busca la ruta física del logo en el servidor (Parámetro 154 o 150).
    """
    logo_param = ''
    for codigo in ('154', '150'):
        val = str(obtener_parametro(codigo, default='') or '').strip()
        if val and not val.startswith('bi-') and ' ' not in val and not val.startswith(('http://', 'https://')):
            logo_param = val
            break

    if not logo_param:
        return None

    rel_path = logo_param.lstrip('/')
    if not rel_path.startswith('static/'):
        rel_path = rel_path if '/' in rel_path else f"img/iconos/{rel_path}"
    else:
        rel_path = rel_path.replace('static/', '', 1)

    ruta = finders.find(rel_path)
    if ruta and os.path.exists(ruta):
        return ruta

    static_root = getattr(settings, 'STATIC_ROOT', None)
    if static_root:
        candidato = os.path.join(static_root, rel_path)
        if os.path.exists(candidato):
            return candidato

    return None
    
def obtener_remitente_correo():
    nombre_empresa = str(obtener_parametro('1', default='Viba-Web') or '').strip()
    correo_verificado = config('RESEND_VERIFIED_EMAIL', default='info@boletoexpreso.com').strip()

    if nombre_empresa:
        return formataddr((nombre_empresa, correo_verificado))

    return getattr(settings, 'DEFAULT_FROM_EMAIL', f'Viba-Web <{correo_verificado}>')
    
def obtener_logo_correo(request=None):
    logo_param = ''
    for codigo in ('154', '150'):
        val = str(obtener_parametro(codigo, default='') or '').strip()
        if val and not val.startswith('bi-') and ' ' not in val:
            logo_param = val
            break

    if not logo_param:
        return ''

    if logo_param.startswith(('http://', 'https://')):
        return logo_param

    ruta = logo_param if '/' in logo_param else f"img/iconos/{logo_param}"
    ruta_static = f"/static/{ruta.lstrip('/')}"

    if request is not None:
        return request.build_absolute_uri(ruta_static)

    from decouple import config
    base_url = config('SITE_URL', default='https://expresosmerida.net').rstrip('/')
    return f"{base_url}{ruta_static}"


def enviar_correo_con_logo(subject, message, html_content, recipient_list, from_email=None):
    """
    Envía un correo usando Anymail / EmailMultiAlternatives.
    Si el HTML referencia 'cid:logo_empresa' y existe el archivo de logo,
    lo adjunta como imagen inline; si falla al leer/adjuntar la imagen,
    continúa enviando el correo sin romper la entrega.
    """
    remitente = from_email or obtener_remitente_correo()
    msg = EmailMultiAlternatives(
        subject=subject,
        body=message,
        from_email=remitente,
        to=recipient_list,
    )

    ruta_logo = obtener_ruta_archivo_logo()
    if ruta_logo and 'cid:logo_empresa' in (html_content or ''):
        try:
            mime_type, _ = mimetypes.guess_type(ruta_logo)
            mimetype_str = mime_type or 'image/png'

            if hasattr(msg, 'attach_inline'):
                with open(ruta_logo, 'rb') as f:
                    msg.attach_inline(
                        f.read(),
                        filename=os.path.basename(ruta_logo),
                        mimetype=mimetype_str,
                        content_id='logo_empresa',
                    )
            else:
                with open(ruta_logo, 'rb') as f:
                    img_data = f.read()
                subtipo = (mimetype_str.split('/')[1] if '/' in mimetype_str else 'png').lower()
                if subtipo == 'jpg':
                    subtipo = 'jpeg'
                imagen = MIMEImage(img_data, _subtype=subtipo)
                imagen.add_header('Content-ID', '<logo_empresa>')
                imagen.add_header('Content-Disposition', 'inline', filename=os.path.basename(ruta_logo))
                msg.attach(imagen)
        except Exception as e:
            print(f"Aviso en enviar_correo_con_logo (no se pudo adjuntar logo): {repr(e)}")

    msg.attach_alternative(html_content, 'text/html')
    return msg.send(fail_silently=False)
    
def _nombre_saludo_usuario(user):
    return (user.first_name or '').strip() or (user.get_full_name() or '').strip() or user.username
    
def _calcular_comision_boleto_oficina(boleto, oficina_liquidacion):
    """
    Calcula la comisión de oficina para un boleto según la configuración de
    `oficina_liquidacion`.
    - Si `tarifa <= monto_minimo_comision_oficina_usd`, retorna 0.00.
    - Soporta `tipo_comision_oficina` en 'fijo' (USD) o 'porcentaje' (%).
    - Nunca excede `monto_tarifa_usd`.
    """
    if not oficina_liquidacion or not boleto:
        return Decimal("0.00")

    tarifa_boleto = Decimal(str(getattr(boleto, "monto_tarifa_usd", 0) or 0))
    if tarifa_boleto <= Decimal("0.00"):
        return Decimal("0.00")

    monto_minimo = Decimal(
        str(getattr(oficina_liquidacion, "monto_minimo_comision_oficina_usd", 0) or 0)
    )
    if monto_minimo > Decimal("0.00") and tarifa_boleto <= monto_minimo:
        return Decimal("0.00")

    modo = (getattr(oficina_liquidacion, "tipo_comision_oficina", None) or "").strip().lower()
    valor = Decimal(str(getattr(oficina_liquidacion, "valor_comision_oficina", 0) or 0))

    if modo not in ("fijo", "porcentaje") or valor <= Decimal("0.00"):
        return Decimal("0.00")

    if modo == "fijo":
        comision = valor.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    else:
        comision = (tarifa_boleto * (valor / Decimal("100"))).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

    return min(max(comision, Decimal("0.00")), tarifa_boleto)


DOS_DECIMALES = Decimal("0.01")
# ~ def es_expresos_merida(viaje) -> bool:
    # ~ """Retorna True si el viaje/bus pertenece a Expresos Mérida."""
    # ~ empresa_nombre = getattr(
        # ~ getattr(getattr(viaje, "bus", None), "empresa", None),
        # ~ "nombre",
        # ~ "",
    # ~ ) or ""
    # ~ normalizada = empresa_nombre.upper()
    # ~ return "MERIDA" in normalizada or "MÉRIDA" in normalizada
    
# ~ def es_expresos_merida(viaje) -> bool:
    # ~ """
    # ~ Retorna True si el viaje/bus pertenece a Expresos Mérida o Aerovías de Venezuela.
    # ~ (Temporal: Aerovías usa la misma lógica de comisión de oficina).
    # ~ """
    # ~ empresa_nombre = getattr(
        # ~ getattr(getattr(viaje, "bus", None), "empresa", None),
        # ~ "nombre",
        # ~ "",
    # ~ ) or ""
    # ~ normalizada = empresa_nombre.upper()
    # ~ return (
        # ~ "MERIDA" in normalizada 
        # ~ or "MÉRIDA" in normalizada
        # ~ or "AEROVIAS" in normalizada
        # ~ or "AEROVÍAS" in normalizada
    # ~ )

# ~ def es_expresos_merida(viaje) -> bool:
    # ~ """
    # ~ Retorna True si el sistema está configurado como Expresos Mérida o Aerovías.
    # ~ """
    # ~ from .utils import obtener_parametro
    # ~ nombre_sistema = str(obtener_parametro('1', default='') or '').upper()
    # ~ return (
        # ~ "MERIDA" in nombre_sistema 
        # ~ or "MÉRIDA" in nombre_sistema
        # ~ or "AEROVIAS" in nombre_sistema
        # ~ or "AEROVÍAS" in nombre_sistema
    # ~ )
    
def es_expresos_merida(viaje) -> bool:
    """
    Retorna True SIEMPRE (temporal: aplica comisión a todas las empresas).
    """
    return True


def calcular_comision_oficina_boleto(monto_boleto_usd, oficina) -> dict:
    """
    Calcula la comisión de oficina según la configuración de la Oficina y el umbral
    monto_minimo_comision_oficina_usd ("nn"). No altera el precio del boleto.
    """
    cero = Decimal("0.00")
    if not oficina:
        return {"tipo": "", "valor": cero, "monto_usd": cero}

    monto = Decimal(str(monto_boleto_usd if monto_boleto_usd is not None else "0.00"))
    umbral_raw = getattr(oficina, "monto_minimo_comision_oficina_usd", cero)
    umbral = Decimal(str(umbral_raw if umbral_raw is not None else "0.00"))

    tipo = (getattr(oficina, "tipo_comision_oficina", "") or "").strip()
    valor_raw = getattr(oficina, "valor_comision_oficina", cero)
    valor = Decimal(str(valor_raw if valor_raw is not None else "0.00")).quantize(
        DOS_DECIMALES, rounding=ROUND_HALF_UP
    )

    # Si el monto del boleto <= umbral ("nn") o no hay comisión configurada, es 0.00
    if monto <= umbral or not tipo or valor <= cero:
        return {"tipo": tipo, "valor": valor, "monto_usd": cero}

    if tipo == "fijo":
        comision = valor
    elif tipo == "porcentaje":
        comision = (monto * valor) / Decimal("100")
    else:
        return {"tipo": "", "valor": cero, "monto_usd": cero}

    return {
        "tipo": tipo,
        "valor": valor,
        "monto_usd": comision.quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP),
    }


def obtener_comision_oficina_para_liquidacion(boleto, viaje, oficina_fallback=None) -> Decimal:
    cero = Decimal("0.00")
    if not boleto or not es_expresos_merida(viaje):
        return cero

    oficina_venta = (
        getattr(getattr(boleto, "transaccion", None), "oficina_venta", None)
        or oficina_fallback
    )

    monto_guardado = getattr(boleto, "comision_oficina_monto_usd", None)
    if monto_guardado is not None:
        comision_hist = Decimal(str(monto_guardado)).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
        if getattr(boleto, "comision_oficina_tipo", "") or comision_hist > cero:
            tarifa = Decimal(str(getattr(boleto, "monto_tarifa_usd", cero) or cero))
            return min(max(cero, comision_hist), max(cero, tarifa))

    if not oficina_venta:
        return cero

    tarifa = Decimal(str(getattr(boleto, "monto_tarifa_usd", cero) or cero))
    calc = calcular_comision_oficina_boleto(tarifa, oficina_venta)
    return min(max(cero, calc["monto_usd"]), max(cero, tarifa))
    
# ⭐ FUNCIONES PARA SINCRONIZAR ASIENTOS AL CAMBIAR DE BUS

ESTADOS_OCUPADOS_VIAJE = ['vendido', 'usado', 'pendiente_verificacion']


def _normalizar_num_asiento_util(valor):
    """Normaliza el número de asiento para comparaciones (quita ceros a la izquierda)."""
    if valor is None:
        return ''
    texto = str(valor).strip()
    if texto.isdigit():
        return str(int(texto))
    return texto.upper()


def sincronizar_asientos_al_cambiar_bus(viaje, bus_anterior):
    """
    Sincroniza los asientos de un viaje al cambiar de bus:
    - Valida que todos los puestos ocupados existan en la plantilla del nuevo bus.
    - Conserva los Asiento que tengan Boleto vinculado (no toca su estado ni su FK).
    - Elimina los Asiento libres/elementos viejos que no tengan boletos.
    - Crea los asientos y posiciones faltantes según la nueva plantilla.
    """
    from django.core.exceptions import ValidationError
    from django.db import transaction
    from .models import Asiento, Boleto, PlantillaAsiento, Viaje

    bus_nuevo = viaje.bus
    if not bus_nuevo or not bus_nuevo.plantilla:
        raise ValidationError(
            f"El bus {getattr(bus_nuevo, 'placa', '')} no tiene una plantilla asignada."
        )

    posiciones_nuevas = list(
        PlantillaAsiento.objects.filter(plantilla=bus_nuevo.plantilla).order_by('piso', 'fila', 'columna')
    )
    if not posiciones_nuevas:
        raise ValidationError(
            f"La plantilla {bus_nuevo.plantilla.nombre} no tiene posiciones definidas."
        )

    with transaction.atomic():
        viaje_db = Viaje.objects.select_for_update().get(pk=viaje.pk)

        # 1. Obtener los números de asiento ya ocupados (con boletos activos)
        boletos_ocupados = Boleto.objects.select_related('asiento').filter(
            viaje=viaje_db,
            estado__in=ESTADOS_OCUPADOS_VIAJE,
            asiento__isnull=False,
        )
        numeros_ocupados = {
            _normalizar_num_asiento_util(b.asiento.numero)
            for b in boletos_ocupados
            if b.asiento and b.asiento.numero
        }

        # 2. Obtener los asientos válidos de la nueva plantilla
        mapa_asientos_nuevos = {}
        numeros_validos_nuevos = set()
        for pos in posiciones_nuevas:
            if pos.tipo == 'asiento' and pos.numero:
                clave = _normalizar_num_asiento_util(pos.numero)
                numeros_validos_nuevos.add(clave)
                mapa_asientos_nuevos[clave] = pos

        # 3. Validar que todos los asientos ocupados existan en el nuevo bus
        faltantes = sorted(numeros_ocupados - numeros_validos_nuevos)
        if faltantes:
            raise ValidationError(
                "No se puede cambiar el bus porque los puestos ya vendidos "
                f"{', '.join(faltantes)} no existen en el nuevo bus. "
                "Reprograma o reubica esos boletos primero."
            )

        # 4. Identificar los asientos que tienen algún boleto (para no borrarlos)
        ids_asientos_con_boleto = set(
            Boleto.objects.filter(viaje=viaje_db, asiento__isnull=False)
            .values_list('asiento_id', flat=True)
        )

        # 5. Conservar y actualizar los asientos con boletos; eliminar los libres
        asientos_conservados_por_clave = {}
        for asiento in Asiento.objects.filter(viaje=viaje_db):
            clave = _normalizar_num_asiento_util(asiento.numero)
            if asiento.id in ids_asientos_con_boleto and clave in mapa_asientos_nuevos:
                # Conservar el asiento y actualizar su posición según la nueva plantilla
                pos = mapa_asientos_nuevos[clave]
                asiento.numero = pos.numero
                asiento.fila = pos.fila
                asiento.columna = pos.columna
                asiento.piso = pos.piso
                asiento.lado = pos.lado
                asiento.tipo = pos.tipo
                asiento.save(update_fields=['numero', 'fila', 'columna', 'piso', 'lado', 'tipo'])
                asientos_conservados_por_clave[clave] = asiento
            elif asiento.id not in ids_asientos_con_boleto:
                # Eliminar asientos libres anteriores
                asiento.delete()

        # 6. Crear los asientos faltantes y los elementos del nuevo mapa
        nuevos_objetos = []
        for pos in posiciones_nuevas:
            if pos.tipo == 'asiento':
                clave = _normalizar_num_asiento_util(pos.numero)
                if clave in asientos_conservados_por_clave:
                    continue
                nuevos_objetos.append(
                    Asiento(
                        viaje=viaje_db,
                        numero=pos.numero,
                        fila=pos.fila,
                        columna=pos.columna,
                        piso=pos.piso,
                        lado=pos.lado,
                        tipo=pos.tipo,
                        estado='disponible',
                    )
                )
            else:
                # Escaleras, baños, etc.
                nuevos_objetos.append(
                    Asiento(
                        viaje=viaje_db,
                        numero='',
                        fila=pos.fila,
                        columna=pos.columna,
                        piso=pos.piso,
                        lado=pos.lado,
                        tipo=pos.tipo,
                        estado='bloqueado',
                    )
                )

        if nuevos_objetos:
            Asiento.objects.bulk_create(nuevos_objetos)
