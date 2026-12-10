# Catálogo para Palantir 3.3.11

Este repositorio mantiene una copia del catálogo y publica parches numerados para las instalaciones que ya tienen una base local. La copia inicial está en `base/catalogo-inicial.sqlite.gz`. La base completa más reciente está en [Releases](../../releases/latest), en el archivo `catalogo.sqlite.gz`. La tabla de claves de la copia pública está vacía.

## Conectar una instalación existente

Guarda `https://api.github.com/repos/sergi403/palantir-catalogo` en `source.txt`, dentro de la carpeta del complemento `plugin.video.palantir3`. Usa UTF-8 sin BOM ni salto de línea final. El complemento recibe las altas mediante archivos como `moria_3_3_11.up0001` y `moria_3_3_11.up0002`. Reaplicar el parche conserva los registros existentes.

## Actualización

GitHub Actions comprueba las fuentes diariamente a las 03:17 UTC. En la pestaña **Actions** se puede iniciar **Actualizar catálogo de Palantir** a mano. Los estrenos recientes proceden de una selección de las carteleras públicas de TMDB. El código consulta también los calendarios de TVmaze. Una ficha de estreno necesita un enlace compatible para aparecer como reproducible en Palantir. Las fechas de emisión por sí solas no generan enlaces de vídeo.

En `fuentes.json`, `carpetas` admite direcciones de carpetas públicas de 1fichier y `publicaciones` admite páginas HTTPS, RSS o enlaces individuales publicados. Revisa las fuentes antes de añadirlas. El listado de una carpeta ya incluye nombres de archivo. Para resolver los nombres de archivos procedentes de publicaciones, configura `ALLDEBRID_API_KEY` como **Actions secret** del repositorio. Los dos listados están vacíos inicialmente.

La tarea reconstruye la copia de distribución desde la base inicial y los parches numerados. Si encuentra registros para añadir, publica un archivo de parche con nombre nuevo en la rama `main`. Cada versión diferente de la base tiene una release identificada por su huella. Los errores de consulta detienen la publicación y quedan en el registro de la ejecución.
