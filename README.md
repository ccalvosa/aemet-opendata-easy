# aemet-opendata-easy

Guia de uso con ejemplos: https://ccalvosa.github.io/aemet-opendata-easy/

Paquete ligero para descargar observaciones climatologicas diarias y horarias de AEMET OpenData.

Usa los endpoints oficiales:

- Inventario: `/api/valores/climatologicos/inventarioestaciones/todasestaciones`
- Diarios: `/api/valores/climatologicos/diarios/datos/fechaini/{fechaIniStr}/fechafin/{fechaFinStr}/estacion/{idema}`
- Diarios todas las estaciones: `/api/valores/climatologicos/diarios/datos/fechaini/{fechaIniStr}/fechafin/{fechaFinStr}/todasestaciones`
- Horarios historico por estacion (ZIP con CSV): `/api/valores/climatologicos/horarios/datos/historicos/estacion/{idema}`
- Observacion convencional todas las estaciones, para el dia en curso: `/api/observacion/convencional/todas`
- Observacion convencional por estacion, para el dia en curso: `/api/observacion/convencional/datos/estacion/{idema}`

## Instalacion

```bash
pip install git+https://github.com/ccalvosa/aemet-opendata-easy.git
```

Para desarrollo:

```bash
git clone https://github.com/ccalvosa/aemet-opendata-easy.git
cd aemet-opendata-easy
python -m pip install -e .
```

No tiene dependencias fuera de la libreria estandar (Python >= 3.8).

## API key

AEMET requiere API key. Puedes pasarla por variable de entorno:

```bash
export AEMET_API_KEY="tu_api_key"
```

O en cada comando con `--api-key`.

## Inventario de estaciones

```bash
aemet-opendata stations --out data/stations/stations.json
```

## Historico diario hasta 2025

Descarga todos los datos diarios disponibles de todas las estaciones hasta el 31 de diciembre de 2025, troceando en ventanas de 15 dias cuando se descargan todas las estaciones, para respetar el limite del endpoint de AEMET y que sea reanudable:

```bash
aemet-opendata historical \
  --start 1900-01-01 \
  --end 2025-12-31 \
  --out data/historical
```

El resultado final queda organizado como un CSV por estacion:

```text
data/historical/
  stations.json
  csv/{indicativo}.csv
  _done/...       # marcadores de reanudacion y limpieza
```

Al finalizar cada CSV historico, el workflow limpia la precipitacion inapreciable de AEMET: cualquier `Ip` en la columna `prec` se cambia a `0,0`. La limpieza tambien normaliza `prec=0` a `0,0` para mantener el formato de coma decimal. Es idempotente y deja marcadores en `data/historical/_done/clean/prec_ip_zero_comma/`.

Durante la descarga se usan trozos temporales en `_chunks/`: ventanas de 15 dias para todas las estaciones y semestres para una estacion concreta. Al finalizar cada estacion, el workflow junta sus trozos en `csv/{indicativo}.csv` y borra los CSV temporales y JSONL crudos. Si una estacion no tiene ningun dato en todo el periodo, no se crea CSV final para ella.

Los bloques que terminan en los ultimos 15 dias (o en el futuro) se descargan pero no se marcan como completos, para que la siguiente ejecucion los vuelva a pedir cuando AEMET los haya publicado. Las estaciones que aparecen en los datos pero no en `stations.json` (estaciones nuevas) tambien se juntan en su CSV final.

Si se corta el proceso, relanza el mismo comando: saltara los bloques marcados como completos en `data/historical/_done/`. Si los datos ya estan descargados pero falta la limpieza, no vuelve a descargar: revisa los CSV finales existentes y solo corrige `prec=Ip` y normaliza `prec=0` a `0,0`. Usa `--overwrite` para regenerar los bloques de descarga.

Para limpiar datos historicos ya descargados sin usar la API ni requerir `AEMET_API_KEY`:

```bash
aemet-opendata clean --out data/historical
```

Puedes limitarlo a estaciones concretas o forzar una nueva revision aunque existan marcadores:

```bash
aemet-opendata clean --out data/historical --station 3195 --overwrite
```

## Historico horario (BNDC)

Descarga el historico horario completo de cada estacion. AEMET devuelve todo el registro de una estacion en una sola peticion, como un ZIP con `{indicativo}.csv`:

```bash
aemet-opendata hourly --out data/hourly                 # todas las estaciones del inventario
aemet-opendata hourly --out data/hourly --station 9434  # solo una (repetible)
```

Resultado:

```text
data/hourly/
  stations.json
  csv/{indicativo}.csv
  _done/hourly/{indicativo}.done   # rows, primera y ultima hora, fecha de descarga
```

El CSV se guarda tal como lo sirve AEMET (separador `;`, coma decimal, cabecera original `Indicativo;Nombre;Provincia;Altitud;Ao;Mes;Dia;Hora;T;P;Dv;Vv;Q;H;N;V`), solo recodificado a UTF-8 y con saltos de linea LF. Variables y unidades segun los metadatos de AEMET:

| Campo | Descripcion | Unidades / valores especiales |
|---|---|---|
| `Ao`, `Mes`, `Dia`, `Hora` | Fecha y hora (0-23) de la observacion | |
| `T` | Temperatura | °C |
| `P` | Precipitacion | mm; `Ip` = inferior a 0,1 mm; `Acum` = acumulada |
| `Dv` | Direccion del viento | decenas de grado; `99` variable, `88` sin dato, `00` calma |
| `Vv` | Velocidad del viento | m/s |
| `Q` | Presion al nivel de la estacion | hPa |
| `H` | Humedad relativa | % |
| `N` | Nubosidad total | octavos; `N` cielo invisible |
| `V` | Visibilidad | decametros |

AEMET actualiza este producto una vez al dia con unos 4 dias de retraso. El workflow es reanudable: salta las estaciones con marcador en `_done/hourly/`. Para actualizar el historico completo con lo ultimo publicado, relanza con `--overwrite` (cada CSV se reescribe de forma atomica). Las estaciones sin datos horarios quedan marcadas con `rows=0` y sin CSV; las que fallan no se marcan y se reintentan en la siguiente ejecucion.

## Actualizacion diaria, TMAX/TMIN

```bash
aemet-opendata today --out data/daily
```

Por defecto descarga la fecha UTC actual (tambien al decidir si la fecha es "hoy"). Para el dia en curso usa observacion convencional y agrega las observaciones disponibles por estacion para obtener una fila diaria con `tmax`, `tmin`, `horatmax` y `horatmin`. Para fechas pasadas usa climatologia diaria. Tambien puedes fijarla:

```bash
aemet-opendata today --date 2026-05-23 --out data/daily
```

El CSV diario contiene `fecha`, `indicativo`, `nombre`, `provincia`, `tmax`, `tmin`, `horatmax` y `horatmin`.

## Ejecucion programada

Ejemplo de cron diario a las 20:30 UTC:

```cron
30 20 * * * AEMET_API_KEY=tu_api_key /path/to/python -m aemet_opendata_workflow.cli today --out /ruta/a/data/daily
```

## Notas practicas

- La API de AEMET devuelve primero una respuesta con una URL `datos`; el paquete hace esa segunda peticion automaticamente.
- Los valores numericos de AEMET pueden venir con coma decimal. En CSV se conservan como texto para no perder el formato original.
- `--sleep` controla la pausa entre peticiones para no castigar la API. El valor por defecto es 1 segundo; para historicos largos puedes usar `--sleep 2` o `--sleep 5`.
- `--retries` controla los reintentos por errores transitorios y rate limit HTTP 429. El valor por defecto es 8.

## Datos y licencia

Los datos son de AEMET y se distribuyen con licencia CC BY 4.0: cita a AEMET como autora. Este paquete no es un producto oficial de AEMET.
