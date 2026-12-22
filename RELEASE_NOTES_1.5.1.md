# Visualia 1.5.1

- **Preparar fotos por ITEM** reconoce etiquetas que muestran solo el código, sin la palabra ITEM, como `AP-300-003` sobre el código de barras.
- También reconoce códigos con letras y guion después de ITEM, como `ITEM NO: AP-301-003`.
- Se conservan todos los formatos anteriores. Fechas, teléfonos y medidas no se toman como ITEM, y si una foto sin código de barras muestra varios códigos distintos, no se adivina.
- Dos etiquetas seguidas con ITEM distinto ahora forman dos productos; antes se juntaban en uno. Si el lector se equivocó, usa *Unir con el anterior*.
