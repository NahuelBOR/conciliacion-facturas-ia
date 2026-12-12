# Conciliación de facturas con IA

Especificación del proyecto de portfolio · 11 de diciembre de 2026

## 1. Objetivo del proyecto

Construir una aplicación web que recibe una orden de compra y una factura en PDF, extrae sus datos con un modelo gratuito de OpenRouter, comprueba las diferencias mediante reglas y deriva los casos dudosos a revisión humana.

**Usuario principal.** Una persona de compras o cuentas a pagar que necesita comprobar qué le están cobrando y dejar una decisión documentada.

**Qué tiene que demostrar la app.** Qué detectó, dónde está la evidencia en los documentos y cuánto trabajo humano ahorró. El proyecto sirve para practicar integración de IA, datos y SQL, modelado de procesos, diseño de interfaz y evaluación con respuestas conocidas.

## 2. Alcance de la primera versión

| Parte | Decisión inicial |
|---|---|
| Entrada | Una orden y una factura por caso. PDF digital en español, con texto seleccionable, hasta 3 páginas y 5 MB por archivo. |
| Datos | Proveedores, identificadores y montos ficticios. Tres diseños de PDF, descripciones abreviadas y formatos numéricos variados. |
| Comparación | Proveedor, referencia de orden, moneda, cantidades, precios, subtotales, impuestos, total y posibles duplicados. |
| Operación | App local de una sola persona revisora. Facturas en ARS. Otra moneda o moneda ausente requiere revisión. |
| Salida | Resultado por caso y renglón, evidencia del PDF, correcciones registradas, decisión humana y CSV. |
| Segunda etapa | Escaneos con OCR, notas de crédito, entregas parciales, varias órdenes por factura y conexión con ERP. La primera etapa termina en la revisión documentada. |

## 3. Flujo funcional

1. **Cargar.** Desde la bandeja, elegir «Nuevo caso» y seleccionar los dos archivos en campos separados. Mostrar nombre, tamaño y opción de reemplazo. «Cargar ejemplo» abre un caso reproducible.
2. **Leer.** Validar tamaño, tipo, páginas y que el PDF abra. Extraer texto localmente por página. Los PDF cifrados, dañados o sin texto suficiente reciben un mensaje específico y el caso ofrece carga manual.
3. **Extraer.** Enviar el texto de cada documento a OpenRouter por separado. Validar la respuesta y guardar los datos con su página y fragmento de origen.
4. **Conciliar.** Emparejar renglones, calcular diferencias y ejecutar controles de importes y duplicados. Mostrar resultado y motivos.
5. **Revisar.** Abrir ambos PDF desde el detalle. La persona puede corregir campos, confirmar un vínculo o aceptar una excepción con motivo. Cada cambio vuelve a correr las reglas y registra el valor anterior, el nuevo, el responsable y la fecha.
6. **Cerrar.** Confirmar o rechazar el caso. El CSV de la bandeja filtrada incluye ID, proveedor, factura, orden, fecha, moneda, totales, resultado, motivos y estado de revisión.

| Dimensión | Estados | Comportamiento |
|---|---|---|
| Procesamiento | Pendiente, Procesando, Listo, Error recuperable | Un reintento continúa sobre el mismo caso. Si falla la factura, se conserva la extracción válida de la orden. |
| Resultado | Compatible, Con diferencias, Datos insuficientes | «Compatible» indica que pasaron las reglas. La confirmación siempre es humana. Si faltan datos críticos, mostrar también cualquier diferencia ya comprobada. |
| Revisión | Pendiente, Confirmada, Rechazada | Editar campos o reemplazar documentos invalida el resultado anterior y reabre la revisión, con historial. |

## 4. Datos, evidencia y reglas

### Campos a extraer

- **Cabecera.** Tipo, número, fecha, identificador y nombre de proveedor, referencia de orden, moneda, subtotal, impuestos y total.
- **Renglones.** Número de línea, código, descripción, cantidad, unidad, precio unitario e importe.
- **Evidencia.** Página y fragmento literal para los datos críticos. Verificar que el fragmento exista en el texto de esa página, tolerando diferencias de espacios. Si falta respaldo, marcar el dato para revisión.
- **Normalización.** Conservar el valor original y el normalizado. Usar nulo para campos ausentes y Decimal para cantidades y montos. Guardar totales como centavos enteros y precios unitarios como decimales exactos. Un separador numérico ambiguo requiere revisión.

### Controles

| Control | Regla inicial |
|---|---|
| Proveedor y orden | Comparar identificador de proveedor y número de orden normalizados. Un ID ausente, una referencia faltante o un valor distinto requieren revisión. |
| Vínculo entre renglones | Emparejar primero por código único. Si falta, probar descripción normalizada exacta y unidad compatible. Cada línea se vincula una sola vez. |
| Descripciones parecidas | La IA puede sugerir vínculos entre candidatos entregados por la app. Validar los IDs y pedir confirmación humana. Si hay ambigüedad, mostrar los candidatos y permitir dejar el renglón pendiente. |
| Cantidad, precio y unidad | Comparar los valores y mostrar esperado, recibido y diferencia. Indicar faltantes, sobrantes y unidades incompatibles. |
| Importes | Verificar cantidad × precio, suma de líneas, subtotal + impuestos y totales entre documentos. Para los ejemplos, usar redondeo decimal ROUND_HALF_UP por renglón y tolerancia configurable de ARS 0,01 por comparación monetaria. |
| Duplicados | Buscar el hash del PDF y la combinación de proveedor y número completo de factura. Mostrar el caso previo. Excluir el caso actual al reintentar o revisar. Una coincidencia se deriva a revisión. |

**Ejemplo de la demo.** La orden OC-0042 solicita 10 filtros a ARS 5.000. La factura abrevia la descripción y cobra 12. La app sugiere el vínculo y muestra **2 unidades de más** y **ARS 10.000 de desvío antes de impuestos**, con las páginas de origen.

## 5. Diseño visual y de interacción

| Pantalla | Contenido y acciones |
|---|---|
| **Bandeja** | Título «Conciliación de facturas», botón «Nuevo caso» y filtros por proveedor, fecha, resultado y estado. Tabla con factura, orden, proveedor, total, diferencia y estado. Un clic abre el detalle. |
| **Nuevo caso** | Dos áreas de carga, «Orden de compra» y «Factura». Errores junto a cada archivo, vista de archivos seleccionados y acción principal «Procesar documentos». Acceso a un ejemplo. |
| **Detalle** | PDF a la izquierda y revisión a la derecha. Selector «Orden / Factura», página, hallazgos críticos primero y tabla con «Orden», «Factura» y «Diferencia». Clic en un fragmento abre su página. Las acciones de confirmar o rechazar quedan visibles al revisar. |
| **Historial** | Panel en el detalle con extracciones, correcciones, reintentos y decisiones. Mostrar fecha, responsable y motivo cuando corresponda. |
| **Evaluación** | Resumen de una corrida con fecha, versión, modelo, aciertos, casos enviados a revisión, errores y tiempos. Mostrar resultados importados del evaluador. |

### Apariencia

- **Estilo.** Herramienta de operaciones sobria. Usar Inter o la tipografía del sistema. Títulos de 24 px, texto de 14–16 px y cifras tabulares para comparar montos.
- **Paleta.** Fondo #F5F7FA, superficies blancas, texto #172033, texto secundario #475569, bordes #D9E1EA y acción #1D4ED8. Estados en verde #166534, ámbar #92400E y rojo #991B1B sobre fondos suaves. Cada estado lleva una etiqueta visible.
- **Composición.** Ancho máximo de 1440 px, margen de 24 px, espacios de 8/16/24 px y esquinas de 8 px. En escritorio, reparto 55/45 en el detalle. En pantalla angosta, pestañas «Documento» y «Revisión» que conservan la página seleccionada.
- **Accesibilidad.** Botón de carga además de arrastrar archivos, foco visible, operación por teclado, contraste AA para texto y mensajes asociados a su campo. Las tablas pueden desplazarse cuando no entren.
- **Estados vacíos y de error.** La bandeja vacía ofrece cargar un ejemplo. Durante el procesamiento, mostrar el paso actual. Si falla la consulta, ofrecer «Reintentar» y «Completar campos manualmente». Formatear montos para Argentina, por ejemplo ARS 125.400,50.

## 6. Arquitectura e integración gratuita

| Parte | Elección propuesta |
|---|---|
| Backend | Python, FastAPI, Pydantic y cliente HTTP para OpenRouter. |
| Interfaz | Jinja2, CSS propio y JavaScript ligero para carga, seguimiento del proceso y vista PDF. |
| Persistencia | SQLite y archivos locales. Tablas para casos, documentos, extracciones, renglones, hallazgos y eventos de revisión. |
| Extracción PDF | pypdf para texto por página. Visor web con navegación por página y descarga del original local. |
| Procesamiento | Una cola local con un trabajador, estado persistido y un intento activo por caso. Si la app se reinicia, permitir recuperar el caso interrumpido. |
| Evaluación | Script Python con el extractor y reglas de la app. Exporta métricas y detalle por caso a JSON o CSV. |

Separar extracción PDF, integración con el modelo, reglas y revisión. **El modelo propone datos y vínculos. El código calcula y valida. La persona decide.** El modelo recibe texto y candidatos acotados. Las decisiones de la app no dependen de una declaración de confianza del modelo.

### Configuración de OpenRouter

1. Crear una clave en OpenRouter. Guardarla en **OPENROUTER_API_KEY** en el entorno del servidor. Incluir un archivo de ejemplo con el valor vacío, excluir el archivo con la clave y mantenerla fuera del navegador y de los registros.
2. Probar **POST https://openrouter.ai/api/v1/chat/completions** con un texto sintético. Usar **openrouter/free** para comprobar conectividad. Ese router puede elegir distintos modelos entre solicitudes.
3. Para la demo y medición, fijar un modelo. Candidato inicial **google/gemma-4-31b-it:free**. Verificar que siga disponible y usar modo JSON cuando el endpoint lo admita. La variante gratuita ofrece JSON sin imponer un esquema estricto. Incluir los campos esperados en el mensaje y validar cada respuesta con Pydantic. Pedir transcripción de hechos visibles, campos ausentes como nulos y fragmentos que puedan verificarse localmente.
4. Aceptar solo un modelo gratuito verificado o el router gratuito. La app usa un tope inicial persistido de **40 intentos por día y 5 por minuto**. OpenRouter publica **50 solicitudes al día y 20 por minuto** para variantes gratuitas sin compra de créditos. Contar fallos, extracción por documento, sugerencias y reintentos. Con 40 llamadas, dos extracciones por caso y sin extras, entran hasta 20 casos por día.
5. Configurar timeout de 45 segundos. Ante timeout o 5xx, habilitar un reintento con espera breve. Ante un 429, respetar Retry-After cuando esté presente y pausar si se agotó la cuota. Ante JSON inválido, permitir un intento de corrección dentro del presupuesto o carga manual. El sistema conserva el caso y evita cambiar a modelos pagos.
6. Guardar ID de modelo solicitado y devuelto, versión del mensaje, esquema, latencia y resultado de validación. Reutilizar extracciones válidas si coinciden hash, tipo de documento y configuración. La demo local puede reproducir resultados guardados con el indicador «Modo demo · sin conexión».

Para esta etapa, enviar únicamente texto de documentos sintéticos. Las prácticas de retención pueden variar según el proveedor. Tratar el texto de los PDF como datos y dejar al modelo sin herramientas ni acceso a la base.

[Modelos gratuitos y cuotas](https://openrouter.ai/collections/free-models) · [Router gratuito](https://openrouter.ai/openrouter/free) · [Gemma 4 31B gratuito](https://openrouter.ai/google/gemma-4-31b-it%3Afree) · [Salidas JSON](https://openrouter.ai/blog/tutorials/structured-output-llm/) · [Privacidad](https://openrouter.ai/privacy/)

## 7. Evaluación y criterios de éxito

Construir **36 casos sintéticos** con archivos y una respuesta esperada independiente. Usar 12 para ajustar y reservar 24 para evaluar. Registrar campos correctos, vínculos, discrepancias, evidencias y resultado esperado. Los casos de duplicados incluyen el caso previo. Mantener la misma versión de modelo y reglas en toda la corrida reservada, aunque haya que dividirla por la cuota.

| Casos | Ajuste | Evaluación |
|---|---:|---:|
| Coincidencia exacta | 2 | 4 |
| Abreviaturas o renglones desordenados | 2 | 4 |
| Cantidad, precio o unidad distinta | 2 | 4 |
| Impuesto, subtotal o total inconsistente | 2 | 4 |
| Duplicados | 1 | 2 |
| Referencia faltante, candidato ambiguo, proveedor o moneda distintos | 2 | 4 |
| PDF con problema de lectura | 1 | 2 |

1. **Probar las reglas con datos correctos cargados a mano.** Así se distinguen errores de conciliación de errores de extracción.
2. **Comparar reglas solas y reglas con sugerencias de IA.** Usar la misma extracción para saber si el modelo encuentra candidatos útiles en descripciones ambiguas.
3. **Medir revisión manual frente a asistida.** Usar casos de dificultad equivalente y alternar el orden. Contar correcciones y separar el tiempo humano de la espera por el modelo.

| Métrica | Objetivo inicial |
|---|---|
| Exactitud de campos críticos | Al menos 95% sobre campos esperados en PDF admitidos. Un campo requerido ausente cuenta como error. |
| Casos críticos que salen «Compatible» | Cero en el conjunto reservado. Informar el denominador y resolver las causas de cualquier falso compatible antes de cerrar el MVP. |
| Casos válidos enviados a revisión | Registrar cantidad y motivo. La primera corrida fija la referencia para reducir derivaciones sin aumentar falsos compatibles. |
| Tiempo humano | Buscar una reducción mediana de al menos 30%, incluidas correcciones. Publicar la espera total por separado. |
| Costo | Inferencia de USD 0 para la demo. Registrar llamadas, fallos, reintentos y agotamiento de cuota. |

Los porcentajes son metas de diseño. Publicar aparte los resultados observados y el tamaño de la muestra. Considerar postentrenamiento solo como experimento posterior si aparece un error repetible y hay suficientes ejemplos para entrenar y evaluar por separado. Compararlo primero contra una instrucción mejorada y otro modelo gratuito.

## 8. Pasos de implementación

| Paso | Objetivo y entregable | Listo cuando |
|---|---|---|
| **1. Casos y maqueta** | Dibujar bandeja, carga y detalle. Crear seis pares de PDF y sus resultados esperados. | Se puede recorrer un caso compatible, uno con diferencias y uno ambiguo. |
| **2. Reglas y datos** | Crear la base y el motor de conciliación. Cargar extracciones manuales para los seis casos. | Pasan los controles de cantidad, impuestos, total, tolerancia, referencias y duplicación. |
| **3. OpenRouter** | Implementar lectura de PDF, cliente gratuito, validación, presupuesto y carga manual. | Un par sintético se procesa con la API y se puede recuperar un caso después de simular cuota agotada. |
| **4. App de revisión** | Completar pantallas, visor, historial y CSV. | Se puede cargar, corregir, decidir y exportar un caso, también mediante teclado. |
| **5. Evaluación** | Completar los 36 casos, correr la evaluación reservada y registrar tiempos. | Hay resultados reproducibles con denominadores y ejemplos de fallos. |
| **6. Portfolio** | Preparar README, capturas, ejemplos y demo breve con modo sin conexión. | Otra persona puede abrir el ejemplo, verificar la diferencia en el PDF y entender la decisión final sin usar su propia clave. |

**Guion de demo.** Mostrar la factura con dos unidades de más, abrir la evidencia en el PDF, registrar la decisión y cerrar con las métricas y el error más importante que se encontró durante la evaluación.
