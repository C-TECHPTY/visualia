# Visualia 1.4.7

- Contador de **consumo real**: cada imagen registra los tokens exactos que informa OpenAI y su costo según el precio oficial. La pantalla principal muestra hoy, este mes y el total registrado.
- Nueva ventana **Ver consumo real** con el historial por ITEM, modelo, calidad, tokens y costo, y acceso directo a la página de uso de OpenAI.
- El saldo local descuenta el costo real en lugar de un estimado fijo, incluidos los reintentos que OpenAI sí cobra.
- El costo estimado de un lote usa el promedio real de tus últimas imágenes con el mismo modelo, calidad y tamaño.
- El reporte CSV agrega `real_cost_usd`, `input_tokens` y `output_tokens`.
- El historial empieza con esta versión y solo incluye lo generado con Visualia en este equipo.
