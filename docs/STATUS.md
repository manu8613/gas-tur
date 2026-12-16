# Estado

Versión publicada: v1.2.0 · En PR: v1.3.0 (rama `feat/historico-facturas`) · Actualizado: 2026-12-16

## Funciona (comprobado)
- Contador por pulsos, precios TUR, factura estimada y panel. CI verde.
- El consumo de hoy y del mes se recupera de las estadísticas al arrancar (1.1.0).
- Tablas de consumo por días y por meses (1.2.0).
- Histórico de facturas cerradas (1.3.0, en PR): tabla en el panel, sensor «Última factura cerrada», acciones `registrar_factura` / `borrar_factura`, recuperación del último cierre desde el recorder. Tests en verde salvo los 2 de panel que dependen de la versión de HA del entorno local.

## Pendiente / por verificar
- Tras instalar 1.3.0: comprobar que aparece la factura cerrada el 16/12/2026 en «Histórico de facturas» (si no, añadirla con `registrar_factura`) y añadir las antiguas con su importe real.

## Últimos cierres
<!-- Pegar aquí el bloque CIERRE de cada tarea (ver CLAUDE.md). Conservar solo los 5 últimos. -->

### 2026-12-16 · Histórico de facturas (v1.3.0)
- Cambios: `bills.py` (lógica de cierres), `tariff.bill_history_rows`, manager/servicios/sensor/panel, traducciones, README, CHANGELOG.
- Pruebas: `tests/test_bills.py`, nuevos casos en `test_init.py` y `test_panel.py`.
- Pendiente: verificar en la instalación real tras el despliegue.

