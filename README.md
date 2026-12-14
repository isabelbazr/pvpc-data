# pvpc-data

Proxy estático y gratuito de precios PVPC para la app **PVPC al Minuto**.

Un workflow de GitHub Actions descarga cada día a las 20:20 (hora de Madrid) el indicador
ESIOS 1001 (PVPC 2.0TD) de hoy y mañana con un token guardado como *secret*, y lo publica
en GitHub Pages. La app solo lee JSON públicos: sin token en el cliente.

## Ficheros publicados

| Fichero | Contenido | Uso en la app |
|---|---|---|
| `pvpc.json` | Hoy y mañana, hora a hora (estructura ESIOS) | Inicio, Optimizar, Calculadora |
| `history_daily.json` | Últimos 90 días con detalle horario | Histórico: 24 h, 7 días, 30 días |
| `history_12m.json` | 365 días resumidos + semanas + meses | Histórico: 12 meses |

Importes del histórico en **€/MWh**. Solo días completos (23, 24 o 25 franjas).

El histórico es **incremental**: cada ejecución añade los días nuevos, deduplica por fecha y solo
pide a ESIOS los días que faltan. La primera ejecución rellena hasta 365 días hacia atrás
(≈12 peticiones); después no hace peticiones extra. Un fallo del histórico nunca impide publicar `pvpc.json`.

## Puesta en marcha

1. Crea un repositorio **público** (por ejemplo `pvpc-data`) y sube estos ficheros.
2. `Settings → Secrets and variables → Actions → New repository secret`
   · Name: `ESIOS_TOKEN` · Secret: tu token de ESIOS.
3. `Actions → Fetch PVPC → Run workflow`. La primera vez crea la rama `gh-pages` y rellena el histórico.
4. `Settings → Pages → Build and deployment → Source: Deploy from a branch`
   · Branch: `gh-pages` · Folder: `/ (root)` → Save.
5. Comprueba `https://<usuario>.github.io/<repo>/pvpc.json`, `.../history_daily.json` y `.../history_12m.json`.

## Tests del script

    python scripts/test_fetch_pvpc.py
