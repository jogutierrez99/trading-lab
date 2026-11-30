# Trading Lab — Hoja de ruta del MVP y evolución posterior

Planificación, no autorización de ejecución. Prioridad: completar primero el MVP.
Base de esta revisión: `69ffc24588699f9b736d3eb315ee3e1c0c252c75`.
Se consultaron README, PROJECT_STATE y los diseños existentes; no había una hoja
de ruta central vigente. Las notas antiguas de fases conservan su ámbito histórico.

## MVP — Agentes y flujos

| Fase | Estado / objetivo |
|---|---|
| 5.9B.0 | COMPLETADO e integrado por PR #9: diseño multiagente V1 |
| 5.9B.1 | COMPLETADO e integrado por PR #10: Investigador exclusivamente simulado |
| 5.9B.2 | COMPLETADO e integrado por PR #11: Diseñador simulado, transferencia y mapeo científico |
| 5.9B.3 | COMPLETADO e integrado por PR #12: Validador exclusivamente simulado y consultivo |
| 5.9B.4 | R3-FIX local: lock nativo sin escritura inicial y postcondición de catálogo garantizada; 1.014 PASS distintos en un proceso limpio, diagnósticos y límites de observación conservados; D4-M01/M02 y M03 preservados. Pendiente nueva auditoría, sin aprobación global ni publicación |
| 5.9C | Pendiente: integración, pruebas y piloto IA con autorización separada |
| 6.0A | Pendiente: Flujo 1 de extremo a extremo hasta Telegram verificado y autorizado |
| 6.0B | Pendiente: Flujo 2 de extremo a extremo hasta Telegram verificado y autorizado |

El MVP solo estará completado tras verificar **ambos flujos**, presupuesto global,
trazabilidad y notificaciones bajo sus autorizaciones. Un DRAFT no es un envío.
El Flujo 1 tiene prioridad sobre la integración completa del Flujo 2. La frecuencia
de 2–3 propuestas diarias depende del presupuesto y calidad medidos; no se garantiza.
La implementación de un componente no activa agentes, scheduling, API o trading.

## Pos-MVP — Fase 7.0: biblioteca y formación especializada

Investigación posterior: biblioteca de papers, manuales y metodologías, RAG o
recuperación, ejemplos especializados, memoria de errores verificados, exámenes,
benchmarks por agente, calificaciones/certificaciones, optimización controlada de
instrucciones y evaluación de mejoras sin regresiones. Cada fuente mantendrá
procedencia y será contenido no confiable, nunca una autorización privilegiada.
Nada de esta fase se implementa en 5.9B.1, 5.9B.2 o 5.9B.3.

## Pos-MVP — Fase 8.0: rendimiento y evolución del motor

Estudiar el backend real y sus cuellos de botella antes de elegir tecnologías:

- Auditoría del motor, indicadores y cálculos; vectorización compatible con su semántica.
- Procesamiento paralelo, caché reproducible y ejecución incremental cuando procedan.
- Rendimiento de backtests masivos, memoria, almacenamiento y escalabilidad por activo/timeframe.
- Benchmark del motor actual frente a VectorBT, Numba y otras alternativas, sin asumir superioridad.
- Comparación de exactitud, tiempos, RAM y reproducibilidad para spot, perpetual y futuros activos.
- Conservación de costes, fills, capital, funding, gaps y auditoría.

Antes de cualquier cambio: benchmarks de referencia, casos de equivalencia
congelados, error numérico medido, semántica de ejecución verificada, resultados
antiguos/nuevos comparados y riesgos de migración revisados. Mejorar eficiencia
no permite cambiar silenciosamente resultados científicos. No se modifica el
motor en 5.9B.1, 5.9B.2 o 5.9B.3. Las fases 7.0 y 8.0 quedan detrás del MVP y requieren otro encargo.

## Gates comunes

Mantener catálogo/ledger/coordinador existentes; sin contabilidad paralela. Cualquier
proveedor real exige modelos y precios vigentes, reservas máximas, credenciales y
ámbito de factura, gasto conciliado y autorización explícita. Los perfiles de precio
caducados no se renuevan por esta planificación. Demo/live nunca se infieren de un
backtest o de una opinión IA. NO_DECISION y los holdouts CONSUMED se conservan.

El [plan multiagente](agents/agent-test-plan-v1.md) define aceptación incremental;
la [implementación del Investigador](agents/agent-01-researcher-implementation-v1.md)
describe exclusivamente simulaciones y sus límites.
La [implementación del Diseñador](agents/agent-02-designer-implementation-v1.md)
añade únicamente transferencia local simulada y especificaciones para revisión.
La [implementación del Validador](agents/agent-03-validator-implementation-v1.md)
interpreta evidencia sintética preparada; no activa el coordinador ni los flujos.
El [diagnóstico de coordinación](agents/agent-04-coordinator-implementation-v1.md)
documenta el cierre simulado y su aceptación; no habilita avanzar a 5.9C.
