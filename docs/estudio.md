# Medir la revisión humana

El objetivo es comparar el tiempo activo para revisar documentos de dificultad equivalente. Cada par usa dos casos distintos. El orden de las modalidades se alterna entre pares y se invierte entre participantes.

## Preparar la sesión

1. Iniciá la aplicación local. Conservá el archivo de progreso de una corrida de OpenRouter que incluya los casos reservados 01 a 12.
2. Generá la planilla y precargá los casos asistidos con las extracciones reales guardadas.

~~~bash
uv run python -m evaluation.study plan --participant P01 --seed-assisted evaluation/progress.json
~~~

Para otro participante usá un seudónimo, otro archivo de salida y alterná el orden inicial con `--assisted-first`. Podés usar un directorio `APP_DATA_DIR` aislado por participante. En ese caso, iniciá la app y ejecutá el comando con el mismo directorio.

## Hacer la prueba

1. Prepará el par antes de iniciar el cronómetro. La terminal enumera las carpetas. Las filas asistidas incluyen un enlace local a la app.
2. En la modalidad manual, abrí los dos PDF y registrá el resultado, la evidencia y la decisión en una nota. En la asistida, revisá la evidencia y registrá la decisión en la app. Aplicá el mismo criterio para ambos casos y procurá completar cada revisión.
3. Medí desde que empezás a inspeccionar los documentos hasta que dejás registrada la decisión. Incluí las correcciones. Contá cada corrección de dato, vínculo o decisión una vez. Registrá `human_seconds` y `corrections` en la planilla. Las filas asistidas precargadas traen `model_wait_seconds` de las llamadas guardadas.
4. Compará las decisiones y la evidencia con la referencia solo al finalizar la sesión. Si un par queda incompleto, retiralo del CSV que vas a resumir.

## Publicar el resumen

~~~bash
uv run python -m evaluation.study report artifacts/estudio.csv
~~~

Importá el JSON en **Evaluación**. El resumen informa pares, participantes, medianas de tiempo y correcciones. Calcula la reducción de cada par como `1 − segundos asistidos / segundos manuales` y toma la mediana de esas reducciones. La espera del modelo tiene su propia métrica.
