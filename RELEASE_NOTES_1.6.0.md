# Visualia 1.6.0

- **Extraer fotos por Excel**: lee los ITEM de un Excel o CSV, busca sus fotos en una carpeta o servidor y las copia listas para generar. Reemplaza a Rodeo Image Extractor.
- Acepta XLSX, XLSM, XLS (también los exportados como HTML o texto) y CSV, con la columna ITEM, Referencia, SKU o Código, aunque haya un título encima.
- Encuentra el ITEM aunque cambien mayúsculas, espacios, barras o guiones, y puede traer todas sus fotos (`_01`, `(2)`, `frente`...).
- Genera un Excel con los ITEM sin foto y sugiere nombres parecidos.
- **Usar en Visualia** carga las fotos y, si es válido, el mismo Excel como ficha de productos.
- Repetir una extracción ya no duplica fotos, y ofrece apartar las que sobraron de la anterior.
- Las fichas de productos aceptan la columna Referencia cuando no hay ITEM, SKU ni Código.
