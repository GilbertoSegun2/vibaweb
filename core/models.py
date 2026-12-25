from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import transaction

class Oficina(models.Model):
    """Oficinas de la empresa (terminales, agencias, etc.)"""
    TIPO_COMISION_OFICINA_CHOICES = [
        ('', 'Sin comisión'),
        ('fijo', 'Monto fijo (USD)'),
        ('porcentaje', 'Porcentaje (%)'),
    ]
    codigo = models.CharField(max_length=10, unique=True, verbose_name="Código")
    nombre = models.CharField(max_length=100, verbose_name="Nombre")
    direccion = models.TextField(blank=True, verbose_name="Dirección")
    telefono = models.CharField(max_length=20, blank=True, verbose_name="Teléfono")
    activa = models.BooleanField(default=True, verbose_name="Activa")
    bloqueada_para_web = models.BooleanField(
        default=False,
        verbose_name="¿Bloqueada para venta web?",
        help_text="Si está marcada, esta oficina no permite ventas web. Los clientes no verán viajes que salgan desde esta oficina."
    )
    ultimo_numero_maleta = models.PositiveSmallIntegerField(
        default=0,
        verbose_name="Último número de maleta (0-999)"
    )
    letra_actual_maleta = models.CharField(
        max_length=1,
        default='A',
        verbose_name="Letra actual de maleta"
    )
    
    ultimo_numero_nota_debito = models.PositiveIntegerField(
        default=0,
        verbose_name="Último número de nota de débito"
    )

    tipo_comision_oficina = models.CharField(
        max_length=15,
        choices=TIPO_COMISION_OFICINA_CHOICES,
        blank=True,
        default='',
        verbose_name="Tipo comisión oficina",
        help_text="Define si la comisión de oficina se calcula como monto fijo en USD o porcentaje del pasaje."
    )
    valor_comision_oficina = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        verbose_name="Valor comisión oficina",
        help_text="Monto en USD (si es fijo) o porcentaje (si es porcentaje) a descontar por boleto."
    )
    monto_minimo_comision_oficina_usd = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        verbose_name="Monto mínimo sin comisión (USD)",
        help_text="Si la tarifa del boleto es menor o igual a este monto (ej. 15.00), no se cobra comisión de oficina."
    )
    
    comision_oficina_usd = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        verbose_name="Comisión de oficina al liquidar (USD)",
    )

    class Meta:
        verbose_name = "Oficina"
        verbose_name_plural = "Oficinas"
        ordering = ['nombre']

    def __str__(self):
        return f"{self.codigo} - {self.nombre}"

    def proximo_codigo_maleta(self):
        num = self.ultimo_numero_maleta + 1
        letra = (self.letra_actual_maleta or 'A').upper()
        if num > 999:
            num = 1
            letra = 'A' if letra >= 'Z' else chr(ord(letra) + 1)
        return f"{num:03d}{letra}"

class Empresa(models.Model):
    """Accionista (dueño de buses) - Alineado con PAEX"""
    codigo = models.CharField(
        max_length=3,
        blank=True,
        verbose_name="Código de Accionista",
        help_text="3 dígitos, ej: 001, 002. Igual que en PAEX."
    )
    nombre = models.CharField(max_length=60, verbose_name="Nombre")
    cedula = models.CharField(max_length=10, blank=True, verbose_name="Cédula / RIF")
    telefono = models.CharField(max_length=20, blank=True, verbose_name="Teléfono")
    telefono2 = models.CharField(max_length=20, blank=True, verbose_name="Teléfono 2")
    fax = models.CharField(max_length=20, blank=True, verbose_name="Fax")
    email = models.EmailField(max_length=150, blank=True, verbose_name="Email")
    direccion1 = models.CharField(max_length=50, blank=True, verbose_name="Dirección 1")
    direccion2 = models.CharField(max_length=50, blank=True, verbose_name="Dirección 2")
    banco = models.CharField(max_length=50, blank=True, verbose_name="Banco")
    telefono_pago = models.CharField(max_length=20, blank=True, verbose_name="Teléfono Pago Móvil")
    cedula_pago = models.CharField(max_length=20, blank=True, verbose_name="Cédula Pago Móvil")
    activa = models.BooleanField(default=True, verbose_name="Activo")

    class Meta:
        verbose_name = "Accionista"
        verbose_name_plural = "Accionistas"
        ordering = ['codigo']

    def __str__(self):
        return f"{self.codigo or '???'} - {self.nombre}"

class Parametro(models.Model):
    """Parámetros configurables del sistema (seguro, tiempos, colores, etc.)"""
    TIPOS = [
        ('numero', 'Numérico'),
        ('texto', 'Texto'),
        ('booleano', 'Sí/No'),
    ]
    
    codigo = models.CharField(max_length=10, unique=True, verbose_name="Código")
    descripcion = models.CharField(max_length=200, verbose_name="Descripción")
    tipo = models.CharField(max_length=10, choices=TIPOS, default='numero', verbose_name="Tipo")
    valor_numerico = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True, verbose_name="Valor numérico")
    valor_texto = models.CharField(max_length=200, blank=True, verbose_name="Valor texto")
    valor_booleano = models.BooleanField(null=True, blank=True, verbose_name="Valor Sí/No")
    activo = models.BooleanField(default=True, verbose_name="Activo")
    observacion = models.CharField(max_length=200, blank=True, verbose_name="Observación")

    class Meta:
        verbose_name = "Parámetro"
        verbose_name_plural = "Parámetros"
        ordering = ['codigo']

    def __str__(self):
        return f"{self.codigo} - {self.descripcion}"

class Bus(models.Model):
    """Bus de la flota (alineado con PAEX)"""
    TIPOS = [
        ('doble_piso', 'Doble Piso'),
        ('yutong', 'Yutong'),
        ('poltrona', 'Poltrona'),
        ('ejecutivo', 'Ejecutivo'),
        ('otro', 'Otro'),
    ]
    
    numero_bus = models.CharField(
        max_length=4,
        unique=True,
        null=True,
        blank=True,
        verbose_name="Número de Bus",
        help_text="Número interno, ej: 0061. Igual que en PAEX."
    )
    empresa = models.ForeignKey(
        Empresa, on_delete=models.PROTECT,
        verbose_name="Accionista (Dueño)"
    )
    placa = models.CharField(max_length=15, unique=True, verbose_name="Placa")
    modelo = models.CharField(max_length=50, blank=True, verbose_name="Modelo")
    tipo = models.CharField(max_length=20, choices=TIPOS, default='otro', verbose_name="Tipo")
    capacidad = models.PositiveIntegerField(default=0, verbose_name="Capacidad total")
    
    conductor = models.CharField(max_length=70, blank=True, verbose_name="Conductor")
    telefono_conductor = models.CharField(max_length=30, blank=True, verbose_name="Teléfono Conductor")
    asistente = models.CharField(max_length=70, blank=True, verbose_name="Asistente")
    telefono_asistente = models.CharField(max_length=30, blank=True, verbose_name="Teléfono Asistente")
    
    puestos_descuento_max = models.PositiveIntegerField(
        null=True, blank=True,
        verbose_name="Máximo de puestos con descuento",
        help_text="Si se deja vacío, se usa el valor del parámetro 110"
    )
    plantilla = models.ForeignKey(
        'PlantillaBus',
        on_delete=models.PROTECT,
        null=True, blank=True,
        related_name='buses',
        verbose_name="Plantilla de asientos"
    )
    activo = models.BooleanField(default=True, verbose_name="Activo")
    observacion = models.CharField(max_length=200, blank=True, verbose_name="Observación")

    class Meta:
        verbose_name = "Bus"
        verbose_name_plural = "Buses"
        ordering = ['numero_bus']

    def __str__(self):
        return f"{self.numero_bus} - {self.placa} ({self.empresa.nombre})"

class Tarifa(models.Model):
    """Tarifas entre oficinas origen y destino (en USD)"""
    origen = models.ForeignKey(
        Oficina,
        related_name='tarifas_origen',
        on_delete=models.PROTECT,
        verbose_name="Oficina origen"
    )
    destino = models.ForeignKey(
        Oficina,
        related_name='tarifas_destino',
        on_delete=models.PROTECT,
        verbose_name="Oficina destino"
    )
    monto_usd = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Monto USD")
    seguro_usd = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        verbose_name="Seguro USD"
    )
    seguro_opcional = models.BooleanField(default=True, verbose_name="¿Seguro opcional?")
    activa = models.BooleanField(default=True, verbose_name="Activa")
    observacion = models.CharField(max_length=200, blank=True, verbose_name="Observación")

    class Meta:
        verbose_name = "Tarifa"
        verbose_name_plural = "Tarifas"
        ordering = ['origen', 'destino']
        unique_together = ('origen', 'destino')

    def __str__(self):
        return f"{self.origen.codigo} → {self.destino.codigo}: ${self.monto_usd}"


class Ruta(models.Model):
    """Agrupación de tarifas desde una oficina origen hacia varias oficinas destino"""
    nombre = models.CharField(max_length=100, unique=True, verbose_name="Nombre") # <-- Agregado unique=True
    origen = models.ForeignKey(
        Oficina,
        related_name='rutas_origen',
        on_delete=models.PROTECT,
        verbose_name="Oficina origen"
    )
    destinos = models.ManyToManyField(
        Oficina,
        related_name='rutas_destino',
        verbose_name="Oficinas destino"
    )
    activa = models.BooleanField(default=True, verbose_name="Activa")
    observacion = models.CharField(max_length=200, blank=True, verbose_name="Observación")
    
    @property
    def destino_final(self):
        # 1. Buscar en RutaParada (por related_name 'paradas' o 'rutaparada_set')
        rel_paradas = getattr(self, 'paradas', None) or self.rutaparada_set
        ultima_parada = rel_paradas.select_related('oficina').order_by('-orden').first()
        if ultima_parada and ultima_parada.oficina:
            return ultima_parada.oficina.nombre
        # 2. Respaldo desde el ManyToMany 'destinos' si no hay paradas cargadas
        ultimo_destino = self.destinos.last()
        return ultimo_destino.nombre if ultimo_destino else ''

    @property
    def recorrido_completo(self):
        nombres = []
        if self.origen_id and self.origen:
            nombres.append(self.origen.nombre)

        paradas_ordenadas = list(self.paradas.select_related("oficina").order_by("orden"))
        if paradas_ordenadas:
            for par in paradas_ordenadas:
                if par.oficina and par.oficina.nombre not in nombres:
                    nombres.append(par.oficina.nombre)
        else:
            for dest in self.destinos.all():
                if dest.nombre not in nombres:
                    nombres.append(dest.nombre)

        return " \u2192 ".join(nombres) if nombres else (self.nombre or f"Ruta #{self.pk}")


    class Meta:
        verbose_name = "Ruta"
        verbose_name_plural = "Rutas"
        ordering = ['nombre']

    def __str__(self):
        return f"{self.nombre} (desde {self.origen.codigo})"
        
        

class Cliente(models.Model):
    """Perfil extendido del usuario registrado"""
    user = models.OneToOneField(User, on_delete=models.CASCADE, verbose_name="Usuario")
    cedula = models.CharField(max_length=20, unique=True, verbose_name="Cédula")
    telefono = models.CharField(max_length=20, verbose_name="Teléfono")
    whatsapp = models.CharField(max_length=20, blank=True, verbose_name="WhatsApp")
    fecha_nacimiento = models.DateField(null=True, blank=True, verbose_name="Fecha de nacimiento")
    direccion = models.TextField(blank=True, verbose_name="Dirección")
    es_discapacitado = models.BooleanField(default=False, verbose_name="¿Discapacitado?")
    es_tercera_edad = models.BooleanField(default=False, verbose_name="¿Tercera edad?")
    fecha_registro = models.DateTimeField(auto_now_add=True, verbose_name="Fecha de registro")
    # ⭐ VERIFICACIÓN DE EMAIL
    email_verificado = models.BooleanField(default=False, verbose_name="¿Email verificado?")
    codigo_verificacion = models.CharField(max_length=6, blank=True, null=True, verbose_name="Código de verificación")
    fecha_expiracion_codigo = models.DateTimeField(blank=True, null=True, verbose_name="Expiración del código")

    # ⭐ TÉRMINOS Y CONDICIONES
    acepto_terminos = models.BooleanField(default=False, verbose_name="¿Aceptó los términos y condiciones?")
    fecha_aceptacion_terminos = models.DateTimeField(null=True, blank=True, verbose_name="Fecha de aceptación")
    class Meta:
        verbose_name = "Cliente"
        verbose_name_plural = "Clientes"
        ordering = ['cedula']


    def __str__(self):
        nombre = self.user.get_full_name() or self.user.username
        return f"{nombre} ({self.cedula})"

# ⭐ CONSTANTES Y FUNCIONES AUXILIARES PARA VALIDACIÓN DE ASIENTOS
ESTADOS_OCUPADOS_ASIENTO = ['vendido', 'usado', 'pendiente_verificacion']

def _normalizar_num_asiento(valor):
    if valor is None:
        return ''
    texto = str(valor).strip()
    if texto.isdigit():
        return str(int(texto))
    return texto.upper()

class Viaje(models.Model):
    """Un viaje programado: bus + ruta + fecha + hora"""
    ESTADOS = [
        ('programado', 'Programado'),
        ('suspendido', 'Suspendido'),
        ('reprogramado', 'Reprogramado'),
        ('en_curso', 'En curso'),
        ('finalizado', 'Finalizado'),
        ('cancelado', 'Cancelado'),
    ]

    ruta = models.ForeignKey(Ruta, on_delete=models.PROTECT, verbose_name="Ruta")
    bus = models.ForeignKey(Bus, on_delete=models.PROTECT, verbose_name="Bus")
    fecha = models.DateField(verbose_name="Fecha")
    hora = models.TimeField(verbose_name="Hora de salida")
    precio_usd = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Precio USD")
    seguro_usd = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Seguro USD")
    estado = models.CharField(max_length=20, choices=ESTADOS, default='programado', verbose_name="Estado")
    cerrado_venta = models.BooleanField(default=False, verbose_name="Venta cerrada")
    
    # Suspensión
    motivo_suspension = models.CharField(max_length=200, blank=True, verbose_name="Motivo de suspensión")
    fecha_suspension = models.DateTimeField(null=True, blank=True, verbose_name="Fecha de suspensión")
    suspendido_por = models.ForeignKey(
        User, on_delete=models.PROTECT, null=True, blank=True,
        related_name='viajes_suspendidos', verbose_name="Suspendido por"
    )
    
    observacion = models.CharField(max_length=200, blank=True, verbose_name="Observación")
    fecha_creacion = models.DateTimeField(auto_now_add=True, verbose_name="Fecha de creación")

    class Meta:
        verbose_name = "Viaje"
        verbose_name_plural = "Viajes"
        ordering = ['fecha', 'hora']
        indexes = [
            models.Index(fields=['fecha', 'estado']),
        ]

    def __str__(self):
        return f"{self.ruta.nombre} - {self.fecha} {self.hora} - {self.bus.placa}"

    def clean(self):
        super().clean()
        from .models import Boleto, PlantillaAsiento
        if self.pk and self.bus_id:
            bus_anterior_id = (
                Viaje.objects.filter(pk=self.pk)
                .values_list('bus_id', flat=True)
                .first()
            )
            if bus_anterior_id and bus_anterior_id != self.bus_id and self.bus and self.bus.plantilla:
                ocupados = {
                    _normalizar_num_asiento(num)
                    for num in Boleto.objects.filter(
                        viaje=self,
                        estado__in=ESTADOS_OCUPADOS_ASIENTO,
                        asiento__isnull=False,
                    ).values_list('asiento__numero', flat=True)
                    if num
                }
                nuevos = {
                    _normalizar_num_asiento(num)
                    for num in PlantillaAsiento.objects.filter(
                        plantilla=self.bus.plantilla,
                        tipo='asiento',
                    ).exclude(numero='').values_list('numero', flat=True)
                }
                faltantes = sorted(ocupados - nuevos)
                if faltantes:
                    raise ValidationError({
                        'bus': (
                            "No se puede cambiar al bus seleccionado porque estos puestos ya "
                            f"tienen boletos y no existen en la nueva plantilla: {', '.join(faltantes)}."
                        )
                    })

    def save(self, *args, **kwargs):
        if self.precio_usd is None:
            self.precio_usd = 0
        if self.seguro_usd is None:
            self.seguro_usd = 0

        es_nuevo = self.pk is None
        bus_anterior = None

        if not es_nuevo:
            viaje_previo = Viaje.objects.select_related('bus').filter(pk=self.pk).first()
            if viaje_previo and viaje_previo.bus_id != self.bus_id:
                bus_anterior = viaje_previo.bus

        self.clean()

        super().save(*args, **kwargs)

        if es_nuevo:
            from .utils import generar_asientos_para_viaje
            generar_asientos_para_viaje(self)
        elif bus_anterior is not None:
            from .utils import sincronizar_asientos_al_cambiar_bus
            sincronizar_asientos_al_cambiar_bus(self, bus_anterior)

class Asiento(models.Model):
    """Asiento (o posición especial) de un viaje"""
    ESTADOS = [
        ('disponible', 'Disponible'),
        ('reservado', 'Reservado'),
        ('pendiente_verificacion', 'Pendiente de verificación de pago'),
        ('vendido', 'Vendido'),
        ('bloqueado', 'Bloqueado'),
    ]
    TIPOS = [
        ('asiento', 'Asiento'),
        ('escalera', 'Escalera'),
        ('baño', 'Baño'),
        ('vacio', 'Vacío'),
    ]

    viaje = models.ForeignKey(Viaje, related_name='asientos', on_delete=models.CASCADE, verbose_name="Viaje")
    numero = models.CharField(max_length=5, blank=True, verbose_name="Número")
    fila = models.PositiveIntegerField(verbose_name="Fila")
    columna = models.PositiveIntegerField(verbose_name="Columna")
    piso = models.PositiveIntegerField(default=1, verbose_name="Piso")
    lado = models.CharField(
        max_length=10,
        choices=[('ventana', 'Ventana'), ('pasillo', 'Pasillo')],
        blank=True,
        verbose_name="Lado"
    )
    tipo = models.CharField(max_length=20, choices=TIPOS, default='asiento', verbose_name="Tipo")
    estado = models.CharField(max_length=30, choices=ESTADOS, default='disponible', verbose_name="Estado")
    reservado_hasta = models.DateTimeField(null=True, blank=True, verbose_name="Reservado hasta")
    reservado_por = models.ForeignKey(
        'auth.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='asientos_reservados',
        verbose_name="Reservado por"
    )

    class Meta:
        verbose_name = "Asiento"
        verbose_name_plural = "Asientos"
        ordering = ['viaje', 'piso', 'fila', 'columna']
        indexes = [
            models.Index(fields=['viaje', 'estado']),
        ]

    def __str__(self):
        if self.tipo == 'asiento':
            return f"Asiento {self.numero} - Viaje {self.viaje.id}"
        return f"{self.get_tipo_display()} (f{self.fila}c{self.columna}) - Viaje {self.viaje.id}"

class Transaccion(models.Model):
    """Una compra de boletos (agrupa varios boletos y sus pagos)"""
    ESTADOS = [
        ('pendiente_pago', 'Pendiente de pago'),
        ('pendiente_verificacion', 'Pago cargado, pendiente de verificación'),
        ('confirmada', 'Confirmada'),
        ('rechazada', 'Rechazada'),
        ('cancelada', 'Cancelada'),
    ]

    codigo = models.CharField(max_length=30, unique=True, verbose_name="Código")
    cliente = models.ForeignKey(
        Cliente, on_delete=models.PROTECT,
        related_name='transacciones', verbose_name="Cliente",
        null=True, blank=True
    )
    viaje = models.ForeignKey(
        Viaje, on_delete=models.PROTECT,
        related_name='transacciones', verbose_name="Viaje"
    )

    # Montos
    cantidad_boletos = models.PositiveIntegerField(verbose_name="Cantidad de boletos")
    monto_total_usd = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Monto total USD")
    monto_total_bs = models.DecimalField(max_digits=20, decimal_places=2, default=0, verbose_name="Monto total Bs.")
    tasa_bcv = models.DecimalField(max_digits=20, decimal_places=4, default=0, verbose_name="Tasa BCV")

    # Estado
    estado = models.CharField(max_length=30, choices=ESTADOS, default='pendiente_pago', verbose_name="Estado")

    # Fechas
    fecha_creacion = models.DateTimeField(auto_now_add=True, verbose_name="Fecha de creación")
    fecha_confirmacion = models.DateTimeField(null=True, blank=True, verbose_name="Fecha de confirmación")
    fecha_cancelacion = models.DateTimeField(null=True, blank=True, verbose_name="Fecha de cancelación")
    
    # --- NUEVOS CAMPOS DE TRAZABILIDAD Y VENTA ---
    vendido_por = models.ForeignKey(
        User, on_delete=models.PROTECT, null=True, blank=True,
        related_name='transacciones_vendidas', verbose_name="Usuario que vendió"
    )
    oficina_venta = models.ForeignKey(
        Oficina, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='transacciones_oficina', verbose_name="Oficina que vendió"
    )
    oficina_destino = models.ForeignKey(
        Oficina, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='transacciones_destino', verbose_name="Oficina destino"
    )
    dispositivo_venta = models.CharField(
        max_length=150, blank=True, verbose_name="Dispositivo / User-Agent"
    )
    numero_liquidacion = models.CharField(
        max_length=50, blank=True, verbose_name="Número de liquidación"
    )
    # PISTEROS
    pistero = models.ForeignKey(
        'Pistero', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='transacciones', verbose_name="Pistero"
    )
    comision_pistero_usd = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        verbose_name="Comisión del pistero (USD)"
    )
    # ---------------------------------------------    
    
    # Auditoría
    confirmada_por = models.ForeignKey(
        User, on_delete=models.PROTECT, null=True, blank=True,
        related_name='transacciones_confirmadas', verbose_name="Confirmada por"
    )
    observacion = models.CharField(max_length=200, blank=True, verbose_name="Observación")
    
    # Facturación a nombre de empresa (opcional, aplica al grupo de boletos de la transacción)
    a_nombre_empresa = models.BooleanField(default=False, verbose_name="A nombre de empresa")
    empresa_rif = models.CharField(max_length=25, blank=True, verbose_name="RIF de la empresa")
    empresa_nombre = models.CharField(max_length=150, blank=True, verbose_name="Nombre de la empresa")
    
    # Cumplimiento LOPNNA (compra web)
    acepto_lopnna = models.BooleanField(
        default=False,
        verbose_name="Aceptó declaración LOPNNA"
    )
    fecha_aceptacion_lopnna = models.DateTimeField(
        null=True, blank=True,
        verbose_name="Fecha y hora de aceptación LOPNNA"
    )
    ip_aceptacion_lopnna = models.GenericIPAddressField(
        null=True, blank=True,
        verbose_name="IP de aceptación LOPNNA"
    )
    usuario_aceptacion_lopnna = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='transacciones_lopnna_aceptadas',
        verbose_name="Usuario que aceptó LOPNNA"
    )

    class Meta:
        verbose_name = "Transacción"
        verbose_name_plural = "Transacciones"
        ordering = ['-fecha_creacion']

    def __str__(self):
        return f"{self.codigo} - {self.cliente} - ${self.monto_total_usd}"

class Boleto(models.Model):
    """Boleto vendido a un pasajero para un viaje y asiento específico"""
    ESTADOS = [
        ('pendiente_verificacion', 'Pendiente de verificación'),
        ('vendido', 'Vendido'),
        ('usado', 'Usado'),
        ('cancelado', 'Cancelado con crédito'),
        ('anulado', 'Anulado por taquilla'),
        ('no_show', 'No se presentó'),
        ('reprogramado', 'Reprogramado'),
        ('liquidado', 'Liquidado'),
        ('no_liquidado', 'No liquidado'),
    ]
    
    TIPOS_PASAJERO = [
        ('normal', 'Normal'),
        ('discapacitado', 'Discapacitado'),
        ('tercera_edad', 'Tercera edad'),
        ('cortesia', 'Cortesía'),
    ]
    
    # Relaciones principales
    transaccion = models.ForeignKey(
        Transaccion, on_delete=models.PROTECT,
        related_name='boletos', null=True, blank=True,
        verbose_name="Transacción"
    )
    viaje = models.ForeignKey(Viaje, on_delete=models.PROTECT, related_name='boletos', verbose_name="Viaje")
    asiento = models.ForeignKey(Asiento, on_delete=models.PROTECT, verbose_name="Asiento")
    
    orden_origen = models.PositiveIntegerField(
        null=True, blank=True, 
        help_text="Orden de la parada donde se sube el pasajero"
    )
    orden_destino = models.PositiveIntegerField(
        null=True, blank=True, 
        help_text="Orden de la parada donde se baja el pasajero"
    )
    
    # Datos del pasajero (desnormalizados para histórico)
    pasajero_cedula = models.CharField(max_length=20, db_index=True, verbose_name="Cédula del pasajero")
    pasajero_nombre = models.CharField(max_length=100, verbose_name="Nombre del pasajero")
    pasajero_telefono = models.CharField(max_length=20, blank=True, verbose_name="Teléfono del pasajero")
    pasajero_whatsapp = models.CharField(max_length=20, blank=True, verbose_name="WhatsApp del pasajero")
    
    # Tipo y descuento
    tipo_pasajero = models.CharField(max_length=20, choices=TIPOS_PASAJERO, default='normal', verbose_name="Tipo de pasajero")
    porcentaje_descuento = models.DecimalField(max_digits=5, decimal_places=2, default=0, verbose_name="% Descuento")
    
    # Montos
    monto_tarifa_usd = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Monto tarifa USD")
    monto_seguro_usd = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Monto seguro USD")
    monto_descuento_usd = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Monto descuento USD")
    monto_total_usd = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Monto total USD")
    
    # ⭐ NUEVOS CAMPOS PARA EL DESGLOSE
    tarifa_original_usd = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal('0.00'),
        verbose_name="Tarifa original USD",
        help_text="Precio base antes de descuentos o comisiones."
    )
    comision_pistero_usd = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal('0.00'),
        verbose_name="Comisión del pistero (USD)",
        help_text="Comisión del pistero para este boleto (solo informativo, no afecta el total)."
    )
    
    
    # Tasa BCV al momento de la venta (histórico)
    tasa_bcv = models.DecimalField(max_digits=20, decimal_places=4, default=0, verbose_name="Tasa BCV")
    monto_total_bs = models.DecimalField(max_digits=20, decimal_places=2, default=0, verbose_name="Monto total Bs.")
    
    # Código QR único
    codigo_qr = models.CharField(max_length=50, unique=True, verbose_name="Código QR")
    
    numero_boleto = models.CharField(
        max_length=20, unique=True, blank=True, null=True,
        verbose_name="Número de boleto",
        help_text="Formato: CÓDIGO OFICINA-SECUENCIA (ej. 001-000123)"
    )
    
    # Estados y fechas
    estado = models.CharField(max_length=30, choices=ESTADOS, default='pendiente_verificacion', verbose_name="Estado")
    fecha_venta = models.DateTimeField(auto_now_add=True, verbose_name="Fecha de venta")
    fecha_chequeo = models.DateTimeField(null=True, blank=True, verbose_name="Fecha de chequeo")
    
    # Auditoría
    vendido_por = models.ForeignKey(User, on_delete=models.PROTECT, null=True, blank=True, related_name='boletos_vendidos', verbose_name="Vendido por")
    chequeado_por = models.ForeignKey(User, on_delete=models.PROTECT, null=True, blank=True, related_name='boletos_chequeados', verbose_name="Chequeado por")
    liberado_por = models.ForeignKey(User, on_delete=models.PROTECT, null=True, blank=True, related_name='boletos_liberados', verbose_name="Liberado por")
    # Auditoría de reimpresiones en taquilla
    reimpresiones = models.PositiveIntegerField(
        default=0,
        verbose_name="Cantidad de reimpresiones"
    )
    ultima_reimpresion = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Última reimpresión"
    )
    reimpreso_por = models.ForeignKey(
        'UsuarioEmpresa',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='boletos_reimpresos',
        verbose_name="Reimpreso por"
    )
    motivo_reimpresion = models.CharField(
        max_length=120,
        blank=True,
        default='',
        verbose_name="Motivo de reimpresión"
    )
    
    
    observacion = models.CharField(max_length=200, blank=True, verbose_name="Observación")
        
    # Comisión de oficina
    comision_oficina_tipo = models.CharField(max_length=15, blank=True, default='')
    comision_oficina_valor= models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    comision_oficina_monto_usd= models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))

    class Meta:
        verbose_name = "Boleto"
        verbose_name_plural = "Boletos"
        ordering = ['-fecha_venta']
        indexes = [
            models.Index(fields=['codigo_qr']),
            models.Index(fields=['pasajero_cedula']),
            models.Index(fields=['viaje', 'estado']),
        ]

    def __str__(self):
        return f"Boleto {self.codigo_qr} - {self.pasajero_nombre}"


class Credito(models.Model):
    """Crédito a favor de un cliente por cancelación o no-show"""
    ESTADOS = [
        ('vigente', 'Vigente'),
        ('parcial', 'Usado parcialmente'),
        ('usado', 'Usado totalmente'),
        ('vencido', 'Vencido'),
    ]

    # Datos del cliente
    cedula = models.CharField(max_length=20, db_index=True, verbose_name="Cédula")
    nombre = models.CharField(max_length=100, verbose_name="Nombre del cliente")

    # Montos separados
    monto_tarifa_usd = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Tarifa original USD")
    monto_seguro_usd = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Seguro original USD")
    saldo_tarifa_usd = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Saldo tarifa USD")
    saldo_seguro_usd = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Saldo seguro USD")

    # Fechas
    fecha_creacion = models.DateField(auto_now_add=True, verbose_name="Fecha de creación")
    fecha_vencimiento = models.DateField(verbose_name="Fecha de vencimiento")

    # Origen
    boleto_origen = models.ForeignKey(
        Boleto, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='creditos_generados',
        verbose_name="Boleto que originó el crédito"
    )

    # Estado
    estado = models.CharField(max_length=20, choices=ESTADOS, default='vigente', verbose_name="Estado")
    observacion = models.CharField(max_length=200, blank=True, verbose_name="Observación")

    class Meta:
        verbose_name = "Crédito"
        verbose_name_plural = "Créditos"
        ordering = ['-fecha_creacion']
        indexes = [
            models.Index(fields=['cedula', 'estado']),
        ]

    def __str__(self):
        return f"{self.cedula} - ${self.saldo_total_usd} - {self.estado}"

    @property
    def saldo_total_usd(self):
        return (self.saldo_tarifa_usd or 0) + (self.saldo_seguro_usd or 0)


class MovimientoAsiento(models.Model):
    """Registro histórico de todos los cambios de estado de un asiento"""
    TIPOS = [
        ('venta', 'Venta'),
        ('reserva', 'Reserva temporal'),
        ('liberacion_reserva', 'Liberación por vencimiento'),
        ('cancelacion', 'Cancelación por el pasajero'),
        ('no_show', 'No se presentó'),
        ('reprogramacion', 'Reprogramación'),
        ('bloqueo', 'Bloqueado por admin'),
        ('desbloqueo', 'Desbloqueado por admin'),
        ('liberacion_manual', 'Liberación manual'),
        ('transferencia', 'Transferencia de asiento'),
    ]

    asiento = models.ForeignKey(Asiento, on_delete=models.PROTECT, related_name='movimientos', verbose_name="Asiento")
    tipo = models.CharField(max_length=30, choices=TIPOS, verbose_name="Tipo de movimiento")
    estado_anterior = models.CharField(max_length=30, verbose_name="Estado anterior")
    estado_nuevo = models.CharField(max_length=30, verbose_name="Estado nuevo")
    usuario = models.ForeignKey(User, on_delete=models.PROTECT, null=True, blank=True, verbose_name="Usuario")
    fecha_hora = models.DateTimeField(auto_now_add=True, verbose_name="Fecha y hora")
    motivo = models.CharField(max_length=200, blank=True, verbose_name="Motivo")
    boleto_relacionado = models.ForeignKey(Boleto, null=True, blank=True, on_delete=models.SET_NULL, verbose_name="Boleto relacionado")

    class Meta:
        verbose_name = "Movimiento de Asiento"
        verbose_name_plural = "Movimientos de Asientos"
        ordering = ['-fecha_hora']
        indexes = [
            models.Index(fields=['asiento', '-fecha_hora']),
            models.Index(fields=['usuario', '-fecha_hora']),
        ]

    def __str__(self):
        return f"{self.asiento} - {self.tipo} - {self.fecha_hora}"

class Pago(models.Model):
    """Pago de una transacción (Pago Móvil, transferencia, efectivo, etc.)"""
    METODOS = [
        ('pago_movil', 'Pago Móvil'),
        ('transferencia', 'Transferencia bancaria'),
        ('efectivo_usd', 'Efectivo USD'),
        ('efectivo_bs', 'Efectivo Bs.'),
        ('punto_venta', 'Punto de venta'),
        ('reprogramacion', 'Reprogramación (Boleto Anterior)'),
    ]
    ESTADOS = [
        ('pendiente', 'Pendiente de verificación'),
        ('confirmado', 'Confirmado'),
        ('rechazado', 'Rechazado'),
    ]

    transaccion = models.ForeignKey(
        Transaccion, on_delete=models.CASCADE,
        related_name='pagos', verbose_name="Transacción"
    )

    # Datos del pago
    metodo = models.CharField(max_length=50, choices=METODOS, verbose_name="Método de pago")
    monto_usd = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Monto USD")
    monto_bs = models.DecimalField(max_digits=20, decimal_places=2, default=0, verbose_name="Monto Bs.")
    tasa_bcv = models.DecimalField(max_digits=20, decimal_places=4, default=0, verbose_name="Tasa BCV")

    # Datos específicos del Pago Móvil
    banco_origen = models.CharField(max_length=50, blank=True, verbose_name="Banco de origen")
    telefono_origen = models.CharField(max_length=20, blank=True, verbose_name="Teléfono de origen")
    cedula_origen = models.CharField(max_length=20, blank=True, verbose_name="Cédula de origen")
    referencia = models.CharField(max_length=30, blank=True, verbose_name="Número de referencia")

    # Comprobante
    comprobante = models.ImageField(
        upload_to='comprobantes/%Y/%m/', blank=True, null=True,
        verbose_name="Imagen del comprobante"
    )

    # Estado
    estado = models.CharField(max_length=20, choices=ESTADOS, default='pendiente', verbose_name="Estado")
    fecha_pago = models.DateTimeField(auto_now_add=True, verbose_name="Fecha del pago")
    fecha_confirmacion = models.DateTimeField(null=True, blank=True, verbose_name="Fecha de confirmación")

    # Auditoría
    confirmado_por = models.ForeignKey(
        User, on_delete=models.PROTECT, null=True, blank=True,
        related_name='pagos_confirmados', verbose_name="Confirmado por"
    )
    observacion = models.CharField(max_length=200, blank=True, verbose_name="Observación")

    class Meta:
        verbose_name = "Pago"
        verbose_name_plural = "Pagos"
        ordering = ['-fecha_pago']

    def __str__(self):
        return f"Pago {self.id} - {self.get_metodo_display()} - ${self.monto_usd}"

class PlantillaBus(models.Model):
    """Plantilla de distribución de asientos para un tipo de bus"""
    nombre = models.CharField(max_length=50, unique=True, verbose_name="Nombre")
    tipo = models.CharField(max_length=20, choices=Bus.TIPOS, verbose_name="Tipo de bus")
    capacidad = models.PositiveIntegerField(verbose_name="Capacidad total")
    pisos = models.PositiveIntegerField(default=1, verbose_name="Cantidad de pisos")
    activa = models.BooleanField(default=True, verbose_name="Activa")
    observacion = models.CharField(max_length=200, blank=True, verbose_name="Observación")

    class Meta:
        verbose_name = "Plantilla de Bus"
        verbose_name_plural = "Plantillas de Buses"
        ordering = ['nombre']

    def __str__(self):
        return f"{self.nombre} ({self.capacidad} puestos)"


class PlantillaAsiento(models.Model):
    """Cada posición dentro de una plantilla de bus (asiento, escalera, baño, etc.)"""
    TIPOS = [
        ('asiento', 'Asiento'),
        ('escalera', 'Escalera'),
        ('baño', 'Baño'),
        ('conductor', 'Conductor'),
        ('vacio', 'Vacío'),
    ]
    LADOS = [
        ('ventana', 'Ventana'),
        ('pasillo', 'Pasillo'),
        ('', 'No aplica'),
    ]

    plantilla = models.ForeignKey(
        PlantillaBus, related_name='posiciones', on_delete=models.CASCADE,
        verbose_name="Plantilla"
    )
    numero = models.CharField(max_length=5, blank=True, verbose_name="Número de asiento")
    fila = models.PositiveIntegerField(verbose_name="Fila")
    columna = models.PositiveIntegerField(verbose_name="Columna")
    piso = models.PositiveIntegerField(default=1, verbose_name="Piso")
    lado = models.CharField(max_length=10, choices=LADOS, blank=True, verbose_name="Lado")
    tipo = models.CharField(max_length=20, choices=TIPOS, default='asiento', verbose_name="Tipo")

    class Meta:
        verbose_name = "Posición de Plantilla"
        verbose_name_plural = "Posiciones de Plantilla"
        ordering = ['plantilla', 'piso', 'fila', 'columna']
        unique_together = ('plantilla', 'piso', 'fila', 'columna')

    def __str__(self):
        if self.tipo == 'asiento':
            return f"{self.plantilla.nombre} - Asiento {self.numero}"
        return f"{self.plantilla.nombre} - {self.get_tipo_display()} (f{self.fila}c{self.columna})"
        
# ============================================================
# SESIÓN ÚNICA (seguridad usuario-web)
# ============================================================
class SesionActiva(models.Model):
    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name='sesion_activa',
        verbose_name="Usuario"
    )
    session_key = models.CharField(max_length=40, verbose_name="Session Key")
    ip_address = models.GenericIPAddressField(null=True, blank=True, verbose_name="Dirección IP")
    user_agent = models.CharField(max_length=250, blank=True, verbose_name="Dispositivo")
    creado_en = models.DateTimeField(auto_now_add=True, verbose_name="Creado en")
    ultima_actividad = models.DateTimeField(default=timezone.now, verbose_name="Última actividad")
    
    # ⭐ NUEVO: Token para el correo de desbloqueo
    token_desbloqueo = models.CharField(
        max_length=64, blank=True, null=True,
        verbose_name="Token de desbloqueo"
    )

    class Meta:
        verbose_name = "Sesión Activa"
        verbose_name_plural = "Sesiones Activas"
        ordering = ['-ultima_actividad']

    def __str__(self):
        return f"{self.user.username} - {self.session_key[:10]}..."
        
from dateutil.relativedelta import relativedelta

class Suscripcion(models.Model):
    """
    Controla el pago mensual (prepago) de la empresa.
    """
    empresa = models.OneToOneField(Empresa, on_delete=models.CASCADE, related_name='suscripcion')
    fecha_inicio = models.DateField(auto_now_add=True, help_text="Fecha en que comenzó el servicio")
    fecha_vencimiento = models.DateField(help_text="Fecha en que se debe renovar el pago")
    activa = models.BooleanField(default=True, help_text="Si se desmarca, el sistema se apaga de inmediato")
    ultimo_pago = models.DateField(null=True, blank=True)
    monto_mensual = models.DecimalField(max_digits=10, decimal_places=2, default=30.00)

    def renovar_mes(self, meses=1):
        """Suma los meses al vencimiento y registra el pago de hoy."""
        from django.utils import timezone
        
        hoy = timezone.now().date()
        # Si ya estaba vencido, la nueva fecha empieza desde hoy. Si no, se suma al vencimiento actual.
        base = self.fecha_vencimiento if self.fecha_vencimiento > hoy else hoy
        
        self.fecha_vencimiento = base + relativedelta(months=meses)
        self.ultimo_pago = hoy
        self.activa = True
        self.save()

    def dias_para_vencer(self):
        from django.utils import timezone
        if not self.activa:
            return 0
        # Si no hay fecha de vencimiento (porque estamos creando una nueva), devolvemos 0
        if not self.fecha_vencimiento:
            return 0
        return (self.fecha_vencimiento - timezone.now().date()).days

    def __str__(self):
        return f"Suscripción {self.empresa.nombre} - Vence: {self.fecha_vencimiento}"
        
class RutaParada(models.Model):
    """
    Define el itinerario ordenado de una ruta (paradas intermedias).
    Ejemplo: Caracas(1) -> Maracay(2) -> Valencia(3) -> San Cristóbal(4).
    """
    ruta = models.ForeignKey(Ruta, on_delete=models.CASCADE, related_name='paradas')
    oficina = models.ForeignKey(Oficina, on_delete=models.CASCADE, verbose_name="Oficina / Parada")
    orden = models.PositiveIntegerField(help_text="Orden de la parada (1=Origen, 2, 3...)")
    hora_estimada = models.CharField(
        max_length=20, 
        blank=True, 
        null=True, 
        help_text="Hora estimada de paso (ej: 05:30 PM)"
    )

    class Meta:
        verbose_name = "Parada de Ruta"
        verbose_name_plural = "Paradas de Ruta"
        ordering = ['ruta', 'orden']
        unique_together = ('ruta', 'orden')

    def __str__(self):
        return f"{self.ruta.nombre} - Parada {self.orden}: {self.oficina.nombre}"
        
class UsuarioEmpresa(models.Model):
    """
    Perfil extendido para empleados de la empresa (taquilleros, supervisores, admin_oficina).
    """
    ROLES = [
        ('taquillero', 'Taquillero'),
        ('supervisor', 'Supervisor'),
        ('admin_oficina', 'Administrador de Oficina'),
    ]

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='usuarioempresa', verbose_name="Usuario de Django")
    cedula = models.CharField(max_length=20, unique=True, verbose_name="Cédula")
    telefono = models.CharField(max_length=20, blank=True, verbose_name="Teléfono")
    rol = models.CharField(max_length=20, choices=ROLES, default='taquillero', verbose_name="Rol")
    oficina = models.ForeignKey(Oficina, on_delete=models.PROTECT, verbose_name="Oficina asignada")
    codigo_empleado = models.CharField(max_length=20, unique=True, blank=True, verbose_name="Código de empleado")
    activo = models.BooleanField(default=True, verbose_name="Activo")
    fecha_ingreso = models.DateField(auto_now_add=True, verbose_name="Fecha de ingreso")

    class Meta:
        verbose_name = "Usuario de Empresa"
        verbose_name_plural = "Usuarios de Empresa"
        ordering = ['oficina', 'user__first_name']

    def __str__(self):
        nombre = self.user.get_full_name() or self.user.username
        return f"{nombre} - {self.get_rol_display()} ({self.oficina.nombre})"
        
class Banco(models.Model):
    codigo = models.CharField(max_length=4, unique=True, verbose_name="Código Sudeban")
    nombre = models.CharField(max_length=100, verbose_name="Nombre del Banco")
    activo = models.BooleanField(default=True, verbose_name="Activo")

    class Meta:
        verbose_name = "Banco"
        verbose_name_plural = "Bancos"
        ordering = ['codigo']

    def __str__(self):
        return f"{self.codigo} - {self.nombre}"
        
class Pistero(models.Model):
    """Persona que capta pasajeros en la puerta del terminal (por comisión)."""
    nombre = models.CharField(max_length=100, verbose_name="Nombre completo")
    cedula = models.CharField(max_length=20, unique=True, verbose_name="Cédula")
    telefono = models.CharField(max_length=20, blank=True, verbose_name="Teléfono")
    oficina = models.ForeignKey(
        Oficina, on_delete=models.PROTECT, 
        related_name='pisteros', verbose_name="Oficina"
    )
    comision_usd = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        verbose_name="Comisión por boleto (USD)"
    )
    activo = models.BooleanField(default=True, verbose_name="Activo")
    fecha_ingreso = models.DateField(auto_now_add=True, verbose_name="Fecha de ingreso")

    class Meta:
        verbose_name = "Pistero"
        verbose_name_plural = "Pisteros"
        ordering = ['oficina', 'nombre']

    def __str__(self):
        return f"{self.nombre} ({self.cedula}) - {self.oficina.nombre}"
        
class Conductor(models.Model):
    """Conductores o Pilotos de la empresa (o de los socios)"""
    cedula = models.CharField(max_length=20, unique=True, verbose_name="Cédula")
    nombre = models.CharField(max_length=100, verbose_name="Nombre Completo")
    telefono = models.CharField(max_length=20, blank=True, verbose_name="Teléfono")
    activo = models.BooleanField(default=True, verbose_name="Activo")

    class Meta:
        verbose_name = "Conductor"
        verbose_name_plural = "Conductores"
        ordering = ['nombre']

    def __str__(self):
        return f"{self.nombre} ({self.cedula})"

class Liquidacion(models.Model):
    """Acta de liquidación de un viaje (bus + fecha + oficina)"""
    
    ESTADOS = [
        ('activa', 'Activa'),
        ('anulada', 'Anulada'),
    ]
    
    # Numeración Correlativa (por oficina)
    numero_liquidacion = models.CharField(max_length=20, unique=True, verbose_name="N° Liquidación")
    
    # ⭐ NUEVO CAMPO: Estado de la liquidación
    estado = models.CharField(max_length=10, choices=ESTADOS, default='activa', verbose_name="Estado")
    veces_impreso = models.PositiveIntegerField(default=0, verbose_name="Veces impreso")
    # Tasa BCV aplicada al momento de liquidar (editable)
    tasa_bcv = models.DecimalField(
        max_digits=14, decimal_places=4, default=0, verbose_name="Tasa BCV"
    )
    
    # Relaciones
    viaje = models.ForeignKey(Viaje, on_delete=models.PROTECT, verbose_name="Viaje")
    bus = models.ForeignKey(Bus, on_delete=models.PROTECT, verbose_name="Bus")
    oficina_liquidacion = models.ForeignKey(Oficina, on_delete=models.PROTECT, verbose_name="Oficina que liquida")
    
    # Datos del bus al momento de liquidar
    dueno = models.ForeignKey(Empresa, on_delete=models.PROTECT, verbose_name="Dueño del Bus")
    conductores_nombres = models.CharField(max_length=250, verbose_name="Nombres de Conductores")
    
    # Totales (Snapshot al momento de liquidar)
    total_bruto_usd = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Total Bruto USD")
    total_bruto_bs = models.DecimalField(max_digits=20, decimal_places=2, default=0, verbose_name="Total Bruto Bs.")
    
    # Porcentaje de la empresa
    porcentaje_empresa = models.DecimalField(max_digits=5, decimal_places=2, default=0, verbose_name="% Empresa")
    monto_porcentaje_empresa_usd = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Monto Empresa USD")
    
    # Gastos
    total_gastos_antes_usd = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Gastos antes del %")
    total_gastos_despues_usd = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Gastos después del %")
    
    # Neto
    neto_a_pagar_usd = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Neto a Pagar USD")
    neto_a_pagar_bs = models.DecimalField(max_digits=20, decimal_places=2, default=0, verbose_name="Neto a Pagar Bs.")
    
    # Auditoría
    fecha_liquidacion = models.DateTimeField(auto_now_add=True)
    liquidado_por = models.ForeignKey(User, on_delete=models.PROTECT, verbose_name="Liquidado por")
    observacion = models.TextField(blank=True, verbose_name="Observación")

    class Meta:
        verbose_name = "Liquidación"
        verbose_name_plural = "Liquidaciones"
        ordering = ['-fecha_liquidacion']

    def __str__(self):
        return f"Liq. {self.numero_liquidacion} - {self.bus.placa} - {self.fecha_liquidacion.strftime('%d/%m/%Y')}"

class GastoLiquidacion(models.Model):
    """Detalle de los gastos aplicados a una liquidación"""
    TIPOS = [
        ('antes', 'Antes del Porcentaje'),
        ('despues', 'Después del Porcentaje'),
    ]
    liquidacion = models.ForeignKey(Liquidacion, on_delete=models.CASCADE, related_name='gastos')
    concepto = models.CharField(max_length=100, verbose_name="Concepto")
    monto_usd = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Monto USD")
    monto_bs = models.DecimalField(
        max_digits=20, decimal_places=2, null=True, blank=True,
        verbose_name="Monto Bs. exacto"
    )
    tipo = models.CharField(max_length=10, choices=TIPOS, default='antes', verbose_name="Tipo")
    pertenece_ingresos_socio = models.BooleanField(default=False, verbose_name="Pertenece a los ingresos del socio")
    
    class Meta:
        verbose_name = "Gasto de Liquidación"
        verbose_name_plural = "Gastos de Liquidación"

    def __str__(self):
        return f"{self.concepto} - ${self.monto_usd}"
        
class TipoGasto(models.Model):
    """Catálogo de gastos reutilizables para las liquidaciones."""
    TIPOS = [
        ('antes', 'Antes del %'),
        ('despues', 'Después del %'),
    ]
    nombre = models.CharField(max_length=100, unique=True, verbose_name="Nombre del Gasto")
    tipo = models.CharField(max_length=10, choices=TIPOS, verbose_name="Tipo")
    activo = models.BooleanField(default=True, verbose_name="Activo")

    class Meta:
        verbose_name = "Tipo de Gasto"
        verbose_name_plural = "Tipos de Gastos"
        ordering = ['tipo', 'nombre']

    def __str__(self):
        return f"{self.nombre} ({self.get_tipo_display()})"
        
class PasajeroListinMenor(models.Model):
    """Bebés, niños y niñas sin pasaje registrados solo para el listín de la salida"""
    viaje = models.ForeignKey(
        'Viaje',
        on_delete=models.CASCADE,
        related_name='menores_listin'
    )
    liquidacion = models.ForeignKey(
        'Liquidacion',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='menores_listin'
    )
    nombre_apellido = models.CharField(max_length=150)
    destino = models.CharField(max_length=100, blank=True)
    registrado_por = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )
    fecha_registro = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']

    def __str__(self):
        return f"{self.nombre_apellido} (Viaje {self.viaje_id})"
        
class NotaDebitoLiquidacion(models.Model):
    """Correlativo persistente de notas de débito por oficina y liquidación"""
    TIPOS_NOTA = [
        ('seguro_pct', 'Nota Seguro y % Empresa'),
        ('despues', 'Nota Descuentos Después del %'),
        ('socio', 'Nota Ingresos del Socio (Post-%)'),
    ]

    liquidacion = models.ForeignKey(
        Liquidacion,
        on_delete=models.CASCADE,
        related_name='notas_debito',
        verbose_name="Liquidación"
    )
    oficina = models.ForeignKey(
        Oficina,
        on_delete=models.PROTECT,
        related_name='notas_debito_emitidas',
        verbose_name="Oficina"
    )
    tipo_nota = models.CharField(
        max_length=20,
        choices=TIPOS_NOTA,
        verbose_name="Tipo de nota"
    )
    numero_nota = models.PositiveIntegerField(
        verbose_name="Número de Nota de Débito"
    )
    fecha_emision = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Nota de Débito de Liquidación"
        verbose_name_plural = "Notas de Débito de Liquidación"
        ordering = ['numero_nota']
        unique_together = [
            ('liquidacion', 'tipo_nota'),
            ('oficina', 'numero_nota'),
        ]

    def __str__(self):
        return f"ND #{self.numero_nota} ({self.oficina.codigo} - {self.liquidacion.numero_liquidacion})"
        
class ReimpresionBoleto(models.Model):
    """Historial de reimpresiones y constancias por extravío en taquilla"""
    TIPOS = [
        ('falla_impresora', 'Falla de impresora / sin papel'),
        ('extravio_pasajero', 'Extravío por parte del pasajero'),
    ]

    boleto = models.ForeignKey(
        Boleto,
        on_delete=models.PROTECT,
        related_name='historial_reimpresiones',
        verbose_name="Boleto"
    )
    tipo = models.CharField(max_length=25, choices=TIPOS, verbose_name="Tipo de reimpresión")
    numero_control = models.PositiveIntegerField(
        null=True, blank=True,
        verbose_name="N° Control Constancia (Extravío)"
    )
    qr_anterior = models.CharField(max_length=50, blank=True, verbose_name="QR anterior invalidado")
    qr_nuevo = models.CharField(max_length=50, blank=True, verbose_name="QR nuevo válido")
    motivo = models.CharField(max_length=150, blank=True, verbose_name="Observación / Motivo")
    oficina = models.ForeignKey(Oficina, on_delete=models.PROTECT, verbose_name="Oficina")
    operador = models.ForeignKey(UsuarioEmpresa, on_delete=models.PROTECT, verbose_name="Operador")
    fecha_hora = models.DateTimeField(auto_now_add=True, verbose_name="Fecha y hora")

    class Meta:
        verbose_name = "Reimpresión de Boleto"
        verbose_name_plural = "Reimpresiones de Boletos"
        ordering = ['-fecha_hora']

    def __str__(self):
        return f"Reimpresión #{self.id} - Boleto {self.boleto.numero_boleto}"
        
# ============================================================
# ⭐ TASA DE CAMBIO BCV — HISTÓRICO Y PROGRAMACIÓN
# ============================================================
class TasaCambio(models.Model):
    """
    Histórico de tasas BCV. La tasa vigente se promueve a Parametro 107/108
    desde aquí (ver utils.promover_tasa_bcv_programada).

    - es_programada=True  → tasa publicada >=16:00, entra en vigor el día siguiente.
    - es_programada=False → tasa ya vigente o histórica.
    """
    MONEDA_CHOICES = [('USD', 'USD')]
    MODO_CHOICES = [('AUTO', 'Automático'), ('MANUAL', 'Manual')]

    moneda = models.CharField(max_length=10, choices=MONEDA_CHOICES, default='USD')
    fuente = models.CharField(max_length=30, default='BCV')
    modo = models.CharField(max_length=10, choices=MODO_CHOICES, default='AUTO')
    valor = models.DecimalField(max_digits=14, decimal_places=4)
    fecha_vigencia = models.DateField(db_index=True)
    es_programada = models.BooleanField(default=False)
    activa = models.BooleanField(default=True)
    observacion = models.CharField(max_length=255, blank=True, default='')
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Tasa de Cambio"
        verbose_name_plural = "Tasas de Cambio"
        ordering = ['-fecha_vigencia', '-creado_en']
        indexes = [
            models.Index(fields=['moneda', 'fecha_vigencia', 'activa']),
        ]

    def __str__(self):
        tag = " (programada)" if self.es_programada else ""
        return f"{self.moneda} {self.valor} @ {self.fecha_vigencia}{tag}"
