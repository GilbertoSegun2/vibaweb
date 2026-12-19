from django.core.management.base import BaseCommand
from django.db import transaction
from core.models import PlantillaBus, PlantillaAsiento


class Command(BaseCommand):
    help = 'Crea la plantilla Andare 46 puestos (1 piso, con baño en filas 11-12 y vacíos en fila 13)'

    def handle(self, *args, **options):
        with transaction.atomic():
            plantilla, created = PlantillaBus.objects.get_or_create(
                nombre='Andare 46 puestos',
                defaults={
                    'tipo': 'otro',
                    'capacidad': 46,
                    'pisos': 1,
                    'activa': True,
                    'observacion': 'Bus Andare C-999 de 46 puestos',
                }
            )
            if not created:
                self.stdout.write(self.style.WARNING('La plantilla "Andare 46 puestos" ya existe. No se modificó.'))
                return

            # Asientos: (numero, fila, columna, lado)
            asientos = [
                # Fila 1
                ('01', 1, 1, 'ventana'), ('02', 1, 2, 'pasillo'), ('04', 1, 3, 'pasillo'), ('03', 1, 4, 'ventana'),
                # Fila 2
                ('05', 2, 1, 'ventana'), ('06', 2, 2, 'pasillo'), ('08', 2, 3, 'pasillo'), ('07', 2, 4, 'ventana'),
                # Fila 3
                ('09', 3, 1, 'ventana'), ('10', 3, 2, 'pasillo'), ('12', 3, 3, 'pasillo'), ('11', 3, 4, 'ventana'),
                # Fila 4
                ('13', 4, 1, 'ventana'), ('14', 4, 2, 'pasillo'), ('16', 4, 3, 'pasillo'), ('15', 4, 4, 'ventana'),
                # Fila 5
                ('17', 5, 1, 'ventana'), ('18', 5, 2, 'pasillo'), ('20', 5, 3, 'pasillo'), ('19', 5, 4, 'ventana'),
                # Fila 6
                ('21', 6, 1, 'ventana'), ('22', 6, 2, 'pasillo'), ('24', 6, 3, 'pasillo'), ('23', 6, 4, 'ventana'),
                # Fila 7
                ('25', 7, 1, 'ventana'), ('26', 7, 2, 'pasillo'), ('28', 7, 3, 'pasillo'), ('27', 7, 4, 'ventana'),
                # Fila 8
                ('29', 8, 1, 'ventana'), ('30', 8, 2, 'pasillo'), ('32', 8, 3, 'pasillo'), ('31', 8, 4, 'ventana'),
                # Fila 9
                ('33', 9, 1, 'ventana'), ('34', 9, 2, 'pasillo'), ('36', 9, 3, 'pasillo'), ('35', 9, 4, 'ventana'),
                # Fila 10
                ('37', 10, 1, 'ventana'), ('38', 10, 2, 'pasillo'), ('40', 10, 3, 'pasillo'), ('39', 10, 4, 'ventana'),
                # Fila 11: 41-42 izquierda (baño a la derecha)
                ('41', 11, 1, 'ventana'), ('42', 11, 2, 'pasillo'),
                # Fila 12: 43-44 izquierda (baño a la derecha)
                ('43', 12, 1, 'ventana'), ('44', 12, 2, 'pasillo'),
                # Fila 13: 45-46 izquierda (vacío a la derecha)
                ('45', 13, 1, 'ventana'), ('46', 13, 2, 'pasillo'),
            ]

            PlantillaAsiento.objects.bulk_create([
                PlantillaAsiento(
                    plantilla=plantilla,
                    numero=numero,
                    fila=fila,
                    columna=columna,
                    piso=1,
                    lado=lado,
                    tipo='asiento',
                )
                for numero, fila, columna, lado in asientos
            ])

            # Baño en filas 11 y 12, columnas 3 y 4
            banios = [
                (11, 3), (11, 4),
                (12, 3), (12, 4),
            ]

            PlantillaAsiento.objects.bulk_create([
                PlantillaAsiento(
                    plantilla=plantilla,
                    numero='',
                    fila=fila,
                    columna=columna,
                    piso=1,
                    lado='',
                    tipo='baño',
                )
                for fila, columna in banios
            ])

            # Fila 13: posiciones 'vacio' en columnas 3-4 para alinear 45 y 46 con la columna 1-2
            PlantillaAsiento.objects.bulk_create([
                PlantillaAsiento(
                    plantilla=plantilla,
                    numero='',
                    fila=13,
                    columna=3,
                    piso=1,
                    lado='',
                    tipo='vacio',
                ),
                PlantillaAsiento(
                    plantilla=plantilla,
                    numero='',
                    fila=13,
                    columna=4,
                    piso=1,
                    lado='',
                    tipo='vacio',
                ),
            ])

        self.stdout.write(self.style.SUCCESS(
            f'✅ Plantilla "Andare 46 puestos" creada: {len(asientos)} asientos + {len(banios)} posiciones de baño + 2 vacíos.'
        ))
