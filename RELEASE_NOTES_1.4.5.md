# Visualia 1.4.5

- Nueva **Carpeta de logos (por MARCA)** en Opciones avanzadas: el valor de la columna MARCA del Excel es el nombre del archivo del logo (FINECASA → FINECASA.png). Se aceptan PNG, WEBP, JPG, BMP y TIFF, y también subcarpetas.
- La comparación ignora mayúsculas, tildes, espacios, guiones y la extensión. Si hay varios archivos con la misma marca, se prefiere PNG.
- La IA ya no dibuja ni inventa logotipos: cuando el producto tiene logo, el prompt le prohíbe escribir marcas, eslóganes o sellos y le pide dejar libre la zona reservada.
- Nueva posición **Recuadro de marca (superior izquierda)**, ahora predeterminada: el logo original se coloca exacto dentro de un recuadro ordenado, siempre en el mismo lugar y tamaño (25 % por defecto).
- Si una marca no tiene archivo se usa el logo general (opcional) o el producto queda sin logo; nunca se genera uno.
- "Revisar coincidencias y datos" muestra qué logo usará cada ITEM y qué marcas no tienen archivo.
- El reporte CSV del lote incluye la columna `logo` con el archivo usado.
- En la infografía local, el nombre de la marca ya no se escribe como texto cuando hay logo real.
