# Conciliación de facturas con IA

Aplicación local para comparar una orden de compra y una factura en PDF. OpenRouter transcribe los datos de documentos sintéticos. El motor de reglas decide qué diferencias mostrar y la persona revisora confirma o rechaza el caso con un registro de la decisión.

![Detalle de la factura, página de origen y desvío antes de impuestos](docs/revision.png)

[Ver la demo en video](docs/demo.webm) · [Bandeja](docs/bandeja.png) · [Carga de documentos](docs/carga.png) · [Especificación](Proyecto%20-%20Conciliacion%20de%20facturas%20con%20IA.md)

## Arranque local

Requiere [uv](https://docs.astral.sh/uv/) y Python 3.12 o superior. Desde la raíz del repositorio:

~~~bash
uv sync --locked
uv run uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
~~~

Abrí [la aplicación local](http://127.0.0.1:8000) y elegí **Cargar ejemplo**. Vinculá el filtro abreviado de la factura con el renglón de la orden OC-0042. La orden solicita 10 unidades a ARS 5.000,00 y la factura cobra 12. El detalle muestra **ARS 10.000,00** de diferencia antes de impuestos y permite abrir la página 2 de la factura desde el hallazgo. Registrá una decisión y consultá el historial. También podés cargar un ejemplo compatible o uno ambiguo desde **Nuevo caso**.

La navegación de escritorio muestra los documentos y la revisión en paralelo. En pantalla angosta, las pestañas conservan la página seleccionada. La bandeja permite filtrar los casos y descargar esa selección en CSV.

## Configurar OpenRouter

Copiá [.env.example](.env.example) a `.env`, completá `OPENROUTER_API_KEY` y reiniciá el servidor. Seleccioná `OPENROUTER_MODEL` entre las variantes `:free` disponibles o usá `openrouter/free` para una prueba de conectividad. Para medir resultados, mantené una variante fija. La app consulta el catálogo y exige costo cero antes de inferir. [Variantes y cuotas de OpenRouter](https://openrouter.ai/collections/free-models)

- La extracción y las sugerencias requieren autorizar el envío de texto sintético. Los PDF se guardan localmente y la opción manual trabaja sin llamadas a OpenRouter.
- Cada PDF admite hasta 3 páginas y 5 MB. Los archivos cifrados, dañados y con texto insuficiente conservan el caso y habilitan la carga manual o el reemplazo.
- Cada documento válido se extrae por separado. Un reintento conserva resultados que ya se guardaron. El presupuesto de 5 intentos por minuto y 40 por día UTC cuenta fallos, correcciones de JSON y sugerencias.
- Los datos locales se guardan bajo `data/` por defecto. `APP_DATA_DIR` permite usar otro directorio. `APP_REVIEWER` identifica a quien revisa y `APP_TOLERANCE` configura la comparación monetaria en ARS.

## Cómo se toma una decisión

1. `app/pdf.py` lee la página de origen. `app/openrouter.py` obtiene JSON y lo valida con Pydantic. Cada fragmento se contrasta con el texto local de su página.
2. `app/rules.py` valida referencias, proveedor, moneda, cantidades, unidades, precios, operaciones monetarias y duplicados. Usa `Decimal`, redondeo `ROUND_HALF_UP` y una tolerancia inicial de ARS 0,01. Los posibles vínculos de IA requieren confirmación humana.
3. `app/worker.py` procesa una cola persistida y recupera las ejecuciones interrumpidas. SQLite guarda los PDF por referencia a su hash, las extracciones, los hallazgos y las versiones de revisión.
4. `app/services.py` aplica correcciones, aceptación de excepciones y decisiones. Cada cambio registra responsable, fecha y valores y vuelve a ejecutar las reglas. Corregir o reemplazar un documento reabre una decisión cerrada.

## Evaluación

El corpus incluye 36 casos sintéticos y tres diseños de PDF. La fuente de referencia se registra durante la generación de los documentos y se compara con la extracción observada. Hay 12 casos de ajuste y 24 reservados para evaluación.

| Corrida reservada | Casos | Controles esperados | Críticos compatibles | Válidos a revisión |
|---|---:|---:|---:|---:|
| Reglas con datos de referencia | 24/24 | 24/24 | 0/16 | 2/8 |
| Primer lote de OpenRouter con Muse Ember 1.1 gratuito | 18/24 | 18/18 | 0/10 | 2/8 |

En el primer lote, el modelo extrajo correctamente **666/666 campos críticos**, todos respaldados por evidencia. En dos casos con descripciones abreviadas, las reglas encontraron 2 vínculos correctos y las sugerencias elevaron el total a 4 sobre la misma extracción. Los renglones quedaron pendientes de confirmación humana. El lote registró 38 llamadas, una mediana de 7,2 s por llamada y USD 0 de inferencia. El límite local diario incluye además las dos llamadas de la prueba de integración y detuvo el primer lote antes del caso 19. El informe de OpenRouter refleja el último avance publicado. [Informe de reglas](evaluation/results/reglas-reservado.json) · [Informe de OpenRouter](evaluation/results/openrouter-reservado.json)

~~~bash
uv run pytest
uv run python -m evaluation.run --split all --out artifacts/reglas.json
uv run python -m evaluation.run --mode live --wait-minute --out artifacts/openrouter.json
~~~

El último comando guarda el avance en `evaluation/progress.json`. Repetilo con la misma configuración después del reinicio de la cuota para seguir desde el último caso. Cada corrida exporta JSON y CSV. El JSON se puede importar en **Evaluación**.

La reducción del tiempo humano sigue pendiente de medir. El [protocolo de revisión](docs/estudio.md) prepara pares equivalentes y registra tiempos activos, correcciones y espera por el modelo. La meta es una reducción mediana del 30 %.
