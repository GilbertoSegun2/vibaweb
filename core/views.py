# ─────────── STDLIB ───────────
import hmac
import json
import random
import threading
import uuid
from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from email.utils import formataddr

# ─────────── DJANGO ───────────
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login as auth_login, logout as auth_logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import close_old_connections, models, transaction
from django.db.models import Count, Prefetch, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

# ─────────── TERCEROS ───────────
from decouple import config

# ─────────── LOCALES ───────────
from .models import (
    Oficina, Viaje, Asiento, Transaccion, Pago, Boleto, Tarifa, Bus, Ruta,
    MovimientoAsiento, UsuarioEmpresa, Cliente, Credito,
    PlantillaBus, PlantillaAsiento, RutaParada, Suscripcion,
    Pistero, SesionActiva, Conductor, Liquidacion, GastoLiquidacion,
    TipoGasto, Parametro, PasajeroListinMenor, NotaDebitoLiquidacion,
    ReimpresionBoleto,
)
from .forms import RegistroForm, LoginForm, PagoWebForm, PasajeroForm, PasarelaVirtualForm
from .permissions import empleado_requerido
from .utils import (
    obtener_parametro, liberar_reservas_vencidas, generar_codigo_transaccion,
    generar_codigo_qr, asiento_esta_disponible_en_tramo,
    generar_numero_boleto, generar_imagen_qr_base64, enmascarar_email,
    enviar_correo_con_logo, obtener_ruta_archivo_logo, obtener_remitente_correo,
    _nombre_saludo_usuario,
    calcular_comision_oficina_boleto,
    obtener_comision_oficina_para_liquidacion,
    _calcular_comision_boleto_oficina,
    es_expresos_merida,
)
from .sms import enviar_sms_compra

from django.http import JsonResponse
from django.views.decorators.http import require_GET

# ~ from .utils import obtener_ordenes_tramo, asiento_esta_disponible_en_tramo


# ============================================================
# FUNCIONES AUXILIARES DE SEGURIDAD Y TRAMOS
# ============================================================
def validar_tarifa_para_viaje(viaje, origen_id, destino_id):
    if not (origen_id and destino_id):
        return (None, True)
    try:
        origen_id_int = int(origen_id)
        destino_id_int = int(destino_id)
    except (ValueError, TypeError):
        return (None, False)
    
    p_origen = viaje.ruta.paradas.filter(oficina_id=origen_id_int).first()
    p_destino = viaje.ruta.paradas.filter(oficina_id=destino_id_int).first()
    
    if p_origen and p_destino:
        if p_origen.orden >= p_destino.orden:
            return (None, False)
    else:
        origen_valido = (viaje.ruta.origen_id == origen_id_int)
        destino_valido = viaje.ruta.destinos.filter(id=destino_id_int).exists()
        if not (origen_valido and destino_valido):
            return (None, False)
            
    tarifa = Tarifa.objects.filter(origen_id=origen_id_int, destino_id=destino_id_int, activa=True).first()
    return (tarifa, True)

def obtener_ordenes_tramo(viaje, origen_id, destino_id):
    if not (origen_id and destino_id):
        return None, None
    try:
        p_origen = viaje.ruta.paradas.filter(oficina_id=int(origen_id)).first()
        p_destino = viaje.ruta.paradas.filter(oficina_id=int(destino_id)).first()
        if p_origen and p_destino:
            return p_origen.orden, p_destino.orden
    except (ValueError, TypeError):
        pass
    return None, None

def inicio(request):
    if request.user.is_authenticated and getattr(request.user, 'usuarioempresa', None):
        return redirect('core:taquilla_inicio')
        
    request.session.pop('reserva_inicio', None)
    logout_reciente = request.session.pop('logout_reciente', False)
    
    oficinas = Oficina.objects.filter(activa=True).order_by('nombre')
    bienvenida_titulo = obtener_parametro('160', default='Bienvenido a Viba-Web')
    bienvenida_subtitulo = obtener_parametro('161', default='Compra tus boletos de autobús de forma rápida y segura')
    hoy = timezone.localtime(timezone.now()).strftime('%Y-%m-%d')
    
    empresa_slug = obtener_parametro('200', default='core')
    template = f'{empresa_slug}/inicio.html'
    
    from django.template.loader import get_template
    from django.template import TemplateDoesNotExist
    
    try:
        get_template(template)
    except TemplateDoesNotExist:
        template = 'core/inicio.html'
    
    return render(request, template, {
        'oficinas': oficinas, 
        'logout_reciente': logout_reciente,
        'bienvenida_titulo': bienvenida_titulo, 
        'bienvenida_subtitulo': bienvenida_subtitulo,
        'hoy': hoy,
        'prefijo_empresa': empresa_slug,
        'es_inicio': True,
    })

@login_required
def detalle_viaje(request, viaje_id):
    viaje = get_object_or_404(Viaje, id=viaje_id)
    
    compras_web_permitidas, mensaje_bloqueo_web = _estado_compras_web()
    if not compras_web_permitidas and not getattr(request.user, 'usuarioempresa', None):
        messages.info(request, mensaje_bloqueo_web)
        return redirect('core:inicio')
        
    Asiento.objects.filter(
        estado='reservado',
        reservado_por=request.user
    ).update(estado='disponible', reservado_por=None, reservado_hasta=None)
    
    minutos_bloqueo = int(obtener_parametro('184', default=60))
    ahora = timezone.localtime(timezone.now())
    hora_limite = ahora + timedelta(minutes=minutos_bloqueo)
    
    if viaje.fecha == ahora.date() and viaje.hora <= hora_limite.time():
        messages.warning(request, "Apreciado cliente: El tiempo limite de compra Web para esta salida a finalizado.")
        return redirect('core:inicio')
    
    # ⭐ PARCHE: reserva_inicio siempre definido (sin UnboundLocalError)
    ahora_dt = timezone.now()
    minutos_reserva = int(obtener_parametro('101', default=10))
    reserva_inicio_str = request.session.get('reserva_inicio')

    if reserva_inicio_str:
        try:
            reserva_inicio = datetime.fromisoformat(reserva_inicio_str)
            if timezone.is_naive(reserva_inicio):
                reserva_inicio = timezone.make_aware(reserva_inicio, timezone.get_current_timezone())
        except (ValueError, TypeError):
            reserva_inicio = ahora_dt
            request.session['reserva_inicio'] = reserva_inicio.isoformat()
    else:
        reserva_inicio = ahora_dt
        request.session['reserva_inicio'] = reserva_inicio.isoformat()

    expira_en = reserva_inicio + timedelta(minutes=minutos_reserva)

    if ahora_dt > expira_en:
        liberar_reservas_vencidas(viaje=viaje)
        request.session.pop('reserva_inicio', None)
        messages.warning(request, "Tu tiempo de reserva ha expirado. Selecciona de nuevo.")
        return redirect('core:inicio')

    segundos_restantes = max(0, int((expira_en - ahora_dt).total_seconds()))

    Asiento.objects.filter(
        viaje=viaje,
        estado='reservado',
        reservado_por=request.user,
    ).update(reservado_hasta=expira_en)

    liberar_reservas_vencidas(viaje=viaje)

    origen_id = None
    destino_id = None
    origen_sesion = request.session.get('busqueda_origen_id')
    destino_sesion = request.session.get('busqueda_destino_id')
    
    if origen_sesion and destino_sesion:
        origen_id = origen_sesion
        destino_id = destino_sesion
    else:
        origen_url = request.GET.get('origen')
        destino_url = request.GET.get('destino')
        if origen_url and destino_url:
            tarifa, es_valido = validar_tarifa_para_viaje(viaje, origen_url, destino_url)
            if es_valido and tarifa:
                origen_id = int(origen_url)
                destino_id = int(destino_url)
                request.session['busqueda_origen_id'] = origen_id
                request.session['busqueda_destino_id'] = destino_id
            elif not es_valido:
                messages.warning(request, "La ruta solicitada no es válida para este viaje. Por favor, busca de nuevo.")
                
    tarifa = None
    if origen_id and destino_id:
        tarifa, es_valido = validar_tarifa_para_viaje(viaje, origen_id, destino_id)
        if not es_valido:
            request.session.pop('busqueda_origen_id', None)
            request.session.pop('busqueda_destino_id', None)
            tarifa = None
            origen_id = None
            destino_id = None
            messages.warning(request, "La ruta seleccionada no coincide con este viaje. Por favor, busca de nuevo.")
            
    if not tarifa:
        messages.error(request, "Este viaje no tiene una tarifa configurada. Por favor, realiza la búsqueda desde el inicio.")
        return redirect('core:inicio')
        
    valor_seguro = obtener_parametro('100', default=0)
    cliente = getattr(request.user, 'cliente', None)
    asientos = viaje.asientos.order_by('piso', 'fila', 'columna')
    asientos_por_piso = {}
    
    parada_origen = viaje.ruta.paradas.filter(oficina_id=origen_id).first()
    parada_destino = viaje.ruta.paradas.filter(oficina_id=destino_id).first()

    for asiento in asientos:
        if asiento.tipo == 'asiento' and parada_origen and parada_destino:
            disponible_para_tramo = asiento_esta_disponible_en_tramo(
                asiento.id, viaje.id, parada_origen.orden, parada_destino.orden
            )
        else:
            disponible_para_tramo = False

        if asiento.estado in ['reservado', 'bloqueado'] and asiento.reservado_por != request.user:
            disponible_para_tramo = False

        # ⭐ estado_efectivo: si está 'disponible' pero el tramo está ocupado, se pinta como 'vendido'
        asiento.estado_efectivo = asiento.estado
        if asiento.estado == 'disponible' and not disponible_para_tramo:
            asiento.estado_efectivo = 'vendido'

        asiento.disponible_para_tramo = disponible_para_tramo

        piso = asiento.piso
        if piso not in asientos_por_piso: asientos_por_piso[piso] = {}
        fila = asiento.fila
        if fila not in asientos_por_piso[piso]: asientos_por_piso[piso][fila] = []
        asientos_por_piso[piso][fila].append(asiento)
        
    for piso in asientos_por_piso:
        asientos_por_piso[piso] = dict(sorted(asientos_por_piso[piso].items()))
        
    if len(asientos_por_piso) > 1:
        asientos_por_piso = dict(reversed(list(asientos_por_piso.items())))

    transaccion_reciente = None
    if cliente:
        hace_5_min = timezone.now() - timedelta(minutes=5)
        transaccion_reciente = Transaccion.objects.filter(
            cliente=cliente, viaje=viaje, fecha_creacion__gte=hace_5_min,
            estado__in=['pendiente_verificacion', 'confirmada']
        ).order_by('-fecha_creacion').first()

    expiracion_iso = expira_en.isoformat()
    
    # ⭐ Calcular nombres de origen y destino
    origen_nombre = None
    destino_nombre = None
    if origen_id:
        origen_obj = Oficina.objects.filter(id=origen_id).first()
        origen_nombre = origen_obj.nombre if origen_obj else None
    if destino_id:
        destino_obj = Oficina.objects.filter(id=destino_id).first()
        destino_nombre = destino_obj.nombre if destino_obj else None

    return render(request, 'detalle_viaje.html', {
        'viaje': viaje, 
        'asientos_por_piso': asientos_por_piso, 
        'cliente_id': cliente.id if cliente else None,
        'usuario_id': request.user.id if request.user.is_authenticated else None,
        'tarifa': tarifa, 
        'tiene_tarifa': tarifa is not None, 
        'seguro': valor_seguro,
        'segundos_restantes': segundos_restantes, 
        'transaccion_reciente': transaccion_reciente,
        'expiracion_iso': expiracion_iso,
        'origen_nombre': origen_nombre,
        'destino_nombre': destino_nombre,
        'origen_id': origen_id,         # ⭐ NUEVO
        'destino_id': destino_id,       # ⭐ NUEVO
    })

# ============================================================
# VISTAS DE AUTENTICACIÓN
# ============================================================
def registro(request):
    if request.user.is_authenticated:
        return redirect('core:perfil')
    if request.method == 'POST':
        form = RegistroForm(request.POST)
        if form.is_valid():
            user = form.save()
            auth_login(request, user)
            messages.success(request, f"¡Bienvenido, {user.first_name}! Tu cuenta fue creada exitosamente.")
            return redirect('core:perfil')
    else:
        form = RegistroForm()
    return render(request, 'registro.html', {'form': form})

def login_view(request):
    if request.user.is_authenticated:
        next_url = request.GET.get('next') or ''
        if next_url and not any(x in next_url for x in ['/perfil', '/login', '/registro']):
            return redirect(next_url)
        return redirect('core:inicio')
    
    if request.method == 'POST':
        form = LoginForm(request.POST)
        if form.is_valid():
            username = form.cleaned_data['username']
            password = form.cleaned_data['password']
            if '@' in username:
                user_obj = User.objects.filter(email=username).first()
                if user_obj: 
                    username = user_obj.username
            user = authenticate(request, username=username, password=password)
            
            if user is not None:
                es_empleado = getattr(user, 'usuarioempresa', None) is not None
                es_admin_o_staff = bool(user.is_staff or user.is_superuser)

                # ⭐ BLOQUEO DE COMPRAS WEB AL INTENTAR INGRESAR (SOLO CLIENTES WEB, ANTES DE LOGUEAR)
                if not es_empleado and not es_admin_o_staff:
                    compras_web_permitidas = str(obtener_parametro('125', default='Sí')).strip().lower() in (
                        'si', 'sí', 'true', '1', 's', 'yes'
                    )
                    if not compras_web_permitidas:
                        mensaje_bloqueo_web = str(obtener_parametro('126', default='') or '').strip()
                        if not mensaje_bloqueo_web:
                            mensaje_bloqueo_web = (
                                "¡Muy pronto estaremos listos! Estamos finalizando la integración "
                                "de nuestras pasarelas de pago en línea para brindarte una compra "
                                "ágil y segura. En los próximos días volverá a estar disponible. "
                                "Mientras tanto, puedes adquirir tus boletos en nuestras taquillas. "
                                "¡Gracias por preferirnos!"
                            )
                        minutos_login = int(obtener_parametro('185', default=2))
                        return render(request, 'login.html', {
                            'form': form,
                            'minutos_login': minutos_login,
                            'mostrar_modal_bloqueo_web': True,
                            'mensaje_bloqueo_web': mensaje_bloqueo_web,
                        })

                # ⭐ VERIFICAR SI YA HAY UNA SESIÓN ACTIVA ANTES DE LOGUEAR
                if not (user.is_staff or user.is_superuser):
                    sesion_existente = SesionActiva.objects.filter(user=user).first()
                    
                    if sesion_existente:
                        minutos_espera = int(obtener_parametro('142', default=3))
                        inactividad = timezone.now() - sesion_existente.ultima_actividad
                        
                        if inactividad < timedelta(minutes=minutos_espera):
                            # ⭐ DETECTAR SI ES TAQUILLERO O CLIENTE WEB
                            es_taquillero = getattr(user, 'usuarioempresa', None) is not None
                            
                            if es_taquillero:
                                # ⭐ TAQUILLERO: Last-Login-Wins (sin correo, sin números)
                                sesion_existente.delete()
                                messages.warning(
                                    request,
                                    "Estimado usuario: su cuenta estaba activa en otro dispositivo. "
                                    "Por seguridad, hemos cerrado la sesión anterior."
                                )
                                # El flujo continúa al auth_login (abajo)
                            else:
                                # ⭐ CLIENTE WEB: Challenge-Response con 8 números y 2 posiciones
                                import random
                                
                                # Generar 8 números aleatorios ÚNICOS
                                numeros = random.sample(range(100, 999), 8)
                                
                                # Elegir 2 posiciones (0 a 7) al azar
                                indices_correctos = random.sample(range(8), 2)
                                codigo_1 = numeros[indices_correctos[0]]
                                codigo_2 = numeros[indices_correctos[1]]
                                
                                # El orden importa
                                codigo_correcto = [codigo_1, codigo_2]
                                
                                request.session['desbloqueo_correcto'] = codigo_correcto
                                request.session['desbloqueo_sesion_id'] = sesion_existente.id
                                request.session['desbloqueo_intentos'] = 2
                                request.session['desbloqueo_numeros'] = numeros
                                request.session['desbloqueo_user_id'] = user.id
                                request.session['desbloqueo_seleccionados'] = []
                                
                                try:
                                    nombre_empresa = obtener_parametro('1', default='Viba-Web')
                                    tiene_logo = obtener_ruta_archivo_logo() is not None

                                    bloque_logo = (
                                        f'<div style="text-align: center; margin-bottom: 20px;">'
                                        f'<img src="cid:logo_empresa" alt="{nombre_empresa}" style="max-height: 80px; max-width: 100%;">'
                                        f'</div>'
                                    ) if tiene_logo else ''

                                    html_content = f"""
                                    <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #e0e0e0; border-radius: 8px;">
                                        {bloque_logo}

                                        <p>Hola <strong>{_nombre_saludo_usuario(user)}</strong>,</p>
                                        <p>Alguien está intentando iniciar sesión en tu cuenta. Para desbloquear la sesión anterior, haz clic en estos dos números <strong>en este orden</strong>:</p>

                                        <table role="presentation" border="0" cellpadding="0" cellspacing="0" width="100%" style="margin: 30px 0;">
                                            <tr>
                                                <td align="center">
                                                    <table role="presentation" border="0" cellpadding="0" cellspacing="0">
                                                        <tr>
                                                            <td style="padding: 10px;">
                                                                <div style="font-size: 48px; font-weight: bold; color: #003366; background-color: #f4f6f8; padding: 15px 25px; border-radius: 12px; letter-spacing: 4px; border: 2px dashed #003366; text-align: center;">
                                                                    {codigo_1}
                                                                </div>
                                                            </td>
                                                            <td style="padding: 10px;">
                                                                <div style="font-size: 48px; font-weight: bold; color: #003366; background-color: #f4f6f8; padding: 15px 25px; border-radius: 12px; letter-spacing: 4px; border: 2px dashed #003366; text-align: center;">
                                                                    {codigo_2}
                                                                </div>
                                                            </td>
                                                        </tr>
                                                    </table>
                                                </td>
                                            </tr>
                                        </table>

                                        <p>Si no fuiste tú, ignora este mensaje y cambia tu contraseña.</p>
                                        <hr style="border: none; border-top: 1px solid #eee; margin: 20px 0;">
                                        <p style="color: #666; font-size: 12px; text-align: center;">Viba-Web - Sistema de venta de boletos</p>
                                    </div>
                                    """

                                    enviar_correo_con_logo(
                                        subject='Alerta de seguridad - Viba-Web',
                                        message=f'Hola {_nombre_saludo_usuario(user)},\n\nHaga clic en estos dos números en este orden: {codigo_1} y luego {codigo_2}.',
                                        html_content=html_content,
                                        recipient_list=[user.email],
                                        from_email=obtener_remitente_correo(),
                                    )
                                    messages.info(request, "Se ha enviado un correo con los números correctos.")
                                except Exception as e:
                                    print(f"Error en login_view al enviar correo: {repr(e)}")
                                    messages.warning(request, "No pudimos enviar el correo. Use 'Reenviar código'.")
                                
                                return render(request, 'login.html', {
                                    'form': form,
                                    'mostrar_desbloqueo': True,
                                    'numeros': numeros,
                                    'intentos': 2,
                                    'seleccionados': [],
                                })

                auth_login(request, user)
                request.session.set_expiry(0)
                
                if getattr(user, 'cliente', None) and not user.cliente.email_verificado:
                    messages.warning(request, "Debes verificar tu correo electrónico antes de continuar.")
                    return redirect('core:verificar_email')
                
                Asiento.objects.filter(
                    estado='reservado',
                    reservado_por=user
                ).update(
                    estado='disponible',
                    reservado_por=None,
                    reservado_hasta=None
                )
                
                request.session.pop('reserva_inicio', None)
                request.session.pop('asientos_seleccionados', None)
                request.session.pop('pasajeros_data', None)
                
                # REGISTRAMOS LA SESIÓN
                if not (user.is_staff or user.is_superuser):
                    SesionActiva.objects.filter(user=user).delete()
                    SesionActiva.objects.create(
                        user=user, 
                        session_key=request.session.session_key, 
                        ip_address=request.META.get('REMOTE_ADDR'), 
                        user_agent=request.META.get('HTTP_USER_AGENT', '')[:250], 
                        ultima_actividad=timezone.now()
                    )
                
                # ⭐ MENSAJES PERSONALIZADOS SEGÚN EL ROL
                nombre = user.first_name or user.username
                
                if getattr(user, 'usuarioempresa', None):
                    oficina = user.usuarioempresa.oficina.nombre
                    rol = user.usuarioempresa.get_rol_display()
                    messages.success(
                        request, 
                        f"Acceso autorizado. Taquilla activa: {oficina} - Operador: {nombre} ({rol})."
                    )
                else:
                    messages.success(
                        request, 
                        f"¡Bienvenido nuevamente, {nombre}! Es un gusto tenerlo de vuelta en Viba-Web."
                    )
                
                next_url = request.POST.get('next') or request.GET.get('next') or ''
                
                if getattr(user, 'usuarioempresa', None):
                    return redirect('core:taquilla_inicio')
                
                if 'taquilla' in next_url and getattr(user, 'cliente', None):
                    messages.info(
                        request, 
                        "Estimado cliente: el área de taquilla es exclusiva para empleados. "
                        "Lo hemos redirigido a su perfil."
                    )
                    return redirect('core:perfil')
                    
                if next_url and not any(x in next_url for x in ['/perfil', '/login', '/registro']):
                    return redirect(next_url)
                else:
                    return redirect('core:inicio')
            else:
                messages.error(request, "Estimado usuario: los datos ingresados no coinciden con nuestros registros. Por favor, verifique su usuario y contraseña e intente nuevamente.")
    else:
        form = LoginForm()
        
    minutos_login = int(obtener_parametro('185', default=2))
    
    return render(request, 'login.html', {
        'form': form,
        'minutos_login': minutos_login,
    })

# ⭐ PRIORIDAD 1: LIBERACIÓN DE ASIENTOS (CORREGIDO PARA TODOS LOS ROLES)
def procesar_liberacion_asientos(user):
    # Quitamos la validación "if cliente:" para que libere tanto a clientes como a taquilleros
    with transaction.atomic():
        asientos_reservados = Asiento.objects.select_for_update().filter(
            estado='reservado', 
            reservado_por=user
        )
        for asiento in asientos_reservados:
            MovimientoAsiento.objects.create(
                asiento=asiento, 
                tipo='liberacion_manual', 
                estado_anterior='reservado', 
                estado_nuevo='disponible', 
                usuario=user, 
                motivo='El usuario cerró sesión o expiró la sesión por inactividad.'
            )
        asientos_reservados.update(estado='disponible', reservado_por=None, reservado_hasta=None)

def logout_view(request):
    # ⭐ PRIORIDAD 2: MENSAJE DE SALIDA SEGÚN EL ROL
    if request.user.is_authenticated:
        procesar_liberacion_asientos(request.user)
        SesionActiva.objects.filter(user=request.user).delete()
        
        if getattr(request.user, 'usuarioempresa', None):
            messages.info(request, "Sesión de taquilla cerrada correctamente. Puestos liberados. ¡Hasta pronto!")
        else:
            messages.info(request, "Estimado cliente: su sesión ha finalizado correctamente. Gracias por preferirnos.")
    else:
        messages.info(request, "Su sesión ha finalizado correctamente. Gracias por preferirnos.")
    
    request.session.pop('asientos_seleccionados', None)
    request.session.pop('reserva_inicio', None)
    request.session.pop('login_inicio', None)
    
    # ~ logout(request)
    auth_logout(request)
    request.session['logout_reciente'] = True
    response = redirect('core:inicio')
    response.status_code = 303
    return response

@require_POST
@login_required
def timeout_logout_view(request):
    if request.user.is_authenticated:
        procesar_liberacion_asientos(request.user)
        SesionActiva.objects.filter(user=request.user).delete()
        # ~ logout(request)
        auth_logout(request)
        return JsonResponse({'status': 'success'})
    return JsonResponse({'status': 'unauthorized'}, status=401)

@login_required
def perfil(request):
    cliente = getattr(request.user, 'cliente', None)
    total_transacciones = 0; transacciones_activas = 0; total_boletos = 0
    if cliente:
        transacciones = Transaccion.objects.filter(cliente=cliente)
        total_transacciones = transacciones.count()
        transacciones_activas = transacciones.exclude(estado__in=['cancelada', 'rechazada']).count()
        total_boletos = Boleto.objects.filter(transaccion__cliente=cliente).exclude(transaccion__estado__in=['cancelada', 'rechazada']).count()
    return render(request, 'perfil.html', {'cliente': cliente, 'total_transacciones': total_transacciones, 'transacciones_activas': transacciones_activas, 'total_boletos': total_boletos})

# ============================================================
# RESERVAS Y PAGOS WEB
# ============================================================
@require_POST
@login_required
def reservar_asientos(request):
    viaje_id = request.POST.get('viaje_id')
    asientos_ids = request.POST.getlist('asientos[]')
    if not viaje_id or not asientos_ids:
        return JsonResponse({'ok': False, 'error': 'Faltan datos.'}, status=400)

    max_puestos = int(obtener_parametro('103', default=5))
    if len(asientos_ids) > max_puestos:
        return JsonResponse({'ok': False, 'error': f'Solo puedes reservar hasta {max_puestos} puestos.'}, status=400)

    cliente = getattr(request.user, 'cliente', None)
    if not cliente:
        return JsonResponse({'ok': False, 'error': 'Debes completar tu perfil.'}, status=400)

    try:
        with transaction.atomic():
            viaje = Viaje.objects.select_related('ruta').filter(id=viaje_id).first()
            if not viaje:
                return JsonResponse({'ok': False, 'error': 'El viaje no existe.'}, status=400)

            # ⭐ Órdenes del tramo (desde sesión/POST)
            origen_id = request.POST.get('origen') or request.session.get('busqueda_origen_id')
            destino_id = request.POST.get('destino') or request.session.get('busqueda_destino_id')

            orden_origen, orden_destino = None, None
            if origen_id and destino_id:
                try:
                    orden_origen, orden_destino = obtener_ordenes_tramo(viaje, int(origen_id), int(destino_id))
                except (TypeError, ValueError):
                    orden_origen, orden_destino = None, None

            # ⭐ Si falta el tramo, no se puede validar solapamiento
            if orden_origen is None or orden_destino is None:
                return JsonResponse(
                    {'ok': False, 'error': 'Falta el tramo (origen/destino). Vuelve a buscar el viaje.'},
                    status=400,
                )

            asientos = Asiento.objects.select_for_update().filter(
                id__in=asientos_ids, viaje_id=viaje_id, tipo='asiento'
            )
            if asientos.count() != len(asientos_ids):
                return JsonResponse({'ok': False, 'error': 'Asientos no existen.'}, status=400)

            # ⭐ Validación de tramo (bloqueado / no disponible / solapamiento)
            for asiento in asientos:
                if asiento.estado == 'bloqueado':
                    return JsonResponse(
                        {'ok': False, 'error': f'El asiento {asiento.numero} está bloqueado.'},
                        status=400,
                    )
                if asiento.estado == 'reservado' and asiento.reservado_por_id == request.user.id:
                    continue
                if asiento.estado != 'disponible' or not asiento_esta_disponible_en_tramo(
                    asiento.id, viaje.id, orden_origen, orden_destino
                ):
                    return JsonResponse(
                        {'ok': False, 'error': f'El asiento {asiento.numero} ya no está disponible para este tramo.'},
                        status=400,
                    )

            minutos = int(obtener_parametro('101', default=10))
            vence = timezone.now() + timedelta(minutes=minutos)
            Asiento.objects.filter(id__in=asientos_ids).update(
                estado='reservado', reservado_hasta=vence, reservado_por=request.user
            )

        return JsonResponse({
            'ok': True,
            'vence': vence.isoformat(),
            'minutos': minutos,
            'cantidad': len(asientos_ids),
        })
    except Exception as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=500)

@require_POST
@login_required
def liberar_reservas_usuario_api(request):
    """API para liberar asientos del usuario actual.
    - Taquillero: libera TODOS sus asientos reservados de inmediato.
    - Cliente Web: libera solo los asientos cuya reserva ya expiró.
    """
    es_taquillero = hasattr(request.user, 'usuarioempresa')
    es_cliente = hasattr(request.user, 'cliente')
    
    if not es_taquillero and not es_cliente:
        return JsonResponse({'ok': False, 'error': 'No autorizado'}, status=403)
    
    ahora = timezone.now()
    
    if es_taquillero:
        # ⭐ TAQUILLERO: Libera TODOS sus asientos reservados (sin importar si expiraron)
        liberados = Asiento.objects.filter(
            estado='reservado',
            reservado_por=request.user
        ).update(estado='disponible', reservado_hasta=None, reservado_por=None)
    else:
        # ⭐ CLIENTE WEB: Libera solo los que ya expiraron
        liberados = Asiento.objects.filter(
            estado='reservado',
            reservado_por=request.user,
            reservado_hasta__lt=ahora
        ).update(estado='disponible', reservado_hasta=None, reservado_por=None)
    
    request.session.pop('reserva_inicio', None)
    request.session.pop('asientos_seleccionados', None)
    
    return JsonResponse({'ok': True, 'liberados': liberados})

@require_POST
@login_required
def liberar_asientos(request):
    asientos_ids = request.POST.getlist('asientos[]')
    if not asientos_ids:
        return JsonResponse({'ok': False, 'error': 'Faltan datos.'}, status=400)
    
    cliente = getattr(request.user, 'cliente', None)
    empleado = getattr(request.user, 'usuarioempresa', None)
    
    if not cliente and not empleado:
        return JsonResponse({'ok': False, 'error': 'Usuario no autorizado.'}, status=400)
    
    try:
        with transaction.atomic():
            asientos = Asiento.objects.select_for_update().filter(
                id__in=asientos_ids, estado='reservado', reservado_por=request.user
            )
            for asiento in asientos:
                MovimientoAsiento.objects.create(
                    asiento=asiento, tipo='liberacion_manual', 
                    estado_anterior='reservado', estado_nuevo='disponible', 
                    usuario=request.user, motivo='El usuario liberó el asiento.'
                )
            asientos.update(estado='disponible', reservado_hasta=None, reservado_por=None)
        
        asientos_sesion = request.session.get('asientos_seleccionados', [])
        asientos_sesion = [aid for aid in asientos_sesion if str(aid) not in asientos_ids]
        request.session['asientos_seleccionados'] = asientos_sesion
        
        return JsonResponse({'ok': True, 'cantidad': len(asientos_ids)})
    except Exception as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=500)

@login_required
def pasajeros(request, viaje_id):
    viaje = get_object_or_404(Viaje, id=viaje_id)
    cliente = getattr(request.user, 'cliente', None)
    if not cliente:
        messages.error(request, "Estimado cliente: para continuar con la compra, primero debe completar los datos de su perfil.")
        return redirect('core:perfil')
    liberar_reservas_vencidas(viaje=viaje)
    minutos = int(obtener_parametro('101', default=10))
    reserva_inicio_str = request.session.get('reserva_inicio')
    if reserva_inicio_str:
        try:
            reserva_inicio = datetime.fromisoformat(reserva_inicio_str)
            expira_en = reserva_inicio + timedelta(minutes=minutos)
            if timezone.now() > expira_en:
                liberar_reservas_vencidas(viaje=viaje)
                request.session.pop('reserva_inicio', None)
                messages.warning(request, "Tu tiempo de reserva ha expirado. Selecciona de nuevo.")
                return redirect('core:inicio')
            segundos_restantes = int((expira_en - timezone.now()).total_seconds())
        except (ValueError, TypeError):
            segundos_restantes = minutos * 60
    else:
        segundos_restantes = minutos * 60
    origen_id = request.session.get('busqueda_origen_id')
    destino_id = request.session.get('busqueda_destino_id')
    tarifa = None
    if origen_id and destino_id:
        tarifa, es_valido = validar_tarifa_para_viaje(viaje, origen_id, destino_id)
        if not es_valido:
            request.session.pop('busqueda_origen_id', None)
            request.session.pop('busqueda_destino_id', None)
            messages.error(request, "Error de seguridad. Vuelve a buscar el viaje.")
            return redirect('core:inicio')
    if not tarifa:
        messages.error(request, "No hay tarifa configurada para esta ruta. Por favor, selecciona el viaje desde la búsqueda.")
        return redirect('core:inicio')
    valor_seguro = obtener_parametro('100', default=0)
    asientos_sesion = request.session.get('asientos_seleccionados', [])
    if asientos_sesion:
        asientos = Asiento.objects.filter(
            id__in=asientos_sesion,
            viaje=viaje,
            estado='reservado',
            reservado_por=request.user,
            reservado_hasta__gt=timezone.now(),
        ).order_by('numero')
    else:
        asientos = Asiento.objects.filter(
            viaje=viaje,
            estado='reservado',
            reservado_por=request.user,
            reservado_hasta__gt=timezone.now(),
        ).order_by('numero')
    if not asientos.exists():
        messages.warning(request, "No tienes asientos reservados. Selecciona asientos primero.")
        return redirect('core:detalle_viaje', viaje_id=viaje.id)
    nuevo_vence = timezone.now() + timedelta(minutes=minutos)
    asientos.update(reservado_hasta=nuevo_vence)

    if request.method == 'POST':
        formularios = []
        valido = True
        for asiento in asientos:
            prefix = f"asiento_{asiento.id}"
            form = PasajeroForm(request.POST, prefix=prefix)
            formularios.append((asiento, form))
            if not form.is_valid():
                valido = False
        if valido:
            pasajeros_data = []
            for asiento, form in formularios:
                pasajeros_data.append({
                    'asiento_id': asiento.id,
                    'asiento_numero': asiento.numero,
                    'nombre': form.cleaned_data['nombre'],
                    'cedula': form.cleaned_data['cedula'],
                    'telefono': form.cleaned_data['telefono'],
                    'tipo_pasajero': form.cleaned_data['tipo_pasajero'],
                })
            request.session['pasajeros_data'] = pasajeros_data
            request.session['viaje_id'] = viaje.id

            a_nombre_empresa = request.POST.get('a_nombre_empresa') == '1'
            if a_nombre_empresa:
                request.session['empresa_data'] = {
                    'a_nombre_empresa': True,
                    'empresa_rif': request.POST.get('empresa_rif', '').strip().upper(),
                    'empresa_nombre': request.POST.get('empresa_nombre', '').strip(),
                }
            else:
                request.session.pop('empresa_data', None)
            
            acepto_lopnna = request.POST.get('acepto_lopnna') == '1'
            if not acepto_lopnna:
                messages.error(request, "Debe aceptar la declaración LOPNNA para continuar con la compra.")
                return render(request, 'pasajeros.html', {
                    'viaje': viaje,
                    'formularios': formularios,
                    'cantidad': asientos.count(),
                    'total_usd': (tarifa.monto_usd + valor_seguro) * asientos.count(),
                    'tarifa': tarifa,
                    'seguro': valor_seguro,
                    'segundos_restantes': segundos_restantes,
                    'expiracion_iso': (timezone.now() + timedelta(seconds=segundos_restantes)).isoformat(),
                    'minutos_reserva': minutos,
                    'cliente': cliente,
                    'origen_nombre': Oficina.objects.filter(id=origen_id).values_list('nombre', flat=True).first() if origen_id else None,
                    'destino_nombre': Oficina.objects.filter(id=destino_id).values_list('nombre', flat=True).first() if destino_id else None,
                    'lopnna_aceptado': False,
                })

            request.session['lopnna_data'] = {
                'acepto_lopnna': True,
                'fecha_aceptacion_lopnna': timezone.now().isoformat(),
            }

            return redirect('core:seleccionar_metodo_pago', viaje_id=viaje.id)
    else:
        pasajeros_previos = request.session.get('pasajeros_data', [])
        pasajeros_dict = {p['asiento_id']: p for p in pasajeros_previos}
        formularios = []

        datos_cliente = {}
        if cliente and not pasajeros_previos:
            datos_cliente = {
                'nombre': cliente.user.get_full_name() or cliente.user.username,
                'cedula': cliente.cedula,
                'telefono': cliente.telefono,
            }

        for i, asiento in enumerate(asientos):
            prefix = f"asiento_{asiento.id}"
            inicial = {}
            if asiento.id in pasajeros_dict:
                p = pasajeros_dict[asiento.id]
                inicial = {
                    'nombre': p.get('nombre', ''),
                    'cedula': p.get('cedula', ''),
                    'telefono': p.get('telefono', ''),
                    'tipo_pasajero': p.get('tipo_pasajero', 'normal'),
                }
            elif i == 0 and datos_cliente:
                inicial = datos_cliente
            form = PasajeroForm(prefix=prefix, initial=inicial)
            formularios.append((asiento, form))

    cantidad = asientos.count()
    precio_unitario = (tarifa.monto_usd + valor_seguro) if tarifa else 0
    total_usd = precio_unitario * cantidad
    expiracion_iso = (timezone.now() + timedelta(seconds=segundos_restantes)).isoformat()

    # ⭐ Calcular nombres de origen y destino
    origen_nombre = None
    destino_nombre = None
    if origen_id:
        origen_obj = Oficina.objects.filter(id=origen_id).first()
        origen_nombre = origen_obj.nombre if origen_obj else None
    if destino_id:
        destino_obj = Oficina.objects.filter(id=destino_id).first()
        destino_nombre = destino_obj.nombre if destino_obj else None

    return render(request, 'pasajeros.html', {
        'viaje': viaje,
        'formularios': formularios,
        'cantidad': cantidad,
        'total_usd': total_usd,
        'tarifa': tarifa,
        'seguro': valor_seguro,
        'segundos_restantes': segundos_restantes,
        'expiracion_iso': expiracion_iso,
        'minutos_reserva': minutos,
        'cliente': cliente,
        'origen_nombre': origen_nombre,
        'destino_nombre': destino_nombre,
        'lopnna_aceptado': bool((request.session.get('lopnna_data') or {}).get('acepto_lopnna')),
    })

def _obtener_ip_cliente(request):
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        return x_forwarded_for.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')

@login_required
def pago(request, viaje_id):
    viaje = get_object_or_404(Viaje, id=viaje_id)

    compras_web_permitidas = str(obtener_parametro('125', default='Sí')).strip().lower() in (
        'si', 'sí', 'true', '1', 's', 'yes'
    )
    if not compras_web_permitidas:
        mensaje_bloqueo_web = str(obtener_parametro('126', default='') or '').strip()
        if not mensaje_bloqueo_web:
            mensaje_bloqueo_web = (
                "¡Muy pronto estaremos listos! Estamos finalizando la integración "
                "de nuestras pasarelas de pago en línea para brindarte una compra "
                "ágil y segura. En los próximos días volverá a estar disponible. "
                "Mientras tanto, puedes adquirir tus boletos en nuestras taquillas. "
                "¡Gracias por preferirnos!"
            )
        messages.info(request, mensaje_bloqueo_web)
        return redirect('core:inicio')

    minutos_bloqueo = int(obtener_parametro('184', default=60))
    ahora = timezone.localtime(timezone.now())
    hora_limite = ahora + timedelta(minutes=minutos_bloqueo)

    if viaje.fecha == ahora.date() and viaje.hora <= hora_limite.time():
        messages.warning(request, "Apreciado cliente: El tiempo limite de compra Web para esta salida a finalizado.")
        return redirect('core:inicio')

    cliente = getattr(request.user, 'cliente', None)
    origen_id = request.session.get('busqueda_origen_id')
    destino_id = request.session.get('busqueda_destino_id')
    tarifa = None
    if origen_id and destino_id:
        tarifa, es_valido = validar_tarifa_para_viaje(viaje, origen_id, destino_id)
        if not es_valido:
            request.session.pop('busqueda_origen_id', None)
            request.session.pop('busqueda_destino_id', None)
            messages.error(request, "Error de seguridad. Vuelve a buscar el viaje.")
            return redirect('core:inicio')
    if not tarifa:
        messages.error(request, "No hay tarifa configurada. No se puede procesar la compra.")
        return redirect('core:inicio')
    valor_seguro = obtener_parametro('100', default=0)
    if not cliente:
        messages.error(request, "Estimado cliente: para continuar con la compra, primero debe completar los datos de su perfil.")
        return redirect('core:perfil')

    lopnna_data = request.session.get('lopnna_data') or {}
    acepto_lopnna_sesion = bool(lopnna_data.get('acepto_lopnna'))

    if not acepto_lopnna_sesion:
        messages.warning(request, "Debe aceptar los requisitos de viaje para niños, niñas y adolescentes (LOPNNA) antes de continuar con el pago.")
        return redirect('core:pasajeros', viaje_id=viaje.id)

    fecha_lopnna_str = lopnna_data.get('fecha_aceptacion_lopnna')
    if fecha_lopnna_str:
        try:
            fecha_lopnna = timezone.datetime.fromisoformat(fecha_lopnna_str)
            if timezone.is_naive(fecha_lopnna):
                fecha_lopnna = timezone.make_aware(fecha_lopnna)
        except (ValueError, TypeError):
            fecha_lopnna = timezone.now()
    else:
        fecha_lopnna = timezone.now()

    pasajeros_data = request.session.get('pasajeros_data', [])
    if not pasajeros_data:
        messages.warning(request, "No hay datos de pasajeros. Completa el formulario primero.")
        return redirect('core:pasajeros', viaje_id=viaje.id)
    asientos_ids = [p['asiento_id'] for p in pasajeros_data]
    asientos = Asiento.objects.filter(id__in=asientos_ids, viaje=viaje, estado='reservado', reservado_por=request.user)
    if asientos.count() != len(asientos_ids):
        messages.warning(request, "Algunos asientos ya no están disponibles. Selecciona de nuevo.")
        return redirect('core:detalle_viaje', viaje_id=viaje.id)
    minutos = int(obtener_parametro('101', default=10))
    reserva_inicio_str = request.session.get('reserva_inicio')
    if reserva_inicio_str:
        try:
            reserva_inicio = datetime.fromisoformat(reserva_inicio_str)
            expira_en = reserva_inicio + timedelta(minutes=minutos)
            if timezone.now() > expira_en:
                liberar_reservas_vencidas(viaje=viaje)
                request.session.pop('reserva_inicio', None)
                messages.warning(request, "Tu tiempo de reserva ha expirado. Selecciona de nuevo.")
                return redirect('core:inicio')
            segundos_restantes = int((expira_en - timezone.now()).total_seconds())
        except (ValueError, TypeError):
            segundos_restantes = minutos * 60
    else:
        segundos_restantes = minutos * 60
    vence = timezone.now() + timedelta(minutes=minutos)
    asientos.update(reservado_hasta=vence)
    cantidad = len(pasajeros_data)
    precio_unitario = tarifa.monto_usd + valor_seguro if tarifa else 0
    total_usd = precio_unitario * cantidad
    tasa_bcv = obtener_parametro('107', default=0)
    total_bs = (total_usd * tasa_bcv).quantize(Decimal('0.01')) if tasa_bcv else 0
    datos_cuenta = {
        'banco': obtener_parametro('120', default=''),
        'telefono': obtener_parametro('121', default=''),
        'cedula': obtener_parametro('122', default=''),
        'cuenta': obtener_parametro('123', default=''),
        'titular': obtener_parametro('124', default=''),
    }

    orden_origen, orden_destino = obtener_ordenes_tramo(viaje, origen_id, destino_id)

    origen_nombre = None
    destino_nombre = None
    if origen_id:
        origen_obj = Oficina.objects.filter(id=origen_id).first()
        origen_nombre = origen_obj.nombre if origen_obj else None
    if destino_id:
        destino_obj = Oficina.objects.filter(id=destino_id).first()
        destino_nombre = destino_obj.nombre if destino_obj else None

    expiracion_iso = (timezone.now() + timedelta(seconds=segundos_restantes)).isoformat()

    if request.method == 'POST':
        datos_post = request.POST.copy()
        monto_str = datos_post.get('monto_pagado_bs', '')
        if monto_str:
            datos_post['monto_pagado_bs'] = monto_str.replace('.', '').replace(',', '.')
        form = PagoWebForm(datos_post, request.FILES)
        if form.is_valid():
            monto_pagado = form.cleaned_data['monto_pagado_bs']
            diferencia = monto_pagado - total_bs
            monto_faltante = abs(diferencia) if diferencia < 0 else Decimal('0')
            monto_excedente = diferencia if diferencia > Decimal('0.01') else Decimal('0')
            confirmar = request.POST.get('confirmar_diferencia')
            if (abs(diferencia) > Decimal('0.01')) and not confirmar:
                return render(request, 'pago.html', {
                    'viaje': viaje, 'form': form, 'cantidad': cantidad,
                    'total_usd': total_usd, 'total_bs': total_bs, 'tasa_bcv': tasa_bcv, 'datos_cuenta': datos_cuenta,
                    'minutos_reserva': minutos, 'tarifa': tarifa, 'monto_pagado': monto_pagado, 'diferencia': diferencia,
                    'monto_faltante': monto_faltante, 'monto_excedente': monto_excedente, 'mostrar_aviso': True,
                    'origen_nombre': origen_nombre, 'destino_nombre': destino_nombre,
                    'expiracion_iso': expiracion_iso,
                    'fecha_aceptacion_lopnna': fecha_lopnna.strftime('%d/%m/%Y %H:%M'),
                })

            empresa_data = request.session.get('empresa_data') or {}
            a_nombre_empresa = bool(empresa_data.get('a_nombre_empresa'))
            empresa_rif = (empresa_data.get('empresa_rif') or '').strip().upper() if a_nombre_empresa else ''
            empresa_nombre = (empresa_data.get('empresa_nombre') or '').strip() if a_nombre_empresa else ''

            codigo = generar_codigo_transaccion()
            tx_id_para_sms = None
            with transaction.atomic():
                transaccion = Transaccion.objects.create(
                    codigo=codigo,
                    cliente=cliente,
                    viaje=viaje,
                    cantidad_boletos=cantidad,
                    monto_total_usd=total_usd,
                    monto_total_bs=total_bs,
                    tasa_bcv=tasa_bcv,
                    estado='pendiente_verificacion',
                    vendido_por=None,
                    dispositivo_venta=request.META.get('HTTP_USER_AGENT', 'Desconocido'),
                    oficina_destino=viaje.ruta.destinos.first(),
                    a_nombre_empresa=a_nombre_empresa,
                    empresa_rif=empresa_rif,
                    empresa_nombre=empresa_nombre,
                    acepto_lopnna=True,
                    fecha_aceptacion_lopnna=fecha_lopnna,
                    ip_aceptacion_lopnna=_obtener_ip_cliente(request),
                    usuario_aceptacion_lopnna=request.user,
                )
                tx_id_para_sms = transaccion.id

                observacion = ''
                if abs(diferencia) > Decimal('0.01'):
                    observacion = f"Diferencia de monto: pagó Bs. {monto_pagado}, esperado Bs. {total_bs}. Diferencia: Bs. {diferencia:,.2f}"
                Pago.objects.create(
                    transaccion=transaccion,
                    metodo=form.cleaned_data['metodo'],
                    monto_usd=total_usd,
                    monto_bs=monto_pagado,
                    tasa_bcv=tasa_bcv,
                    banco_origen=form.cleaned_data['banco_origen'],
                    telefono_origen=form.cleaned_data['telefono_origen'],
                    cedula_origen=form.cleaned_data['cedula_origen'],
                    referencia=form.cleaned_data['referencia'],
                    comprobante=form.cleaned_data['comprobante'],
                    estado='pendiente',
                    observacion=observacion,
                )
                horas_verificacion = int(obtener_parametro('141', default=72))
                vence_verificacion = timezone.now() + timedelta(hours=horas_verificacion)
                for p in pasajeros_data:
                    asiento = Asiento.objects.select_for_update().get(id=p['asiento_id'])
                    asiento.estado = 'pendiente_verificacion'
                    asiento.reservado_hasta = vence_verificacion
                    asiento.reservado_por = request.user
                    asiento.save()
                    monto_tarifa = tarifa.monto_usd if tarifa else 0
                    monto_seguro = valor_seguro if tarifa else 0
                    monto_total_boleto = monto_tarifa + monto_seguro
                    Boleto.objects.create(
                        transaccion=transaccion,
                        viaje=viaje,
                        asiento=asiento,
                        orden_origen=orden_origen,
                        orden_destino=orden_destino,
                        pasajero_cedula=p['cedula'],
                        pasajero_nombre=p['nombre'],
                        pasajero_telefono=p.get('telefono', ''),
                        tipo_pasajero=p['tipo_pasajero'],
                        monto_tarifa_usd=monto_tarifa,
                        monto_seguro_usd=monto_seguro,
                        monto_total_usd=monto_total_boleto,
                        tasa_bcv=tasa_bcv,
                        monto_total_bs=(monto_total_boleto * tasa_bcv).quantize(Decimal('0.01')) if tasa_bcv else 0,
                        numero_boleto=generar_numero_boleto(None, es_continuo=obtener_parametro('179', default=False)),
                        codigo_qr=generar_codigo_qr(),
                        estado='pendiente_verificacion',
                    )

                transaction.on_commit(lambda tx_id=tx_id_para_sms: enviar_sms_compra(tx_id))

            request.session.pop('pasajeros_data', None)
            request.session.pop('viaje_id', None)
            request.session.pop('asientos_seleccionados', None)
            request.session.pop('empresa_data', None)
            request.session.pop('lopnna_data', None)
            messages.success(request, "¡Pago registrado! Tu compra está pendiente de verificación.")
            return redirect('core:confirmacion', transaccion_id=transaccion.id)
    else:
        metodo_inicial = request.GET.get('metodo', 'pago_movil')
        form = PagoWebForm(initial={'metodo': metodo_inicial})
    return render(request, 'pago.html', {
        'viaje': viaje,
        'form': form,
        'cantidad': cantidad,
        'tarifa': tarifa,
        'seguro': valor_seguro,
        'segundos_restantes': segundos_restantes,
        'total_usd': total_usd,
        'total_bs': total_bs,
        'tasa_bcv': tasa_bcv,
        'datos_cuenta': datos_cuenta,
        'minutos_reserva': minutos,
        'origen_nombre': origen_nombre,
        'destino_nombre': destino_nombre,
        'expiracion_iso': expiracion_iso,
        'fecha_aceptacion_lopnna': fecha_lopnna.strftime('%d/%m/%Y %H:%M'),
    })

@login_required
def confirmacion(request, transaccion_id):
    transaccion = get_object_or_404(Transaccion, id=transaccion_id)
    cliente = getattr(request.user, 'cliente', None)
    if not cliente or transaccion.cliente != cliente:
        messages.error(request, "No tienes acceso a esta transacción.")
        return redirect('core:inicio')
    boletos = transaccion.boletos.all().order_by('asiento__numero')
    pagos = transaccion.pagos.all()
    
    # ⭐ Calcular origen y destino real de cada boleto
    for boleto in boletos:
        boleto.imagen_qr = generar_imagen_qr_base64(boleto.codigo_qr)
        
        if boleto.orden_origen:
            parada_origen = transaccion.viaje.ruta.paradas.filter(orden=boleto.orden_origen).first()
            boleto.origen_nombre = parada_origen.oficina.nombre if parada_origen else transaccion.viaje.ruta.origen.nombre
        else:
            boleto.origen_nombre = transaccion.viaje.ruta.origen.nombre
        
        if boleto.orden_destino:
            parada_destino = transaccion.viaje.ruta.paradas.filter(orden=boleto.orden_destino).first()
            boleto.destino_nombre = parada_destino.oficina.nombre if parada_destino else 'Sin destino'
        else:
            boleto.destino_nombre = 'Sin destino'
    
    return render(request, 'confirmacion.html', {
        'transaccion': transaccion, 
        'boletos': boletos, 
        'pagos': pagos,
        'fecha_venta': transaccion.fecha_creacion,
    })

# ============================================================
# SELECCIÓN DE MÉTODO DE PAGO Y PASARELA
# ============================================================
@login_required
def seleccionar_metodo_pago(request, viaje_id):
    viaje = get_object_or_404(Viaje, id=viaje_id)
    cliente = getattr(request.user, 'cliente', None)
    if not cliente:
        messages.error(request, "Estimado cliente: para continuar con la compra, primero debe completar los datos de su perfil.")
        return redirect('core:perfil')
    pasajeros_data = request.session.get('pasajeros_data', [])
    if not pasajeros_data:
        messages.warning(request, "No hay datos de pasajeros. Completa el formulario primero.")
        return redirect('core:pasajeros', viaje_id=viaje.id)
    permite_pago_movil = obtener_parametro('131', default=True)
    permite_transferencia = obtener_parametro('130', default=False)
    permite_pasarela = obtener_parametro('132', default=True)
    metodos = []
    if permite_pago_movil: metodos.append({'id': 'pago_movil', 'nombre': 'Pago Móvil', 'icono': 'bi-phone-fill', 'descripcion': 'Paga desde tu banco con tu teléfono en segundos.', 'url': f'/viajes/{viaje.id}/pago/?metodo=pago_movil'})
    if permite_transferencia: metodos.append({'id': 'transferencia', 'nombre': 'Transferencia Bancaria', 'icono': 'bi-bank2', 'descripcion': 'Transfiere desde tu banca en línea o taquilla.', 'url': f'/viajes/{viaje.id}/pago/?metodo=transferencia'})
    if permite_pasarela: metodos.append({'id': 'pasarela', 'nombre': 'Pasarela Digital', 'icono': 'bi-credit-card-fill', 'descripcion': 'Paga con tarjeta de crédito/débito de forma segura.', 'url': f'/viajes/{viaje.id}/pasarela-virtual/'})
    if not metodos:
        messages.error(request, "No hay métodos de pago habilitados. Contacta a la empresa.")
        return redirect('core:inicio')
    from_cancelar = request.GET.get('from') == 'cancelar'
    if len(metodos) == 1 and not from_cancelar: return redirect(metodos[0]['url'])
    cantidad = len(pasajeros_data)
    valor_seguro = obtener_parametro('100', default=0)
    origen_id = request.session.get('busqueda_origen_id')
    destino_id = request.session.get('busqueda_destino_id')
    tarifa = None
    if origen_id and destino_id:
        tarifa, es_valido = validar_tarifa_para_viaje(viaje, origen_id, destino_id)
        if not es_valido:
            request.session.pop('busqueda_origen_id', None)
            request.session.pop('busqueda_destino_id', None)
            messages.error(request, "Error de seguridad. Vuelve a buscar el viaje.")
            return redirect('core:inicio')
    if not tarifa:
        messages.error(request, "No hay tarifa configurada.")
        return redirect('core:inicio')
    precio_unitario = tarifa.monto_usd + valor_seguro
    total_usd = precio_unitario * cantidad
    tasa_bcv = obtener_parametro('107', default=0)
    total_bs = (total_usd * tasa_bcv).quantize(Decimal('0.01')) if tasa_bcv else 0
    # ⭐ Calcular nombres de origen y destino
    origen_nombre = None
    destino_nombre = None
    if origen_id:
        origen_obj = Oficina.objects.filter(id=origen_id).first()
        origen_nombre = origen_obj.nombre if origen_obj else None
    if destino_id:
        destino_obj = Oficina.objects.filter(id=destino_id).first()
        destino_nombre = destino_obj.nombre if destino_obj else None
        
    # ⭐ Calcular tiempo restante de la reserva
    minutos = int(obtener_parametro('101', default=10))
    reserva_inicio_str = request.session.get('reserva_inicio')

    if reserva_inicio_str:
        try:
            reserva_inicio = datetime.fromisoformat(reserva_inicio_str)
            expira_en = reserva_inicio + timedelta(minutes=minutos)
            if timezone.now() > expira_en:
                liberar_reservas_vencidas(viaje=viaje)
                request.session.pop('reserva_inicio', None)
                messages.warning(request, "Tu tiempo de reserva ha expirado. Selecciona de nuevo.")
                return redirect('core:inicio')
            segundos_restantes = int((expira_en - timezone.now()).total_seconds())
        except (ValueError, TypeError):
            segundos_restantes = minutos * 60
    else:
        segundos_restantes = minutos * 60

    # Pasar al template
    expiracion_iso = (timezone.now() + timedelta(seconds=segundos_restantes)).isoformat()

    return render(request, 'seleccionar_metodo_pago.html', {
        'viaje': viaje, 
        'metodos': metodos, 
        'cantidad': cantidad, 
        'total_usd': total_usd, 
        'total_bs': total_bs, 
        'tasa_bcv': tasa_bcv, 
        'mostrar_cancelar': from_cancelar,
        'origen_nombre': origen_nombre,
        'destino_nombre': destino_nombre,
        'expiracion_iso': expiracion_iso,
    })

@login_required
def pasarela_virtual_view(request, viaje_id):
    viaje = get_object_or_404(Viaje, id=viaje_id)
    cliente = getattr(request.user, 'cliente', None)
    permite_pasarela = obtener_parametro('132', default=True)
    if not permite_pasarela:
        messages.error(request, "La pasarela digital no está habilitada. Elige otro método de pago.")
        return redirect('core:seleccionar_metodo_pago', viaje_id=viaje.id)
    if not cliente:
        messages.error(request, "Estimado cliente: para continuar con la compra, primero debe completar los datos de su perfil.")
        return redirect('core:perfil')
    pasajeros_data = request.session.get('pasajeros_data', [])
    if not pasajeros_data:
        messages.warning(request, "No hay datos de pasajeros. Completa el formulario primero.")
        return redirect('core:pasajeros', viaje_id=viaje.id)
    asientos_ids = [p['asiento_id'] for p in pasajeros_data]
    asientos = Asiento.objects.filter(id__in=asientos_ids, viaje=viaje, estado='reservado', reservado_por=request.user)
    if asientos.count() != len(asientos_ids):
        messages.warning(request, "Algunos asientos ya no están disponibles.")
        return redirect('core:detalle_viaje', viaje_id=viaje.id)
    cantidad = len(pasajeros_data)
    valor_seguro = obtener_parametro('100', default=0)
    origen_id = request.session.get('busqueda_origen_id')
    destino_id = request.session.get('busqueda_destino_id')
    tarifa = None
    if origen_id and destino_id:
        tarifa, es_valido = validar_tarifa_para_viaje(viaje, origen_id, destino_id)
        if not es_valido:
            request.session.pop('busqueda_origen_id', None)
            request.session.pop('busqueda_destino_id', None)
            messages.error(request, "Error de seguridad. Vuelve a buscar el viaje.")
            return redirect('core:inicio')
    if not tarifa:
        messages.error(request, "No hay tarifa configurada. No se puede procesar la compra.")
        return redirect('core:inicio')
    precio_unitario = (tarifa.monto_usd + valor_seguro) if tarifa else 0
    total_usd = precio_unitario * cantidad
    tasa_bcv = obtener_parametro('107', default=0)
    total_bs = (total_usd * tasa_bcv).quantize(Decimal('0.01')) if tasa_bcv else 0

    orden_origen, orden_destino = obtener_ordenes_tramo(viaje, origen_id, destino_id)

    if request.method == 'POST':
        form = PasarelaVirtualForm(request.POST)
        if form.is_valid():
            codigo = generar_codigo_transaccion()
            with transaction.atomic():
                transaccion = Transaccion.objects.create(codigo=codigo, cliente=cliente, viaje=viaje, cantidad_boletos=cantidad, monto_total_usd=total_usd, monto_total_bs=total_bs, tasa_bcv=tasa_bcv, estado='confirmada', fecha_confirmacion=timezone.now(), vendido_por=None, dispositivo_venta=request.META.get('HTTP_USER_AGENT', 'Desconocido'), oficina_destino=viaje.ruta.destinos.first())
                Pago.objects.create(transaccion=transaccion, metodo='pasarela_digital', monto_usd=total_usd, monto_bs=total_bs, tasa_bcv=tasa_bcv, referencia='PASS-' + codigo, estado='aprobado', observacion="Pago procesado exitosamente mediante Pasarela Digital segura.")
                for p in pasajeros_data:
                    asiento = Asiento.objects.select_for_update().get(id=p['asiento_id'])
                    asiento.estado = 'vendido'
                    asiento.reservado_hasta = None
                    asiento.reservado_por = None
                    asiento.save()
                    monto_tarifa = tarifa.monto_usd if tarifa else 0
                    monto_seguro = valor_seguro if tarifa else 0
                    monto_total_boleto = monto_tarifa + monto_seguro
                    Boleto.objects.create(
                        transaccion=transaccion, viaje=viaje, asiento=asiento, 
                        orden_origen=orden_origen,
                        orden_destino=orden_destino,
                        pasajero_cedula=p['cedula'], 
                        pasajero_nombre=p['nombre'], 
                        pasajero_telefono=p.get('telefono', ''), 
                        tipo_pasajero=p['tipo_pasajero'], 
                        monto_tarifa_usd=monto_tarifa, 
                        monto_seguro_usd=monto_seguro, 
                        monto_total_usd=monto_total_boleto, 
                        tasa_bcv=tasa_bcv, 
                        monto_total_bs=(monto_total_boleto * tasa_bcv).quantize(Decimal('0.01')) if tasa_bcv else 0, 
                        numero_boleto=generar_numero_boleto(None, es_continuo=obtener_parametro('179', default=False)),
                        codigo_qr=generar_codigo_qr(), 
                        estado='vendido'
                    )
            request.session.pop('pasajeros_data', None)
            request.session.pop('asientos_seleccionados', None)
            messages.success(request, "¡Compra registrada exitosamente!")
            return redirect('core:confirmacion', transaccion_id=transaccion.id)
    else:
        form = PasarelaVirtualForm()
    return render(request, 'pasarela_virtual.html', {'form': form, 'viaje': viaje, 'cantidad': cantidad, 'total_usd': total_usd, 'total_bs': total_bs, 'tasa_bcv': tasa_bcv})

# ============================================================
# VISTAS DE UTILIDAD
# ============================================================
def mi_vista_error_csrf(request, reason=""):
    if (request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.headers.get('Accept', '').startswith('application/json')):
        return JsonResponse({'ok': False, 'error': 'Sesión expirada. Recarga la página e intenta de nuevo.', 'csrf_failed': True}, status=403)
    messages.warning(request, "Tu sesión de seguridad expiró. Por favor, intenta de nuevo.")
    if request.path.startswith('/login/'): return redirect('core:login')
    if request.path.startswith('/registro/'): return redirect('core:registro')
    return redirect('core:inicio')

@login_required
def mis_boletos(request):
    cliente = getattr(request.user, 'cliente', None)
    if not cliente:
        messages.error(request, "Debes completar tu perfil antes de ver tus boletos.")
        return redirect('core:perfil')
    transacciones = Transaccion.objects.filter(cliente=cliente).order_by('-fecha_creacion')
    transacciones_con_boletos = []
    for t in transacciones:
        boletos = t.boletos.all().order_by('asiento__numero')
        for boleto in boletos:
            boleto.imagen_qr = generar_imagen_qr_base64(boleto.codigo_qr)
        transacciones_con_boletos.append({'transaccion': t, 'boletos': boletos, 'cantidad': boletos.count()})
    return render(request, 'mis_boletos.html', {'cliente': cliente, 'transacciones_con_boletos': transacciones_con_boletos})

def session_check(request):
    return JsonResponse({'authenticated': request.user.is_authenticated}, status=200 if request.user.is_authenticated else 401)

def ayuda(request):
    from .models import Parametro
    def ptexto(codigo, default=''):
        try:
            p = Parametro.objects.get(codigo=codigo, activo=True)
            return p.valor_texto or default
        except Parametro.DoesNotExist:
            return default
    contexto = {'empresa_nombre': ptexto(1, 'Viba-Web'), 'empresa_rif': ptexto(2, ''), 'empresa_direccion': ptexto(3, ''), 'empresa_telefono': ptexto(4, ''), 'empresa_email': ptexto(5, ''), 'banco_empresa': ptexto(120, ''), 'telefono_pago_movil': ptexto(121, ''), 'cedula_pago_movil': ptexto(122, ''), 'cuenta_bancaria': ptexto(123, ''), 'titular_cuenta': ptexto(124, '')}
    return render(request, 'ayuda.html', contexto)

# ============================================================
# VISTAS DE TAQUILLA (EMPLEADOS)
# ============================================================
@login_required
@empleado_requerido()
def taquilla_inicio(request):
    viajes_con_reservas = Viaje.objects.filter(
        asientos__estado='reservado',
        asientos__reservado_hasta__lt=timezone.now()
    ).distinct()
    for viaje in viajes_con_reservas:
        liberar_reservas_vencidas(viaje=viaje)

    request.session.pop('reserva_inicio', None)
    if not request.user.is_authenticated:
        return redirect('core:login')
    try:
        empleado = request.user.usuarioempresa
    except UsuarioEmpresa.DoesNotExist:
        messages.error(request, "No tiene permisos para acceder a la taquilla.")
        return redirect('core:inicio')

    origen_id = request.GET.get('origen', empleado.oficina.id)
    destino_id = request.GET.get('destino')
    fecha_str = request.GET.get('fecha')
    
    if not fecha_str:
        fecha_str = timezone.localtime(timezone.now()).strftime('%Y-%m-%d')
    
    viajes_con_info = []
    tasa_bcv = obtener_parametro('107', default=0)
    oficinas = Oficina.objects.filter(activa=True).order_by('nombre')
    
    if destino_id and fecha_str and origen_id:
        try:
            fecha = datetime.strptime(fecha_str, '%Y-%m-%d').date()
            oficina_origen = Oficina.objects.get(id=origen_id)
            oficina_destino = Oficina.objects.get(id=destino_id)

            viajes_del_dia = (
                Viaje.objects.filter(
                    fecha=fecha,
                    estado='programado',
                    cerrado_venta=False,
                    ruta__activa=True,
                )
                .select_related('ruta', 'bus')
                .prefetch_related('ruta__paradas__oficina')
                .order_by('hora')
            )

            for viaje in viajes_del_dia:
                paradas = list(viaje.ruta.paradas.all())  # ✅ usa el prefetch
                parada_origen = next((p for p in paradas if p.oficina_id == oficina_origen.id), None)
                parada_destino = next((p for p in paradas if p.oficina_id == oficina_destino.id), None)

                if parada_origen and parada_destino and parada_origen.orden < parada_destino.orden:
                    tarifa = Tarifa.objects.filter(
                        origen=oficina_origen, destino=oficina_destino, activa=True
                    ).first()
                    disponibles = viaje.asientos.filter(estado='disponible').count()

                    viajes_con_info.append({
                        'viaje': viaje,
                        'tarifa': tarifa,
                        'precio_usd': tarifa.monto_usd if tarifa else 0,
                        'precio_bs': (tarifa.monto_usd * tasa_bcv) if tarifa and tasa_bcv else 0,
                        'disponibles': disponibles,
                    })
        except (ValueError, Oficina.DoesNotExist):
            messages.error(request, "Formato de fecha o datos inválidos.")
    
    destino_seleccionado_nombre = None
    if destino_id:
        destino_obj = Oficina.objects.filter(id=destino_id).first()
        destino_seleccionado_nombre = destino_obj.nombre if destino_obj else None

    origen_seleccionado_nombre = None
    if origen_id:
        origen_obj = Oficina.objects.filter(id=origen_id).first()
        origen_seleccionado_nombre = origen_obj.nombre if origen_obj else None

    return render(request, 'taquilla/inicio.html', {
        'empleado': empleado, 'oficinas': oficinas,
        'viajes_con_info': viajes_con_info,
        'origen_seleccionado': int(origen_id) if origen_id else None,
        'destino_seleccionado': int(destino_id) if destino_id else None,
        'destino_seleccionado_nombre': destino_seleccionado_nombre,
        'fecha_seleccionada': fecha_str, 'tasa_bcv': tasa_bcv,
        'origen_seleccionado_nombre': origen_seleccionado_nombre,
    })

@login_required
@empleado_requerido()
def taquilla_mapa(request, viaje_id):
    if not request.user.is_authenticated:
        return redirect('core:login')

    try:
        empleado = request.user.usuarioempresa
    except UsuarioEmpresa.DoesNotExist:
        messages.error(request, "No tiene permisos para acceder a la taquilla.")
        return redirect('core:inicio')

    viaje = get_object_or_404(Viaje, id=viaje_id)
    
    Asiento.objects.filter(
        estado='reservado',
        reservado_por=request.user
    ).update(estado='disponible', reservado_por=None, reservado_hasta=None)
    
    minutos_reserva = int(obtener_parametro('171', default=5))
    reserva_inicio_str = request.session.get('reserva_inicio')
    
    if not reserva_inicio_str:
        reserva_inicio = timezone.now()
        request.session['reserva_inicio'] = reserva_inicio.isoformat()
    else:
        try:
            reserva_inicio = datetime.fromisoformat(reserva_inicio_str)
        except (ValueError, TypeError):
            reserva_inicio = timezone.now()
            request.session['reserva_inicio'] = reserva_inicio.isoformat()

    expira_en = reserva_inicio + timedelta(minutes=minutos_reserva)
    tiempo_actual = timezone.now()

    if tiempo_actual > expira_en:
        Asiento.objects.filter(estado='reservado', reservado_por=request.user).update(
            estado='disponible', reservado_por=None, reservado_hasta=None
        )
        request.session.pop('reserva_inicio', None)
        # ⭐ PRIORIDAD 3: TONO BANCO EN TAQUILLA
        messages.warning(request, "Tiempo de espera agotado. Los puestos seleccionados han sido liberados. Por favor, seleccione los asientos nuevamente.")
        return redirect('core:taquilla_inicio')

    Asiento.objects.filter(
        viaje=viaje,
        estado='reservado',
        reservado_por=request.user
    ).update(reservado_hasta=expira_en)

    liberar_reservas_vencidas(viaje=viaje, usuario=request.user)

    origen_id = request.GET.get('origen', empleado.oficina.id)
    
    # ⭐ GESTIÓN SEGURA E INMUTABLE DEL DESTINO DE VENTA
    destino_id = request.GET.get('destino')
    
    if not destino_id:
        # Intentamos recuperarlo de la sesión de este viaje específico si el taquillero navega (ej. al escáner)
        destino_id = request.session.get(f'taquilla_destino_{viaje_id}')

    if not destino_id:
        # Rescate automático absoluto (primer ingreso): toma el ÚLTIMO destino de la ruta del viaje
        ultimo_destino = (
            viaje.ruta.paradas
            .exclude(oficina_id=origen_id)
            .order_by('orden')
            .last()
        )
        if ultimo_destino:
            destino_id = ultimo_destino.oficina_id
        else:
            messages.error(request, "No se seleccionó un destino.")
            return redirect('core:taquilla_inicio')

    # Guardamos/fijamos el destino en la sesión para que se mantenga inmutable durante la venta/chequeo
    request.session[f'taquilla_destino_{viaje_id}'] = destino_id

    parada_origen = viaje.ruta.paradas.filter(oficina_id=origen_id).first()
    parada_destino = viaje.ruta.paradas.filter(oficina_id=destino_id).first()

    if not parada_origen or not parada_destino:
        messages.error(request, "Ruta no válida para este tramo.")
        return redirect('core:taquilla_inicio')

    # ⭐ Rebotar si el tramo está invertido (origen con orden mayor que destino)
    if parada_origen.orden >= parada_destino.orden:
        # Limpiar el destino de sesión para que no se quede pegado
        request.session.pop(f'taquilla_destino_{viaje_id}', None)
        messages.error(request, "El sentido del tramo no coincide con la ruta de este viaje. Verifica el origen y el destino.")
        return redirect('core:taquilla_inicio')

    tarifa = Tarifa.objects.filter(origen_id=origen_id, destino_id=destino_id, activa=True).first()
    tasa_bcv = obtener_parametro('107', default=0)
    valor_seguro = obtener_parametro('100', default=0)

    asientos = list(viaje.asientos.order_by('piso', 'fila', 'columna'))

    # ⭐ Precargamos boletos activos con relaciones para saber oficina/vendedor
    boletos_activos_map = {}
    for b in Boleto.objects.filter(
        viaje=viaje,
        estado__in=['vendido', 'usado', 'pendiente_verificacion', 'liquidado']
    ).select_related(
        'asiento',
        'vendido_por',
        'transaccion',
        'transaccion__oficina_venta',
        'transaccion__vendido_por',
    ):
        boletos_activos_map.setdefault(b.asiento_id, b)

    def _nombre_usuario(user_obj):
        if not user_obj:
            return ''
        return user_obj.get_full_name() or user_obj.username

    def _es_empleado(user_obj):
        if not user_obj:
            return False
        try:
            return bool(user_obj.usuarioempresa)
        except UsuarioEmpresa.DoesNotExist:
            return False

    reporte_salida = []

    conteo = {
        'libres': 0,
        'reservados': 0,
        'bloqueados': 0,
        'pendiente_verificacion': 0,
        'vendidos_local': 0,
        'vendidos_otra_oficina': 0,
        'abordados': 0,
        'total_asientos': 0,
    }

    asientos_por_piso = {}
    for asiento in asientos:
        if asiento.tipo == 'asiento':
            conteo['total_asientos'] += 1
            disponible_para_tramo = asiento_esta_disponible_en_tramo(
                asiento.id, viaje.id, parada_origen.orden, parada_destino.orden
            )
        else:
            disponible_para_tramo = False

        if asiento.estado in ['reservado', 'bloqueado'] and asiento.reservado_por != request.user:
            disponible_para_tramo = False

        # ⭐ estado_efectivo: si está 'disponible' pero el tramo está ocupado, se pinta como 'vendido'
        asiento.estado_efectivo = asiento.estado
        if asiento.estado == 'disponible' and not disponible_para_tramo:
            asiento.estado_efectivo = 'vendido'

        asiento.estado_real = asiento.estado
        asiento.disponible_para_tramo = disponible_para_tramo
        asiento.info_pasajero = None
        asiento.es_venta_web = False
        asiento.oficina_venta_texto = ''
        asiento.vendido_por_texto = ''
        asiento.info_venta = ''

        boleto = boletos_activos_map.get(asiento.id)
        if asiento.estado_efectivo in ['vendido', 'usado', 'pendiente_verificacion'] and boleto:
            asiento.info_pasajero = f"{boleto.pasajero_nombre} ({boleto.numero_boleto or boleto.codigo_qr})"

            tx = boleto.transaccion
            oficina_obj = getattr(tx, 'oficina_venta', None)
            vendedor_obj = getattr(tx, 'vendido_por', None) or boleto.vendido_por
            es_emp = _es_empleado(vendedor_obj)
            asiento.es_venta_web = (oficina_obj is None and not es_emp)
            if asiento.es_venta_web:
                asiento.oficina_venta_texto = 'WEB'
                asiento.vendido_por_texto = _nombre_usuario(vendedor_obj) or 'Cliente Web'
                asiento.info_venta = f"WEB · Vendido por: {asiento.vendido_por_texto}"
            else:
                asiento.oficina_venta_texto = str(oficina_obj) if oficina_obj else 'Oficina sin asignar'
                asiento.vendido_por_texto = _nombre_usuario(vendedor_obj) or 'Sin registro'
                asiento.info_venta = f"Oficina {asiento.oficina_venta_texto} · Vendido por: {asiento.vendido_por_texto}"

            oficina_venta_id = getattr(tx, 'oficina_venta_id', None)
            if asiento.es_venta_web:
                canal_grupo = 'web'
            elif oficina_venta_id and oficina_venta_id != empleado.oficina_id:
                canal_grupo = 'otra_oficina'
            else:
                canal_grupo = 'local'

            reporte_salida.append({
                'asiento_numero': asiento.numero,
                'piso': asiento.piso,
                'estado': boleto.get_estado_display(),
                'estado_raw': boleto.estado,
                'canal_grupo': canal_grupo,
                'canal_label': 'WEB' if asiento.es_venta_web else 'Taquilla',
                'oficina': asiento.oficina_venta_texto,
                'vendido_por': asiento.vendido_por_texto,
                'pasajero': boleto.pasajero_nombre,
                'cedula': boleto.pasajero_cedula,
                'boleto': boleto.numero_boleto or boleto.codigo_qr,
                'tramo': f"{boleto.orden_origen or '?'}→{boleto.orden_destino or '?'}",
            })

        # Clasificación para la barra resumida y el modal "Distribución"
        if asiento.tipo == 'asiento':
            if asiento.estado == 'bloqueado':
                conteo['bloqueados'] += 1
            elif asiento.estado == 'reservado':
                conteo['reservados'] += 1
            elif asiento.estado == 'pendiente_verificacion' or (boleto and boleto.estado == 'pendiente_verificacion'):
                conteo['pendiente_verificacion'] += 1
            elif boleto and boleto.estado == 'usado':
                conteo['abordados'] += 1
            elif asiento.estado == 'vendido' or (boleto and boleto.estado in ['vendido', 'liquidado']):
                oficina_venta_id = getattr(getattr(boleto, 'transaccion', None), 'oficina_venta_id', None)
                if oficina_venta_id and oficina_venta_id != empleado.oficina_id:
                    conteo['vendidos_otra_oficina'] += 1
                else:
                    conteo['vendidos_local'] += 1
            elif disponible_para_tramo or asiento.estado == 'disponible':
                conteo['libres'] += 1

        piso = asiento.piso
        if piso not in asientos_por_piso:
            asientos_por_piso[piso] = {}
        fila = asiento.fila
        if fila not in asientos_por_piso[piso]:
            asientos_por_piso[piso][fila] = []
        asientos_por_piso[piso][fila].append(asiento)

    # Totales para la barra resumida
    conteo['vendidos_total'] = (
        conteo['vendidos_local']
        + conteo['vendidos_otra_oficina']
        + conteo['pendiente_verificacion']
        + conteo['abordados']
    )

    if len(asientos_por_piso) > 1:
        asientos_por_piso = dict(reversed(list(asientos_por_piso.items())))

    expiracion_iso = expira_en.isoformat()
    segundos_restantes = max(0, int((expira_en - tiempo_actual).total_seconds()))
    hoy_local = timezone.localtime(timezone.now()).date()
    puede_vender = (viaje.fecha >= hoy_local)

    return render(request, 'detalle_viaje.html', {
        'viaje': viaje,
        'asientos_por_piso': asientos_por_piso,
        'cliente_id': request.user.id,
        'usuario_id': request.user.id,
        'tarifa': tarifa,
        'tiene_tarifa': True,
        'seguro': valor_seguro,
        'segundos_restantes': segundos_restantes,
        'transaccion_reciente': None,
        'origen_id': origen_id,
        'destino_id': destino_id,
        'origen_nombre': parada_origen.oficina.nombre if parada_origen else '',
        'destino_nombre': parada_destino.oficina.nombre if parada_destino else '',
        'expiracion_iso': expiracion_iso,
        'puede_vender': puede_vender,
        'conteo': conteo,
        'reporte_salida': reporte_salida,   # ⭐ NUEVO
    })

@login_required
@empleado_requerido()
def taquilla_cobrar(request, viaje_id):
    if not request.user.is_authenticated:
        return redirect('core:login')
    try:
        empleado = request.user.usuarioempresa
    except UsuarioEmpresa.DoesNotExist:
        messages.error(request, "No tiene permisos para acceder a la taquilla.")
        return redirect('core:inicio')

    viaje = get_object_or_404(Viaje, id=viaje_id)

    destino_id = request.GET.get('destino') or request.POST.get('destino')
    origen_id = request.GET.get('origen') or request.POST.get('origen') or empleado.oficina.id

    if not destino_id:
        messages.error(request, "No se seleccionó un destino.")
        return redirect('core:taquilla_inicio')

    parada_origen = viaje.ruta.paradas.filter(oficina_id=origen_id).first()
    parada_destino = viaje.ruta.paradas.filter(oficina_id=destino_id).first()

    tarifa = Tarifa.objects.filter(origen_id=origen_id, destino_id=destino_id, activa=True).first()
    tasa_bcv = obtener_parametro('107', default=0)
    valor_seguro = obtener_parametro('100', default=0)

    descuento_preferencial = obtener_parametro('174', default=50)
    cobrar_seguro_cortesia = obtener_parametro('175', default=True)
    max_descuento_manual = obtener_parametro('205', default=100)
    intervalo_renovacion = int(obtener_parametro('114', default=20))

    if not tarifa:
        messages.error(request, "No hay tarifa configurada para este tramo.")
        return redirect('core:taquilla_inicio')

    minutos_reserva = int(obtener_parametro('171', default=5))
    reserva_inicio_str = request.session.get('reserva_inicio')

    if not reserva_inicio_str:
        reserva_inicio = timezone.now()
        request.session['reserva_inicio'] = reserva_inicio.isoformat()
    else:
        try:
            reserva_inicio = datetime.fromisoformat(reserva_inicio_str)
        except (ValueError, TypeError):
            reserva_inicio = timezone.now()
            request.session['reserva_inicio'] = reserva_inicio.isoformat()

    expira_en = reserva_inicio + timedelta(minutes=minutos_reserva)
    tiempo_actual = timezone.now()

    if tiempo_actual > expira_en:
        Asiento.objects.filter(estado='reservado', reservado_por=request.user).update(
            estado='disponible', reservado_por=None, reservado_hasta=None
        )
        request.session.pop('reserva_inicio', None)
        messages.warning(
            request,
            "Tiempo de espera agotado. Los puestos seleccionados han sido liberados. Por favor, seleccione los asientos nuevamente."
        )
        return redirect('core:taquilla_inicio')

    expiracion_iso = expira_en.isoformat()
    segundos_restantes = max(0, int((expira_en - tiempo_actual).total_seconds()))

    liberar_reservas_vencidas(viaje=viaje, usuario=request.user)

    asientos_ids = request.GET.getlist('asientos[]')
    asientos_seleccionados = list(
        Asiento.objects.filter(id__in=asientos_ids).values_list('numero', flat=True).order_by('numero')
    )
    cantidad = len(asientos_ids)

    asientos_con_datos = []
    for asiento_id in asientos_ids:
        asiento = Asiento.objects.filter(id=asiento_id).first()
        if asiento:
            asientos_con_datos.append({
                'id': asiento.id,
                'numero': asiento.numero,
                'lado': asiento.get_lado_display() if hasattr(asiento, 'get_lado_display') else '',
            })

    precio_unitario = tarifa.monto_usd + valor_seguro
    total_usd = precio_unitario * cantidad
    total_bs = (total_usd * tasa_bcv).quantize(Decimal('0.01')) if tasa_bcv else 0

    pisteros = Pistero.objects.filter(oficina=empleado.oficina, activo=True).order_by('nombre')
    
    # ⭐ Idempotencia: token de un solo uso
    if request.method == 'POST':
        idem_post = (request.POST.get('idempotency_key') or '').strip()
        idem_sesion = request.session.get('taquilla_cobro_idem_key')
        if not idem_post or idem_post != idem_sesion:
            tx_previa_id = request.session.get('ultima_tx_taquilla_id')
            if tx_previa_id:
                return redirect('core:taquilla_confirmacion', transaccion_id=tx_previa_id)
            messages.warning(request, "Esta orden de cobro ya fue procesada o expiró.")
            return redirect('core:taquilla_inicio')
        # Consumir la clave antes de confirmar
        request.session.pop('taquilla_cobro_idem_key', None)

    if request.method == 'POST':
        asientos_ids = request.POST.getlist('asientos[]')
        pagos_json = request.POST.get('pagos_json', '[]')

        if not asientos_ids:
            messages.error(request, "No hay asientos seleccionados.")
            return redirect('core:taquilla_mapa', viaje_id=viaje.id)

        boletos_creados = []
        total_venta_usd = Decimal('0.00')
        total_venta_bs = Decimal('0.00')
        tasa_dec = Decimal(str(tasa_bcv)) if tasa_bcv else Decimal('0.00')
        tarifa_orig = Decimal(str(tarifa.monto_usd))
        seguro_orig = Decimal(str(valor_seguro))
        max_pct = Decimal(str(max_descuento_manual))

        pistero_id = request.POST.get('pistero_id')
        pistero = Pistero.objects.filter(id=pistero_id, oficina=empleado.oficina).first() if pistero_id else None

        url_reintento = (
            f"/taquilla/viaje/{viaje.id}/cobrar/?destino={destino_id}&origen={origen_id}&"
            + "&".join([f"asientos[]={aid}" for aid in asientos_ids])
        )

        for asiento_id in asientos_ids:
            cedula = request.POST.get(f'cedula_{asiento_id}')
            nombre = request.POST.get(f'nombre_{asiento_id}')
            telefono = request.POST.get(f'telefono_{asiento_id}', '')
            tipo = request.POST.get(f'tipo_pasajero_{asiento_id}', 'normal')

            if not cedula or not nombre:
                messages.error(request, f"Faltan datos para el asiento {asiento_id}.")
                return redirect(url_reintento)

            if tipo == 'cortesia':
                precio_base_tipo = Decimal('0.00')
                seguro_final = seguro_orig if cobrar_seguro_cortesia else Decimal('0.00')
                desc_tipo_usd = tarifa_orig
            elif tipo in ['tercera_edad', 'discapacitado']:
                precio_base_tipo = (
                    tarifa_orig * (Decimal('1') - (Decimal(str(descuento_preferencial)) / Decimal('100')))
                ).quantize(Decimal('0.01'))
                seguro_final = seguro_orig
                desc_tipo_usd = tarifa_orig - precio_base_tipo
            else:
                precio_base_tipo = tarifa_orig
                seguro_final = seguro_orig
                desc_tipo_usd = Decimal('0.00')

            moneda_desc = request.POST.get(f'moneda_descuento_{asiento_id}', 'usd')
            desc_raw = request.POST.get(f'descuento_valor_{asiento_id}', '').strip()
            motivo_desc = request.POST.get(f'motivo_descuento_{asiento_id}', '').strip()

            desc_manual_usd = Decimal('0.00')
            if desc_raw:
                try:
                    val_dec = Decimal(desc_raw.replace(',', '.'))
                    if val_dec > 0:
                        if moneda_desc == 'bs':
                            if tasa_dec <= 0:
                                messages.error(request, "No hay tasa BCV configurada para aplicar descuento en Bs.")
                                return redirect(url_reintento)
                            desc_manual_usd = (val_dec / tasa_dec).quantize(Decimal('0.01'))
                        else:
                            desc_manual_usd = val_dec.quantize(Decimal('0.01'))
                except Exception:
                    messages.error(request, "El monto del descuento manual no es válido.")
                    return redirect(url_reintento)

            max_desc_permitido = (precio_base_tipo * (max_pct / Decimal('100'))).quantize(Decimal('0.01'))
            if desc_manual_usd > max_desc_permitido:
                messages.error(
                    request,
                    f"El descuento manual (${desc_manual_usd:.2f}) excede el máximo permitido "
                    f"({max_pct:.0f}% = ${max_desc_permitido:.2f})."
                )
                return redirect(url_reintento)

            if tipo in ['tercera_edad', 'discapacitado', 'cortesia']:
                comision_pistero_boleto = Decimal('0.00')
            else:
                comision_pistero_boleto = Decimal(str(pistero.comision_usd)) if pistero else Decimal('0.00')

            if tipo in ['tercera_edad', 'discapacitado']:
                valor_a_mostrar = precio_base_tipo
            elif tipo == 'cortesia':
                valor_a_mostrar = Decimal('0.00')
            else:
                valor_a_mostrar = max(Decimal('0.00'), tarifa_orig - comision_pistero_boleto)

            monto_tarifa_neta = max(Decimal('0.00'), valor_a_mostrar - desc_manual_usd).quantize(Decimal('0.01'))

            total_unitario = max(
                Decimal('0.00'),
                valor_a_mostrar + seguro_final + comision_pistero_boleto - desc_manual_usd
            ).quantize(Decimal('0.01'))

            descuento_total_usd = desc_tipo_usd + desc_manual_usd
            pct_total = (
                ((descuento_total_usd / tarifa_orig) * Decimal('100')).quantize(Decimal('0.01'))
                if tarifa_orig > 0 else Decimal('0.00')
            )

            total_venta_usd += total_unitario
            total_venta_bs += (total_unitario * tasa_dec).quantize(Decimal('0.01')) if tasa_dec > 0 else Decimal('0.00')

            obs_boleto = ''
            if desc_manual_usd > 0:
                desc_bs_txt = (desc_manual_usd * tasa_dec).quantize(Decimal('0.01')) if tasa_dec > 0 else Decimal('0.00')
                obs_boleto = f"Desc. manual: -${desc_manual_usd:.2f} (Bs. {desc_bs_txt:,.2f})"
                if motivo_desc:
                    obs_boleto += f" - {motivo_desc}"

            boletos_creados.append({
                'asiento_id': asiento_id,
                'cedula': cedula,
                'nombre': nombre,
                'telefono': telefono,
                'tipo': tipo,
                'precio': monto_tarifa_neta,
                'seguro': seguro_final,
                'total': total_unitario,
                'porcentaje_descuento': min(Decimal('100.00'), pct_total),
                'observacion': obs_boleto[:200],
                'tarifa_original': tarifa_orig,
                'valor_mostrar': valor_a_mostrar,
                'descuento_total_usd': descuento_total_usd,
                'descuento_manual_usd': desc_manual_usd,
                'comision_pistero_usd': comision_pistero_boleto,
            })

        try:
            pagos_lista = json.loads(pagos_json)
        except json.JSONDecodeError:
            pagos_lista = []

        if not pagos_lista:
            messages.error(request, "Debe registrar al menos un pago.")
            return redirect(url_reintento)

        total_pagado = sum(float(p['monto_usd']) for p in pagos_lista)
        if abs(total_pagado - float(total_venta_usd)) > 0.02:
            messages.error(
                request,
                f"El total pagado (${total_pagado:.2f}) no coincide con el total a cobrar (${total_venta_usd:.2f})."
            )
            return redirect(url_reintento)

        a_nombre_empresa = request.POST.get('a_nombre_empresa') == '1'
        empresa_rif = request.POST.get('empresa_rif', '').strip().upper() if a_nombre_empresa else ''
        empresa_nombre = request.POST.get('empresa_nombre', '').strip() if a_nombre_empresa else ''
        total_comision_pistero_usd = sum(
            (b['comision_pistero_usd'] for b in boletos_creados),
            Decimal('0.00')
        )

        try:
            tx_id_para_sms = None
            with transaction.atomic():
                codigo = generar_codigo_transaccion()
                transaccion = Transaccion.objects.create(
                    codigo=codigo,
                    cliente=None,
                    viaje=viaje,
                    cantidad_boletos=len(boletos_creados),
                    monto_total_usd=total_venta_usd,
                    monto_total_bs=total_venta_bs,
                    tasa_bcv=tasa_bcv,
                    estado='confirmada',
                    fecha_confirmacion=timezone.now(),
                    vendido_por=request.user,
                    oficina_venta=empleado.oficina,
                    oficina_destino=parada_destino.oficina,
                    dispositivo_venta='Taquilla',
                    pistero=pistero if total_comision_pistero_usd > 0 else None,
                    comision_pistero_usd=total_comision_pistero_usd,
                    a_nombre_empresa=a_nombre_empresa,
                    empresa_rif=empresa_rif,
                    empresa_nombre=empresa_nombre,
                )
                tx_id_para_sms = transaccion.id

                for p in pagos_lista:
                    Pago.objects.create(
                        transaccion=transaccion,
                        metodo=p['metodo'],
                        monto_usd=Decimal(p['monto_usd']),
                        monto_bs=Decimal(p['monto_bs']),
                        tasa_bcv=tasa_bcv,
                        referencia=p.get('referencia', ''),
                        estado='confirmado',
                        confirmado_por=request.user,
                        fecha_confirmacion=timezone.now(),
                    )

                for b in boletos_creados:
                    asiento = Asiento.objects.select_for_update().get(id=b['asiento_id'], viaje=viaje)
                    
                    # ⭐ Verificar que no exista ya un Boleto activo para ese viaje y asiento
                    ya_emitido = Boleto.objects.filter(
                        viaje=viaje,
                        asiento=asiento,
                        estado__in=['pendiente_verificacion', 'vendido', 'usado', 'liquidado'],
                    ).exists()
                    if ya_emitido:
                        raise ValueError(f"El asiento {asiento.numero} ya tiene un boleto activo.")
                    
                    if asiento.estado not in ['disponible', 'reservado'] or (
                        asiento.estado == 'reservado' and asiento.reservado_por and asiento.reservado_por != request.user
                    ):
                        raise ValueError(f"El asiento {asiento.numero} ya fue ocupado por otro usuario.")
                    asiento.estado = 'vendido'
                    asiento.reservado_hasta = None
                    asiento.reservado_por = None
                    asiento.save()

                    Boleto.objects.create(
                        transaccion=transaccion,
                        viaje=viaje,
                        asiento=asiento,
                        orden_origen=parada_origen.orden,
                        orden_destino=parada_destino.orden,
                        pasajero_cedula=b['cedula'],
                        pasajero_nombre=b['nombre'],
                        pasajero_telefono=b['telefono'],
                        tipo_pasajero=b['tipo'],
                        porcentaje_descuento=b['porcentaje_descuento'],
                        monto_tarifa_usd=b['precio'],
                        monto_seguro_usd=b['seguro'],
                        monto_descuento_usd=b['descuento_manual_usd'],
                        monto_total_usd=b['total'],
                        tarifa_original_usd=b['valor_mostrar'],
                        comision_pistero_usd=b['comision_pistero_usd'],
                        tasa_bcv=tasa_dec,
                        monto_total_bs=(b['total'] * tasa_dec).quantize(Decimal('0.01')) if tasa_dec else 0,
                        codigo_qr=generar_codigo_qr(),
                        estado='vendido',
                        vendido_por=request.user,
                        numero_boleto=generar_numero_boleto(
                            empleado.oficina,
                            es_continuo=obtener_parametro('179', default=False)
                        ),
                        observacion=b['observacion'],
                    )

                    cedula_limpia = (b['cedula'] or '').strip().upper()
                    nombre_limpio = (b['nombre'] or '').strip()
                    telefono_limpio = (b['telefono'] or '').strip()

                    if cedula_limpia:
                        cliente_existente = (
                            Cliente.objects.select_related('user')
                            .filter(cedula__iexact=cedula_limpia)
                            .first()
                        )
                        if cliente_existente:
                            if telefono_limpio and cliente_existente.telefono != telefono_limpio:
                                cliente_existente.telefono = telefono_limpio
                                cliente_existente.save(update_fields=['telefono'])

                            if nombre_limpio and cliente_existente.user:
                                partes_nombre = nombre_limpio.split(None, 1)
                                nuevo_first = partes_nombre[0][:150]
                                nuevo_last = (partes_nombre[1] if len(partes_nombre) > 1 else '')[:150]
                                if (
                                    cliente_existente.user.first_name != nuevo_first
                                    or cliente_existente.user.last_name != nuevo_last
                                ):
                                    cliente_existente.user.first_name = nuevo_first
                                    cliente_existente.user.last_name = nuevo_last
                                    cliente_existente.user.save(update_fields=['first_name', 'last_name'])

                minutos_auto = int(obtener_parametro('202', default=15))
                ahora = timezone.localtime(timezone.now())
                fecha_hora_viaje = timezone.make_aware(datetime.combine(viaje.fecha, viaje.hora))
                minutos_para_salida = (fecha_hora_viaje - ahora).total_seconds() / 60

                if 0 <= minutos_para_salida <= minutos_auto:
                    for boleto_creado in transaccion.boletos.all():
                        boleto_creado.estado = 'usado'
                        boleto_creado.fecha_chequeo = timezone.now()
                        boleto_creado.chequeado_por = request.user
                        nota_auto = f"Auto-chequeado al vender (faltan {int(minutos_para_salida)} min)."
                        boleto_creado.observacion = (
                            f"{boleto_creado.observacion} | {nota_auto}" if boleto_creado.observacion else nota_auto
                        )[:200]
                        boleto_creado.save()

                        asiento_creado = boleto_creado.asiento
                        asiento_creado.estado = 'usado'
                        asiento_creado.save()

                        MovimientoAsiento.objects.create(
                            asiento=boleto_creado.asiento,
                            tipo='chequeo',
                            estado_anterior='vendido',
                            estado_nuevo='usado',
                            usuario=request.user,
                            motivo=f'Auto-chequeo al vender. Boleto: {boleto_creado.numero_boleto}',
                            boleto_relacionado=boleto_creado,
                        )

                transaction.on_commit(lambda tx_id=tx_id_para_sms: enviar_sms_compra(tx_id))
                request.session['ultima_tx_taquilla_id'] = transaccion.id
			
            request.session.pop('reserva_inicio', None)
            messages.success(request, f"¡Venta exitosa! Código: {codigo}")
            return redirect('core:taquilla_confirmacion', transaccion_id=transaccion.id)

        except Exception as e:
          request.session['taquilla_cobro_idem_key'] = idem_post
          messages.error(request, f"Error al procesar la venta: {str(e)}")
          return redirect('core:taquilla_mapa', viaje_id=viaje.id)
            
            
    # ⭐ Generar idempotency_key en el GET (si no existe)
    idem_key = request.session.get('taquilla_cobro_idem_key')
    if not idem_key:
        idem_key = uuid.uuid4().hex
        request.session['taquilla_cobro_idem_key'] = idem_key

    return render(request, 'taquilla/cobrar.html', {
        'empleado': empleado,
        'viaje': viaje,
        'parada_origen': parada_origen,
        'parada_destino': parada_destino,
        'idempotency_key': idem_key,
        'tarifa': tarifa,
        'tasa_bcv': tasa_bcv,
        'valor_seguro': valor_seguro,
        'destino_id': destino_id,
        'origen_id': origen_id,
        'asientos_seleccionados': asientos_seleccionados,
        'asientos_ids': asientos_ids,
        'asientos_con_datos': asientos_con_datos,
        'total_usd': total_usd,
        'total_bs': total_bs,
        'intervalo_renovacion': intervalo_renovacion,
        'descuento_preferencial': descuento_preferencial,
        'cobrar_seguro_cortesia': cobrar_seguro_cortesia,
        'max_descuento_manual': max_descuento_manual,
        'expiracion_iso': expiracion_iso,
        'segundos_restantes': segundos_restantes,
        'minutos_reserva': minutos_reserva,
        'pisteros': pisteros,
        'origen_nombre': parada_origen.oficina.nombre if parada_origen else '',
        'destino_nombre': parada_destino.oficina.nombre if parada_destino else '',
    })

@never_cache
@login_required
@empleado_requerido()
def taquilla_confirmacion(request, transaccion_id):
    try:
        empleado = request.user.usuarioempresa
    except UsuarioEmpresa.DoesNotExist:
        messages.error(request, "No tiene permisos para acceder a la taquilla.")
        return redirect('core:inicio')

    transaccion = get_object_or_404(Transaccion, id=transaccion_id)
    boletos = transaccion.boletos.all().order_by('asiento__numero')
    pagos = transaccion.pagos.all()

    for boleto in boletos:
        boleto.imagen_qr = generar_imagen_qr_base64(boleto.codigo_qr)

        if boleto.orden_origen:
            parada_origen = transaccion.viaje.ruta.paradas.filter(orden=boleto.orden_origen).first()
            boleto.origen_nombre = parada_origen.oficina.nombre if parada_origen else transaccion.viaje.ruta.origen.nombre
        else:
            boleto.origen_nombre = transaccion.viaje.ruta.origen.nombre

        if boleto.orden_destino:
            parada_destino = transaccion.viaje.ruta.paradas.filter(orden=boleto.orden_destino).first()
            boleto.destino_nombre = parada_destino.oficina.nombre if parada_destino else 'Sin destino'
        else:
            boleto.destino_nombre = 'Sin destino'

    logo_url = _resolver_url_logo('154', '150')
    rif_empresa = str(obtener_parametro('2', default='') or '').strip()

    # Evita que se vuelva a auto-imprimir si se recarga taquilla_confirmacion
    clave_sesion = f"boleto_auto_impreso_{transaccion.id}"
    auto_imprimir = not request.session.get(clave_sesion, False)
    if auto_imprimir:
        request.session[clave_sesion] = True
    
    dominio_web_empresa = str(obtener_parametro('6', default='') or '').strip()
    
    return render(request, 'taquilla/confirmacion.html', {
        'transaccion': transaccion,
        'boletos': boletos,
        'pagos': pagos,
        'empleado': empleado,
        'fecha_venta': transaccion.fecha_creacion,
        'formato_impresion': obtener_parametro('176', default=1),
        'logo_empresa_url': logo_url,
        'rif_empresa': rif_empresa,
        'auto_imprimir': auto_imprimir,
        'es_reimpresion': False,
        'dominio_web_empresa': dominio_web_empresa,
    })


@login_required
def taquilla_buscar_pasajero(request):
    cedula_raw = request.GET.get('cedula', '').strip()
    if not cedula_raw:
        return JsonResponse({'encontrado': False})
    
    cedula_numeros = ''.join(filter(str.isdigit, cedula_raw))
    if len(cedula_numeros) < 5:
        return JsonResponse({'encontrado': False})

    cliente = Cliente.objects.filter(cedula__icontains=cedula_numeros).first()
    if cliente:
        return JsonResponse({
            'encontrado': True,
            'nombre': cliente.user.get_full_name() or cliente.user.username,
            'telefono': cliente.telefono
        })

    boleto_historico = Boleto.objects.filter(pasajero_cedula__icontains=cedula_numeros).order_by('-fecha_venta').first()
    if boleto_historico:
        return JsonResponse({
            'encontrado': True,
            'nombre': boleto_historico.pasajero_nombre,
            'telefono': boleto_historico.pasajero_telefono
        })

    return JsonResponse({'encontrado': False})
    
def registro_usuario(request):
    if request.user.is_authenticated:
        return redirect('core:inicio')

    if request.method == 'POST':
        form = RegistroForm(request.POST)
        if form.is_valid():
            data = form.cleaned_data
            minutos_expiracion = int(obtener_parametro('188', default=1))
            codigo = str(random.randint(100000, 999999))

            try:
                with transaction.atomic():
                    user = User.objects.create_user(
                        username=data['username'],
                        email=data['email'],
                        password=data['password1'],
                        first_name=data.get('first_name', ''),
                        last_name=data.get('last_name', '')
                    )

                    Cliente.objects.create(
                        user=user,
                        cedula=data['cedula'],
                        telefono=data['telefono'],
                        whatsapp=data.get('whatsapp', ''),
                        codigo_verificacion=codigo,
                        fecha_expiracion_codigo=timezone.now() + timedelta(minutes=minutos_expiracion),
                        email_verificado=False,
                        acepto_terminos=True,
                        fecha_aceptacion_terminos=timezone.now(),
                    )

                    html_content = render_to_string('email_verificacion.html', {
                        'user': user,
                        'codigo': codigo,
                        'first_name': _nombre_saludo_usuario(user),
                        'mostrar_logo': obtener_ruta_archivo_logo() is not None,
                        'nombre_empresa': obtener_parametro('1', default='Viba-Web'),
                    })

                    enviar_correo_con_logo(
                        subject="Verifica tu cuenta - Viba-Web",
                        message=f"Tu código de verificación es: {codigo}",
                        html_content=html_content,
                        recipient_list=[user.email],
                        from_email=obtener_remitente_correo(),
                    )

                request.session['verificacion_user_id'] = user.id
                messages.success(
                    request,
                    f"¡Registro exitoso, {user.first_name}! Te hemos enviado un código de verificación a tu correo: {user.email}. Revisa tu bandeja de entrada y la carpeta de spam."
                )
                return redirect('core:verificar_email')

            except Exception as e:
                print(f"Error en registro_usuario al enviar correo: {repr(e)}")
                messages.error(
                    request,
                    "No pudimos completar el registro porque falló el envío del correo de verificación. Intenta nuevamente en unos minutos."
                )
                return render(request, 'registro.html', {'form': form})
    else:
        form = RegistroForm()

    return render(request, 'registro.html', {'form': form})
    
@require_POST
@login_required
def reservar_temporal(request):
    viaje_id = request.POST.get('viaje_id')
    asiento_id = request.POST.get('asiento_id')

    if not viaje_id or not asiento_id:
        return JsonResponse({'ok': False, 'error': 'Faltan datos.'}, status=400)

    cliente = getattr(request.user, 'cliente', None)
    empleado = getattr(request.user, 'usuarioempresa', None)

    if not cliente and not empleado:
        return JsonResponse({'ok': False, 'error': 'Usuario no autorizado.'}, status=400)

    # ⭐ Leer origen/destino según el tipo de usuario
    if empleado:
        max_puestos = int(obtener_parametro('203', default=60))
        minutos = float(obtener_parametro('171', default=5))
        origen_id = (
            request.POST.get('origen_id')
            or request.POST.get('origen')
            or getattr(empleado.oficina, 'id', None)
        )
        destino_id = (
            request.POST.get('destino_id')
            or request.POST.get('destino')
            or request.session.get(f'taquilla_destino_{viaje_id}')
        )
    else:
        max_puestos = int(obtener_parametro('103', default=5))
        minutos = float(obtener_parametro('101', default=10))
        origen_id = (
            request.POST.get('origen_id')
            or request.POST.get('origen')
            or request.session.get('busqueda_origen_id')
        )
        destino_id = (
            request.POST.get('destino_id')
            or request.POST.get('destino')
            or request.session.get('busqueda_destino_id')
        )

    vence = timezone.now() + timedelta(minutes=minutos)

    try:
        with transaction.atomic():
            viaje = Viaje.objects.select_related('ruta').filter(id=viaje_id).first()
            if not viaje:
                return JsonResponse({'ok': False, 'error': 'El viaje no existe.'}, status=404)

            asiento = Asiento.objects.select_for_update().get(id=asiento_id, viaje_id=viaje_id)

            if asiento.tipo != 'asiento':
                return JsonResponse({'ok': False, 'error': 'Esta posición no es un asiento.'}, status=400)

            if asiento.estado == 'bloqueado':
                return JsonResponse({'ok': False, 'error': 'El asiento está bloqueado.'})

            if asiento.estado == 'reservado' and asiento.reservado_por_id == request.user.id:
                asiento.reservado_hasta = vence
                asiento.save(update_fields=['reservado_hasta'])
                return JsonResponse({'ok': True, 'vence': vence.isoformat()})

            asientos_actuales = Asiento.objects.filter(
                viaje_id=viaje_id,
                estado='reservado',
                reservado_por=request.user,
                reservado_hasta__gt=timezone.now(),
            ).count()

            if asientos_actuales >= max_puestos:
                return JsonResponse({
                    'ok': False,
                    'error': f'Ya tienes {asientos_actuales} asientos reservados. El máximo es {max_puestos}.',
                }, status=400)

            orden_origen, orden_destino = None, None
            if origen_id and destino_id:
                try:
                    orden_origen, orden_destino = obtener_ordenes_tramo(
                        viaje, int(origen_id), int(destino_id)
                    )
                except (TypeError, ValueError):
                    orden_origen, orden_destino = None, None

            if orden_origen is None or orden_destino is None:
                return JsonResponse({
                    'ok': False,
                    'error': 'No se pudo identificar el tramo (origen/destino). Vuelve a buscar el viaje e inténtalo de nuevo.',
                }, status=400)

            if orden_origen >= orden_destino:
                return JsonResponse({
                    'ok': False,
                    'error': 'El sentido del tramo no coincide con la ruta de este viaje.',
                }, status=400)

            if asiento.estado != 'disponible' or not asiento_esta_disponible_en_tramo(
                asiento.id, viaje.id, orden_origen, orden_destino
            ):
                return JsonResponse({
                    'ok': False,
                    'error': 'El asiento ya no está disponible para este tramo.',
                }, status=409)

            asiento.estado = 'reservado'
            asiento.reservado_hasta = vence
            asiento.reservado_por = request.user
            asiento.save(update_fields=['estado', 'reservado_hasta', 'reservado_por'])

            asientos_sesion = request.session.get('asientos_seleccionados', [])
            if asiento.id not in asientos_sesion:
                asientos_sesion.append(asiento.id)
                request.session['asientos_seleccionados'] = asientos_sesion

        return JsonResponse({'ok': True, 'vence': vence.isoformat()})

    except Asiento.DoesNotExist:
        return JsonResponse({'ok': False, 'error': 'Asiento no encontrado.'}, status=404)
    except Exception as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=500)

@require_POST
@login_required
def renovar_reserva(request):
    viaje_id = request.POST.get('viaje_id')
    asientos_ids = request.POST.getlist('asientos[]')
    
    if not viaje_id or not asientos_ids:
        return JsonResponse({'ok': False, 'error': 'Faltan datos.'}, status=400)
    
    cliente = getattr(request.user, 'cliente', None)
    empleado = getattr(request.user, 'usuarioempresa', None)
    
    if not cliente and not empleado:
        return JsonResponse({'ok': False, 'error': 'Usuario no autorizado.'}, status=400)
    
    if empleado:
        minutos = int(obtener_parametro('171', default=5))
    else:
        minutos = int(obtener_parametro('101', default=10))
    
    vence = timezone.now() + timedelta(minutes=minutos)
    
    try:
        with transaction.atomic():
            Asiento.objects.select_for_update().filter(
                id__in=asientos_ids, viaje_id=viaje_id, estado='reservado', reservado_por=request.user
            ).update(reservado_hasta=vence)
        
        return JsonResponse({'ok': True, 'vence': vence.isoformat()})
    
    except Exception as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=500)
        
@require_POST
def heartbeat(request):
    if request.user.is_authenticated:
        SesionActiva.objects.filter(user=request.user).update(
            ultima_actividad=timezone.now()
        )
        return JsonResponse({'ok': True})
    return JsonResponse({'ok': False}, status=401)
        
def buscar_viajes(request):
    # ⭐ Chequeo del Parámetro 125 (compras web permitidas)
    compras_web_permitidas, mensaje_bloqueo_web = _estado_compras_web()

    origen_id = request.GET.get('origen')
    destino_id = request.GET.get('destino')
    fecha_str = request.GET.get('fecha')

    if not (origen_id and destino_id and fecha_str):
        return render(request, 'buscar_viajes.html', {
            'viajes_con_info': [],
            'oficinas': Oficina.objects.filter(activa=True).order_by('nombre'),
            'compras_web_permitidas': compras_web_permitidas,
            'mensaje_bloqueo_web': mensaje_bloqueo_web,
        })

    try:
        origen_id = int(origen_id)
        destino_id = int(destino_id)
    except ValueError:
        return render(request, 'buscar_viajes.html', {
            'viajes_con_info': [],
            'oficinas': Oficina.objects.filter(activa=True).order_by('nombre'),
            'compras_web_permitidas': compras_web_permitidas,
            'mensaje_bloqueo_web': mensaje_bloqueo_web,
        })

    oficina_origen = Oficina.objects.filter(id=origen_id).first()
    oficina_destino = Oficina.objects.filter(id=destino_id).first()

    if not oficina_origen or not oficina_destino:
        return render(request, 'buscar_viajes.html', {
            'viajes_con_info': [],
            'oficinas': Oficina.objects.filter(activa=True).order_by('nombre'),
            'compras_web_permitidas': compras_web_permitidas,
            'mensaje_bloqueo_web': mensaje_bloqueo_web,
        })

    viajes_base = Viaje.objects.filter(
        estado='programado',
        cerrado_venta=False,
        ruta__activa=True
    ).select_related('ruta', 'bus').prefetch_related('ruta__paradas__oficina')

    viajes_validos = []
    for viaje in viajes_base:
        paradas = list(viaje.ruta.paradas.all())  # ✅ usa el prefetch
        parada_origen = next((p for p in paradas if p.oficina_id == oficina_origen.id), None)
        parada_destino = next((p for p in paradas if p.oficina_id == oficina_destino.id), None)

        if parada_origen and parada_destino and parada_origen.orden < parada_destino.orden:
            viajes_validos.append(viaje)

    fecha = None
    tarifa = None
    viajes_finales = []

    try:
        fecha = datetime.strptime(fecha_str, '%Y-%m-%d').date()
        hoy = timezone.localdate()

        if fecha >= hoy:
            for viaje in viajes_validos:
                if viaje.fecha == fecha:
                    if fecha == hoy:
                        minutos_bloqueo = int(obtener_parametro('184', default=60))
                        ahora_local = timezone.localtime(timezone.now())
                        hora_actual = ahora_local.time()
                        dt_actual = datetime.combine(hoy, hora_actual) + timedelta(minutes=minutos_bloqueo)
                        hora_limite = dt_actual.time()
                        if viaje.hora > hora_limite:
                            viajes_finales.append(viaje)
                    else:
                        viajes_finales.append(viaje)
    except ValueError:
        viajes_finales = []

    if oficina_origen and oficina_destino:
        tarifa = Tarifa.objects.filter(origen=oficina_origen, destino=oficina_destino, activa=True).first()

    if oficina_origen:
        request.session['busqueda_origen_id'] = oficina_origen.id
    if oficina_destino:
        request.session['busqueda_destino_id'] = oficina_destino.id

    for viaje in viajes_finales:
        liberar_reservas_vencidas(viaje=viaje)

    viajes_con_info = []
    tasa_bcv = obtener_parametro('107', default=0)

    for viaje in viajes_finales:
        disponibles = viaje.asientos.filter(estado='disponible').count()
        precio_usd = tarifa.monto_usd if tarifa else 0
        precio_bs_num = (precio_usd * tasa_bcv) if tasa_bcv else 0
        precio_bs_formateado = f"{precio_bs_num:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

        viajes_con_info.append({
            'viaje': viaje,
            'disponibles': disponibles,
            'tarifa': tarifa,
            'precio_usd': precio_usd,
            'precio_bs': precio_bs_formateado,
        })

    return render(request, 'buscar_viajes.html', {
        'viajes_con_info': viajes_con_info,
        'oficina_origen': oficina_origen,
        'oficina_destino': oficina_destino,
        'fecha': fecha,
        'tarifa': tarifa,
        'oficinas': Oficina.objects.filter(activa=True).order_by('nombre'),
        'compras_web_permitidas': compras_web_permitidas,
        'mensaje_bloqueo_web': mensaje_bloqueo_web,
    })
    
@require_POST
def solicitar_desbloqueo_login(request):
    username = request.POST.get('username')
    user = User.objects.filter(username=username).first() or User.objects.filter(email=username).first()

    if not user:
        messages.error(request, "Usuario no encontrado.")
        return redirect('core:login')

    cliente = getattr(user, 'cliente', None)
    if not cliente:
        messages.error(request, "Esta cuenta no es de tipo cliente.")
        return redirect('core:login')

    codigo = str(random.randint(100000, 999999))
    nombre_empresa = obtener_parametro('1', default='Viba-Web')
    tiene_logo = obtener_ruta_archivo_logo() is not None

    bloque_logo = (
        f'<div style="text-align: center; margin-bottom: 20px;">'
        f'<img src="cid:logo_empresa" alt="{nombre_empresa}" style="max-height: 80px; max-width: 100%;">'
        f'</div>'
    ) if tiene_logo else ''

    html_content = f"""
    <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #e0e0e0; border-radius: 8px;">
        {bloque_logo}

        <h2 style="color: #003366; text-align: center;">Viba-Web - Seguridad</h2>
        <p>Hola <strong>{_nombre_saludo_usuario(user)}</strong>,</p>
        <p>Has solicitado desbloquear tu sesión activa y liberar tus asientos pendientes.</p>
        <p>Tu código de verificación es:</p>
        <div style="text-align: center; margin: 30px 0;">
            <span style="font-size: 36px; font-weight: bold; color: #dc3545; background-color: #f4f6f8; padding: 12px 24px; border-radius: 6px; letter-spacing: 6px; border: 1px dashed #dc3545;">
                {codigo}
            </span>
        </div>
        <p>Este código expirará en <strong>15 minutos</strong>.</p>
        <hr style="border: none; border-top: 1px solid #eee; margin: 20px 0;">
        <p style="color: #666; font-size: 12px; text-align: center;">Si no solicitaste este cambio, puedes ignorar este mensaje.<br>Viba-Web</p>
    </div>
    """

    try:
        with transaction.atomic():
            cliente.codigo_verificacion = codigo
            cliente.fecha_expiracion_codigo = timezone.now() + timedelta(minutes=15)
            cliente.save()

            enviar_correo_con_logo(
                subject='Código de desbloqueo de sesión - Viba-Web',
                message=f'Hola {_nombre_saludo_usuario(user)},\n\nHas solicitado desbloquear tu sesión activa en Viba-Web.\nTu código de verificación es: {codigo}\n\nEste código expirará en 15 minutos.',
                html_content=html_content,
                recipient_list=[user.email],
                from_email=obtener_remitente_correo(),
            )

        request.session['usuario_desbloqueo_id'] = user.id
        messages.success(request, "Te hemos enviado un código de desbloqueo a tu correo electrónico.")
        return redirect('core:confirmar_desbloqueo')
    except Exception as e:
        print(f"Error en solicitar_desbloqueo_login: {repr(e)}")
        messages.error(request, "No pudimos enviar el correo de desbloqueo. Intente nuevamente.")
        return redirect('core:login')
    
def verificar_email(request):
    user_id = request.session.get('verificacion_user_id')
    if not user_id:
        messages.error(request, "No hay ningún proceso de verificación pendiente.")
        return redirect('core:login')
        
    user = get_object_or_404(User, id=user_id)
    cliente = getattr(user, 'cliente', None)
    
    if not cliente or cliente.email_verificado:
        return redirect('core:inicio')
    
    if request.method == 'POST':
        codigo_ingresado = request.POST.get('codigo', '').strip()
        
        if codigo_ingresado == cliente.codigo_verificacion:
            if timezone.now() > cliente.fecha_expiracion_codigo:
                messages.error(request, "El código ha expirado. Solicita uno nuevo.")
                return render(request, 'verificar_email.html')
            
            cliente.email_verificado = True
            cliente.codigo_verificacion = None
            cliente.fecha_expiracion_codigo = None
            cliente.save()
            
            auth_login(request, user)
            request.session.pop('verificacion_user_id', None)
            
            # ⭐ Chequear si las compras web están permitidas (Parámetros 125 y 126)
            compras_web_permitidas, mensaje_bloqueo_web = _estado_compras_web()
            if not compras_web_permitidas:
                messages.info(request, mensaje_bloqueo_web)
            else:
                messages.success(request, "¡Email verificado exitosamente! Bienvenido a Viba-Web.")
            return redirect('core:inicio')

        else:
            messages.error(request, "El código ingresado no es correcto.")
    
    return render(request, 'verificar_email.html')
    
def confirmar_desbloqueo_view(request):
    user_id = request.session.get('usuario_desbloqueo_id')
    if not user_id:
        messages.warning(request, "Por favor, ingresa tu usuario primero.")
        return redirect('core:login')
        
    user = get_object_or_404(User, id=user_id)
    cliente = getattr(user, 'cliente', None)
    
    if request.method == 'POST':
        codigo_ingresado = request.POST.get('codigo', '').strip()
        
        if codigo_ingresado and codigo_ingresado == cliente.codigo_verificacion:
            if timezone.now() > cliente.fecha_expiracion_codigo:
                messages.error(request, "El código ha expirado. Solicita uno nuevo.")
                return render(request, 'confirmar_desbloqueo.html')
                
            with transaction.atomic():
                SesionActiva.objects.filter(user=user).delete()
                Asiento.objects.filter(
                    estado='reservado',
                    reservado_por=user
                ).update(
                    estado='disponible',
                    reservado_por=None,
                    reservado_hasta=None
                )
                cliente.codigo_verificacion = None
                cliente.fecha_expiracion_codigo = None
                cliente.save()
                
            auth_login(request, user)
            request.session.pop('usuario_desbloqueo_id', None)
            request.session.pop('reserva_inicio', None)
            request.session.pop('asientos_seleccionados', None)
            
            messages.success(request, "¡Sesión desbloqueada y liberada con éxito! Has ingresado limpiamente.")
            return redirect('core:perfil')
        else:
            messages.error(request, "El código ingresado es incorrecto.")
            
    return render(request, 'confirmar_desbloqueo.html', {'user_obj': user})

def cancelar_registro(request):
    user_id = request.session.get('verificacion_user_id')
    if user_id:
        try:
            user = User.objects.get(id=user_id)
            user.delete()
        except User.DoesNotExist:
            pass
        
        del request.session['verificacion_user_id']
        
    messages.info(request, "El registro ha sido cancelado.")
    return redirect('core:inicio')
    
def api_destinos_populares(request):
    origen_id = request.GET.get('origen_id')
    if not origen_id:
        return JsonResponse([], safe=False)

    populares = Boleto.objects.filter(
        viaje__ruta__origen_id=origen_id,
        estado__in=['vendido', 'usado', 'liquidado']
    ).values(
        'viaje__ruta__destinos__id', 
        'viaje__ruta__destinos__nombre'
    ).annotate(
        total=Count('id')
    ).order_by('-total')[:10]

    data = []
    for p in populares:
        if p['viaje__ruta__destinos__id']:
            data.append({
                'id': p['viaje__ruta__destinos__id'],
                'nombre': p['viaje__ruta__destinos__nombre']
            })

    if not data:
        destinos = Oficina.objects.filter(activa=True).order_by('nombre')
        data = [{'id': d.id, 'nombre': d.nombre} for d in destinos]

    return JsonResponse(data, safe=False)
    
def api_buscar_oficinas(request):
    query = request.GET.get('q', '')
    if len(query) < 2:
        return JsonResponse([], safe=False)
    
    oficinas = Oficina.objects.filter(
        nombre__icontains=query,
        activa=True
    ).order_by('nombre')[:10]
    
    data = [{'id': o.id, 'nombre': o.nombre} for o in oficinas]
    return JsonResponse(data, safe=False)
    
@login_required
def taquilla_buscar_boleto(request):
    if not hasattr(request.user, 'usuarioempresa'):
        return JsonResponse({'ok': False, 'error': 'No autorizado'}, status=403)
        
    query = request.GET.get('q', '').strip()
    if not query:
        return JsonResponse({'ok': False, 'error': 'Ingrese un dato de búsqueda'}, status=400)
        
    filtros = Q(pasajero_cedula__icontains=query) | Q(codigo_qr__icontains=query) | Q(numero_boleto__icontains=query)
    boletos = Boleto.objects.filter(filtros, estado='vendido').select_related('viaje', 'asiento', 'viaje__ruta').order_by('-fecha_venta')[:10]
    
    resultados = [{
        'id': b.id,
        'cedula': b.pasajero_cedula,
        'nombre': b.pasajero_nombre,
        'asiento_numero': b.asiento.numero,
        'asiento_id': b.asiento.id,
        'viaje_id': b.viaje_id,
        'viaje_ruta': b.viaje.ruta.nombre,
        'viaje_hora': b.viaje.hora.strftime('%I:%M %p'),
    } for b in boletos]
        
    return JsonResponse({'ok': True, 'resultados': resultados})

@require_POST
@login_required
def taquilla_ejecutar_transferencia(request):
    if not hasattr(request.user, 'usuarioempresa'):
        return JsonResponse({'ok': False, 'error': 'No autorizado'}, status=403)
        
    boleto_id = request.POST.get('boleto_id')
    nuevo_asiento_id = request.POST.get('nuevo_asiento_id')
    
    if not boleto_id or not nuevo_asiento_id:
        return JsonResponse({'ok': False, 'error': 'Faltan datos.'}, status=400)
        
    try:
        with transaction.atomic():
            boleto = Boleto.objects.select_for_update().get(id=boleto_id, estado='vendido')
            asiento_viejo = boleto.asiento
            asiento_nuevo = Asiento.objects.select_for_update().get(id=nuevo_asiento_id)
            
            if asiento_nuevo.estado != 'disponible' and asiento_nuevo.reservado_por != request.user:
                return JsonResponse({'ok': False, 'error': 'El asiento ya fue tomado por otro usuario.'}, status=400)

            asiento_viejo.estado = 'disponible'
            asiento_viejo.save()
            
            asiento_nuevo.estado = 'vendido'
            asiento_nuevo.reservado_por = None
            asiento_nuevo.reservado_hasta = None
            asiento_nuevo.save()
            
            boleto.asiento = asiento_nuevo
            boleto.viaje = asiento_nuevo.viaje
            boleto.save()
            
            MovimientoAsiento.objects.create(
                asiento=asiento_viejo, tipo='transferencia', 
                estado_anterior='vendido', estado_nuevo='disponible', 
                usuario=request.user, motivo=f'Transferido al asiento {asiento_nuevo.numero} (Bus {asiento_nuevo.viaje.id})', boleto_relacionado=boleto
            )
            MovimientoAsiento.objects.create(
                asiento=asiento_nuevo, tipo='transferencia', 
                estado_anterior='disponible', estado_nuevo='vendido', 
                usuario=request.user, motivo=f'Recibido del asiento {asiento_viejo.numero} (Bus {asiento_viejo.viaje.id})', boleto_relacionado=boleto
            )
            
        return JsonResponse({'ok': True, 'mensaje': f'Pasajero movido al asiento {asiento_nuevo.numero} del bus {asiento_nuevo.viaje.hora}.'})
    except Boleto.DoesNotExist:
        return JsonResponse({'ok': False, 'error': 'Boleto no encontrado.'}, status=404)
    except Exception as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=500)

@login_required
@empleado_requerido()
def taquilla_buscar_boleto_reprogramar(request):
    if not hasattr(request.user, 'usuarioempresa'):
        return JsonResponse({'ok': False, 'error': 'No autorizado'}, status=403)
        
    query = request.GET.get('q', '').strip()
    if not query:
        return JsonResponse({'ok': False, 'error': 'Ingrese un dato'}, status=400)
        
    filtros = Q(pasajero_cedula__icontains=query) | Q(codigo_qr__icontains=query) | Q(numero_boleto__icontains=query)
    boletos = Boleto.objects.filter(filtros, estado='vendido').select_related('viaje', 'asiento', 'viaje__ruta').order_by('-fecha_venta')[:10]
    
    resultados = [{
        'id': b.id, 'numero_boleto': b.numero_boleto, 'cedula': b.pasajero_cedula, 'nombre': b.pasajero_nombre,
        'viaje_ruta': b.viaje.ruta.nombre, 'viaje_fecha': b.viaje.fecha.strftime('%d/%m/%Y'),
        'asiento_numero': b.asiento.numero, 'monto_total_usd': float(b.monto_total_usd), 
        'monto_total_bs': float(b.monto_total_bs), 'tasa_bcv': float(b.tasa_bcv),
    } for b in boletos]
    return JsonResponse({'ok': True, 'resultados': resultados})

@login_required
@empleado_requerido()
def taquilla_reprogramar_cobro(request, viaje_id, boleto_id):
    if not hasattr(request.user, 'usuarioempresa'):
        return redirect('core:inicio')

    viaje_nuevo = get_object_or_404(Viaje, id=viaje_id)
    boleto_viejo = get_object_or_404(Boleto, id=boleto_id, estado='vendido')
    
    asiento_id_url = request.GET.get('asiento_id')
    if not asiento_id_url:
        messages.error(request, "Debe seleccionar un asiento en el mapa antes de reprogramar.")
        return redirect('core:taquilla_mapa', viaje_id=viaje_id)
    
    destino_id = request.GET.get('destino')
    origen_id = request.GET.get('origen') or request.user.usuarioempresa.oficina.id
    
    tarifa_nueva = Tarifa.objects.filter(origen_id=origen_id, destino_id=destino_id, activa=True).first()
    if not tarifa_nueva:
        messages.error(request, "No hay tarifa para el nuevo viaje.")
        return redirect('core:taquilla_mapa', viaje_id=viaje_id)

    tasa_bcv_actual = Decimal(str(obtener_parametro('107', default=0)))
    valor_seguro = Decimal(str(obtener_parametro('100', default=0)))
    
    monto_nuevo_usd = tarifa_nueva.monto_usd + valor_seguro
    monto_nuevo_bs = (monto_nuevo_usd * tasa_bcv_actual).quantize(Decimal('0.01'))
    
    diferencia_bs = monto_nuevo_bs - boleto_viejo.monto_total_bs
    
    if tasa_bcv_actual > 0:
        diferencia_usd = (diferencia_bs / tasa_bcv_actual).quantize(Decimal('0.01'))
    else:
        diferencia_usd = Decimal('0.00')

    if diferencia_bs < 0:
        messages.error(request, "El boleto nuevo es más barato en Bolívares. Use la opción de generar crédito.")
        return redirect('core:taquilla_mapa', viaje_id=viaje_id)

    if request.method == 'POST':
        asiento_nuevo_id = request.POST.get('asiento_id')
        pagos_json = request.POST.get('pagos_json', '[]')
        
        try:
            pagos_lista = json.loads(pagos_json)
            
            total_pagado_bs = sum(Decimal(str(p['monto_bs'])) for p in pagos_lista)
            if pagos_lista and abs(total_pagado_bs - diferencia_bs) > Decimal('0.05'):
                messages.warning(request, f"El pago registrado (Bs. {total_pagado_bs}) no coincide con la diferencia (Bs. {diferencia_bs}). Verifique los montos.")
                return redirect(request.path + f"?origen={origen_id}&destino={destino_id}&asiento_id={asiento_nuevo_id}&numero={request.GET.get('numero')}")

            with transaction.atomic():
                asiento_nuevo = Asiento.objects.select_for_update().get(id=asiento_nuevo_id)
                boleto_viejo.estado = 'reprogramado'
                boleto_viejo.save()
                asiento_viejo = boleto_viejo.asiento
                asiento_viejo.estado = 'disponible'
                asiento_viejo.save()
                
                asiento_nuevo.estado = 'vendido'
                asiento_nuevo.save()
                
                codigo_tx = generar_codigo_transaccion()
                transaccion = Transaccion.objects.create(
                    codigo=codigo_tx, cliente=None, viaje=viaje_nuevo, cantidad_boletos=1,
                    monto_total_usd=monto_nuevo_usd, monto_total_bs=monto_nuevo_bs, tasa_bcv=tasa_bcv_actual,
                    estado='confirmada', fecha_confirmacion=timezone.now(),
                    vendido_por=request.user, oficina_venta=request.user.usuarioempresa.oficina,
                    dispositivo_venta='Taquilla (Reprogramación)',
                    observacion=f"Reprogramación del boleto {boleto_viejo.numero_boleto}"
                )
                
                Pago.objects.create(
                    transaccion=transaccion, metodo='reprogramacion',
                    monto_usd=boleto_viejo.monto_total_usd, monto_bs=boleto_viejo.monto_total_bs,
                    tasa_bcv=boleto_viejo.tasa_bcv, referencia=f"Boleto Nro: {boleto_viejo.numero_boleto}",
                    estado='confirmado', confirmado_por=request.user, fecha_confirmacion=timezone.now(),
                    observacion=f"Abono por reprogramación del boleto {boleto_viejo.numero_boleto}"
                )
                
                for p in pagos_lista:
                    Pago.objects.create(
                        transaccion=transaccion, metodo=p['metodo'], monto_usd=Decimal(p['monto_usd']),
                        monto_bs=Decimal(p['monto_bs']), tasa_bcv=tasa_bcv_actual, referencia=p.get('referencia', ''),
                        estado='confirmado', confirmado_por=request.user, fecha_confirmacion=timezone.now()
                    )

                Boleto.objects.create(
                    transaccion=transaccion, viaje=viaje_nuevo, asiento=asiento_nuevo,
                    pasajero_cedula=boleto_viejo.pasajero_cedula,
                    pasajero_nombre=boleto_viejo.pasajero_nombre,
                    pasajero_telefono=boleto_viejo.pasajero_telefono,
                    tipo_pasajero=boleto_viejo.tipo_pasajero,
                    monto_tarifa_usd=tarifa_nueva.monto_usd,
                    monto_seguro_usd=valor_seguro,
                    monto_total_usd=monto_nuevo_usd, tasa_bcv=tasa_bcv_actual,
                    monto_total_bs=monto_nuevo_bs,
                    codigo_qr=generar_codigo_qr(), estado='vendido', vendido_por=request.user,
                    numero_boleto=generar_numero_boleto(request.user.usuarioempresa.oficina, es_continuo=obtener_parametro('179', default=False)),
                    observacion=f"Generado por reprogramación. Boleto original: {boleto_viejo.numero_boleto}"
                )
                
            messages.success(request, f"Reprogramación exitosa. Nuevo código: {codigo_tx}")
            return redirect('core:taquilla_confirmacion', transaccion_id=transaccion.id)
            
        except Exception as e:
            messages.error(request, f"Error al reprogramar: {str(e)}")

    return render(request, 'taquilla/reprogramar.html', {
        'boleto_viejo': boleto_viejo,
        'viaje_nuevo': viaje_nuevo,
        'tarifa_nueva': tarifa_nueva,
        'tasa_bcv': tasa_bcv_actual,
        'monto_nuevo_usd': monto_nuevo_usd,
        'monto_nuevo_bs': monto_nuevo_bs,
        'diferencia_usd': diferencia_usd,
        'diferencia_bs': diferencia_bs,
        'asiento_id': request.GET.get('asiento_id'),
    })

@require_POST
@login_required
def taquilla_bloquear_asiento_reprogramar(request):
    if not hasattr(request.user, 'usuarioempresa'):
        return JsonResponse({'ok': False, 'error': 'No autorizado'}, status=403)
        
    asiento_id = request.POST.get('asiento_id')
    if not asiento_id:
        return JsonResponse({'ok': False, 'error': 'Falta el asiento.'}, status=400)
        
    try:
        with transaction.atomic():
            asiento = Asiento.objects.select_for_update().get(id=asiento_id)
            
            if asiento.estado == 'reservado' and asiento.reservado_por == request.user:
                return JsonResponse({'ok': True, 'mensaje': 'Asiento ya reservado por usted.'})
            
            if asiento.estado != 'disponible':
                return JsonResponse({'ok': False, 'error': 'El asiento ya fue tomado por otro usuario.'}, status=400)
                
            minutos = int(obtener_parametro('171', default=5))
            vence = timezone.now() + timedelta(minutes=minutos)
            
            asiento.estado = 'reservado'
            asiento.reservado_por = request.user
            asiento.reservado_hasta = vence
            asiento.save()
            
        return JsonResponse({'ok': True, 'vence': vence.isoformat()})
    except Exception as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=500)

@require_POST
@login_required
def taquilla_liberar_asiento_reprogramar(request):
    if not hasattr(request.user, 'usuarioempresa'):
        return JsonResponse({'ok': False, 'error': 'No autorizado'}, status=403)
        
    asiento_id = request.POST.get('asiento_id')
    if not asiento_id:
        return JsonResponse({'ok': False, 'error': 'Falta el asiento.'}, status=400)
        
    try:
        with transaction.atomic():
            asiento = Asiento.objects.select_for_update().filter(
                id=asiento_id, estado='reservado', reservado_por=request.user
            ).first()
            
            if asiento:
                asiento.estado = 'disponible'
                asiento.reservado_por = None
                asiento.reservado_hasta = None
                asiento.save()
                
        return JsonResponse({'ok': True})
    except Exception as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=500)

@login_required
def taquilla_api_asientos_disponibles_bloquear(request):
    if not hasattr(request.user, 'usuarioempresa'):
        return JsonResponse({'ok': False, 'error': 'No autorizado'}, status=403)
        
    viaje_id = request.GET.get('viaje_id')
    if not viaje_id:
        return JsonResponse({'ok': False, 'error': 'Falta viaje_id'}, status=400)
        
    asientos = Asiento.objects.filter(
        viaje_id=viaje_id, estado='disponible', tipo='asiento'
    ).exclude(numero='').order_by('numero')
    
    data = [{
        'asiento_id': a.id,
        'asiento_numero': a.numero,
    } for a in asientos]
    
    return JsonResponse({'ok': True, 'asientos': data})

@require_POST
@login_required
def taquilla_api_bloquear_asientos(request):
    if not hasattr(request.user, 'usuarioempresa'):
        return JsonResponse({'ok': False, 'error': 'No autorizado'}, status=403)
        
    asientos_ids = request.POST.getlist('asientos_ids[]')
    if not asientos_ids:
        return JsonResponse({'ok': False, 'error': 'No se seleccionaron asientos.'}, status=400)
        
    try:
        with transaction.atomic():
            asientos = Asiento.objects.select_for_update().filter(
                id__in=asientos_ids, 
                estado='reservado',
                reservado_por=request.user
            )
            
            bloqueados = 0
            for asiento in asientos:
                asiento.estado = 'bloqueado'
                asiento.reservado_por = None
                asiento.reservado_hasta = None
                asiento.save()
                
                MovimientoAsiento.objects.create(
                    asiento=asiento, tipo='bloqueo',
                    estado_anterior='reservado', estado_nuevo='bloqueado',
                    usuario=request.user,
                    motivo='Asiento bloqueado desde la taquilla (posible falla mecánica).'
                )
                bloqueados += 1
            
            if bloqueados < len(asientos_ids):
                return JsonResponse({
                    'ok': True, 
                    'mensaje': f'{bloqueados} de {len(asientos_ids)} asientos bloqueados. Algunos ya habían sido tomados por otro usuario y se omitieron.'
                })
                
        return JsonResponse({'ok': True, 'mensaje': f'{bloqueados} asiento(s) bloqueado(s) exitosamente.'})
    except Exception as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=500)

@login_required
def taquilla_api_asientos_bloqueados(request):
    if not hasattr(request.user, 'usuarioempresa'):
        return JsonResponse({'ok': False, 'error': 'No autorizado'}, status=403)
        
    viaje_id = request.GET.get('viaje_id')
    if not viaje_id:
        return JsonResponse({'ok': False, 'error': 'Falta viaje_id'}, status=400)
        
    asientos = Asiento.objects.filter(
        viaje_id=viaje_id, estado='bloqueado'
    ).exclude(numero='').order_by('numero')  
    
    data = [{
        'asiento_id': a.id,
        'asiento_numero': a.numero,
    } for a in asientos]
    
    return JsonResponse({'ok': True, 'asientos': data})


@require_POST
@login_required
def taquilla_api_desbloquear_asientos(request):
    if not hasattr(request.user, 'usuarioempresa'):
        return JsonResponse({'ok': False, 'error': 'No autorizado'}, status=403)
        
    asientos_ids = request.POST.getlist('asientos_ids[]')
    if not asientos_ids:
        return JsonResponse({'ok': False, 'error': 'No se seleccionaron asientos.'}, status=400)
        
    try:
        with transaction.atomic():
            asientos = Asiento.objects.select_for_update().filter(
                id__in=asientos_ids, estado='bloqueado'
            )
            
            desbloqueados = 0
            for asiento in asientos:
                asiento.estado = 'disponible'
                asiento.save()
                
                MovimientoAsiento.objects.create(
                    asiento=asiento, tipo='desbloqueo',
                    estado_anterior='bloqueado', estado_nuevo='disponible',
                    usuario=request.user,
                    motivo='Asiento desbloqueado desde la taquilla.'
                )
                desbloqueados += 1
                
        return JsonResponse({'ok': True, 'mensaje': f'{desbloqueados} asiento(s) desbloqueado(s) exitosamente.'})
    except Exception as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=500)
    
# ============================================================
# MÓDULO DE ABORDAJE Y CHEQUEO QR
# ============================================================
@login_required
@empleado_requerido()
def taquilla_escaner(request):
    try:
        empleado = request.user.usuarioempresa
    except UsuarioEmpresa.DoesNotExist:
        messages.error(request, "No tiene permisos.")
        return redirect('core:inicio')

    hoy = timezone.localtime(timezone.now()).date()
    viajes = Viaje.objects.filter(
        fecha=hoy, estado__in=['programado', 'en_curso']
    ).select_related('ruta', 'bus').order_by('hora')

    viaje_id_preseleccionado = request.GET.get('viaje_id')
    
    total_abordados = 0
    if viaje_id_preseleccionado:
        total_abordados = Boleto.objects.filter(viaje_id=viaje_id_preseleccionado, estado='usado').count()

    return render(request, 'taquilla/escaner_qr.html', {
        'viajes': viajes,
        'viaje_preseleccionado': viaje_id_preseleccionado,
        'total_abordados': total_abordados,
        'codigo_oficina_actual': empleado.oficina.codigo if empleado.oficina else '001', # ⭐ NUEVO CLAVE
    })

@require_POST
@login_required
def api_validar_qr(request):
    if not hasattr(request.user, 'usuarioempresa'):
        return JsonResponse({'ok': False, 'error': 'No autorizado'}, status=403)
    
    codigo_qr = request.POST.get('codigo_qr', '').strip()
    numero_boleto_manual = request.POST.get('numero_boleto', '').strip()
    viaje_id = request.POST.get('viaje_id')
    
    if not (codigo_qr or numero_boleto_manual):
        return JsonResponse({'ok': False, 'error': 'Debe escanear el QR o escribir el número de boleto.'}, status=400)
        
    try:
        with transaction.atomic():
            boleto = None
            if codigo_qr:
                boleto = Boleto.objects.select_for_update().filter(codigo_qr=codigo_qr).first()
            if not boleto and numero_boleto_manual:
                boleto = Boleto.objects.select_for_update().filter(numero_boleto=numero_boleto_manual).first()
            
            if not boleto:
                return JsonResponse({'ok': False, 'error': 'Boleto no encontrado. Verifique el código o el número.'})
            
            if str(boleto.viaje.id) != str(viaje_id):
                return JsonResponse({'ok': False, 'error': f'Este boleto es para otro viaje (Ruta: {boleto.viaje.ruta.nombre} - {boleto.viaje.hora}).'})
            
            if boleto.estado == 'usado':
                return JsonResponse({'ok': False, 'error': 'Este boleto ya fue abordado anteriormente.'})
            if boleto.estado == 'liquidado':
                return JsonResponse({'ok': False, 'error': 'Este boleto ya fue liquidado (viaje cerrado). No puede abordar.'})
            if boleto.estado != 'vendido':
                return JsonResponse({'ok': False, 'error': f'El boleto está en estado: {boleto.get_estado_display()}. No se puede abordar.'})
            
            boleto.estado = 'usado'
            boleto.fecha_chequeo = timezone.now()
            boleto.chequeado_por = request.user
            boleto.save()
            
            asiento = boleto.asiento
            asiento.estado = 'usado'
            asiento.save()
            
            MovimientoAsiento.objects.create(
                asiento=boleto.asiento, tipo='chequeo',
                estado_anterior='vendido', estado_nuevo='usado',
                usuario=request.user, motivo=f'Abordaje por QR/Nro Boleto. Boleto: {boleto.numero_boleto}', boleto_relacionado=boleto
            )
            
            return JsonResponse({
                'ok': True, 
                'mensaje': '✅ Abordado correctamente',
                'pasajero': boleto.pasajero_nombre,
                'cedula': boleto.pasajero_cedula,
                'asiento': boleto.asiento.numero,
                'boleto': boleto.numero_boleto
            })
    except Exception as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=500)


@require_POST
@login_required
def taquilla_cerrar_venta(request, viaje_id):
    if not hasattr(request.user, 'usuarioempresa'):
        return JsonResponse({'ok': False, 'error': 'No autorizado'}, status=403)
    try:
        viaje = Viaje.objects.get(id=viaje_id)
        if viaje.cerrado_venta:
            return JsonResponse({'ok': False, 'error': 'La venta ya está cerrada.'}, status=400)
        viaje.cerrado_venta = True
        viaje.save()
        return JsonResponse({'ok': True, 'mensaje': 'Venta cerrada exitosamente.'})
    except Viaje.DoesNotExist:
        return JsonResponse({'ok': False, 'error': 'Viaje no encontrado.'}, status=404)
        
@login_required
@empleado_requerido()
def taquilla_consultar_boleto(request):
    try:
        empleado = request.user.usuarioempresa
    except UsuarioEmpresa.DoesNotExist:
        messages.error(request, "No tiene permisos.")
        return redirect('core:inicio')

    boleto = None
    movimientos = []
    busqueda = request.GET.get('q', '').strip()

    if busqueda:
        boleto = Boleto.objects.select_related(
            'viaje', 'viaje__ruta', 'asiento',
            'transaccion', 'transaccion__oficina_venta',
            'vendido_por', 'chequeado_por'
        ).filter(numero_boleto__iexact=busqueda).first()
        if boleto:
            movimientos = MovimientoAsiento.objects.filter(
                boleto_relacionado=boleto
            ).order_by('-fecha_hora')

    if request.method == 'POST':
        accion = request.POST.get('accion')
        boleto_id = request.POST.get('boleto_id')
        boleto = get_object_or_404(
            Boleto.objects.select_related(
                'viaje', 'viaje__ruta', 'viaje__bus',
                'asiento', 'transaccion', 'transaccion__oficina_venta',
                'transaccion__vendido_por'
            ),
            id=boleto_id
        )
        url_retorno = f"{request.path}?q={boleto.numero_boleto}"

        # Candado global: solo se pueden ejecutar acciones sobre boletos de la misma oficina
        oficina_boleto_id = getattr(boleto.transaccion, 'oficina_venta_id', None)
        if not oficina_boleto_id or oficina_boleto_id != empleado.oficina_id:
            messages.error(
                request,
                f"Solo puede ejecutar acciones sobre boletos emitidos en su oficina ({empleado.oficina.nombre})."
            )
            return redirect(url_retorno)

        # 1. REACTIVAR BOLETO (usado / liquidado -> vendido)
        if accion == 'activar':
            password = request.POST.get('password')

            if boleto.estado not in ['usado', 'liquidado']:
                messages.error(
                    request,
                    f"No se puede reactivar el boleto {boleto.numero_boleto}. "
                    f"Estado actual: {boleto.get_estado_display()}. "
                    f"Solo se reactivan boletos chequeados o liquidados."
                )
                return redirect(url_retorno)

            if not request.user.check_password(password):
                messages.error(request, "Clave incorrecta. No puede reactivar el boleto.")
                return redirect(url_retorno)

            with transaction.atomic():
                estado_anterior = boleto.estado
                viaje = boleto.viaje
                tasa_bcv = Decimal(str(obtener_parametro('107', default=0)))

                boleto.estado = 'vendido'
                boleto.fecha_chequeo = None
                boleto.chequeado_por = None
                boleto.save()

                asiento = boleto.asiento
                asiento.estado = 'disponible'
                asiento.reservado_por = None
                asiento.reservado_hasta = None
                asiento.save()

                if estado_anterior == 'liquidado' and viaje:
                    liq_activa = Liquidacion.objects.select_for_update().filter(
                        viaje=viaje, estado='activa'
                    ).first()
                    if liq_activa:
                        boletos_restantes = Boleto.objects.filter(
                            viaje=viaje, estado='liquidado'
                        )
                        nuevo_bruto_usd = sum(
                            (b.monto_tarifa_usd for b in boletos_restantes), Decimal('0.00')
                        ).quantize(Decimal('0.01'))
                        nuevo_bruto_bs = (nuevo_bruto_usd * tasa_bcv).quantize(Decimal('0.01')) if tasa_bcv > 0 else Decimal('0.00')
                        nuevo_monto_empresa = (
                            nuevo_bruto_usd * (liq_activa.porcentaje_empresa / Decimal('100'))
                        ).quantize(Decimal('0.01'))
                        nuevo_neto_usd = (
                            nuevo_bruto_usd
                            - liq_activa.total_gastos_antes_usd
                            - nuevo_monto_empresa
                            - liq_activa.total_gastos_despues_usd
                        ).quantize(Decimal('0.01'))
                        nuevo_neto_bs = (nuevo_neto_usd * tasa_bcv).quantize(Decimal('0.01')) if tasa_bcv > 0 else Decimal('0.00')

                        liq_activa.total_bruto_usd = nuevo_bruto_usd
                        liq_activa.total_bruto_bs = nuevo_bruto_bs
                        liq_activa.monto_porcentaje_empresa_usd = nuevo_monto_empresa
                        liq_activa.neto_a_pagar_usd = nuevo_neto_usd
                        liq_activa.neto_a_pagar_bs = nuevo_neto_bs
                        liq_activa.save()

                    if boleto.transaccion and not Boleto.objects.filter(
                        transaccion=boleto.transaccion, estado='liquidado'
                    ).exists():
                        boleto.transaccion.numero_liquidacion = None
                        boleto.transaccion.save(update_fields=['numero_liquidacion'])

                MovimientoAsiento.objects.create(
                    asiento=asiento,
                    tipo='desbloqueo',
                    estado_anterior=estado_anterior,
                    estado_nuevo='vendido',
                    usuario=request.user,
                    motivo=(
                        f"Boleto reactivado ({estado_anterior} -> vendido), puesto liberado y retirado de liquidación. "
                        f"Boleto: {boleto.numero_boleto}"
                    ),
                    boleto_relacionado=boleto
                )

            messages.success(request, f"Boleto {boleto.numero_boleto} reactivado y puesto liberado exitosamente.")
            return redirect(url_retorno)

        # 2. ANULAR BOLETO (solo estado 'vendido' y vendido HOY por su vendedor original)
        if accion == 'anular':
            password = request.POST.get('password')

            if boleto.estado != 'vendido':
                messages.error(
                    request,
                    f"No se puede anular el boleto {boleto.numero_boleto}. "
                    f"Estado actual: {boleto.get_estado_display()}. "
                    f"Solo se anulan boletos con estado 'Vendido'."
                )
                return redirect(url_retorno)

            hoy = timezone.localtime(timezone.now()).date()
            fecha_venta_boleto = timezone.localtime(boleto.fecha_venta).date()
            if fecha_venta_boleto < hoy:
                messages.error(
                    request,
                    f"No se puede anular el boleto {boleto.numero_boleto}. "
                    f"Fue vendido el {fecha_venta_boleto.strftime('%d/%m/%Y')} y la caja de esa fecha ya fue cerrada. "
                    f"Solo se pueden anular boletos vendidos el día de HOY."
                )
                return redirect(url_retorno)

            if not boleto.vendido_por:
                messages.error(request, "Este boleto no tiene un vendedor registrado.")
                return redirect(url_retorno)

            if not boleto.vendido_por.check_password(password):
                messages.error(request, "Clave incorrecta. Solo el taquillero que vendió el boleto puede anularlo.")
                return redirect(url_retorno)

            with transaction.atomic():
                boleto.estado = 'anulado'
                boleto.save()

                asiento = boleto.asiento
                asiento.estado = 'disponible'
                asiento.reservado_por = None
                asiento.reservado_hasta = None
                asiento.save()

                MovimientoAsiento.objects.create(
                    asiento=asiento,
                    tipo='cancelacion',
                    estado_anterior='vendido',
                    estado_nuevo='disponible',
                    usuario=request.user,
                    motivo=f'Boleto anulado por el taquillero original. Boleto: {boleto.numero_boleto}',
                    boleto_relacionado=boleto
                )

            messages.success(request, f"Boleto {boleto.numero_boleto} anulado exitosamente.")
            return redirect(url_retorno)

        # 3. REIMPRIMIR / REIMPRIMIR POR EXTRAVÍO (solo estado 'vendido' de esta oficina)
        if accion in ('reimprimir', 'reimprimir_extravio'):
            if boleto.estado != 'vendido':
                messages.error(
                    request,
                    f"No se puede reimprimir el boleto {boleto.numero_boleto}. "
                    f"Estado actual: {boleto.get_estado_display()}. Solo se reimprimen boletos con estado 'Vendido'."
                )
                return redirect(url_retorno)

            es_extravio = (accion == 'reimprimir_extravio')
            if es_extravio:
                cedula_ingresada = (request.POST.get('cedula_confirmacion') or '').strip().upper()
                ced_bd = (boleto.pasajero_cedula or '').strip().upper().replace('.', '').replace('-', '')
                ced_in = cedula_ingresada.replace('.', '').replace('-', '')
                if not ced_in or ced_bd != ced_in:
                    messages.error(
                        request,
                        "La cédula ingresada no coincide con el titular del boleto. No se realizó la reimpresión por extravío."
                    )
                    return redirect(url_retorno)

            with transaction.atomic():
                boleto_lock = Boleto.objects.select_for_update().get(pk=boleto.pk)

                if boleto_lock.estado != 'vendido' or getattr(boleto_lock.transaccion, 'oficina_venta_id', None) != empleado.oficina_id:
                    messages.error(request, "El estado o la oficina del boleto no permiten la reimpresión.")
                    return redirect(url_retorno)

                qr_anterior = boleto_lock.codigo_qr
                qr_nuevo = qr_anterior
                numero_control = None

                if es_extravio:
                    qr_nuevo = generar_codigo_qr()
                    boleto_lock.codigo_qr = qr_nuevo
                    ultimo_ctrl = ReimpresionBoleto.objects.filter(
                        tipo='extravio_pasajero',
                        numero_control__isnull=False
                    ).aggregate(models.Max('numero_control'))['numero_control__max'] or 0
                    numero_control = ultimo_ctrl + 1
                    motivo_texto = f"Extravío pasajero (Ctrl #{numero_control:06d}; QR anterior {qr_anterior} revocado)"
                else:
                    motivo_texto = (request.POST.get('motivo_reimpresion') or 'Falla de impresora / sin papel').strip()

                boleto_lock.reimpresiones = (boleto_lock.reimpresiones or 0) + 1
                boleto_lock.ultima_reimpresion = timezone.now()
                boleto_lock.reimpreso_por = empleado
                boleto_lock.motivo_reimpresion = motivo_texto[:120]
                boleto_lock.save(update_fields=[
                    'codigo_qr', 'reimpresiones', 'ultima_reimpresion',
                    'reimpreso_por', 'motivo_reimpresion'
                ])

                registro_reimpresion = ReimpresionBoleto.objects.create(
                    boleto=boleto_lock,
                    tipo='extravio_pasajero' if es_extravio else 'falla_impresora',
                    numero_control=numero_control,
                    qr_anterior=qr_anterior,
                    qr_nuevo=qr_nuevo,
                    motivo=motivo_texto[:150],
                    oficina=empleado.oficina,
                    operador=empleado,
                )

                tipo_mov = 'reimpresion' if any(t[0] == 'reimpresion' for t in MovimientoAsiento.TIPOS) else 'desbloqueo'
                MovimientoAsiento.objects.create(
                    asiento=boleto_lock.asiento,
                    tipo=tipo_mov,
                    estado_anterior='vendido',
                    estado_nuevo='vendido',
                    usuario=request.user,
                    motivo=motivo_texto[:200],
                    boleto_relacionado=boleto_lock,
                )
                boleto = boleto_lock

            transaccion = boleto.transaccion
            pagos = transaccion.pagos.all()
            boleto.imagen_qr = generar_imagen_qr_base64(boleto.codigo_qr)

            if boleto.orden_origen:
                parada_origen = transaccion.viaje.ruta.paradas.filter(orden=boleto.orden_origen).first()
                boleto.origen_nombre = parada_origen.oficina.nombre if parada_origen else transaccion.viaje.ruta.origen.nombre
            else:
                boleto.origen_nombre = transaccion.viaje.ruta.origen.nombre

            if boleto.orden_destino:
                parada_destino = transaccion.viaje.ruta.paradas.filter(orden=boleto.orden_destino).first()
                boleto.destino_nombre = parada_destino.oficina.nombre if parada_destino else 'Sin destino'
            else:
                boleto.destino_nombre = 'Sin destino'
                
            dominio_web_empresa = str(obtener_parametro('6', default='') or '').strip()
            
            return render(request, 'taquilla/confirmacion.html', {
                'transaccion': transaccion,
                'boletos': [boleto],
                'pagos': pagos,
                'empleado': empleado,
                'fecha_venta': transaccion.fecha_creacion,
                'formato_impresion': obtener_parametro('176', default=1),
                'logo_empresa_url': _resolver_url_logo('154', '150'),
                'empresa_nombre': str(obtener_parametro('1', default='Viba-Web') or '').strip(),
                'rif_empresa': str(obtener_parametro('2', default='') or '').strip(),
                'auto_imprimir': True,
                'es_reimpresion': True,
                'es_extravio': es_extravio,
                'registro_reimpresion': registro_reimpresion,
                'dominio_web_empresa': dominio_web_empresa,
            })

    return render(request, 'taquilla/consultar_boleto.html', {
        'boleto': boleto,
        'movimientos': movimientos,
        'busqueda': busqueda,
    })
    
@login_required
def taquilla_api_boletos_vendidos(request):
    if not hasattr(request.user, 'usuarioempresa'):
        return JsonResponse({'ok': False, 'error': 'No autorizado'}, status=403)
        
    viaje_id = request.GET.get('viaje_id')
    if not viaje_id:
        return JsonResponse({'ok': False, 'error': 'Falta viaje_id'}, status=400)
        
    boletos = Boleto.objects.filter(
        viaje_id=viaje_id, 
        estado='vendido',
        asiento__estado='vendido'
    ).select_related('asiento').order_by('asiento__numero')
    
    data = [{
        'boleto_id': b.id,
        'asiento_numero': b.asiento.numero,
        'asiento_id': b.asiento.id,
        'pasajero_nombre': b.pasajero_nombre,
        'pasajero_cedula': b.pasajero_cedula,
        'numero_boleto': b.numero_boleto
    } for b in boletos]
    
    return JsonResponse({'ok': True, 'boletos': data})


@require_POST
@login_required
def taquilla_api_liberar_puestos_vendidos(request):
    if not hasattr(request.user, 'usuarioempresa'):
        return JsonResponse({'ok': False, 'error': 'No autorizado'}, status=403)
        
    asientos_ids = request.POST.getlist('asientos_ids[]')
    if not asientos_ids:
        return JsonResponse({'ok': False, 'error': 'No se seleccionaron asientos.'}, status=400)
        
    try:
        with transaction.atomic():
            boletos = Boleto.objects.select_for_update().filter(
                asiento_id__in=asientos_ids, estado='vendido'
            )
            
            liberados = 0
            for boleto in boletos:
                asiento = boleto.asiento
                asiento.estado = 'disponible'
                asiento.reservado_por = None
                asiento.reservado_hasta = None
                asiento.save()
                
                MovimientoAsiento.objects.create(
                    asiento=asiento, tipo='liberacion_manual',
                    estado_anterior='vendido', estado_nuevo='disponible',
                    usuario=request.user,
                    motivo=f'Liberación de puesto (Lista de Espera). Boleto original: {boleto.numero_boleto}',
                    boleto_relacionado=boleto
                )
                liberados += 1
                
        return JsonResponse({'ok': True, 'mensaje': f'{liberados} puesto(s) liberado(s) exitosamente.'})
    except Exception as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=500)

def confirmar_desbloqueo_por_email(request, token, accion):
    sesion = SesionActiva.objects.filter(token_desbloqueo=token).first()
    
    if not sesion:
        messages.error(request, "El enlace de desbloqueo no es válido o ya expiró.")
        return redirect('core:login')
    
    user = sesion.user
    
    with transaction.atomic():
        # 1. Eliminar todas las sesiones activas asociadas a este usuario
        SesionActiva.objects.filter(user=user).delete()
        
        # 2. Liberar de inmediato todos los asientos que tuviera reservados
        Asiento.objects.filter(
            estado='reservado',
            reservado_por=user
        ).update(
            estado='disponible',
            reservado_por=None,
            reservado_hasta=None
        )
    
    if accion == 'si':
        messages.success(request, "Sesión anterior liberada y asientos desbloqueados con éxito. Ya puedes ingresar con tu contraseña.")
    else:
        messages.warning(request, "Hemos cerrado la sesión anterior por seguridad. Si no fuiste tú, te recomendamos cambiar tu contraseña.")
    
    return redirect('/login/?refrescar=1')

def reenviar_codigo_verificacion(request):
    user_id = request.session.get('verificacion_user_id')
    if not user_id:
        messages.error(request, "No hay ningún proceso de verificación pendiente.")
        return redirect('core:login')
    
    user = get_object_or_404(User, id=user_id)
    cliente = getattr(user, 'cliente', None)
    
    if not cliente:
        messages.error(request, "Usuario no encontrado.")
        return redirect('core:login')
    
    if cliente.email_verificado:
        messages.info(request, "Tu email ya fue verificado. Puedes iniciar sesión.")
        return redirect('core:login')
    
    minutos_expiracion = int(obtener_parametro('188', default=1))
    codigo = str(random.randint(100000, 999999))
    
    cliente.codigo_verificacion = codigo
    cliente.fecha_expiracion_codigo = timezone.now() + timedelta(minutes=minutos_expiracion)
    cliente.save()
    
    try:
        html_content = render_to_string('email_verificacion.html', {
            'user': user,
            'codigo': codigo,
            'first_name': _nombre_saludo_usuario(user),
            'mostrar_logo': obtener_ruta_archivo_logo() is not None,
            'nombre_empresa': obtener_parametro('1', default='Viba-Web'),
        })

        enviar_correo_con_logo(
            subject="Nuevo código de verificación - Viba-Web",
            message=f"Tu nuevo código de verificación es: {codigo}",
            html_content=html_content,
            recipient_list=[user.email],
            from_email=obtener_remitente_correo(),
        )

        messages.success(request, f"Te hemos enviado un nuevo código a {user.email}. Revisa tu bandeja de entrada y la carpeta de spam.")

    except Exception as e:
        print(f"Error en reenviar_codigo_verificacion: {repr(e)}")
        messages.error(request, f"No pudimos reenviar el correo. Intenta de nuevo en unos minutos. Error: {str(e)}")
    
    return redirect('core:verificar_email')
    
@require_POST
@login_required
def api_crear_tipo_gasto(request):
    if not hasattr(request.user, 'usuarioempresa'):
        return JsonResponse({'ok': False, 'error': 'No autorizado'}, status=403)
    
    nombre = request.POST.get('nombre', '').strip().upper()
    tipo = request.POST.get('tipo') # 'antes' o 'despues'
    
    if not nombre or tipo not in ['antes', 'despues']:
        return JsonResponse({'ok': False, 'error': 'Datos inválidos'}, status=400)
    
    tipo_gasto, created = TipoGasto.objects.get_or_create(
        nombre=nombre,
        defaults={'tipo': tipo, 'activo': True}
    )
    
    if not created and tipo_gasto.tipo != tipo:
        return JsonResponse({'ok': False, 'error': 'Este gasto ya existe en otra categoría.'}, status=400)
    
    return JsonResponse({'ok': True, 'id': tipo_gasto.id, 'nombre': tipo_gasto.nombre})
    
@require_POST
def desbloquear_sesion_view(request):
    codigo = request.POST.get('codigo')
    codigo_correcto = request.session.get('desbloqueo_correcto')
    sesion_id = request.session.get('desbloqueo_sesion_id')
    user_id = request.session.get('desbloqueo_user_id')
    intentos = request.session.get('desbloqueo_intentos', 2)
    seleccionados = request.session.get('desbloqueo_seleccionados', [])
    numeros = request.session.get('desbloqueo_numeros', [])

    if not codigo or not codigo_correcto or not sesion_id or not user_id:
        messages.error(request, "Sesión de desbloqueo inválida. Intente de nuevo.")
        return redirect('core:login')

    if intentos <= 0:
        SesionActiva.objects.filter(id=sesion_id).delete()
        for key in ['desbloqueo_correcto', 'desbloqueo_sesion_id', 'desbloqueo_intentos', 'desbloqueo_numeros', 'desbloqueo_user_id', 'desbloqueo_seleccionados']:
            request.session.pop(key, None)
        messages.error(request, "Ha agotado sus oportunidades. Su cuenta ha sido bloqueada temporalmente.")
        return redirect('core:inicio')

    # Agregar el clic
    if codigo not in seleccionados:
        seleccionados.append(codigo)
        request.session['desbloqueo_seleccionados'] = seleccionados

    # Si ya hizo los 2 clics
    if len(seleccionados) == 2:
        if seleccionados == [str(c) for c in codigo_correcto]:
            # ⭐ ACERTÓ: Login directo
            user = User.objects.get(id=user_id)
            SesionActiva.objects.filter(id=sesion_id).delete()
            for key in ['desbloqueo_correcto', 'desbloqueo_sesion_id', 'desbloqueo_intentos', 'desbloqueo_numeros', 'desbloqueo_user_id', 'desbloqueo_seleccionados']:
                request.session.pop(key, None)
            
            auth_login(request, user)
            request.session.set_expiry(0)
            SesionActiva.objects.create(
                user=user,
                session_key=request.session.session_key,
                ip_address=request.META.get('REMOTE_ADDR'),
                user_agent=request.META.get('HTTP_USER_AGENT', '')[:250],
                ultima_actividad=timezone.now()
            )
            messages.success(request, f"¡Bienvenido nuevamente, {user.first_name or user.username}! Su sesión ha sido desbloqueada.")
            if getattr(user, 'usuarioempresa', None):
                return redirect('core:taquilla_inicio')
            return redirect('core:inicio')
        else:
            # ⭐ FALLÓ
            intentos -= 1
            request.session['desbloqueo_intentos'] = intentos
            request.session['desbloqueo_seleccionados'] = []
            
            if intentos <= 0:
                SesionActiva.objects.filter(id=sesion_id).delete()
                for key in ['desbloqueo_correcto', 'desbloqueo_sesion_id', 'desbloqueo_intentos', 'desbloqueo_numeros', 'desbloqueo_user_id', 'desbloqueo_seleccionados']:
                    request.session.pop(key, None)
                messages.error(request, "Ha agotado sus oportunidades. Su cuenta ha sido bloqueada temporalmente.")
                return redirect('core:inicio')
            
            return render(request, 'login.html', {
                'form': LoginForm(),  # <-- Agregado
                'minutos_login': int(obtener_parametro('185', default=2)), # <-- Agregado
                'mostrar_desbloqueo': True,
                'numeros': numeros,
                'intentos': intentos,
                'seleccionados': seleccionados,
            })
    
    # Si solo ha hecho el primer clic
    return render(request, 'login.html', {
        'mostrar_desbloqueo': True,
        'numeros': numeros,
        'intentos': intentos,
        'seleccionados': seleccionados,
    })

@require_POST
def reenviar_desbloqueo_view(request):
    sesion_id = request.session.get('desbloqueo_sesion_id')
    user_id = request.session.get('desbloqueo_user_id')
    
    if not sesion_id or not user_id:
        messages.error(request, "No hay un desbloqueo pendiente.")
        return redirect('core:login')
    
    try:
        user = User.objects.get(id=user_id)
        
        # Generar 8 números y 2 correctos en orden
        import random
        numeros = random.sample(range(100, 999), 8)
        indices_correctos = random.sample(range(8), 2)
        codigo_1 = numeros[indices_correctos[0]]
        codigo_2 = numeros[indices_correctos[1]]
        codigo_correcto = [codigo_1, codigo_2]
        
        request.session['desbloqueo_correcto'] = codigo_correcto
        request.session['desbloqueo_numeros'] = numeros
        request.session['desbloqueo_intentos'] = 2
        request.session['desbloqueo_seleccionados'] = []

        nombre_empresa = obtener_parametro('1', default='Viba-Web')
        tiene_logo = obtener_ruta_archivo_logo() is not None

        bloque_logo = (
            f'<div style="text-align: center; margin-bottom: 20px;">'
            f'<img src="cid:logo_empresa" alt="{nombre_empresa}" style="max-height: 80px; max-width: 100%;">'
            f'</div>'
        ) if tiene_logo else ''

        html_content = f"""
        <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #e0e0e0; border-radius: 8px;">
            {bloque_logo}
            <p>Hola <strong>{_nombre_saludo_usuario(user)}</strong>,</p>
            <p>Se ha generado un nuevo código. Haga clic en estos dos números <strong>en este orden</strong>:</p>
            <table role="presentation" border="0" cellpadding="0" cellspacing="0" width="100%" style="margin: 30px 0;">
                <tr>
                    <td align="center">
                        <table role="presentation" border="0" cellpadding="0" cellspacing="0">
                            <tr>
                                <td style="padding: 10px;">
                                    <div style="font-size: 48px; font-weight: bold; color: #003366; background-color: #f4f6f8; padding: 15px 25px; border-radius: 12px; letter-spacing: 4px; border: 2px dashed #003366; text-align: center;">{codigo_1}</div>
                                </td>
                                <td style="padding: 10px;">
                                    <div style="font-size: 48px; font-weight: bold; color: #003366; background-color: #f4f6f8; padding: 15px 25px; border-radius: 12px; letter-spacing: 4px; border: 2px dashed #003366; text-align: center;">{codigo_2}</div>
                                </td>
                            </tr>
                        </table>
                    </td>
                </tr>
            </table>
            <p>Si no fuiste tú, ignora este mensaje y cambia tu contraseña.</p>
            <hr style="border: none; border-top: 1px solid #eee; margin: 20px 0;">
            <p style="color: #666; font-size: 12px; text-align: center;">Viba-Web - Sistema de venta de boletos</p>
        </div>
        """

        enviar_correo_con_logo(
            subject='Nuevo código de seguridad - Viba-Web',
            message=f'Hola {_nombre_saludo_usuario(user)},\n\nHaga clic en estos dos números en este orden: {codigo_1} y luego {codigo_2}.',
            html_content=html_content,
            recipient_list=[user.email],
            from_email=obtener_remitente_correo(),
        )
        messages.info(request, "Se ha enviado un nuevo código a su correo.")
        
        # ⭐ En lugar de redirigir al login, renderizamos el login con los nuevos números
        return render(request, 'login.html', {
            'form': LoginForm(),
            'mostrar_desbloqueo': True,
            'numeros': numeros,
            'intentos': 2,
            'seleccionados': [],
            'minutos_login': int(obtener_parametro('185', default=2)),
        })
        
    except Exception as e:
        messages.error(request, "No pudimos reenviar el correo. Intente de nuevo.")
        return redirect('core:login')
    
# ============================================================
# FLUJO DE RECUPERACIÓN DE CONTRASEÑA (8 BOTONES)
# ============================================================

def solicitar_recuperacion_view(request):
    """
    Paso 1: el usuario ingresa su email. Si existe, generamos 8 números,
    elegimos 2 correctos en orden, enviamos email y mostramos el teclado.
    """
    if request.user.is_authenticated:
        return redirect('core:inicio')

    if request.method == 'POST':
        email = request.POST.get('email', '').strip().lower()
        if not email:
            messages.error(request, "Por favor, ingrese su correo electrónico.")
            return render(request, 'registration/password_reset_form.html', {'email': email})

        user = User.objects.filter(email__iexact=email).first()
        if not user:
            # Por seguridad, no revelamos si el email existe o no
            messages.info(request, "Si el correo está registrado, recibirá un código de verificación.")
            return redirect('core:password_reset_done')

        # Generar 8 números y 2 correctos en orden
        numeros = random.sample(range(100, 999), 8)
        indices_correctos = random.sample(range(8), 2)
        codigo_1 = numeros[indices_correctos[0]]
        codigo_2 = numeros[indices_correctos[1]]
        codigo_correcto = [codigo_1, codigo_2]

        request.session['recuperacion_correcto'] = codigo_correcto
        request.session['recuperacion_numeros'] = numeros
        request.session['recuperacion_intentos'] = 2
        request.session['recuperacion_seleccionados'] = []
        request.session['recuperacion_user_id'] = user.id

        try:
            nombre_empresa = obtener_parametro('1', default='Viba-Web')
            tiene_logo = obtener_ruta_archivo_logo() is not None

            bloque_logo = (
                f'<div style="text-align: center; margin-bottom: 20px;">'
                f'<img src="cid:logo_empresa" alt="{nombre_empresa}" style="max-height: 80px; max-width: 100%;">'
                f'</div>'
            ) if tiene_logo else ''

            html_content = f"""
            <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #e0e0e0; border-radius: 8px;">
                {bloque_logo}

                <h2 style="color: #003366; text-align: center;">Viba-Web - Recuperación</h2>
                <p>Hola <strong>{_nombre_saludo_usuario(user)}</strong>,</p>
                <p>Ha solicitado recuperar su contraseña. Para verificar su identidad, haga clic en estos dos números <strong>en este orden</strong>:</p>

                <table role="presentation" border="0" cellpadding="0" cellspacing="0" width="100%" style="margin: 30px 0;">
                    <tr>
                        <td align="center">
                            <table role="presentation" border="0" cellpadding="0" cellspacing="0">
                                <tr>
                                    <td style="padding: 10px;">
                                        <div style="font-size: 48px; font-weight: bold; color: #003366; background-color: #f4f6f8; padding: 15px 25px; border-radius: 12px; letter-spacing: 4px; border: 2px dashed #003366; text-align: center;">
                                            {codigo_1}
                                        </div>
                                    </td>
                                    <td style="padding: 10px;">
                                        <div style="font-size: 48px; font-weight: bold; color: #003366; background-color: #f4f6f8; padding: 15px 25px; border-radius: 12px; letter-spacing: 4px; border: 2px dashed #003366; text-align: center;">
                                            {codigo_2}
                                        </div>
                                    </td>
                                </tr>
                            </table>
                        </td>
                    </tr>
                </table>

                <p>Si no fue usted, ignore este mensaje. Su contraseña no cambiará.</p>
                <hr style="border: none; border-top: 1px solid #eee; margin: 20px 0;">
                <p style="color: #666; font-size: 12px; text-align: center;">Viba-Web - Sistema de venta de boletos</p>
            </div>
            """

            enviar_correo_con_logo(
                subject='Recuperación de contraseña - Viba-Web',
                message=f'Hola {_nombre_saludo_usuario(user)},\n\nHaga clic en estos dos números en este orden: {codigo_1} y luego {codigo_2}.',
                html_content=html_content,
                recipient_list=[user.email],
                from_email=obtener_remitente_correo(),
            )
            messages.info(request, "Se ha enviado un correo con los números de verificación.")

        except Exception as e:
            print(f"Error en solicitar_recuperacion_view: {repr(e)}")
            messages.warning(request, "No pudimos enviar el correo. Use 'Reenviar código'.")

        return render(request, 'verificar_recuperacion.html', {
            'numeros': numeros,
            'intentos': 2,
            'seleccionados': [],
        })

    # GET: mostrar formulario de email
    return render(request, 'registration/password_reset_form.html')


@require_POST
def verificar_recuperacion_view(request):
    codigo = request.POST.get('codigo')
    codigo_correcto = request.session.get('recuperacion_correcto')
    user_id = request.session.get('recuperacion_user_id')
    intentos = request.session.get('recuperacion_intentos', 2)
    seleccionados = request.session.get('recuperacion_seleccionados', [])
    numeros = request.session.get('recuperacion_numeros', [])

    if not codigo or not codigo_correcto or not user_id:
        messages.error(request, "Sesión de recuperación inválida. Intente de nuevo.")
        return redirect('core:password_reset')

    if intentos <= 0:
        for key in ['recuperacion_correcto', 'recuperacion_numeros', 'recuperacion_intentos',
                    'recuperacion_seleccionados', 'recuperacion_user_id', 'recuperacion_autorizado']:
            request.session.pop(key, None)
        messages.error(request, "Ha agotado sus oportunidades. Solicite un nuevo código.")
        return redirect('core:password_reset')

    if codigo not in seleccionados:
        seleccionados.append(codigo)
        request.session['recuperacion_seleccionados'] = seleccionados

    if len(seleccionados) == 2:
        if seleccionados == [str(c) for c in codigo_correcto]:
            # ⭐ ACERTÓ: marcar autorizado y redirigir a nueva contraseña
            request.session['recuperacion_autorizado'] = True
            for key in ['recuperacion_correcto', 'recuperacion_numeros', 'recuperacion_intentos', 'recuperacion_seleccionados']:
                request.session.pop(key, None)
            messages.success(request, "Identidad verificada. Ahora puede crear su nueva contraseña.")
            return redirect('core:nueva_clave')
        else:
            intentos -= 1
            request.session['recuperacion_intentos'] = intentos
            request.session['recuperacion_seleccionados'] = []

            if intentos <= 0:
                for key in ['recuperacion_correcto', 'recuperacion_numeros', 'recuperacion_intentos',
                            'recuperacion_seleccionados', 'recuperacion_user_id']:
                    request.session.pop(key, None)
                messages.error(request, "Ha agotado sus oportunidades. Solicite un nuevo código.")
                return redirect('core:password_reset')

            messages.warning(request, f"Números incorrectos. Le queda {intentos} oportunidad.")
            return render(request, 'verificar_recuperacion.html', {
                'numeros': numeros,
                'intentos': intentos,
                'seleccionados': [],
            })

    return render(request, 'verificar_recuperacion.html', {
        'numeros': numeros,
        'intentos': intentos,
        'seleccionados': seleccionados,
    })

@require_POST
def reenviar_recuperacion_view(request):
    user_id = request.session.get('recuperacion_user_id')
    if not user_id:
        messages.error(request, "No hay una recuperación pendiente.")
        return redirect('core:password_reset')

    try:
        user = User.objects.get(id=user_id)
        import random
        numeros = random.sample(range(100, 999), 8)
        indices_correctos = random.sample(range(8), 2)
        codigo_1 = numeros[indices_correctos[0]]
        codigo_2 = numeros[indices_correctos[1]]

        request.session['recuperacion_correcto'] = [codigo_1, codigo_2]
        request.session['recuperacion_numeros'] = numeros
        request.session['recuperacion_intentos'] = 2
        request.session['recuperacion_seleccionados'] = []

        nombre_empresa = obtener_parametro('1', default='Viba-Web')
        tiene_logo = obtener_ruta_archivo_logo() is not None

        bloque_logo = (
            f'<div style="text-align: center; margin-bottom: 20px;">'
            f'<img src="cid:logo_empresa" alt="{nombre_empresa}" style="max-height: 80px; max-width: 100%;">'
            f'</div>'
        ) if tiene_logo else ''

        html_content = f"""
        <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #e0e0e0; border-radius: 8px;">
            {bloque_logo}

            <h2 style="color: #003366; text-align: center;">Viba-Web - Recuperación</h2>
            <p>Hola <strong>{_nombre_saludo_usuario(user)}</strong>,</p>
            <p>Se ha generado un nuevo código. Haga clic en estos dos números <strong>en este orden</strong>:</p>
            <table role="presentation" border="0" cellpadding="0" cellspacing="0" width="100%" style="margin: 30px 0;">
                <tr>
                    <td align="center">
                        <table role="presentation" border="0" cellpadding="0" cellspacing="0">
                            <tr>
                                <td style="padding: 10px;">
                                    <div style="font-size: 48px; font-weight: bold; color: #003366; background-color: #f4f6f8; padding: 15px 25px; border-radius: 12px; letter-spacing: 4px; border: 2px dashed #003366; text-align: center;">{codigo_1}</div>
                                </td>
                                <td style="padding: 10px;">
                                    <div style="font-size: 48px; font-weight: bold; color: #003366; background-color: #f4f6f8; padding: 15px 25px; border-radius: 12px; letter-spacing: 4px; border: 2px dashed #003366; text-align: center;">{codigo_2}</div>
                                </td>
                            </tr>
                        </table>
                    </td>
                </tr>
            </table>
            <p>Si no fue usted, ignore este mensaje.</p>
            <hr style="border: none; border-top: 1px solid #eee; margin: 20px 0;">
            <p style="color: #666; font-size: 12px; text-align: center;">Viba-Web - Sistema de venta de boletos</p>
        </div>
        """

        enviar_correo_con_logo(
            subject='Nuevo código de recuperación - Viba-Web',
            message=f'Hola {_nombre_saludo_usuario(user)},\n\nHaga clic en estos dos números en este orden: {codigo_1} y luego {codigo_2}.',
            html_content=html_content,
            recipient_list=[user.email],
            from_email=obtener_remitente_correo(),
        )
        messages.info(request, "Se ha enviado un nuevo código a su correo.")

        return render(request, 'verificar_recuperacion.html', {
            'numeros': numeros,
            'intentos': 2,
            'seleccionados': [],
        })
    except Exception as e:
        print(f"Error en reenviar_recuperacion_view: {repr(e)}")
        messages.error(request, "No pudimos reenviar el correo. Intente de nuevo.")
        return redirect('core:password_reset')

def nueva_clave_view(request):
    if not request.session.get('recuperacion_autorizado'):
        messages.error(request, "Debe verificar su identidad primero.")
        return redirect('core:password_reset')

    user_id = request.session.get('recuperacion_user_id')
    if not user_id:
        messages.error(request, "Sesión inválida. Intente de nuevo.")
        return redirect('core:password_reset')

    if request.method == 'POST':
        clave1 = request.POST.get('clave1', '')
        clave2 = request.POST.get('clave2', '')

        if not clave1 or not clave2:
            messages.error(request, "Debe completar ambos campos.")
        elif clave1 != clave2:
            messages.error(request, "Las contraseñas no coinciden.")
        elif len(clave1) < 8:
            messages.error(request, "La contraseña debe tener al menos 8 caracteres.")
        else:
            try:
                user = User.objects.get(id=user_id)
                user.set_password(clave1)
                user.save()

                # Limpiar sesión de recuperación
                for key in ['recuperacion_autorizado', 'recuperacion_user_id']:
                    request.session.pop(key, None)

                messages.success(request, "¡Contraseña actualizada! Ya puede iniciar sesión.")
                return redirect('core:login')
            except User.DoesNotExist:
                messages.error(request, "Usuario no encontrado. Intente de nuevo.")
                return redirect('core:password_reset')

    return render(request, 'nueva_clave.html')
    
def api_marcar_no_show(request):
    """Permite al taquillero marcar un boleto 'vendido' como 'no_show' antes de cerrar la liquidación."""
    if request.method != 'POST' or not hasattr(request.user, 'usuarioempresa'):
        return JsonResponse({'ok': False, 'error': 'No autorizado'}, status=403)

    boleto_id = request.POST.get('boleto_id')
    try:
        with transaction.atomic():
            boleto = Boleto.objects.select_for_update().get(id=boleto_id)
            if boleto.estado != 'vendido':
                return JsonResponse({'ok': False, 'error': f'El boleto está en estado {boleto.get_estado_display()}.'})

            boleto.estado = 'no_show'
            boleto.liberado_por = request.user
            nota = f"Marcado No-Show en liquidación por {request.user.username}."
            boleto.observacion = (f"{boleto.observacion} | {nota}" if boleto.observacion else nota)[:200]
            boleto.save()

            if boleto.asiento:
                MovimientoAsiento.objects.create(
                    asiento=boleto.asiento,
                    tipo='no_show',
                    estado_anterior=boleto.asiento.estado,
                    estado_nuevo=boleto.asiento.estado,
                    usuario=request.user,
                    motivo=f"Pasajero no abordó (No-Show). Boleto {boleto.numero_boleto}",
                    boleto_relacionado=boleto,
                )

            return JsonResponse({'ok': True})
    except Boleto.DoesNotExist:
        return JsonResponse({'ok': False, 'error': 'Boleto no encontrado.'}, status=404)
    except Exception as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=500)

@require_POST
@login_required
@empleado_requerido()
def taquilla_anular_liquidacion(request, liquidacion_id):
    try:
        empleado = request.user.usuarioempresa
    except UsuarioEmpresa.DoesNotExist:
        messages.error(request, "No tiene permisos.")
        return redirect('core:inicio')

    liquidacion = get_object_or_404(Liquidacion, id=liquidacion_id)
    if liquidacion.oficina_liquidacion_id != empleado.oficina_id and not request.user.is_superuser:
        messages.error(
            request,
            "Modo solo lectura: esta liquidación pertenece a otra oficina y no puede anularse desde aquí."
        )
        return redirect('core:taquilla_liquidacion_detalle', liquidacion.id)

    if liquidacion.estado == 'anulada':
        messages.warning(request, "Esta liquidación ya está anulada.")
        return redirect('core:taquilla_liquidacion_detalle', liquidacion.id)

    password = request.POST.get('password')
    if not request.user.check_password(password):
        messages.error(request, "Clave incorrecta. No puede anular la liquidación.")
        return redirect('core:taquilla_liquidacion_detalle', liquidacion.id)

    try:
        with transaction.atomic():
            Boleto.objects.filter(
                viaje=liquidacion.viaje,
                estado='liquidado'
            ).update(estado='usado')

            Transaccion.objects.filter(
                viaje=liquidacion.viaje,
                numero_liquidacion=liquidacion.numero_liquidacion
            ).update(numero_liquidacion='')

            liquidacion.estado = 'anulada'
            liquidacion.observacion = f"{liquidacion.observacion}\n\nANULADA por {request.user.username} el {timezone.now().strftime('%d/%m/%Y %H:%M')}".strip()
            liquidacion.save()

            liquidacion.viaje.cerrado_venta = False
            liquidacion.viaje.save(update_fields=['cerrado_venta'])

        messages.success(request, f"Liquidación {liquidacion.numero_liquidacion} anulada. Los boletos vuelven a estar disponibles para liquidar.")
    except Exception as e:
        messages.error(request, f"Error al anular: {str(e)}")

    return redirect('core:taquilla_liquidacion_detalle', liquidacion.id)
    
def _obtener_o_crear_porcentaje_empresa():
    """Lee el parámetro 201 (% empresa en liquidaciones) y asegura que devuelva un Decimal válido."""
    try:
        param = Parametro.objects.filter(codigo='201').first()
        if param:
            # Si el parámetro existe, revisamos su valor_numerico
            if param.valor_numerico is not None:
                return Decimal(str(param.valor_numerico))
            else:
                # Si existe pero está vacío, le asignamos 20.00 por defecto y lo guardamos
                param.valor_numerico = Decimal('20.00')
                param.save(update_fields=['valor_numerico'])
                return Decimal('20.00')
        else:
            # Si no existe en absoluto, lo creamos de una vez
            param_nuevo = Parametro.objects.create(
                codigo='201',
                descripcion='Porcentaje de la empresa en liquidaciones (%)',
                tipo='numero',
                valor_numerico=Decimal('20.00'),
                activo=True
            )
            return Decimal('20.00')
    except Exception:
        return Decimal('20.00')
        
def _calcular_montos_liquidacion_vfp(boletos_qs, oficina_liquidacion, *args, **kwargs):
    param_100 = Decimal(str(obtener_parametro('100', default='0.00') or '0.00').replace(',', '.')).quantize(Decimal('0.01'))
    param_189 = bool(obtener_parametro('189', default=False))
    aplica_seguro_en_bruto = param_189 and (param_100 > Decimal('0.00'))

    minimo_comision = Decimal(str(getattr(oficina_liquidacion, 'monto_minimo_comision_oficina_usd', 0) or '0.00')).quantize(Decimal('0.01'))
    tipo_comision = str(getattr(oficina_liquidacion, 'tipo_comision_oficina', 'fijo') or 'fijo').strip().lower()
    valor_comision = Decimal(str(getattr(oficina_liquidacion, 'valor_comision_oficina', 0) or '0.00')).quantize(Decimal('0.01'))

    total_monto_seguro_usd = Decimal('0.00')
    total_monto_base_liquidar = Decimal('0.00')
    total_local_usd = Decimal('0.00')
    total_externo_usd = Decimal('0.00')
    seguro_local_usd = Decimal('0.00')
    seguro_externo_usd = Decimal('0.00')
    items = []

    for b in boletos_qs:
        tarifa_usd = Decimal(str(b.monto_tarifa_usd or '0.00')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        seguro_usd = Decimal(str(b.monto_seguro_usd or '0.00')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

        # 1. Base inicial según parámetro 100 y 189
        if param_100 > Decimal('0.00'):
            monto_base_liquidar = tarifa_usd + (seguro_usd if param_189 else Decimal('0.00'))
        else:
            monto_base_liquidar = tarifa_usd

        # 2. Comisión de oficina si tarifa > monto_minimo_comision_oficina_usd
        comision_oficina = Decimal('0.00')
        if tarifa_usd > minimo_comision and valor_comision > Decimal('0.00'):
            if tipo_comision == 'fijo':
                comision_oficina = valor_comision
            else:
                comision_oficina = ((tarifa_usd * valor_comision) / Decimal('100')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            monto_base_liquidar = max(Decimal('0.00'), monto_base_liquidar - comision_oficina)

        monto_base_liquidar = monto_base_liquidar.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

        total_monto_base_liquidar += monto_base_liquidar
        total_monto_seguro_usd += seguro_usd

        oficina_tx = b.transaccion.oficina_venta if b.transaccion else None
        es_propio = (oficina_tx == oficina_liquidacion)
        if es_propio:
            total_local_usd += monto_base_liquidar
            seguro_local_usd += seguro_usd
        else:
            total_externo_usd += monto_base_liquidar
            seguro_externo_usd += seguro_usd

        items.append({
            'boleto': b,
            'es_propio': es_propio,
            'oficina_nombre': oficina_tx.nombre if oficina_tx else 'Venta Web',
            'tarifa_usd': tarifa_usd,
            'seguro_usd': seguro_usd,
            'comision_oficina': comision_oficina,
            'monto_base_liquidar': monto_base_liquidar,
        })

    total_monto_base_liquidar = total_monto_base_liquidar.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    total_monto_seguro_usd = total_monto_seguro_usd.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    menos_seguro_usd = total_monto_seguro_usd if aplica_seguro_en_bruto else Decimal('0.00')
    total_neto1_usd = (total_monto_base_liquidar - menos_seguro_usd).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    return {
        'param_100': param_100,
        'param_189': param_189,
        'aplica_seguro_en_bruto': aplica_seguro_en_bruto,
        'items': items,
        'total_bruto_usd': total_monto_base_liquidar,
        'total_monto_seguro_usd': total_monto_seguro_usd,
        'menos_seguro_usd': menos_seguro_usd,
        'total_neto1_usd': total_neto1_usd,
        'total_local_usd': total_local_usd.quantize(Decimal('0.01')),
        'total_externo_usd': total_externo_usd.quantize(Decimal('0.01')),
        'seguro_local_usd': seguro_local_usd.quantize(Decimal('0.01')),
        'seguro_externo_usd': seguro_externo_usd.quantize(Decimal('0.01')),
    }

@login_required
@empleado_requerido()
def taquilla_liquidar(request):
    try:
        empleado = request.user.usuarioempresa
    except UsuarioEmpresa.DoesNotExist:
        messages.error(request, "No tiene permisos.")
        return redirect('core:inicio')

    porcentaje_default = _obtener_o_crear_porcentaje_empresa()

    viaje_id_param = request.GET.get('viaje_id') or request.POST.get('viaje_id')
    origen_id = request.GET.get('origen', empleado.oficina.id)

    liq_activa_prev = (
        Liquidacion.objects.filter(viaje_id=viaje_id_param, estado='activa').first()
        if viaje_id_param else None
    )
    tasa_bcv = (
        Decimal(str(liq_activa_prev.tasa_bcv))
        if (liq_activa_prev and liq_activa_prev.tasa_bcv)
        else Decimal(str(obtener_parametro('107', default=0)))
    )

    destino_id = request.GET.get('destino')
    if not destino_id and viaje_id_param:
        destino_id = request.session.get(f'taquilla_destino_{viaje_id_param}')

    if request.method == 'POST':
        bus_id = request.POST.get('bus_id')
        viaje_id = request.POST.get('viaje_id') or viaje_id_param
        conductores_nombres = request.POST.get('conductores_nombres', '').strip()
        observacion = request.POST.get('observacion', '').strip()

        try:
            tasa_bcv = Decimal(str(request.POST.get('tasa_bcv', tasa_bcv)).replace(',', '.')).quantize(Decimal('0.0001'))
            if tasa_bcv < 0:
                tasa_bcv = Decimal('0.0000')
        except Exception:
            pass

        try:
            porcentaje_empresa = Decimal(str(request.POST.get('porcentaje_empresa', porcentaje_default)).replace(',', '.'))
            if porcentaje_empresa < 0 or porcentaje_empresa > 100:
                porcentaje_empresa = porcentaje_default
        except Exception:
            porcentaje_empresa = porcentaje_default

        try:
            with transaction.atomic():
                viaje = Viaje.objects.select_for_update().get(id=viaje_id)
                bus = Bus.objects.get(id=bus_id) if bus_id else viaje.bus

                # ⭐ BUSCAR SI YA EXISTE UNA LIQUIDACIÓN ACTIVA PARA ESTE VIAJE (MISMO NÚMERO CASADO)
                liq_existente = Liquidacion.objects.select_for_update().filter(
                    viaje=viaje, estado='activa'
                ).first()

                # ⭐ INCLUIR TANTO LOS YA LIQUIDADOS ANTES COMO LOS NUEVOS ESCANEADOS ('usado')
                todos_los_boletos = _filtrar_boletos_parametro_206(
                    Boleto.objects.select_for_update().filter(
                        viaje=viaje, estado__in=['usado', 'liquidado']
                    ).select_related('transaccion', 'transaccion__oficina_venta'),
                    viaje
                )

                if not todos_los_boletos.exists():
                    messages.warning(request, "No hay boletos abordados (escaneados) para liquidar en este viaje.")
                    return redirect(f"{reverse('core:taquilla_liquidar')}?viaje_id={viaje_id}&origen={origen_id}&destino={destino_id}")

                calc = _calcular_montos_liquidacion_vfp(todos_los_boletos, empleado.oficina)

                total_bruto_usd = calc['total_bruto_usd']
                total_bruto_bs = (total_bruto_usd * tasa_bcv).quantize(Decimal('0.01')) if tasa_bcv > 0 else Decimal('0.00')
                total_comision_oficina = Decimal('0.00')  # ya no se usa aparte, pero lo dejamos por compatibilidad
                total_seguro_liquidacion = calc['menos_seguro_usd']
                subtotal_sin_seguro = calc['total_neto1_usd']

                # El % de la empresa se calcula sobre el subtotal sin seguro
                monto_empresa_usd = (subtotal_sin_seguro * (porcentaje_empresa / Decimal('100'))).quantize(Decimal('0.01'))

                # ⭐ CALCULAR GASTOS ANTES (Antes del neto)
                gastos_antes_montos = request.POST.getlist('gasto_antes_monto[]')
                gastos_antes_conceptos = request.POST.getlist('gasto_antes_concepto[]')
                total_gastos_antes = Decimal('0.00')
                lista_gastos_antes = []
                for i, concepto in enumerate(gastos_antes_conceptos):
                    concepto_limpio = (concepto or '').strip()
                    if not concepto_limpio or concepto_limpio == 'NUEVO':
                        continue
                    raw_m = gastos_antes_montos[i] if i < len(gastos_antes_montos) else '0'
                    val_m = _parsear_monto_decimal(raw_m)
                    if val_m > 0:
                        total_gastos_antes += val_m
                        lista_gastos_antes.append((concepto_limpio, val_m))

                # ⭐ CALCULAR GASTOS DESPUÉS
                gastos_despues_montos = request.POST.getlist('gasto_despues_monto[]')
                gastos_despues_conceptos = request.POST.getlist('gasto_despues_concepto[]')
                gastos_despues_socios = request.POST.getlist('gasto_despues_socio[]')
                gastos_despues_montos_bs = request.POST.getlist('gasto_despues_monto_bs[]')
                total_gastos_despues = Decimal('0.00')
                lista_gastos_despues = []
                for i, concepto in enumerate(gastos_despues_conceptos):
                    concepto_limpio = (concepto or '').strip()
                    if not concepto_limpio or concepto_limpio == 'NUEVO':
                        continue
                    raw_m = gastos_despues_montos[i] if i < len(gastos_despues_montos) else '0'
                    val_m = _parsear_monto_decimal(raw_m)
                    raw_bs = gastos_despues_montos_bs[i] if i < len(gastos_despues_montos_bs) else ''
                    val_bs = _parsear_monto_decimal(raw_bs) if (raw_bs or '').strip() else None
                    es_socio = (gastos_despues_socios[i] == '1') if i < len(gastos_despues_socios) else False
                    if val_m > 0:
                        total_gastos_despues += val_m
                        lista_gastos_despues.append((concepto_limpio, val_m, es_socio, val_bs))

                # ⭐ NETO A PAGAR
                neto_usd = (subtotal_sin_seguro - total_gastos_antes - monto_empresa_usd - total_gastos_despues).quantize(Decimal('0.01'))
                neto_bs = (neto_usd * tasa_bcv).quantize(Decimal('0.01')) if tasa_bcv > 0 else Decimal('0.00')

                default_cond = ', '.join([c for c in [bus.conductor, bus.asistente] if c]) or 'No especificado'

                obs_final = observacion
                if porcentaje_empresa != porcentaje_default and "% Empresa modificado manualmente" not in obs_final:
                    aviso_pct = f"⚠️ % Empresa modificado manualmente: {porcentaje_empresa}% (Estándar: {porcentaje_default}%)"
                    obs_final = f"{obs_final}\n{aviso_pct}".strip() if obs_final else aviso_pct

                if liq_existente:
                    numero_liq = liq_existente.numero_liquidacion
                    liq_existente.bus = bus
                    liq_existente.dueno = bus.empresa
                    liq_existente.conductores_nombres = conductores_nombres or default_cond
                    liq_existente.tasa_bcv = tasa_bcv
                    liq_existente.total_bruto_usd = total_bruto_usd
                    liq_existente.total_bruto_bs = total_bruto_bs
                    liq_existente.porcentaje_empresa = porcentaje_empresa
                    liq_existente.monto_porcentaje_empresa_usd = monto_empresa_usd
                    liq_existente.total_gastos_antes_usd = total_gastos_antes
                    liq_existente.total_gastos_despues_usd = total_gastos_despues
                    liq_existente.neto_a_pagar_usd = neto_usd
                    liq_existente.neto_a_pagar_bs = neto_bs
                    liq_existente.observacion = obs_final
                    liq_existente.save()

                    liq_existente.gastos.all().delete()
                    liquidacion = liq_existente
                    mensaje_exito = f"Liquidación {numero_liq} actualizada exitosamente."
                else:
                    ultima_liq = Liquidacion.objects.filter(oficina_liquidacion=empleado.oficina).order_by('-id').first()
                    if ultima_liq and '-' in ultima_liq.numero_liquidacion:
                        try:
                            nuevo_num = int(ultima_liq.numero_liquidacion.split('-')[1]) + 1
                        except ValueError:
                            nuevo_num = Liquidacion.objects.filter(oficina_liquidacion=empleado.oficina).count() + 1
                    else:
                        nuevo_num = 1
                    numero_liq = f"{empleado.oficina.codigo}-{nuevo_num:06d}"

                    liquidacion = Liquidacion.objects.create(
                        numero_liquidacion=numero_liq,
                        viaje=viaje,
                        bus=bus,
                        oficina_liquidacion=empleado.oficina,
                        dueno=bus.empresa,
                        conductores_nombres=conductores_nombres or default_cond,
                        tasa_bcv=tasa_bcv,
                        total_bruto_usd=total_bruto_usd,
                        total_bruto_bs=total_bruto_bs,
                        porcentaje_empresa=porcentaje_empresa,
                        monto_porcentaje_empresa_usd=monto_empresa_usd,
                        total_gastos_antes_usd=total_gastos_antes,
                        total_gastos_despues_usd=total_gastos_despues,
                        neto_a_pagar_usd=neto_usd,
                        neto_a_pagar_bs=neto_bs,
                        liquidado_por=request.user,
                        observacion=obs_final,
                    )
                    mensaje_exito = f"Liquidación {numero_liq} generada exitosamente."

                for concepto, monto in lista_gastos_antes:
                    GastoLiquidacion.objects.create(
                        liquidacion=liquidacion,
                        concepto=concepto,
                        monto_usd=monto,
                        tipo='antes',
                    )

                for concepto, monto, es_socio, monto_bs in lista_gastos_despues:
                    GastoLiquidacion.objects.create(
                        liquidacion=liquidacion,
                        concepto=concepto,
                        monto_usd=monto,
                        monto_bs=monto_bs,
                        tipo='despues',
                        pertenece_ingresos_socio=es_socio,
                    )

                # ⭐ GUARDAR BEBÉS / NIÑOS / NIÑAS SIN PASAJE SOLO PARA EL LISTÍN DE ESTA SALIDA
                nombres_menores = request.POST.getlist('menor_nombre[]')
                destinos_menores = request.POST.getlist('menor_destino[]')

                PasajeroListinMenor.objects.filter(viaje=viaje).delete()
                for idx, nombre in enumerate(nombres_menores):
                    nombre_limpio = (nombre or '').strip()
                    if nombre_limpio:
                        PasajeroListinMenor.objects.create(
                            viaje=viaje,
                            liquidacion=liquidacion,
                            nombre_apellido=nombre_limpio,
                            destino=(
                                destinos_menores[idx].strip()
                                if idx < len(destinos_menores) and destinos_menores[idx].strip()
                                else (viaje.ruta.destino_final or '')
                            ),
                            registrado_por=request.user,
                        )

                imprimir_listin = request.POST.get('imprimir_listin') == '1'

                tx_ids = set(todos_los_boletos.values_list('transaccion_id', flat=True))
                Transaccion.objects.filter(id__in=tx_ids).update(numero_liquidacion=numero_liq)
                todos_los_boletos.update(estado='liquidado')

                # ⭐ EL VIAJE NO SE CIERRA AQUÍ (Solo el taquillero lo cierra manualmente)
                messages.success(request, mensaje_exito)
                url_detalle = reverse('core:taquilla_liquidacion_detalle', args=[liquidacion.id])
                if imprimir_listin:
                    return redirect(f"{url_detalle}?imprimir_listin=1")
                return redirect('core:taquilla_liquidacion_detalle', liquidacion.id)

        except Exception as e:
            messages.error(request, f"Error al liquidar: {str(e)}")
            return redirect(f"{reverse('core:taquilla_liquidar')}?viaje_id={viaje_id}&origen={origen_id}&destino={destino_id}")

    # ⭐ YA NO EXCLUIMOS VIAJES LIQUIDADOS PARA QUE SIEMPRE APAREZCAN DISPONIBLES
    hoy = timezone.localtime(timezone.now()).date()
    viajes_qs = Viaje.objects.filter(
        fecha=hoy, estado__in=['programado', 'en_curso']
    ).select_related('ruta', 'bus').order_by('hora')

    viaje_obj = None
    liq_activa = None
    viajes_lista = list(viajes_qs)

    if viaje_id_param:
        viaje_obj = Viaje.objects.select_related('ruta', 'bus').filter(id=viaje_id_param).first()
        if viaje_obj:
            if not any(v.id == viaje_obj.id for v in viajes_lista):
                viajes_lista.insert(0, viaje_obj)
            liq_activa = Liquidacion.objects.filter(viaje=viaje_obj, estado='activa').prefetch_related('gastos').first()

    menores_listin = PasajeroListinMenor.objects.filter(viaje=viaje_obj) if viaje_obj else PasajeroListinMenor.objects.none()

    return render(request, 'taquilla/liquidar.html', {
        'viajes': viajes_lista,
        'viaje': viaje_obj,
        'liq_activa': liq_activa,
        'porcentaje_empresa': liq_activa.porcentaje_empresa if liq_activa else porcentaje_default,
        'viaje_id_preseleccionado': viaje_id_param,
        'empleado': empleado,
        'tasa_bcv': tasa_bcv,
        'origen_id': origen_id,
        'destino_id': destino_id,
        'gastos_antes': _gastos_ordenados_por_uso('antes'),
        'gastos_despues': _gastos_ordenados_por_uso('despues'),
        'menores_listin': menores_listin,
        'incluir_seguro_en_liquidacion': bool(obtener_parametro('189', default=False)),
        'param_100': Decimal(str(obtener_parametro('100', default='0.00') or '0.00').replace(',', '.')),
        'param_189': bool(obtener_parametro('189', default=False)),
    })

def _gastos_ordenados_por_uso(tipo):
    """Devuelve los TipoGasto activos de esa categoría ordenados por frecuencia de uso."""
    usos = dict(
        GastoLiquidacion.objects.filter(tipo=tipo)
        .values('concepto')
        .annotate(total=Count('id'))
        .values_list('concepto', 'total')
    )
    tipos_gasto = list(TipoGasto.objects.filter(tipo=tipo, activo=True))
    tipos_gasto.sort(key=lambda g: (-usos.get(g.nombre, 0), g.nombre))
    return tipos_gasto

def api_datos_liquidacion(request):
    if not hasattr(request.user, 'usuarioempresa'):
        return JsonResponse({'ok': False, 'error': 'No autorizado'}, status=403)

    viaje_id = request.GET.get('viaje_id')
    if not viaje_id:
        return JsonResponse({'ok': False, 'error': 'Falta viaje_id'}, status=400)

    try:
        empleado = request.user.usuarioempresa
        viaje = Viaje.objects.select_related('bus', 'bus__empresa', 'ruta').get(id=viaje_id)

        liq_activa = Liquidacion.objects.filter(viaje=viaje, estado='activa').prefetch_related('gastos').first()

        numero_bus = liq_activa.bus.numero_bus if liq_activa and liq_activa.bus else (viaje.bus.numero_bus or '')

        dueno_obj = liq_activa.dueno if liq_activa and liq_activa.dueno else viaje.bus.empresa
        dueno_codigo = dueno_obj.codigo if dueno_obj else ''
        dueno_nombre = dueno_obj.nombre if dueno_obj else 'Sin dueño'
        dueno = f"{dueno_codigo} - {dueno_nombre}" if dueno_codigo else dueno_nombre

        conductores = (
            liq_activa.conductores_nombres
            if liq_activa
            else (', '.join([c for c in [viaje.bus.conductor, viaje.bus.asistente] if c]) or 'No especificado')
        )

        boletos_usados = _filtrar_boletos_parametro_206(
            Boleto.objects.filter(
                viaje=viaje,
                estado__in=['usado', 'liquidado']
            ).select_related('asiento', 'transaccion', 'transaccion__oficina_venta').order_by('asiento__numero'),
            viaje
        )

        boletos_no_abordaron = Boleto.objects.filter(
            viaje=viaje,
            estado='vendido'
        ).select_related('asiento').order_by('asiento__numero')

        calc = _calcular_montos_liquidacion_vfp(boletos_usados, empleado.oficina)

        boletos_data = [{
            'id': item['boleto'].id,
            'numero_boleto': item['boleto'].numero_boleto or item['boleto'].codigo_qr[:8],
            'asiento': item['boleto'].asiento.numero,
            'nombre': item['boleto'].pasajero_nombre,
            'cedula': item['boleto'].pasajero_cedula,
            'monto_tarifa_usd': float(item['tarifa_usd']),
            'monto_seguro_usd': float(item['seguro_usd']),
            'comision_oficina': float(item['comision_oficina']),
            'monto_base_liquidar': float(item['monto_base_liquidar']),
            'es_propio': item['es_propio'],
            'oficina_venta': item['oficina_nombre'],
        } for item in calc['items']]

        no_abordaron_data = [{
            'asiento': b.asiento.numero,
            'numero_boleto': b.numero_boleto or '—',
            'nombre': b.pasajero_nombre,
            'cedula': b.pasajero_cedula,
        } for b in boletos_no_abordaron]

        gastos_antes_data = []
        gastos_despues_data = []
        porcentaje_empresa = float(liq_activa.porcentaje_empresa) if liq_activa else None
        observacion = liq_activa.observacion if liq_activa else ''
        numero_liquidacion = liq_activa.numero_liquidacion if liq_activa else ''

        if liq_activa:
            for g in liq_activa.gastos.all():
                if g.tipo == 'antes':
                    gastos_antes_data.append({
                        'concepto': g.concepto,
                        'monto_usd': float(g.monto_usd),
                    })
                else:
                    gastos_despues_data.append({
                        'concepto': g.concepto,
                        'monto_usd': float(g.monto_usd),
                        'monto_bs': float(g.monto_bs) if g.monto_bs is not None else None, 
                        'pertenece_ingresos_socio': bool(g.pertenece_ingresos_socio),
                    })

        tasa_actual = (
            float(liq_activa.tasa_bcv)
            if (liq_activa and liq_activa.tasa_bcv)
            else float(Decimal(str(obtener_parametro('107', default=0) or 0)))
        )

        return JsonResponse({
            'ok': True,
            'bus_id': (liq_activa.bus.id if liq_activa and liq_activa.bus else viaje.bus.id),
            'numero_bus': numero_bus,
            'dueno': dueno,
            'destino_final': viaje.ruta.destino_final,
            'conductores': conductores,
            'porcentaje_empresa': porcentaje_empresa,
            'observacion': observacion,
            'numero_liquidacion': numero_liquidacion,
            'gastos_antes': gastos_antes_data,
            'gastos_despues': gastos_despues_data,
            'boletos': boletos_data,
            'no_abordaron': no_abordaron_data,
            'seguro_local_usd': float(calc['seguro_local_usd']),
            'seguro_externo_usd': float(calc['seguro_externo_usd']),
            'tasa_bcv': tasa_actual,
            'param_100': float(calc['param_100']),
            'param_189': calc['param_189'],
            'aplica_seguro_en_bruto': calc['aplica_seguro_en_bruto'],
            'total_bruto_usd': float(calc['total_bruto_usd']),
            'total_monto_seguro_usd': float(calc['total_monto_seguro_usd']),
            'menos_seguro_usd': float(calc['menos_seguro_usd']),
            'total_neto1_usd': float(calc['total_neto1_usd']),
        })
    except Exception as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=500)
        
@login_required
def api_registrar_impresion_liquidacion(request, liquidacion_id):
    if request.method == 'POST':
        liq = get_object_or_404(Liquidacion, id=liquidacion_id)
        liq.veces_impreso = (liq.veces_impreso or 0) + 1
        liq.save(update_fields=['veces_impreso'])
        return JsonResponse({'ok': True, 'veces_impreso': liq.veces_impreso})
    return JsonResponse({'ok': False}, status=400)

def api_buscar_bus(request):
    """Busca un bus por su número interno y devuelve dueño y ambos conductores."""
    if not hasattr(request.user, 'usuarioempresa'):
        return JsonResponse({'ok': False, 'error': 'No autorizado'}, status=403)

    numero = request.GET.get('numero', '').strip()
    if not numero:
        return JsonResponse({'ok': False, 'error': 'Ingrese un número de bus'}, status=400)

    bus = Bus.objects.select_related('empresa').filter(numero_bus=numero, activo=True).first()
    if not bus and numero.isdigit():
        bus = Bus.objects.select_related('empresa').filter(numero_bus=numero.zfill(4), activo=True).first()

    if not bus:
        return JsonResponse({'ok': False, 'error': 'Bus no encontrado'})

    lista_cond = [c for c in [bus.conductor, bus.asistente] if c]
    return JsonResponse({
        'ok': True,
        'bus_id': bus.id,
        'numero_bus': bus.numero_bus,
        'accionista_codigo': bus.empresa.codigo if bus.empresa else '',
        'accionista_nombre': bus.empresa.nombre if bus.empresa else 'Sin dueño',
        'conductores': ', '.join(lista_cond),
    })


@login_required
@empleado_requerido()
def taquilla_liquidacion_detalle(request, liquidacion_id):
    try:
        empleado = request.user.usuarioempresa
    except UsuarioEmpresa.DoesNotExist:
        messages.error(request, "No tiene permisos.")
        return redirect('core:inicio')

    liquidacion = get_object_or_404(Liquidacion, id=liquidacion_id)
    # ⭐ Lógica de solo lectura para liquidaciones ajenas
    es_solo_lectura = (
        liquidacion.oficina_liquidacion_id != empleado.oficina_id
        and not request.user.is_superuser
        and not (hasattr(request.user, 'usuarioempresa') and request.user.usuarioempresa.rol in ['admin', 'supervisor'])
    )
    gastos = liquidacion.gastos.all().order_by('tipo', 'id')

    boletos = _filtrar_boletos_parametro_206(
        Boleto.objects.filter(
            viaje=liquidacion.viaje,
            estado__in=['liquidado', 'usado']
        ).select_related(
            'asiento',
            'transaccion',
            'transaccion__oficina_venta',
            'transaccion__oficina_destino',
        ).order_by('numero_boleto'),
        liquidacion.viaje
    )

    # Tasa única de referencia para toda el acta y sus notas
    tasa_liquidacion = liquidacion.tasa_bcv or Decimal("0.00")
    if tasa_liquidacion <= 0 and liquidacion.total_bruto_usd and liquidacion.total_bruto_usd > 0:
        tasa_liquidacion = (liquidacion.total_bruto_bs / liquidacion.total_bruto_usd).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )
    if tasa_liquidacion <= 0:
        tasa_liquidacion = Decimal(str(obtener_parametro('107', default=0) or 0))

    calc = _calcular_montos_liquidacion_vfp(boletos, liquidacion.oficina_liquidacion)

    ruta_viaje = getattr(liquidacion.viaje, 'ruta', None)
    destino_final_ruta = (
        getattr(ruta_viaje, 'destino_final', None)
        or getattr(ruta_viaje, 'nombre', '')
    )

    paradas_destino_map = {}
    if ruta_viaje:
        paradas_destino_map = {
            p.orden: p.oficina.nombre
            for p in RutaParada.objects.filter(ruta=ruta_viaje).select_related('oficina')
        }

    boletos_detalle = []
    for item in calc['items']:
        b = item['boleto']
        tx_destino = getattr(getattr(b, 'transaccion', None), 'oficina_destino', None)
        destino_boleto = (
            paradas_destino_map.get(getattr(b, 'orden_destino', None))
            or getattr(tx_destino, 'nombre', None)
            or getattr(b, 'destino_nombre', None)
            or destino_final_ruta
        )
        boletos_detalle.append({
            'asiento': b.asiento.numero,
            'numero_boleto': b.numero_boleto or '—',
            'pasajero': b.pasajero_nombre,
            'cedula': b.pasajero_cedula,
            'oficina': item['oficina_nombre'],
            'es_propio': item['es_propio'],
            'tarifa_usd': item['monto_base_liquidar'],
            'seguro_usd': item['seguro_usd'],
            'destino': destino_boleto,
        })

    total_bruto_usd = calc['total_bruto_usd']
    total_bruto_bs = (
        (total_bruto_usd * tasa_liquidacion).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        if tasa_liquidacion > 0 else Decimal('0.00')
    )
    menos_seguro_usd = calc['menos_seguro_usd']
    total_bruto_neto_usd = calc['total_neto1_usd']
    total_bruto_neto_bs = (
        (total_bruto_neto_usd * tasa_liquidacion).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        if tasa_liquidacion > 0 else Decimal('0.00')
    )

    total_local_usd = calc['total_local_usd']
    total_externo_usd = calc['total_externo_usd']
    seguro_local_usd = calc['seguro_local_usd']
    seguro_externo_usd = calc['seguro_externo_usd']

    pct_empresa = Decimal(str(liquidacion.porcentaje_empresa or '0.00'))
    monto_empresa_neto_usd = (
        total_bruto_neto_usd * (pct_empresa / Decimal('100'))
    ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    neto_a_pagar_neto_usd = (
        total_bruto_neto_usd
        - Decimal(str(liquidacion.total_gastos_antes_usd or '0.00'))
        - monto_empresa_neto_usd
        - Decimal(str(liquidacion.total_gastos_despues_usd or '0.00'))
    ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    neto_a_pagar_neto_bs = (
        (neto_a_pagar_neto_usd * tasa_liquidacion).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        if tasa_liquidacion > 0 else Decimal('0.00')
    )

    seguro_local_bs = (seguro_local_usd * tasa_liquidacion).quantize(Decimal('0.01')) if tasa_liquidacion > 0 else Decimal('0.00')
    seguro_externo_bs = (seguro_externo_usd * tasa_liquidacion).quantize(Decimal('0.01')) if tasa_liquidacion > 0 else Decimal('0.00')
    menores_listin = PasajeroListinMenor.objects.filter(viaje=liquidacion.viaje)

    nombre_empresa = str(obtener_parametro('1', default='') or '').strip()
    if not nombre_empresa:
        nombre_empresa = (
            getattr(getattr(liquidacion.oficina_liquidacion, 'empresa', None), 'nombre', None)
            or liquidacion.oficina_liquidacion.nombre
            or 'Viba-Web'
        )
    rif_empresa = str(obtener_parametro('2', default='') or '').strip()

    gastos_despues_normales = [
        g for g in gastos if g.tipo == 'despues' and not g.pertenece_ingresos_socio
    ]
    gastos_ingresos_socio = [
        g for g in gastos if g.pertenece_ingresos_socio
    ]
    
    total_ingresos_socio_bs_exacto = sum(
        (
            g.monto_bs if g.monto_bs is not None
            else (g.monto_usd * tasa_liquidacion if tasa_liquidacion > 0 else Decimal('0.00'))
        )
        for g in gastos_ingresos_socio
    )
    
    total_ingresos_socio_usd = sum(
        (g.monto_usd for g in gastos_ingresos_socio), Decimal('0.00')
    )

    notas_requeridas = []
    if seguro_local_usd > 0 or monto_empresa_neto_usd > 0:
        notas_requeridas.append('seguro_pct')
    if gastos_despues_normales:
        notas_requeridas.append('despues')
    if gastos_ingresos_socio:
        notas_requeridas.append('socio')

    numeros_notas = _asignar_numeros_notas_debito_oficina(
        liquidacion,
        notas_requeridas,
    )

    imprimir_notas_debito = bool(obtener_parametro('190', default=True))

    plantilla_concepto_nd = str(
        obtener_parametro(
            '191',
            default='Tome nota que en esta fecha hemos procedido a efectuar un debito a su cuenta por concepto  de  liquidacion NRO.'
        ) or 'Tome nota que en esta fecha hemos procedido a efectuar un debito a su cuenta por concepto  de  liquidacion NRO.'
    ).strip()

    nro_liq_str = str(liquidacion.numero_liquidacion or '').strip()
    if nro_liq_str and nro_liq_str not in plantilla_concepto_nd:
        sep = '' if plantilla_concepto_nd.endswith(('.', ':')) else ' '
        concepto_nd_liquidacion = f"{plantilla_concepto_nd}{sep}{nro_liq_str}"
    else:
        concepto_nd_liquidacion = plantilla_concepto_nd

    total_nota_seguro_pct_usd = (
        (seguro_local_usd or Decimal('0.00'))
        + (monto_empresa_neto_usd or Decimal('0.00'))
    )
    total_gastos_despues_normales_usd = sum(
        (g.monto_usd for g in gastos_despues_normales), Decimal('0.00')
    )
    
    total_gastos_despues_normales_bs_exacto = sum(
        (
            g.monto_bs if g.monto_bs is not None
            else (g.monto_usd * tasa_liquidacion if tasa_liquidacion > 0 else Decimal('0.00'))
        )
        for g in gastos_despues_normales
    )

    total_pasajeros_listin = len(boletos_detalle) + menores_listin.count()

    return render(request, 'taquilla/liquidacion_detalle.html', {
        'liquidacion': liquidacion,
        'gastos': gastos,
        'boletos_detalle': boletos_detalle,
        'aplica_seguro_en_bruto': calc['aplica_seguro_en_bruto'],
        'total_bruto_usd': total_bruto_usd,
        'total_bruto_bs': total_bruto_bs,
        'menos_seguro_usd': menos_seguro_usd,
        'total_bruto_neto_usd': total_bruto_neto_usd,
        'total_bruto_neto_bs': total_bruto_neto_bs,
        'monto_empresa_neto_usd': monto_empresa_neto_usd,
        'neto_a_pagar_neto_usd': neto_a_pagar_neto_usd,
        'neto_a_pagar_neto_bs': neto_a_pagar_neto_bs,
        'total_local_usd': total_local_usd,
        'total_externo_usd': total_externo_usd,
        'seguro_local_usd': seguro_local_usd,
        'seguro_local_bs': seguro_local_bs,
        'seguro_externo_usd': seguro_externo_usd,
        'seguro_externo_bs': seguro_externo_bs,
        'menores_listin': menores_listin,
        'auto_imprimir_listin': request.GET.get('imprimir_listin') == '1',
        'nombre_empresa': nombre_empresa,
        'rif_empresa': rif_empresa,
        'logo_impresion_url': _resolver_url_logo('154', '150'),
        'tasa_liquidacion': tasa_liquidacion,
        'gastos_despues_normales': gastos_despues_normales,
        'gastos_ingresos_socio': gastos_ingresos_socio,
        'total_ingresos_socio_usd': total_ingresos_socio_usd,
        'nota_seguro_pct_num': numeros_notas.get('seguro_pct'),
        'nota_despues_num': numeros_notas.get('despues'),
        'nota_socio_num': numeros_notas.get('socio'),
        'incluir_seguro_en_liquidacion': calc['param_189'],
        'total_seguro_liquidacion': calc['total_monto_seguro_usd'],
        'imprimir_notas_debito': imprimir_notas_debito,
        'concepto_nd_liquidacion': concepto_nd_liquidacion,
        'total_nota_seguro_pct_usd': total_nota_seguro_pct_usd,
        'total_gastos_despues_normales_usd': total_gastos_despues_normales_usd,
        'total_pasajeros_listin': total_pasajeros_listin,
        'es_solo_lectura': es_solo_lectura,
        'total_ingresos_socio_bs_exacto': total_ingresos_socio_bs_exacto,
        'total_gastos_despues_normales_bs_exacto': total_gastos_despues_normales_bs_exacto,
    })

    
        
from django.db import transaction
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from .models import Oficina, Parametro
from .permissions import empleado_requerido


def _avanzar_correlativo_maleta(contador, cantidad_tickets):
    """
    Genera `cantidad_tickets` códigos correlativos: 001A..999A, 001B..999B, ...
    Actualiza `contador.ultimo_numero` y `contador.letra_actual` en memoria.
    """
    codigos = []
    num = contador.ultimo_numero
    letra = (contador.letra_actual or 'A').upper()

    for _ in range(cantidad_tickets):
        num += 1
        if num > 999:
            num = 1
            letra = 'A' if letra >= 'Z' else chr(ord(letra) + 1)
        codigos.append(f"{num:03d}{letra}")

    contador.ultimo_numero = num
    contador.letra_actual = letra
    return codigos


def _proximo_correlativo_maleta(contador):
    num = contador.ultimo_numero + 1
    letra = (contador.letra_actual or 'A').upper()
    if num > 999:
        num = 1
        letra = 'A' if letra >= 'Z' else chr(ord(letra) + 1)
    return f"{num:03d}{letra}"

@login_required
@empleado_requerido()
def taquilla_tickets_maleta(request):
    empleado = request.user.usuarioempresa
    oficina_usuario = empleado.oficina

    # Todas las oficinas activas, colocando primero la del taquillero logueado
    otras_oficinas = list(
        Oficina.objects.filter(activa=True).exclude(id=oficina_usuario.id).order_by('nombre')
    )
    oficinas = [oficina_usuario] + otras_oficinas

    contador, _ = ContadorTicketMaleta.objects.get_or_create(id=1)

    if request.method == 'POST':
        oficina_id = request.POST.get('oficina_id')
        try:
            cantidad_hojas = int(request.POST.get('cantidad_hojas', 1))
        except (TypeError, ValueError):
            cantidad_hojas = 0

        if cantidad_hojas < 1 or cantidad_hojas > 50:
            messages.error(request, 'Indique una cantidad válida de hojas (entre 1 y 50).')
            return redirect('core:taquilla_tickets_maleta')

        oficina_sel = get_object_or_404(Oficina, id=oficina_id)
        total_tickets = cantidad_hojas * 10

        with transaction.atomic():
            contador_lock, _ = ContadorTicketMaleta.objects.select_for_update().get_or_create(id=1)
            codigos = _avanzar_correlativo_maleta(contador_lock, total_tickets)
            contador_lock.save()

        # Agrupar de 10 en 10 (1 hoja Carta = 10 tickets)
        hojas = [codigos[i:i + 10] for i in range(0, len(codigos), 10)]

        request.session['tickets_maleta_imprimir'] = {
            'oficina_nombre': oficina_sel.nombre.upper(),
            'oficina_codigo': getattr(oficina_sel, 'codigo', ''),
            'hojas': hojas,
            'desde': codigos[0],
            'hasta': codigos[-1],
            'total_tickets': total_tickets,
        }
        return redirect('core:taquilla_tickets_maleta_imprimir')

    context = {
        'oficinas': oficinas,
        'oficina_default': oficina_usuario,
        'proximo_codigo': _proximo_correlativo_maleta(contador),
        'opciones_hojas': range(1, 21),  # 1 a 20 hojas (10 a 200 tickets)
    }
    return render(request, 'taquilla/tickets_maleta.html', context)

@login_required
@empleado_requerido()
def taquilla_tickets_maleta_imprimir(request):
    lote = request.session.pop('tickets_maleta_imprimir', None)
    if not lote:
        messages.warning(request, 'No hay tickets de maleta pendientes por imprimir o el lote ya fue consumido.')
        return redirect('core:taquilla_tickets_maleta')

    nombre_empresa, logo_empresa_url = _obtener_datos_empresa_maleta()

    context = {
        'lote': lote,
        'nombre_empresa': nombre_empresa,
        'logo_empresa_url': logo_empresa_url,
    }
    return render(request, 'taquilla/tickets_maleta_imprimir.html', context)
    
from django.templatetags.static import static
from .models import Parametro


def _obtener_datos_empresa_maleta():
    params = {
        str(p.codigo).strip(): p
        for p in Parametro.objects.filter(codigo__in=['1', '154', '150', '160'], activo=True)
    }

    p_nombre = params.get('1')
    p_titulo = params.get('160')
    nombre_empresa = (
        (p_nombre.valor_texto if p_nombre and p_nombre.valor_texto else None)
        or (p_titulo.valor_texto if p_titulo and p_titulo.valor_texto else None)
        or 'Viba-Web'
    ).strip()

    p_logo_print = params.get('154')
    p_logo_nav = params.get('150')
    logo_raw = ''
    for p in (p_logo_print, p_logo_nav):
        val = (p.valor_texto or '').strip() if p and p.valor_texto else ''
        if val and not val.startswith('bi-'):
            logo_raw = val
            break

    logo_url = ''
    if logo_raw:
        if logo_raw.startswith(('http://', 'https://', '/')):
            logo_url = logo_raw
        else:
            # Si viene con subruta (ej. "iconos/logo_merida.png") o solo el archivo ("logo_merida.png")
            ruta_rel = logo_raw if '/' in logo_raw or '\\' in logo_raw else f"img/iconos/{logo_raw}"
            logo_url = static(ruta_rel.lstrip('/'))

    return nombre_empresa, logo_url

def _avanzar_correlativo_oficina_maleta(oficina_lock, cantidad_tickets):
    """
    Avanza el contador individual de la oficina: 001A..999A, 001B..999B, ...
    Modifica `ultimo_numero_maleta` y `letra_actual_maleta` en `oficina_lock`.
    """
    codigos = []
    num = oficina_lock.ultimo_numero_maleta
    letra = (oficina_lock.letra_actual_maleta or 'A').upper()

    for _ in range(cantidad_tickets):
        num += 1
        if num > 999:
            num = 1
            letra = 'A' if letra >= 'Z' else chr(ord(letra) + 1)
        codigos.append(f"{num:03d}{letra}")

    oficina_lock.ultimo_numero_maleta = num
    oficina_lock.letra_actual_maleta = letra
    return codigos


@empleado_requerido()
def taquilla_tickets_maleta(request):
    empleado = request.user.usuarioempresa
    oficina_usuario = empleado.oficina

    # Todas las oficinas activas, colocando primero la del taquillero logueado
    otras_oficinas = list(
        Oficina.objects.filter(activa=True).exclude(id=oficina_usuario.id).order_by('nombre')
    )
    oficinas = [oficina_usuario] + otras_oficinas

    if request.method == 'POST':
        oficina_id = request.POST.get('oficina_id')
        try:
            cantidad_hojas = int(request.POST.get('cantidad_hojas', 1))
        except (TypeError, ValueError):
            cantidad_hojas = 0

        if cantidad_hojas < 1 or cantidad_hojas > 50:
            messages.error(request, 'Indique una cantidad válida de hojas (entre 1 y 50).')
            return redirect('core:taquilla_tickets_maleta')

        total_tickets = cantidad_hojas * 10

        with transaction.atomic():
            oficina_lock = get_object_or_404(
                Oficina.objects.select_for_update(),
                id=oficina_id,
            )
            codigos = _avanzar_correlativo_oficina_maleta(oficina_lock, total_tickets)
            oficina_lock.save(update_fields=['ultimo_numero_maleta', 'letra_actual_maleta'])

        hojas = [codigos[i:i + 10] for i in range(0, len(codigos), 10)]

        request.session['tickets_maleta_imprimir'] = {
            'oficina_id': oficina_lock.id,
            'oficina_nombre': oficina_lock.nombre.upper(),
            'oficina_codigo': getattr(oficina_lock, 'codigo', ''),
            'hojas': hojas,
            'desde': codigos[0],
            'hasta': codigos[-1],
            'total_tickets': total_tickets,
        }
        return redirect('core:taquilla_tickets_maleta_imprimir')

    # Mapa id -> próximo código para actualizar el aviso en pantalla si el usuario cambia de oficina en el select
    proximos_por_oficina = {
        str(ofi.id): ofi.proximo_codigo_maleta() for ofi in oficinas
    }

    context = {
        'oficinas': oficinas,
        'oficina_default': oficina_usuario,
        'proximo_codigo': oficina_usuario.proximo_codigo_maleta(),
        'proximos_por_oficina': proximos_por_oficina,
        'opciones_hojas': range(1, 21),
    }
    return render(request, 'taquilla/tickets_maleta.html', context)
    
def _filtrar_boletos_parametro_206(boletos_qs, viaje):
    """
    Si el parámetro lógico '206' está activo (Sí / True), permite boletos de otras fechas
    (misma u otra oficina). Si está desactivado (No / False), excluye boletos de otras fechas.
    """
    permitir_otras_fechas = bool(obtener_parametro('206', default=False))
    if permitir_otras_fechas:
        return boletos_qs

    fecha_referencia = viaje.fecha
    ids_validos = []
    for b in boletos_qs:
        fecha_boleto = None
        if getattr(b, 'fecha_venta', None):
            fecha_boleto = timezone.localtime(b.fecha_venta).date()
        elif b.transaccion and getattr(b.transaccion, 'fecha_confirmacion', None):
            fecha_boleto = timezone.localtime(b.transaccion.fecha_confirmacion).date()

        if fecha_boleto is None or fecha_boleto == fecha_referencia:
            ids_validos.append(b.id)

    return boletos_qs.filter(id__in=ids_validos)
    
def _resolver_url_logo(codigo_preferido='154', codigo_respaldo='150'):
    logo_raw = str(obtener_parametro(codigo_preferido, default='') or '').strip()
    if not logo_raw and codigo_respaldo:
        logo_raw = str(obtener_parametro(codigo_respaldo, default='') or '').strip()

    if not logo_raw or logo_raw.startswith('bi-'):
        return ''

    if logo_raw.startswith(('http://', 'https://', '/')):
        return logo_raw

    ruta_rel = logo_raw if '/' in logo_raw or '\\' in logo_raw else f"img/iconos/{logo_raw}"
    return static(ruta_rel.lstrip('/'))
    
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

DOS_DECIMALES = Decimal("0.01")


def _parsear_monto_decimal(valor_raw):
    if valor_raw is None:
        return Decimal("0.00")
    texto = str(valor_raw).strip().replace("$", "").replace("Bs.", "").replace(" ", "")
    if not texto:
        return Decimal("0.00")
    # Maneja formatos tipo "1.250,50" -> "1250.50", "1,250.50" -> "1250.50" o "15,00" -> "15.00"
    if "," in texto and "." in texto:
        if texto.rfind(",") > texto.rfind("."):
            texto = texto.replace(".", "").replace(",", ".")
        else:
            texto = texto.replace(",", "")
    elif "," in texto:
        texto = texto.replace(",", ".")
    try:
        return Decimal(texto).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return Decimal("0.00")
        
def _asignar_numeros_notas_debito_oficina(liquidacion, notas_requeridas):
    """
    Devuelve {tipo_nota: numero_nota} para `liquidacion` usando el contador propio
    de `liquidacion.oficina_liquidacion`.
    - Las notas ya asignadas a esta liquidación conservan su número original.
    - Solo se reserva correlativo nuevo si aparece un `tipo_nota` que esta
      liquidación no tenía antes.
    """
    existentes = {
        nd.tipo_nota: nd.numero_nota
        for nd in NotaDebitoLiquidacion.objects.filter(liquidacion=liquidacion)
    }

    # Solo notas requeridas que aún no tienen número asignado en esta liquidación
    faltantes = [t for t in notas_requeridas if t not in existentes]
    if not faltantes:
        return existentes

    with transaction.atomic():
        oficina_lock = Oficina.objects.select_for_update().get(
            id=liquidacion.oficina_liquidacion_id
        )
        actual = int(oficina_lock.ultimo_numero_nota_debito or 0)

        for tipo_nota in faltantes:
            # Doble verificación dentro del lock por si hubo concurrencia
            nd_existente = NotaDebitoLiquidacion.objects.filter(
                liquidacion=liquidacion,
                tipo_nota=tipo_nota,
            ).first()
            if nd_existente:
                existentes[tipo_nota] = nd_existente.numero_nota
                continue

            actual += 1
            nd = NotaDebitoLiquidacion.objects.create(
                liquidacion=liquidacion,
                oficina=oficina_lock,
                tipo_nota=tipo_nota,
                numero_nota=actual,
            )
            existentes[tipo_nota] = nd.numero_nota

        if actual > int(oficina_lock.ultimo_numero_nota_debito or 0):
            oficina_lock.ultimo_numero_nota_debito = actual
            oficina_lock.save(update_fields=['ultimo_numero_nota_debito'])

    return existentes
    
@login_required
@empleado_requerido()
def taquilla_reimprimir_boleto(request):
    try:
        empleado = request.user.usuarioempresa
    except UsuarioEmpresa.DoesNotExist:
        messages.error(request, "No tiene permisos para acceder a la taquilla.")
        return redirect('core:inicio')

    rif_empresa = str(obtener_parametro('2', default='') or '').strip()
    logo_url = _resolver_url_logo('154', '150')

    if request.method == 'POST':
        busqueda = (request.POST.get('numero_boleto') or '').strip()
        if not busqueda:
            messages.error(request, "Ingresa el número o serial del boleto a reimprimir.")
            return render(request, 'taquilla/reimprimir_boleto.html', {'rif_empresa': rif_empresa})

        boleto = Boleto.objects.select_related(
            'transaccion', 'transaccion__viaje', 'transaccion__viaje__ruta',
            'transaccion__viaje__bus', 'transaccion__oficina_venta',
            'transaccion__vendido_por', 'asiento'
        ).filter(
            models.Q(numero_boleto__iexact=busqueda) | models.Q(codigo_qr__iexact=busqueda)
        ).first()

        if not boleto:
            messages.error(request, f"No se encontró ningún boleto con el serial '{busqueda}'.")
            return render(request, 'taquilla/reimprimir_boleto.html', {'rif_empresa': rif_empresa})

        # Si tu modelo Boleto tiene campo `reimpresiones` (IntegerField), descomenta estas 2 líneas:
        # boleto.reimpresiones = (boleto.reimpresiones or 0) + 1
        # boleto.save(update_fields=['reimpresiones'])

        transaccion = boleto.transaccion
        pagos = transaccion.pagos.all()
        boleto.imagen_qr = generar_imagen_qr_base64(boleto.codigo_qr)

        if boleto.orden_origen:
            parada_origen = transaccion.viaje.ruta.paradas.filter(orden=boleto.orden_origen).first()
            boleto.origen_nombre = parada_origen.oficina.nombre if parada_origen else transaccion.viaje.ruta.origen.nombre
        else:
            boleto.origen_nombre = transaccion.viaje.ruta.origen.nombre

        if boleto.orden_destino:
            parada_destino = transaccion.viaje.ruta.paradas.filter(orden=boleto.orden_destino).first()
            boleto.destino_nombre = parada_destino.oficina.nombre if parada_destino else 'Sin destino'
        else:
            boleto.destino_nombre = 'Sin destino'
            
        dominio_web_empresa = str(obtener_parametro('6', default='') or '').strip()

        return render(request, 'taquilla/confirmacion.html', {
            'transaccion': transaccion,
            'boletos': [boleto],
            'pagos': pagos,
            'empleado': empleado,
            'fecha_venta': transaccion.fecha_creacion,
            'formato_impresion': obtener_parametro('176', default=1),
            'logo_empresa_url': logo_url,
            'rif_empresa': rif_empresa,
            'auto_imprimir': True,
            'es_reimpresion': True,
            'dominio_web_empresa': dominio_web_empresa,
        })

    return render(request, 'taquilla/reimprimir_boleto.html', {
        'rif_empresa': rif_empresa,
    })

@login_required
@empleado_requerido()
def taquilla_liquidaciones_lista(request):
    try:
        empleado = request.user.usuarioempresa
    except UsuarioEmpresa.DoesNotExist:
        messages.error(request, "No tiene permisos.")
        return redirect('core:inicio')

    oficina_id = (request.GET.get('oficina') or '').strip()
    fecha_str = (request.GET.get('fecha') or '').strip()
    numero_q = (request.GET.get('numero') or '').strip()
    bus_q = (request.GET.get('bus') or '').strip()
    estado_q = (request.GET.get('estado') or '').strip()

    qs = (
        Liquidacion.objects.select_related(
            'viaje', 'viaje__ruta', 'bus', 'oficina_liquidacion', 'dueno', 'liquidado_por'
        )
        .order_by('-fecha_liquidacion', '-id')
    )

    if oficina_id:
        qs = qs.filter(oficina_liquidacion_id=oficina_id)

    if fecha_str:
        qs = qs.filter(fecha_liquidacion__date=fecha_str)

    if numero_q:
        qs = qs.filter(numero_liquidacion__icontains=numero_q)

    if bus_q:
        qs = qs.filter(
            Q(bus__numero_bus__icontains=bus_q) | Q(bus__placa__icontains=bus_q)
        )

    if estado_q in ['activa', 'anulada']:
        qs = qs.filter(estado=estado_q)

    liquidaciones = list(qs[:150])
    for liq in liquidaciones:
        liq.es_solo_lectura = (
            liq.oficina_liquidacion_id != empleado.oficina_id
            and not request.user.is_superuser
        )

    oficinas = Oficina.objects.filter(activa=True).order_by('nombre')

    return render(request, 'taquilla/liquidaciones_lista.html', {
        'empleado': empleado,
        'liquidaciones': liquidaciones,
        'oficinas': oficinas,
        'filtro_oficina': oficina_id,
        'filtro_fecha': fecha_str,
        'filtro_numero': numero_q,
        'filtro_bus': bus_q,
        'filtro_estado': estado_q,
    })

def _construir_reporte_ventas_boletos(boletos_qs, moneda='usd', tasa_fallback=Decimal('0.00')):
    """
    Calcula filas y totales de boletos para reportes de ventas.
    - Ordena por numero_boleto y coloca los boletos 'anulado' al final en negativo.
    - No expone nombre, cédula ni teléfono de pasajero.
    """
    moneda_norm = 'bs' if str(moneda).lower() == 'bs' else 'usd'
    tasa_def = Decimal(str(tasa_fallback or '0.00'))

    metodos_display = dict(Pago.METODOS)
    boletos_lista = list(boletos_qs)

    def _clave_orden(b):
        es_anulado = 1 if b.estado == 'anulado' else 0
        num_str = (b.numero_boleto or '').strip()
        return (es_anulado, num_str, b.id)

    boletos_lista.sort(key=_clave_orden)

    filas = []
    totales = {
        'cantidad_activos': 0,
        'cantidad_anulados': 0,
        'tarifa_original': Decimal('0.00'),
        'descuento_manual': Decimal('0.00'),
        'pago_pistero': Decimal('0.00'),
        'tarifa_neta': Decimal('0.00'),
        'seguro': Decimal('0.00'),
        'total_boleto': Decimal('0.00'),
    }

    for b in boletos_lista:
        signo = Decimal('-1') if b.estado == 'anulado' else Decimal('1')

        tasa_b = Decimal(str(b.tasa_bcv or '0'))
        if tasa_b <= 0:
            tx_tasa = Decimal(str(getattr(b.transaccion, 'tasa_bcv', None) or '0'))
            tasa_b = tx_tasa if tx_tasa > 0 else tasa_def

        factor = tasa_b if (moneda_norm == 'bs' and tasa_b > 0) else Decimal('1')

        # Tarifa original base del boleto
        tarifa_orig_usd = Decimal(str(b.tarifa_original_usd or '0'))
        if tarifa_orig_usd <= 0:
            tarifa_orig_usd = (
                Decimal(str(b.monto_tarifa_usd or '0'))
                + Decimal(str(b.monto_descuento_usd or '0'))
                + Decimal(str(b.comision_pistero_usd or '0'))
            )

        desc_manual_usd = Decimal(str(b.monto_descuento_usd or '0'))
        pago_pistero_usd = Decimal(str(b.comision_pistero_usd or '0'))
        seguro_usd = Decimal(str(b.monto_seguro_usd or '0'))

        # Tarifa original menos descuento manual y menos pago del pistero
        tarifa_neta_usd = max(
            Decimal('0.00'),
            tarifa_orig_usd - desc_manual_usd - pago_pistero_usd
        )
        total_boleto_usd = tarifa_neta_usd + seguro_usd

        tarifa_orig_val = (tarifa_orig_usd * factor * signo).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        desc_manual_val = (desc_manual_usd * factor * signo).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        pago_pistero_val = (pago_pistero_usd * factor * signo).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        tarifa_neta_val = (tarifa_neta_usd * factor * signo).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        seguro_val = (seguro_usd * factor * signo).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        total_boleto_val = (total_boleto_usd * factor * signo).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

        if b.estado == 'anulado':
            totales['cantidad_anulados'] += 1
        else:
            totales['cantidad_activos'] += 1

        totales['tarifa_original'] += tarifa_orig_val
        totales['descuento_manual'] += desc_manual_val
        totales['pago_pistero'] += pago_pistero_val
        totales['tarifa_neta'] += tarifa_neta_val
        totales['seguro'] += seguro_val
        totales['total_boleto'] += total_boleto_val

        pagos_tx = list(b.transaccion.pagos.all()) if b.transaccion else []
        if pagos_tx:
            metodos_str = ', '.join(
                dict.fromkeys(metodos_display.get(p.metodo, p.metodo) for p in pagos_tx if p.metodo)
            ) or '—'
        else:
            metodos_str = '—'

        oficina_nombre = '—'
        if b.transaccion and b.transaccion.oficina_venta:
            oficina_nombre = f"{b.transaccion.oficina_venta.codigo} - {b.transaccion.oficina_venta.nombre}"
        elif getattr(b.vendido_por, 'usuarioempresa', None) and b.vendido_por.usuarioempresa.oficina:
            of_emp = b.vendido_por.usuarioempresa.oficina
            oficina_nombre = f"{of_emp.codigo} - {of_emp.nombre}"

        taquillero_nombre = '—'
        if b.vendido_por:
            taquillero_nombre = b.vendido_por.get_full_name() or b.vendido_por.username

        filas.append({
            'numero_boleto': b.numero_boleto or f"ID-{b.id}",
            'asiento': b.asiento.numero if b.asiento else '—',
            'estado': b.estado,
            'es_anulado': b.estado == 'anulado',
            'oficina': oficina_nombre,
            'taquillero': taquillero_nombre,
            'forma_pago': metodos_str,
            'tarifa_original': tarifa_orig_val,
            'descuento_manual': desc_manual_val,
            'pago_pistero': pago_pistero_val,
            'tarifa_neta': tarifa_neta_val,
            'seguro': seguro_val,
            'total_boleto': total_boleto_val,
        })

    return filas, totales, moneda_norm


def _parsear_rango_fechas(desde_str, hasta_str):
    hoy = timezone.localtime(timezone.now()).date()
    try:
        fecha_desde = datetime.strptime(desde_str, '%Y-%m-%d').date() if desde_str else hoy
    except ValueError:
        fecha_desde = hoy

    try:
        fecha_hasta = datetime.strptime(hasta_str, '%Y-%m-%d').date() if hasta_str else fecha_desde
    except ValueError:
        fecha_hasta = fecha_desde

    if fecha_hasta < fecha_desde:
        fecha_desde, fecha_hasta = fecha_hasta, fecha_desde

    tz = timezone.get_current_timezone()
    inicio_dt = timezone.make_aware(datetime.combine(fecha_desde, time.min), tz)
    fin_dt = timezone.make_aware(datetime.combine(fecha_hasta, time.max), tz)
    return fecha_desde, fecha_hasta, inicio_dt, fin_dt


@login_required
@empleado_requerido()
def taquilla_reporte_ventas_taquillero(request):
    try:
        empleado = request.user.usuarioempresa
    except UsuarioEmpresa.DoesNotExist:
        messages.error(request, "No tiene permisos.")
        return redirect('core:inicio')

    desde_str = (request.GET.get('desde') or '').strip()
    hasta_str = (request.GET.get('hasta') or '').strip()
    moneda = (request.GET.get('moneda') or 'usd').strip().lower()
    usuario_id_str = (request.GET.get('usuario_id') or '').strip()

    fecha_desde, fecha_hasta, inicio_dt, fin_dt = _parsear_rango_fechas(desde_str, hasta_str)

    if usuario_id_str.isdigit():
        usuario_id_sel = int(usuario_id_str)
    else:
        usuario_id_sel = request.user.id

    empleados_qs = UsuarioEmpresa.objects.select_related('user', 'oficina').filter(activo=True).order_by('user__first_name', 'user__username')

    boletos_qs = (
        Boleto.objects.filter(
            vendido_por_id=usuario_id_sel,
            fecha_venta__gte=inicio_dt,
            fecha_venta__lte=fin_dt,
        )
        .exclude(estado='pendiente_verificacion')
        .select_related('asiento', 'vendido_por', 'vendido_por__usuarioempresa', 'vendido_por__usuarioempresa__oficina', 'transaccion', 'transaccion__oficina_venta')
        .prefetch_related(Prefetch('transaccion__pagos', queryset=Pago.objects.all()))
    )

    tasa_fallback = Decimal(str(obtener_parametro('107', default=0) or 0))
    filas, totales, moneda_norm = _construir_reporte_ventas_boletos(boletos_qs, moneda=moneda, tasa_fallback=tasa_fallback)

    usuario_sel = empleados_qs.filter(user_id=usuario_id_sel).first()
    nombre_taquillero = (
        (usuario_sel.user.get_full_name() or usuario_sel.user.username)
        if usuario_sel else request.user.get_full_name() or request.user.username
    )

    return render(request, 'taquilla/reporte_ventas.html', {
        'titulo_reporte': 'Reporte de Ventas por Taquillero',
        'tipo_reporte': 'taquillero',
        'empleado': empleado,
        'empleados': empleados_qs,
        'usuario_id_sel': usuario_id_sel,
        'nombre_taquillero': nombre_taquillero,
        'desde': fecha_desde.strftime('%Y-%m-%d'),
        'hasta': fecha_hasta.strftime('%Y-%m-%d'),
        'moneda': moneda_norm,
        'simbolo_moneda': 'Bs.' if moneda_norm == 'bs' else '$',
        'filas': filas,
        'totales': totales,
    })


@login_required
@empleado_requerido()
def taquilla_reporte_ventas_oficina(request):
    try:
        empleado = request.user.usuarioempresa
    except UsuarioEmpresa.DoesNotExist:
        messages.error(request, "No tiene permisos.")
        return redirect('core:inicio')

    desde_str = (request.GET.get('desde') or '').strip()
    hasta_str = (request.GET.get('hasta') or '').strip()
    moneda = (request.GET.get('moneda') or 'usd').strip().lower()
    oficina_id_str = (request.GET.get('oficina_id') or '').strip()

    fecha_desde, fecha_hasta, inicio_dt, fin_dt = _parsear_rango_fechas(desde_str, hasta_str)

    if oficina_id_str.isdigit():
        oficina_id_sel = int(oficina_id_str)
    else:
        oficina_id_sel = empleado.oficina_id

    oficinas_qs = Oficina.objects.filter(activa=True).order_by('nombre')

    boletos_qs = (
        Boleto.objects.filter(
            fecha_venta__gte=inicio_dt,
            fecha_venta__lte=fin_dt,
        )
        .filter(
            Q(transaccion__oficina_venta_id=oficina_id_sel)
            | Q(transaccion__oficina_venta__isnull=True, vendido_por__usuarioempresa__oficina_id=oficina_id_sel)
        )
        .exclude(estado='pendiente_verificacion')
        .select_related('asiento', 'vendido_por', 'vendido_por__usuarioempresa', 'vendido_por__usuarioempresa__oficina', 'transaccion', 'transaccion__oficina_venta')
        .prefetch_related(Prefetch('transaccion__pagos', queryset=Pago.objects.all()))
    )

    tasa_fallback = Decimal(str(obtener_parametro('107', default=0) or 0))
    filas, totales, moneda_norm = _construir_reporte_ventas_boletos(boletos_qs, moneda=moneda, tasa_fallback=tasa_fallback)

    oficina_sel = oficinas_qs.filter(id=oficina_id_sel).first()
    nombre_oficina = f"{oficina_sel.codigo} - {oficina_sel.nombre}" if oficina_sel else empleado.oficina.nombre

    return render(request, 'taquilla/reporte_ventas.html', {
        'titulo_reporte': 'Reporte de Ventas por Oficina',
        'tipo_reporte': 'oficina',
        'empleado': empleado,
        'oficinas': oficinas_qs,
        'oficina_id_sel': oficina_id_sel,
        'nombre_oficina': nombre_oficina,
        'desde': fecha_desde.strftime('%Y-%m-%d'),
        'hasta': fecha_hasta.strftime('%Y-%m-%d'),
        'moneda': moneda_norm,
        'simbolo_moneda': 'Bs.' if moneda_norm == 'bs' else '$',
        'filas': filas,
        'totales': totales,
    })


def _apikey_valida(request):
    esperada = getattr(settings, "BNC_API_KEY", "") or ""
    recibida = request.headers.get("x-api-key") or ""
    if not esperada or not recibida:
        return False
    return hmac.compare_digest(recibida.strip(), esperada.strip())


def _extraer_datos_notificacion(payload):
    """
    Normaliza campos comunes y específicos de NotificationPush V2.0
    para P2P (Pago Móvil) y TRF/DEP (Transferencia/Depósito).
    """
    referencia = (
        payload.get("OriginBankReference")
        or payload.get("DestinyBankReference")
        or payload.get("Reference")
        or ""
    )
    monto_bs = payload.get("Amount")

    # Campos específicos P2P
    client_phone = payload.get("ClientPhone") or ""
    concept = payload.get("Concept") or ""
    client_id = payload.get("ClientID") or ""
    commerce_phone = payload.get("CommercePhone") or ""

    # Campos específicos TRF/DEP
    debtor_account = payload.get("DebtorAccount") or ""
    debtor_id = payload.get("DebtorID") or ""
    creditor_account = payload.get("CreditorAccount") or ""

    # Detección orientativa del tipo de notificación
    if client_phone or commerce_phone or concept:
        tipo_notif = "P2P"
    elif debtor_account or creditor_account:
        tipo_notif = "TRF_DEP"
    else:
        tipo_notif = "DESCONOCIDO"

    detalle = {
        "tipo_notif": tipo_notif,
        "client_phone": str(client_phone).strip(),
        "concept": str(concept).strip(),
        "client_id": str(client_id).strip(),
        "commerce_phone": str(commerce_phone).strip(),
        "debtor_account": str(debtor_account).strip(),
        "debtor_id": str(debtor_id).strip(),
        "creditor_account": str(creditor_account).strip(),
    }
    return str(referencia).strip(), monto_bs, detalle


def _confirmar_transaccion_atomica(referencia_o_codigo, monto_notif_bs=None, detalle=None):
    if not referencia_o_codigo:
        return "referencia_vacia"

    detalle = detalle or {}

    with transaction.atomic():
        transaccion = (
            Transaccion.objects.select_for_update()
            .filter(codigo=referencia_o_codigo)
            .first()
        )
        if not transaccion:
            pago_match = (
                Pago.objects.select_related("transaccion")
                .filter(referencia=referencia_o_codigo)
                .first()
            )
            if pago_match:
                transaccion = (
                    Transaccion.objects.select_for_update()
                    .filter(pk=pago_match.transaccion_id)
                    .first()
                )

        if not transaccion:
            return "no_encontrada"

        if transaccion.estado != "pendiente_verificacion":
            return f"estado_actual_{transaccion.estado}"

        if monto_notif_bs is not None:
            try:
                monto_dec = Decimal(str(monto_notif_bs))
            except (InvalidOperation, TypeError, ValueError):
                return "monto_invalido"

            if abs((transaccion.monto_total_bs or Decimal("0.00")) - monto_dec) > Decimal("0.01"):
                return "monto_no_coincide"

        ahora = timezone.now()
        tipo_notif = detalle.get("tipo_notif", "SNP")
        resumen_snp = f"BNC SNP ({tipo_notif}) ref={referencia_o_codigo}"
        if detalle.get("client_phone"):
            resumen_snp += f" tel={detalle['client_phone']}"
        if detalle.get("debtor_account"):
            resumen_snp += f" cta={detalle['debtor_account']}"

        transaccion.estado = "confirmada"
        transaccion.fecha_confirmacion = ahora
        if not transaccion.observacion:
            transaccion.observacion = resumen_snp[:200]
        transaccion.save(update_fields=["estado", "fecha_confirmacion", "observacion"])

        for pago in transaccion.pagos.select_for_update().filter(estado="pendiente"):
            pago.estado = "confirmado"
            pago.fecha_confirmacion = ahora
            if not pago.observacion:
                pago.observacion = resumen_snp[:200]
            pago.save(update_fields=["estado", "fecha_confirmacion", "observacion"])

        boletos = list(
            transaccion.boletos.select_related("asiento").select_for_update()
        )
        for boleto in boletos:
            boleto.estado = "vendido"
            boleto.save(update_fields=["estado"])

            asiento = boleto.asiento
            if asiento:
                estado_ant = asiento.estado
                asiento.estado = "vendido"
                asiento.reservado_hasta = None
                asiento.reservado_por = None
                asiento.save(update_fields=["estado", "reservado_hasta", "reservado_por"])

                MovimientoAsiento.objects.create(
                    asiento=asiento,
                    tipo="venta",
                    estado_anterior=estado_ant,
                    estado_nuevo="vendido",
                    usuario=None,
                    motivo=resumen_snp[:200],
                    boleto_relacionado=boleto,
                )

        return "confirmada"


@csrf_exempt
@require_POST
def webhook_bnc_notificacion(request):
    """
    Valida autenticación y JSON rápido, lanza el procesamiento en segundo plano
    y responde HTTP 200 OK de forma inmediata.
    """
    if not _apikey_valida(request):
        return HttpResponse("Credenciales inválidas", status=401)

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return HttpResponse("JSON inválido", status=400)

    referencia, monto_bs, detalle = _extraer_datos_notificacion(payload)

    def procesar_en_segundo_plano():
        close_old_connections()
        try:
            resultado = _confirmar_transaccion_atomica(
                referencia_o_codigo=referencia,
                monto_notif_bs=monto_bs,
                detalle=detalle,
            )
            print(f"Webhook BNC SNP resultado [{referencia}]: {resultado}")
        except Exception as exc:
            print(f"Error procesando webhook BNC en segundo plano [{referencia}]: {exc}")
        finally:
            close_old_connections()

    threading.Thread(target=procesar_en_segundo_plano, daemon=True).start()
    return HttpResponse("OK", status=200)
    

def _obtener_ue_despacho(user):
    ue = getattr(user, 'usuarioempresa', None)
    if ue and ue.activo and ue.rol in ('admin_oficina', 'supervisor'):
        return ue
    return None


@login_required
def despacho_viajes(request):
    ue = _obtener_ue_despacho(request.user)
        
    if not ue:
        messages.error(request, 'No tienes permisos para acceder al despacho de salidas.')
        return redirect('core:inicio')

    fecha_str = request.GET.get('fecha') or timezone.localdate().isoformat()
    viajes = (
        Viaje.objects.select_related('ruta__origen', 'bus', 'bus__plantilla')
        .filter(ruta__origen_id=ue.oficina_id, fecha=fecha_str)
        .order_by('hora')
    )
    rutas = (
		Ruta.objects.filter(origen_id=ue.oficina_id, activa=True)
		.select_related('origen')
		.prefetch_related('paradas__oficina', 'destinos')
		.order_by('nombre')
	)
    buses = Bus.objects.select_related('plantilla').filter(activo=True).order_by('numero_bus', 'placa')

    return render(request, 'taquilla/despacho_viajes.html', {
        'oficina': ue.oficina,
        'fecha': fecha_str,
        'viajes': viajes,
        'rutas': rutas,
        'buses': buses,
    })

@login_required
def despacho_viaje_crear(request):
    ue = _obtener_ue_despacho(request.user)
    if not ue or request.method != 'POST':
        messages.error(request, 'Acceso no autorizado.')
        return redirect('core:despacho_viajes')

    ruta_id = request.POST.get('ruta')
    bus_id = request.POST.get('bus')
    fecha = (request.POST.get('fecha') or '').strip()
    hora = (request.POST.get('hora') or '').strip()
    observacion = (request.POST.get('observacion') or '').strip()
    fecha_redirect = fecha or timezone.localdate().isoformat()

    if not all([ruta_id, bus_id, fecha, hora]):
        messages.error(request, 'Completa ruta, bus, fecha y hora para crear la salida.')
        return redirect(f"{reverse('core:despacho_viajes')}?fecha={fecha_redirect}")

    ruta = get_object_or_404(Ruta, pk=ruta_id, origen_id=ue.oficina_id, activa=True)
    bus = get_object_or_404(Bus, pk=bus_id, activo=True)

    precio_usd = Decimal('0.00')
    seguro_usd = Decimal('0.00')
    ultima_parada = ruta.paradas.select_related('oficina').order_by('-orden').first()
    destino = ultima_parada.oficina if ultima_parada else ruta.destinos.last()
    if destino:
        tarifa = Tarifa.objects.filter(origen=ruta.origen, destino=destino, activa=True).first()
        if tarifa:
            precio_usd = tarifa.monto_usd
            seguro_usd = tarifa.seguro_usd

    try:
        with transaction.atomic():
            viaje = Viaje(
                ruta=ruta,
                bus=bus,
                fecha=fecha,
                hora=hora,
                precio_usd=precio_usd,
                seguro_usd=seguro_usd,
                estado='programado',
                cerrado_venta=False,
                observacion=observacion,
            )
            viaje.save()
        messages.success(
            request,
            f'Salida creada: {ruta.recorrido_completo} ({fecha} {hora}) — Bus {bus.numero_bus or bus.placa}.'
        )
    except ValidationError as e:
        messages.error(request, '; '.join(e.messages))
    except Exception as exc:
        messages.error(request, f'No se pudo crear la salida: {exc}')

    return redirect(f"{reverse('core:despacho_viajes')}?fecha={fecha_redirect}")


@login_required
def despacho_viaje_cambiar_bus(request, viaje_id):
    ue = _obtener_ue_despacho(request.user)
    if not ue or request.method != 'POST':
        messages.error(request, 'Acceso no autorizado.')
        return redirect('core:despacho_viajes')

    viaje = get_object_or_404(
        Viaje.objects.select_related('ruta__origen', 'bus'),
        pk=viaje_id,
        ruta__origen_id=ue.oficina_id,
    )

    if viaje.estado in ('finalizado', 'cancelado'):
        messages.error(request, 'No se puede cambiar el bus de un viaje finalizado o cancelado.')
        return redirect(f'/despacho/viajes/?fecha={viaje.fecha.isoformat()}')

    if viaje.liquidacion_set.filter(estado='activa').exists():
        messages.error(request, 'No se puede cambiar el bus porque el viaje ya tiene una liquidación activa.')
        return redirect(f'/despacho/viajes/?fecha={viaje.fecha.isoformat()}')

    nuevo_bus = get_object_or_404(Bus, pk=request.POST.get('bus'), activo=True)
    if nuevo_bus.id == viaje.bus_id:
        messages.info(request, 'El bus seleccionado es el mismo que ya tiene el viaje.')
        return redirect(f'/despacho/viajes/?fecha={viaje.fecha.isoformat()}')

    try:
        viaje.bus = nuevo_bus
        viaje.save()  # Ejecuta clean() (valida puestos ocupados) y sincronizar_asientos_al_cambiar_bus()
        messages.success(request, f'Bus actualizado a {nuevo_bus.numero_bus or nuevo_bus.placa} ({nuevo_bus.capacidad} puestos).')
    except ValidationError as e:
        messages.error(request, '; '.join(e.messages))
    except Exception as exc:
        messages.error(request, f'No se pudo cambiar el bus: {exc}')

    return redirect(f'/despacho/viajes/?fecha={viaje.fecha.isoformat()}')
    
@property
def recorrido_completo(self):
    nombres = []
    if self.origen_id:
        nombres.append(self.origen.nombre)

    paradas_ordenadas = list(self.paradas.select_related('oficina').order_by('orden'))
    if paradas_ordenadas:
        for p in paradas_ordenadas:
            if p.oficina and p.oficina.nombre not in nombres:
                nombres.append(p.oficina.nombre)
    else:
        for d in self.destinos.all():
            if d.nombre not in nombres:
                nombres.append(d.nombre)
    return " → ".join(nombres) if nombres else self.nombre
    
    
def _estado_compras_web():
    permitidas = str(obtener_parametro('125', default='Sí')).strip().lower() in (
        'si', 'sí', 'true', '1', 's', 'yes'
    )
    mensaje = str(obtener_parametro('126', default='') or '').strip() or (
        "Estamos ultimando detalles en nuestras pasarelas de pago web para ofrecerte "
        "una mejor experiencia. Las compras en línea estarán habilitadas en los próximos días. "
        "Te esperamos en nuestras taquillas."
    )
    return permitidas, mensaje
    
@require_GET
def manifest_json(request):
    data = {
        "name": "Viba-Web",
        "short_name": "Viba-Web",
        "description": "Venta de boletos de autobús en línea",
        "start_url": "/",
        "display": "standalone",
        "orientation": "portrait",
        "background_color": "#ffffff",
        "theme_color": "#003366",
        "lang": "es-VE",
        "dir": "ltr",
        "scope": "/",
        "icons": [
            {
                "src": "/static/img/pwa/icon-192x192.png",
                "sizes": "192x192",
                "type": "image/png",
            },
            {
                "src": "/static/img/pwa/icon-512x512.png",
                "sizes": "512x512",
                "type": "image/png",
            },
        ],
    }
    response = JsonResponse(data, content_type="application/manifest+json")
    response["Cache-Control"] = "public, max-age=3600"
    return response

from django.views.decorators.http import require_GET

@require_GET
def api_destinos_disponibles(request):
    origen_raw = request.GET.get('origen_id') or request.GET.get('origen')
    fecha_str = (request.GET.get('fecha') or '').strip()
    es_web = request.GET.get('contexto') == 'web'

    try:
        origen_id = int(origen_raw)
        fecha = datetime.strptime(fecha_str, '%Y-%m-%d').date()
    except (TypeError, ValueError):
        return JsonResponse([], safe=False)

    hoy = timezone.localdate()
    if fecha < hoy:
        return JsonResponse([], safe=False)

    viajes_qs = Viaje.objects.filter(
        fecha=fecha,
        estado='programado',
        cerrado_venta=False,
        ruta__activa=True,
    ).prefetch_related('ruta__paradas__oficina')

    if es_web and fecha == hoy:
        minutos_bloqueo = int(obtener_parametro('184', default=60))
        hora_limite = (
            datetime.combine(hoy, timezone.localtime(timezone.now()).time())
            + timedelta(minutes=minutos_bloqueo)
        ).time()
        viajes_qs = viajes_qs.filter(hora__gt=hora_limite)

    destinos_map = {}
    for viaje in viajes_qs:
        paradas = sorted(viaje.ruta.paradas.all(), key=lambda p: p.orden)
        parada_origen = next((p for p in paradas if p.oficina_id == origen_id), None)
        if not parada_origen:
            continue
        for p in paradas:
            if p.orden > parada_origen.orden and p.oficina and p.oficina.activa:
                destinos_map[p.oficina_id] = {
                    'id': p.oficina_id,
                    'nombre': p.oficina.nombre,
                    'orden_min': min(
                        destinos_map.get(p.oficina_id, {}).get('orden_min', p.orden),
                        p.orden,
                    ),
                }

    data = [
        {'id': v['id'], 'nombre': v['nombre']}
        for v in sorted(destinos_map.values(), key=lambda x: (x['orden_min'], x['nombre']))
    ]
    return JsonResponse(data, safe=False)
    
    
ESTADOS_BLOQUEAN_TRAMO = ('vendido', 'usado', 'pendiente_verificacion', 'liquidado')


def asiento_esta_disponible_en_tramo(asiento_id, viaje_id, nuevo_orden_origen, nuevo_orden_destino):
    if nuevo_orden_origen is None or nuevo_orden_destino is None:
        return False
    if nuevo_orden_origen >= nuevo_orden_destino:
        return False

    from .models import Boleto
    choque = Boleto.objects.filter(
        viaje_id=viaje_id,
        asiento_id=asiento_id,
        estado__in=ESTADOS_BLOQUEAN_TRAMO,
        orden_origen__isnull=False,
        orden_destino__isnull=False,
        orden_origen__lt=nuevo_orden_destino,
        orden_destino__gt=nuevo_orden_origen,
    ).exists()
    return not choque


def obtener_ordenes_tramo(viaje, origen_id, destino_id):
    if not (viaje and origen_id and destino_id):
        return None, None
    try:
        origen_int = int(origen_id)
        destino_int = int(destino_id)
        p_origen = viaje.ruta.paradas.filter(oficina_id=origen_int).first()
        p_destino = viaje.ruta.paradas.filter(oficina_id=destino_int).first()
        if p_origen and p_destino:
            return p_origen.orden, p_destino.orden
    except (ValueError, TypeError, AttributeError):
        pass
    return None, None


import hmac
import os
import sys
import traceback
from io import StringIO

from django.core.management import call_command
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST


@csrf_exempt
@require_POST
def api_sync_bcv(request):
    expected = os.environ.get("BCV_CRON_TOKEN", "")
    received = request.headers.get("X-Cron-Token", "")

    if not expected or not hmac.compare_digest(received, expected):
        return JsonResponse({"ok": False, "error": "Unauthorized"}, status=401)

    out = StringIO()
    err = StringIO()
    try:
        call_command("sync_bcv_rate", stdout=out, stderr=err)
        return JsonResponse({
            "ok": True,
            "detail": out.getvalue().strip(),
            "stderr": err.getvalue().strip(),
        })
    except BaseException as exc:
        tb = traceback.format_exc()
        print(tb, file=sys.stderr, flush=True)
        return JsonResponse(
            {
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
                "stderr": err.getvalue().strip(),
            },
            status=500,
        )
