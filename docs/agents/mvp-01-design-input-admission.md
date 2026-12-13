# MVP-01 — admisión supervisada de investigación a DESIGN

ID: `TRADING_LAB_MVP_01_RESEARCH_TO_DESIGN_HANDOFF_001`.
Implementación local sobre `main`, base
`4c5c128433681b8ed50bd9b5529a0e64a2b981c3`.

**MVP-01: CIERRE TÉCNICO APROBADO** — `2026-12-13`.
Estado vigente: `TRADING_LAB_MVP_01_CLOSED_APPROVED`. Autoridad: Joshua.
Implementación completada, validación funcional satisfactoria y auditoría
independiente favorable; cierre técnico confirmado por el Arquitecto y aprobado
por Joshua. La consolidación mediante commit local sigue pendiente de autorización
específica: los cambios no están publicados ni integrados en un commit.
El cierre acredita únicamente admisión humana supervisada, persistente e inerte
de una hipótesis científica del Investigador 01 al dominio DESIGN.

## Alcance implementado

`AgentCoordinator.design_intake(journal)` construye `ResearchDesignIntake` sobre
un `AgentJournal` de `OperationalWorkspace`. Es una entrada explícita al dominio
de diseño; no instancia el Coordinador simulado, presupuestos, proveedores o
workspaces nuevos. No modifica B4, su evidencia, permisos, reservas o ledger.

1. `binding(request_id, permit_id, candidate_id, request_bytes, context_bytes,
   capabilities)` verifica el expediente, GENERATE_ONCE persistido, sus hashes,
   origen, petición y contexto autorizados. Reabre la evidencia científica canónica
   de SQLite, comprueba los eventos GENERATE_RESULT/SCIENCE_REVIEW, exige PASS y
   HYPOTHESIS_PROPOSED y revalida el contrato y las referencias/limitaciones mediante
   `validate_proposal`. No requiere que el permiso API histórico siga vigente:
   la vigencia de la nueva decisión humana se comprueba por separado.
2. El host presenta ese binding al operador. Tras su decisión humana explícita,
   `record_review(binding, actor=..., authorization_ref=...,
   authorization_sha=..., expires_at_utc=...)` registra el evento inmutable
   DESIGN_INPUT_HUMAN_REVIEW. Vincula workspace, expediente, origen, permiso B4,
   candidato, bytes de petición/contexto, SHA de respuesta científica original,
   SHA de ResearchHypothesis y capacidades. Actor, referencia y SHA identifican
   el registro humano externo. Esta API es del host confiable; no hay un dispatcher
   de JSON ni un booleano de aprobación procedente del modelo.
3. `handoff(..., decision_ref=...)` vuelve a verificar toda esa evidencia y exige
   una decisión persistida, idéntica y vigente. Registra DESIGN_INPUT_ADMITTED,
   etapa DESIGN, estado INPUT_ADMITTED_NO_DISPATCH, en una transacción inmediata.
   Devuelve `DesignInput`, con bytes originales y binding, sin efectos operativos.

La referencia de revisión deriva del workspace y del identificador externo de
autorización. Repetir la misma revisión devuelve la referencia previa; cambiarla
con ese identificador produce conflicto. Solo se admite una transición por
expediente/candidato. Tras reinicio se reconstruye la API con el mismo Journal y
se suministran de nuevo los bytes originales; se recupera la misma entrada sin
duplicar el evento. Una decisión caducada tampoco permite recuperar la entrega.
Se rechazan decisiones ausentes, expiradas o incompatibles. La repetición y
recuperación idempotentes se acreditaron en el escenario secuencial validado.
No se garantiza exactamente una vez en consumidores externos: no se invoca ninguno.

## Barreras conservadas y límite de integración

Sin decisión, la ruta conserva BIPHASIC_RESEARCH_REVIEW_ONLY. La vía existente
`AgentCoordinator.design()` conserva íntegro su bloqueo para investigación
bifásica y `DesignReviewHost` sigue exigiendo recibos sintéticos. `DesignInput`
no se hace pasar por uno de esos recibos ni por un permiso SIMULATED_ONLY.
La salida representa admisión científica de entrada, no DESIGN ejecutado.

La ejecución posterior del Diseñador sobre entradas B4 necesita un adaptador y
una autorización de ejecución independientes, aún no implementados. Conectar esa
ejecución al `design()` actual exigiría resolver su contrato de simulación; esta
entrega se detiene antes de alterar esa garantía. No hay migración, conversión de
workspaces, API nueva de gasto ni autoridad adicional de ejecución. La autoridad
humana nueva queda limitada a la admisión científica solicitada en MVP-01.

Los eventos usan `agent_events`, sus hashes y triggers inmutables existentes.
BEGIN IMMEDIATE serializa revisión y transición locales. No cambia el esquema.
El host y el sistema de archivos conservan la frontera de confianza existente;
el SHA del registro humano identifica evidencia, no constituye una firma digital.
No se transfieren permisos COUNT/GENERATE a DESIGN. El cargo B4 puede seguir
UNKNOWN: la admisión científica no lo concilia, libera ni permite gastar de nuevo.
Backtesting, implementación, notificaciones, scheduler y trading siguen separados.

## Antecedentes de verificación local — 10/12/2026

El gate histórico `MVP_01_ENVIRONMENT_BLOCKED` correspondía a esta incidencia
anterior a la validación satisfactoria del 13/12/2026; no es el estado vigente.

Únicamente fixtures sintéticos y pruebas funcionales ordinarias; sin llamadas
externas, pruebas explotativas, backtests, modelos reales o envíos. Temporales
de pytest confinados a `reports/` dentro del checkout. No se ampliaron permisos.

Primer intento:

```powershell
python -m pytest tests/coordinator/test_design_intake.py -q --basetemp=reports/mvp-01-pytest-initial
```

Resultado: **14 errores de preparación en 4,25 s**, ninguna prueba funcional
ejecutada. Todos fallan en `tests/designer/conftest.py:139` antes de entrar al
código MVP-01: el Investigador de fixture devuelve BLOCKED al leer el catálogo.
Hubo además dos avisos de acceso denegado al caché preexistente de pytest.

Comprobación independiente sobre una prueba preexistente, sin modificarla:

```powershell
python -m pytest tests/coordinator/test_research_biphasic.py::test_biphasic_hypothesis_ready_for_review -q --tb=short -p no:cacheprovider --basetemp=reports/mvp-01-baseline
```

Resultado: **1 error de preparación en 0,88 s**, en el mismo punto. La consulta
de solo lectura al catálogo de ese fixture devolvió exactamente
`status=BLOCKED`, `reason=Catalogue path identity could not be anchored`.
La protección vigente usa el anclaje nativo NTFS de ruta/ancestros. El diagnóstico
posterior localizó el rechazo de `QueryDosDeviceW("C:")` con WinError 5, antes de
abrir el catálogo. No se atribuyó de forma concluyente a ACL o sandbox; no se
relajó el anclaje ni se ampliaron permisos.

Ruff detectó inicialmente orden de imports, formato y el alias de una fixture
del test nuevo; se corrigieron en los archivos nuevos. Resultado final:
`ruff check --no-cache` sobre los tres Python afectados, **All checks passed!**;
`ruff format --check --no-cache`, **3 files already formatted**;
`git diff --check`, sin incidencias.

Los tests preparados cubren admisión válida, falta de decisión, caducidad incluso
tras entrega previa, identidad/evidencia/contexto incompatibles, repetición y
reapertura, conflictos y separación de autoridades. En aquel momento su
comportamiento seguía sin verificarse por el bloqueo de preparación; escribir
los casos no constituía evidencia PASS. Se corrigió después la fixture que leía
`records["request"]` tras reutilizar ese diccionario para evidencia económica:
ahora recupera los bytes originales de `request_hex` mediante el Journal.
Estos antecedentes no se sustituyen por un supuesto éxito del primer intento.

## Validación funcional satisfactoria — 2026-12-13

Expediente externo:
`C:\Users\joshu\AppData\Local\TLV\MVP01\20261213T012113Z-0ba87c00`.

- **15 pruebas aprobadas, 0 fallos, 0 errores y 0 omisiones**: 14 casos nuevos
  MVP-01 y una regresión bifásica preexistente. No equivale a la suite completa.
- Código de salida pytest: **0**; código del procedimiento: **0**;
  `acceptance_criteria_met=true`.
- Preflight nativo Windows satisfactorio; `QueryDosDeviceW` devolvió 25,
  WinError 0. Entorno del subprocess restringido por lista permitida explícita
  de variables, sin heredar credenciales.
- Coincidencia de los 15 identificadores seleccionados con JUnit.
- Integridad del checkout preservada; manifiestos antes/después de **970 rutas
  idénticos**, sin cambios Git adicionales. Logs y JUnit fuera del repositorio.

La actualización documental posterior contrastó estos artefactos en solo lectura;
no ejecutó nuevamente las pruebas ni alteró la evidencia. No se ejecutaron etapas
posteriores, servicios reales, llamadas operacionales, backtesting o Telegram.

## Auditoría independiente y aprobación

Auditor: **GUARDIAN**. ID: `TRADING_LAB_MVP_01_GUARDIAN_AUDIT_001`.
Dictamen comunicado: **`MVP_01_GUARDIAN_AUDIT_PASS`**.
Revisión estática en solo lectura y contraste documental con la evidencia
funcional existente, sin volver a ejecutar pruebas. No se identificaron defectos
materiales dentro del alcance autorizado. El Arquitecto confirmó el cierre y
Joshua aprobó el cierre técnico el `2026-12-13`.

Hallazgo documental **`MVP01-INFO-01`**: resuelto en esta actualización al retirar
`MVP_01_ENVIRONMENT_BLOCKED` del estado vigente y conservarlo únicamente como
antecedente. El estado actual es `TRADING_LAB_MVP_01_CLOSED_APPROVED`.

## Límites y riesgos residuales aceptados

- **Autenticidad humana:** el host confiable debe registrar una decisión humana
  legítima. El SHA identifica el registro asociado, pero no autentica por sí mismo
  al operador. No se auditó una interfaz externa de autenticación.
- **Concurrencia y atomicidad:** se validaron repetición y recuperación secuencial.
  No se certificaron concurrencia, interrupción dentro de una transacción ni
  atomicidad interna de contratos externos no examinados. El uso de BEGIN
  IMMEDIATE descrito arriba no constituye esa certificación.
- **Dependencias:** la auditoría ligera no volvió a examinar integralmente los
  contratos internos de Journal, Workspace, validadores u otros componentes
  preexistentes.
- **Ejecución posterior:** `DesignInput` mantiene el estado
  `INPUT_ADMITTED_NO_DISPATCH`. La admisión no ejecuta al Diseñador y no ofrece
  entrega exactamente una vez a consumidores externos, porque no hay despachos.
  No autoriza ejecución del Diseñador, presupuesto de simulación, llamadas
  operacionales, backtesting, Telegram, scheduler ni trading real.

Se conservan `BIPHASIC_RESEARCH_REVIEW_ONLY` y la separación de autoridades
operacionales y de simulación. Estos límites se aceptaron dentro del cierre
técnico; no son funcionalidades implementadas ni garantías certificadas adicionales.

## Situación posterior al cierre

MVP-01 tiene cierre técnico aprobado; esta actualización documental está autorizada.
Commit local pendiente de autorización específica de Joshua, sin publicación.
**MVP-02 no iniciado y no autorizado.** El flujo completo hasta Telegram todavía
no está acreditado. El cierre no modifica la hoja de ruta de las demás fases.
