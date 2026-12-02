from django.contrib import admin
from django.db import transaction
from django.utils.safestring import mark_safe
from django.contrib.admin.views.decorators import staff_member_required
from django.shortcuts import render, redirect
from django.urls import path
from django.contrib import messages
from django.utils import timezone
import subprocess
import sys

# Librería de Importar/Exportar
from import_export import resources
from import_export.admin import ImportExportModelAdmin

from .models import (
    Oficina, Empresa, Parametro, Bus, Tarifa, Ruta, Cliente, 
    Viaje, Asiento, Boleto, Credito, MovimientoAsiento, 
    PlantillaBus, PlantillaAsiento, RutaParada, Suscripcion, 
    Transaccion, Pago, UsuarioEmpresa, Banco, Pistero,
    TipoGasto,  # ⭐ AGREGAR ESTA LÍNEA
)

# ============================================================
# CLASE BASE PARA IMPORTAR/EXPORTAR
# ============================================================
class BaseImportExportAdmin(ImportExportModelAdmin):
    """Clase base que agrega botones de Importar/Exportar a cualquier modelo."""
    pass


# ============================================================
# MODELOS
# ============================================================

@admin.register(Oficina)
class OficinaAdmin(BaseImportExportAdmin):
    list_display = (
        'codigo',
        'nombre',
        'telefono',
        'activa',
        'bloqueada_para_web',
        'tipo_comision_oficina',
        'valor_comision_oficina',
        'monto_minimo_comision_oficina_usd',
    )
    list_editable = (
        'tipo_comision_oficina',
        'valor_comision_oficina',
        'monto_minimo_comision_oficina_usd',
    )
    list_filter = ('activa', 'bloqueada_para_web', 'tipo_comision_oficina')
    search_fields = ('codigo', 'nombre')
    ordering = ('nombre',)
    fieldsets = (
        (None, {
            'fields': ('codigo', 'nombre', 'direccion', 'telefono', 'activa', 'bloqueada_para_web')
        }),
        ('Correlativos', {
            'fields': ('ultimo_numero_maleta', 'letra_actual_maleta', 'ultimo_numero_nota_debito')
        }),
        ('Comisión de Oficina en Liquidación', {
            'fields': (
                'tipo_comision_oficina',
                'valor_comision_oficina',
                'monto_minimo_comision_oficina_usd',
            )
        }),
    )


@admin.register(Empresa)
class EmpresaAdmin(BaseImportExportAdmin):
    list_display = ('codigo', 'nombre', 'cedula', 'telefono', 'email', 'activa')
    list_filter = ('activa',)
    search_fields = ('codigo', 'nombre', 'cedula', 'email')
    ordering = ('codigo',)

# ============================================================
# ADMIN DE PARÁMETROS CON URLS PERSONALIZADAS
# ============================================================
class ParametroAdmin(ImportExportModelAdmin):
    list_display = ('codigo', 'descripcion', 'tipo', 'valor_numerico', 'valor_texto', 'activo')
    list_filter = ('tipo', 'activo')
    search_fields = ('codigo', 'descripcion')
    ordering = ('codigo',)
    change_list_template = 'admin/parametro_change_list.html'
    
    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path('actualizar-bcv/', self.admin_site.admin_view(actualizar_bcv_view), name='actualizar_bcv'),
        ]
        return custom_urls + urls


admin.site.register(Parametro, ParametroAdmin)

@admin.register(Bus)
class BusAdmin(BaseImportExportAdmin):
    list_display = ('numero_bus', 'placa', 'empresa', 'conductor', 'capacidad', 'activo')
    list_filter = ('tipo', 'activo', 'empresa')
    search_fields = ('numero_bus', 'placa', 'empresa__nombre')
    ordering = ('numero_bus',)
    fieldsets = (
        ('Identificación', {
            'fields': ('numero_bus', 'placa', 'modelo', 'tipo', 'capacidad', 'activo')
        }),
        ('Accionista (Dueño)', {
            'fields': ('empresa',),
        }),
        ('Conductores y Asistentes', {
            'fields': ('conductor', 'telefono_conductor', 'asistente', 'telefono_asistente'),
            'description': 'Nombres completos del conductor y asistente habituales.'
        }),
        ('Configuración de asientos', {
            'fields': ('plantilla',),
        }),
        ('Descuentos', {
            'fields': ('puestos_descuento_max',),
        }),
        ('Otros', {
            'fields': ('observacion',)
        }),
    )

@admin.register(Tarifa)
class TarifaAdmin(BaseImportExportAdmin):
    list_display = ('origen', 'destino', 'monto_usd', 'seguro_usd', 'activa')
    list_filter = ('activa', 'origen', 'destino')
    search_fields = ('origen__codigo', 'origen__nombre', 'destino__codigo', 'destino__nombre')
    ordering = ('origen', 'destino')


class RutaParadaInline(admin.TabularInline):
    model = RutaParada
    extra = 3
    ordering = ['orden']


@admin.register(Ruta)
class RutaAdmin(BaseImportExportAdmin):
    list_display = ('nombre', 'origen', 'destino_final', 'ver_recorrido')
    search_fields = ('nombre', 'origen__nombre', 'paradas__oficina__nombre')
    inlines = [RutaParadaInline]

    def destino_final(self, obj):
        ultima_parada = obj.paradas.order_by('-orden').first()
        if ultima_parada:
            return ultima_parada.oficina.nombre
        return "⚠️ Sin configurar"
    
    destino_final.short_description = 'Destino Final'
    destino_final.admin_order_field = 'paradas__oficina__nombre'

    def ver_recorrido(self, obj):
        paradas = obj.paradas.all().order_by('orden')
        
        if not paradas.exists():
            return "⚠️ Sin paradas configuradas"
        
        nombres = [p.oficina.nombre for p in paradas]
        
        if nombres[0] != obj.origen.nombre:
            nombres.insert(0, obj.origen.nombre)
            
        return " ➔ ".join(nombres)

    ver_recorrido.short_description = 'Recorrido de la Ruta'


@admin.register(Cliente)
class ClienteAdmin(BaseImportExportAdmin):
    list_display = ('cedula', 'get_nombre_completo', 'telefono', 'whatsapp', 'es_discapacitado', 'es_tercera_edad')
    search_fields = ('cedula', 'user__username', 'user__first_name', 'user__last_name', 'telefono')
    list_filter = ('es_discapacitado', 'es_tercera_edad')
    ordering = ('cedula',)
    raw_id_fields = ('user',)
    
    def get_nombre_completo(self, obj):
        return obj.user.get_full_name() or obj.user.username
    get_nombre_completo.short_description = 'Nombre'


@admin.register(Viaje)
class ViajeAdmin(BaseImportExportAdmin):
    list_display = ('id', 'ruta', 'bus', 'fecha', 'hora', 'precio_usd', 'estado', 'cerrado_venta')
    list_filter = ('estado', 'cerrado_venta', 'fecha', 'ruta')
    search_fields = ('ruta__nombre', 'bus__placa')
    ordering = ('-fecha', '-hora')
    raw_id_fields = ('ruta', 'bus', 'suspendido_por')
    readonly_fields = ('precio_usd', 'seguro_usd')
    
    fieldsets = (
        ('Información del viaje', {
            'fields': ('ruta', 'bus', 'fecha', 'hora', 'estado')
        }),
        ('Precio (heredado de la tarifa)', {
            'fields': ('precio_usd', 'seguro_usd'),
            'description': 'Estos valores se heredan automáticamente de la tarifa. Para cambiarlos, edita la tarifa correspondiente.'
        }),
        ('Control de venta', {
            'fields': ('cerrado_venta', 'observacion')
        }),
        ('Suspensión', {
            'fields': ('motivo_suspension', 'fecha_suspension', 'suspendido_por'),
            'classes': ('collapse',)
        }),
    )


@admin.register(Asiento)
class AsientoAdmin(BaseImportExportAdmin):
    list_display = ('viaje', 'numero', 'fila', 'columna', 'piso', 'lado', 'estado', 'reservado_hasta')
    list_filter = ('estado', 'piso', 'lado')
    search_fields = ('viaje__ruta__nombre', 'numero')
    ordering = ('viaje', 'piso', 'fila', 'columna')
    raw_id_fields = ('viaje',)


@admin.register(Boleto)
class BoletoAdmin(BaseImportExportAdmin):
    list_display = ('codigo_qr', 'pasajero_nombre', 'pasajero_cedula', 'viaje', 'asiento', 'monto_total_usd', 'estado', 'fecha_venta')
    list_filter = ('estado', 'tipo_pasajero', 'viaje__ruta')
    search_fields = ('codigo_qr', 'pasajero_cedula', 'pasajero_nombre')
    ordering = ('-fecha_venta',)
    raw_id_fields = ('viaje', 'asiento', 'vendido_por', 'chequeado_por', 'liberado_por')
    readonly_fields = ('fecha_venta',)


@admin.register(Credito)
class CreditoAdmin(BaseImportExportAdmin):
    list_display = ('cedula', 'nombre', 'saldo_tarifa_usd', 'saldo_seguro_usd', 'get_saldo_total', 'fecha_vencimiento', 'estado')
    list_filter = ('estado', 'fecha_vencimiento')
    search_fields = ('cedula', 'nombre')
    ordering = ('-fecha_creacion',)
    raw_id_fields = ('boleto_origen',)
    
    def get_saldo_total(self, obj):
        return f"${obj.saldo_total_usd}"
    get_saldo_total.short_description = 'Saldo total'


@admin.register(MovimientoAsiento)
class MovimientoAsientoAdmin(BaseImportExportAdmin):
    list_display = ('asiento', 'tipo', 'estado_anterior', 'estado_nuevo', 'usuario', 'fecha_hora', 'motivo')
    list_filter = ('tipo', 'fecha_hora', 'usuario')
    search_fields = ('asiento__numero', 'asiento__viaje__ruta__nombre', 'motivo')
    ordering = ('-fecha_hora',)
    raw_id_fields = ('asiento', 'usuario', 'boleto_relacionado')
    readonly_fields = ('fecha_hora',)
    

@admin.register(PlantillaBus)
class PlantillaBusAdmin(BaseImportExportAdmin):
    list_display = ('nombre', 'tipo', 'capacidad', 'pisos', 'activa')
    list_filter = ('tipo', 'pisos', 'activa')
    search_fields = ('nombre',)
    ordering = ('nombre',)


@admin.register(PlantillaAsiento)
class PlantillaAsientoAdmin(BaseImportExportAdmin):
    list_display = ('plantilla', 'piso', 'fila', 'columna', 'numero', 'lado', 'tipo')
    list_filter = ('plantilla', 'piso', 'tipo', 'lado')
    search_fields = ('plantilla__nombre', 'numero')
    ordering = ('plantilla', 'piso', 'fila', 'columna')
    raw_id_fields = ('plantilla',)


# ============================================================
# ACCIONES MASIVAS PARA TRANSACCIONES
# ============================================================
@admin.action(description='✅ Aprobar pago (marcar como confirmada)')
def aprobar_pago_action(modeladmin, request, queryset):
    from django.utils import timezone
    from .models import Asiento, Boleto, MovimientoAsiento
    
    aprobadas = 0
    omitidas = 0
    
    for transaccion in queryset:
        if transaccion.estado not in ('pendiente_verificacion', 'pendiente_pago'):
            omitidas += 1
            continue
        
        with transaction.atomic():
            transaccion.estado = 'confirmada'
            transaccion.fecha_confirmacion = timezone.now()
            transaccion.confirmada_por = request.user
            transaccion.save()
            
            for boleto in transaccion.boletos.all():
                asiento = boleto.asiento
                
                MovimientoAsiento.objects.create(
                    asiento=asiento,
                    tipo='venta',
                    estado_anterior=asiento.estado,
                    estado_nuevo='vendido',
                    usuario=request.user,
                    motivo=f'Pago aprobado. Transacción {transaccion.codigo}',
                    boleto_relacionado=boleto,
                )
                
                asiento.estado = 'vendido'
                asiento.reservado_hasta = None
                asiento.reservado_por = None
                asiento.save()
                
                boleto.estado = 'vendido'
                boleto.save()
            
            transaccion.pagos.update(
                estado='confirmado',
                confirmado_por=request.user,
                fecha_confirmacion=timezone.now(),
            )
        
        aprobadas += 1
    
    msg = f'✅ {aprobadas} transacción(es) aprobada(s).'
    if omitidas:
        msg += f' ({omitidas} omitida(s) por estado incorrecto.)'
    modeladmin.message_user(request, msg)


@admin.action(description='❌ Rechazar pago (liberar asientos)')
def rechazar_pago_action(modeladmin, request, queryset):
    from django.utils import timezone
    from .models import Asiento, Boleto, MovimientoAsiento
    
    rechazadas = 0
    omitidas = 0
    
    for transaccion in queryset:
        if transaccion.estado not in ('pendiente_verificacion', 'pendiente_pago'):
            omitidas += 1
            continue
        
        with transaction.atomic():
            transaccion.estado = 'rechazada'
            transaccion.fecha_cancelacion = timezone.now()
            transaccion.save()
            
            for boleto in transaccion.boletos.all():
                asiento = boleto.asiento
                
                MovimientoAsiento.objects.create(
                    asiento=asiento,
                    tipo='liberacion_manual',
                    estado_anterior=asiento.estado,
                    estado_nuevo='disponible',
                    usuario=request.user,
                    motivo=f'Pago rechazado. Transacción {transaccion.codigo}',
                    boleto_relacionado=boleto,
                )
                
                asiento.estado = 'disponible'
                asiento.reservado_hasta = None
                asiento.reservado_por = None
                asiento.save()
                
                boleto.estado = 'cancelado'
                boleto.save()
            
            transaccion.pagos.update(
                estado='rechazado',
                confirmado_por=request.user,
                fecha_confirmacion=timezone.now(),
            )
        
        rechazadas += 1
    
    msg = f'❌ {rechazadas} transacción(es) rechazada(s). Asientos liberados.'
    if omitidas:
        msg += f' ({omitidas} omitida(s) por estado incorrecto.)'
    modeladmin.message_user(request, msg)


@admin.register(Transaccion)
class TransaccionAdmin(BaseImportExportAdmin):
    list_display = ('codigo', 'get_cliente_nombre', 'get_pasajeros_resumen', 'viaje', 'cantidad_boletos', 'monto_total_usd', 'estado', 'fecha_creacion')
    list_filter = ('estado', 'fecha_creacion', 'viaje__ruta')
    search_fields = ('codigo', 'cliente__cedula', 'cliente__user__username')
    ordering = ('-fecha_creacion',)
    raw_id_fields = ('cliente', 'viaje', 'confirmada_por')
    readonly_fields = ('fecha_creacion', 'fecha_confirmacion', 'fecha_cancelacion', 'get_pasajeros_detalle')
    actions = [aprobar_pago_action, rechazar_pago_action]
    
    fieldsets = (
        ('Información de la transacción', {
            'fields': ('codigo', 'cliente', 'viaje', 'cantidad_boletos', 'estado')
        }),
        ('Pasajeros', {
            'fields': ('get_pasajeros_detalle',),
        }),
        ('Montos', {
            'fields': ('monto_total_usd', 'monto_total_bs', 'tasa_bcv')
        }),
        ('Fechas', {
            'fields': ('fecha_creacion', 'fecha_confirmacion', 'fecha_cancelacion')
        }),
        ('Auditoría', {
            'fields': ('confirmada_por', 'observacion'),
            'classes': ('collapse',)
        }),
        ('Trazabilidad', {
            'fields': ('vendido_por', 'oficina_venta', 'oficina_destino', 'dispositivo_venta', 'numero_liquidacion'),
            'classes': ('collapse',)
        }),
    )
    
    def get_pasajeros_detalle(self, obj):
        boletos = obj.boletos.all().order_by('asiento__numero')
        if not boletos:
            return '—'
        
        html = '<ul style="margin: 8px 0; padding-left: 0; list-style: none;">'
        for b in boletos:
            html += (
                f'<li style="padding: 6px 0; border-bottom: 1px solid #eee;">'
                f'<span style="display:inline-block; width: 110px;">'
                f'<strong style="color: #003366;">Asiento {b.asiento.numero}</strong>'
                f'</span> '
                f'<span style="font-weight: 500;">{b.pasajero_nombre}</span> '
                f'<span style="color: #666;">({b.pasajero_cedula})</span> '
                f'<span style="color: #999; font-size: 0.85em;">— {b.get_tipo_pasajero_display()}</span>'
                f'</li>'
            )
        html += '</ul>'
        return mark_safe(html)
    get_pasajeros_detalle.short_description = 'Pasajeros'
    
    def get_cliente_nombre(self, obj):
        if not obj.cliente:
            return '—'
        nombre = obj.cliente.user.get_full_name() or obj.cliente.user.username
        return f"{nombre} ({obj.cliente.cedula})"
    get_cliente_nombre.short_description = 'Cliente'
    get_cliente_nombre.admin_order_field = 'cliente__user__first_name'
    
    def get_pasajeros_resumen(self, obj):
        boletos = obj.boletos.all()
        if not boletos:
            return '—'
        
        nombres = [b.pasajero_nombre for b in boletos[:3]]
        resumen = ', '.join(nombres)
        
        if boletos.count() > 3:
            resumen += f' (+{boletos.count() - 3} más)'
        
        return resumen
    get_pasajeros_resumen.short_description = 'Pasajeros'


@admin.register(Pago)
class PagoAdmin(BaseImportExportAdmin):
    list_display = ('id', 'transaccion', 'metodo', 'monto_usd', 'monto_bs', 'referencia', 'estado', 'fecha_pago')
    list_filter = ('metodo', 'estado', 'fecha_pago')
    search_fields = ('transaccion__codigo', 'referencia', 'banco_origen')
    ordering = ('-fecha_pago',)
    raw_id_fields = ('transaccion', 'confirmado_por')
    readonly_fields = ('fecha_pago',)


# ============================================================
# VISTA PERSONALIZADA: ACTUALIZAR TASA BCV
# ============================================================
@staff_member_required
def actualizar_bcv_view(request):
    resultado = None
    
    if request.method == 'POST':
        try:
            proceso = subprocess.run(
                [sys.executable, 'manage.py', 'actualizar_bcv'],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=30,
            )
            
            resultado = {
                'exito': proceso.returncode == 0,
                'salida': proceso.stdout,
                'error': proceso.stderr,
                'fecha': timezone.now(),
            }
            
            if proceso.returncode == 0:
                messages.success(request, "✓ Tasa BCV actualizada correctamente.")
            else:
                messages.error(request, f"✗ Error: {proceso.stderr}")
                
        except subprocess.TimeoutExpired:
            resultado = {
                'exito': False,
                'salida': '',
                'error': 'Timeout: el comando tardó más de 30 segundos.',
                'fecha': timezone.now(),
            }
            messages.error(request, "Timeout al actualizar la tasa BCV.")
        except Exception as e:
            resultado = {
                'exito': False,
                'salida': '',
                'error': str(e),
                'fecha': timezone.now(),
            }
            messages.error(request, f"Error: {str(e)}")
    
    from .utils import obtener_parametro
    from .models import Parametro
    
    tasa_actual = obtener_parametro('107', default=None)
    
    fecha_actualizacion = None
    try:
        p = Parametro.objects.get(codigo='108')
        fecha_actualizacion = p.valor_texto
    except Parametro.DoesNotExist:
        pass
    
    return render(request, 'admin/actualizar_bcv.html', {
        'titulo': 'Actualizar Tasa BCV',
        'tasa_actual': tasa_actual,
        'fecha_actualizacion': fecha_actualizacion,
        'resultado': resultado,
    })


@admin.register(Suscripcion)
class SuscripcionAdmin(BaseImportExportAdmin):
    list_display = ('empresa', 'fecha_vencimiento', 'dias_para_vencer', 'activa', 'monto_mensual')
    list_filter = ('activa',)
    readonly_fields = ('fecha_inicio', 'ultimo_pago', 'dias_para_vencer')
    actions = ['renovar_suscripcion']

    @admin.action(description='✅ Registrar Pago (Renovar 1 mes)')
    def renovar_suscripcion(self, request, queryset):
        for suscripcion in queryset:
            suscripcion.renovar_mes()
        self.message_user(request, f"Suscripciones renovadas exitosamente.", level=messages.SUCCESS)


@admin.register(UsuarioEmpresa)
class UsuarioEmpresaAdmin(BaseImportExportAdmin):
    list_display = ('cedula', 'get_nombre_completo', 'rol', 'oficina', 'activo')
    list_filter = ('rol', 'oficina', 'activo')
    search_fields = ('cedula', 'user__username', 'user__first_name', 'user__last_name')
    raw_id_fields = ('user',)

    def get_nombre_completo(self, obj):
        return obj.user.get_full_name() or obj.user.username
    get_nombre_completo.short_description = 'Nombre'


@admin.register(Banco)
class BancoAdmin(BaseImportExportAdmin):
    list_display = ('codigo', 'nombre', 'activo')
    list_filter = ('activo',)
    search_fields = ('codigo', 'nombre')
    ordering = ('codigo',)


@admin.register(Pistero)
class PisteroAdmin(BaseImportExportAdmin):
    list_display = ('nombre', 'cedula', 'oficina', 'comision_usd', 'activo')
    list_filter = ('oficina', 'activo')
    search_fields = ('nombre', 'cedula')
    
from .models import Conductor, Liquidacion, GastoLiquidacion

@admin.register(Conductor)
class ConductorAdmin(admin.ModelAdmin):
    list_display = ('cedula', 'nombre', 'telefono', 'activo')
    list_filter = ('activo',)
    search_fields = ('cedula', 'nombre')
    ordering = ('nombre',)

@admin.register(Liquidacion)
class LiquidacionAdmin(admin.ModelAdmin):
    list_display = ('numero_liquidacion', 'bus', 'oficina_liquidacion', 'fecha_liquidacion', 'neto_a_pagar_usd', 'liquidado_por')
    list_filter = ('oficina_liquidacion', 'fecha_liquidacion')
    search_fields = ('numero_liquidacion', 'bus__placa')
    readonly_fields = ('numero_liquidacion', 'fecha_liquidacion', 'liquidado_por')
    ordering = ('-fecha_liquidacion',)
    
    fieldsets = (
        ('Información Básica', {
            'fields': ('numero_liquidacion', 'viaje', 'bus', 'oficina_liquidacion', 'dueno', 'conductores_nombres')
        }),
        ('Montos', {
            'fields': ('total_bruto_usd', 'total_bruto_bs', 'porcentaje_empresa', 'monto_porcentaje_empresa_usd', 'total_gastos_antes_usd', 'total_gastos_despues_usd', 'neto_a_pagar_usd', 'neto_a_pagar_bs')
        }),
        ('Auditoría', {
            'fields': ('fecha_liquidacion', 'liquidado_por', 'observacion')
        }),
    )

@admin.register(GastoLiquidacion)
class GastoLiquidacionAdmin(admin.ModelAdmin):
    list_display = ('liquidacion', 'concepto', 'monto_usd', 'tipo')
    list_filter = ('tipo',)
    search_fields = ('concepto', 'liquidacion__numero_liquidacion')
    
# ============================================================
# SESIONES ACTIVAS (Desbloqueo manual de usuarios)
# ============================================================
from .models import SesionActiva

@admin.register(SesionActiva)
class SesionActivaAdmin(admin.ModelAdmin):
    list_display = ('user', 'ip_address', 'ultima_actividad', 'creado_en')
    list_filter = ('ultima_actividad',)
    search_fields = ('user__username', 'user__first_name', 'ip_address')
    ordering = ('-ultima_actividad',)
    readonly_fields = ('user', 'session_key', 'ip_address', 'user_agent', 'creado_en', 'ultima_actividad', 'token_desbloqueo')

    def has_add_permission(self, request):
        # No permitir crear sesiones manualmente (solo ver y borrar)
        return False
        
@admin.register(TipoGasto)
class TipoGastoAdmin(BaseImportExportAdmin):
    list_display = ('nombre', 'tipo', 'activo')
    list_filter = ('tipo', 'activo')
    search_fields = ('nombre',)
    
