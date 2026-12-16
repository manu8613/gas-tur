# Changelog

Formato: [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/) · Versiones: [SemVer](https://semver.org/lang/es/).

## [1.3.0] - 2026-12-16
- Histórico de facturas: cada vez que cierras una factura (desde el panel o con `nueva_factura`) se guarda su periodo, m³, kWh, importe estimado e importe real opcional.
- Tabla «Histórico de facturas» en el panel y sensor «Última factura cerrada» con el detalle en el atributo `facturas`.
- Acciones `registrar_factura` (añadir facturas antiguas o corregirlas) y `borrar_factura`; `nueva_factura` admite `importe`.
- Al actualizar, la factura cerrada en los últimos días se recupera del historial del recorder.

## [1.2.0] - 2026-11-25
- Tabla «Consumo por días» en el panel (m³, kWh y coste de los últimos 30 días) y sensor «Gas ayer» con el detalle en el atributo `dias`.
- Tabla «Consumo por meses» (últimos 12 meses) y sensor «Gas mes anterior» con el detalle en el atributo `meses`.

## [1.1.0] - 2026-11-06
- El consumo de hoy y del mes se recupera de las estadísticas de Home Assistant al arrancar.

## [1.0.0] - 2026-11-02
- Primera versión: contador de gas por pulsos, precios TUR y factura estimada.
- Selectores con paso libre para decimales finos.
- README: requisitos del panel y cómo conservar el historial.
