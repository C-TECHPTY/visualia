# Visualia 1.5.0

- **FotosPorItem ahora está dentro de Visualia.** El botón *Preparar fotos por ITEM* lee las etiquetas, agrupa las fotos por producto y permite corregirlas con los mismos botones y atajos. Se procesa en tu equipo, sin gastar en OpenAI.
- **Usar en Visualia** carga los productos listos, como una imagen por ITEM o con cada foto por separado.
- Avisa qué ITEM leídos no están en el Excel antes de generar imágenes.
- Si quedaron fotos de una generación anterior, ofrece apartarlas sin borrarlas para no pagar por ellas.
- Nueva agrupación *Por ITEM numerado (_01, _02)*. El ITEM impreso no lleva el número de foto.
- Los ITEM con color, como `173-029 TAUPE`, se encuentran en el Excel aunque el archivo se llame `173-029-TAUPE`.
- **Reducir tamaño de fotos**: baja el peso por lote (máximo en MB, mitad o calidad fija) sin cambiar el nombre ni perder los originales, con comparación antes/después. Reemplaza a ImageOptimizer Pro.
- El instalador es más grande porque incluye el lector de etiquetas y el modelo que quita fondos.

## Incluye también los cambios de la 1.4.7

- Contador de **consumo real**: cada imagen registra los tokens exactos que informa OpenAI y su costo según el precio oficial. La pantalla principal muestra hoy, este mes y el total registrado.
- Nueva ventana **Ver consumo real** con el historial por ITEM, modelo, calidad, tokens y costo, y acceso directo a la página de uso de OpenAI.
- El saldo local descuenta el costo real en lugar de un estimado fijo, incluidos los reintentos que OpenAI sí cobra.
- El costo estimado de un lote usa el promedio real de tus últimas imágenes con el mismo modelo, calidad y tamaño.
- El reporte CSV agrega `real_cost_usd`, `input_tokens` y `output_tokens`.
- El historial empieza con esta versión y solo incluye lo generado con Visualia en este equipo.
