# pvpc-data

Proxy estático y gratuito de precios PVPC para la app **PVPC al Minuto**.

Un workflow de GitHub Actions descarga cada día a las 20:20 (hora de Madrid) el indicador
ESIOS 1001 (PVPC 2.0TD) de hoy y mañana con un token guardado como *secret*, y lo publica
como `pvpc.json` en GitHub Pages. La app solo lee ese JSON público: sin token en el cliente.

## Puesta en marcha

1. Crea un repositorio **público** (por ejemplo `pvpc-data`) y sube estos ficheros.
2. `Settings → Secrets and variables → Actions → New repository secret`
   · Name: `ESIOS_TOKEN` · Secret: tu token de ESIOS.
3. `Actions` → si aparece el aviso, pulsa *"I understand my workflows, go ahead and enable them"*.
4. `Actions → Fetch PVPC → Run workflow` (marca *require_tomorrow* si son más de las 20:15).
   Crea la rama `gh-pages` en el primer ejecutado.
5. `Settings → Pages → Build and deployment → Source: Deploy from a branch`
   · Branch: `gh-pages` · Folder: `/ (root)` → Save.
6. Tras 1-2 minutos, comprueba `https://<usuario>.github.io/<repo>/pvpc.json`.

## Tests del script

    python scripts/test_fetch_pvpc.py
