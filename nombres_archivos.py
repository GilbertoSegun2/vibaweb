from pathlib import Path

ruta = Path(r"C:\webmios\vibawebDocumentacion\bnc\Fwd_ Soluciones en Línea_ AEROVÍAS DE VENEZUELA CA - semuyvaliente@gmail.com - Gmail_files")  # En Linux/Mac usa "/ruta/de/tu/carpeta"

archivos = [archivo.name for archivo in ruta.iterdir() if archivo.is_file()]

print(archivos)
