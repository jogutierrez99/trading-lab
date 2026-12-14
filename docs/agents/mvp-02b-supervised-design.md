# MVP-02B — ejecución técnica supervisada del Diseñador 02

ID: `TRADING_LAB_MVP_02B_SUPERVISED_DESIGN_EXECUTION_001`.
Autorización de Joshua: 2026-12-13. Base `main`,
`2e0220f875ea30dd52cb2e80ce96980b3bf20abb`.
**Cierre técnico limitado aprobado por Joshua — 2026-12-14.**
Implementación completada y validación funcional sintética satisfactoria.
Auditoría independiente `TRADING_LAB_MVP_02B_INDEPENDENT_AUDIT_001`:
`MVP_02B_GUARDIAN_AUDIT_PASS`, aceptada por el Arquitecto mediante
`MVP_02B_READY_FOR_TECHNICAL_CLOSURE`. Joshua aprobó expresamente el cierre
limitado y autorizó esta actualización bajo
`TRADING_LAB_MVP_02B_TECHNICAL_CLOSURE_001`.
La revisión de esta actualización documental corresponde al Arquitecto.
Consolidación Git pendiente de autorización independiente; sin commit de MVP-02B
ni publicación. MVP-02C continúa sin autorización; no se declara operativo el MVP
completo. El antiguo **MVP_02B_ENVIRONMENT_BLOCKED** es un antecedente histórico,
no el estado vigente (`MVP02B-INFO-01`).

## Alcance e interfaces

`AgentCoordinator.design_execution(journal, catalogue, limits=...)` crea una ruta
separada, exclusivamente para un OperationalWorkspace marcado synthetic_test_only.
No construye SimulationBudget ni convierte workspaces. La ruta legacy de diseño
y su barrera BIPHASIC_RESEARCH_REVIEW_ONLY permanecen intactas.

1. `prepare(entry, capabilities, provider)` revalida el DesignInput contra el
   Journal original mediante ResearchDesignIntake.handoff. Exige los mismos bytes,
   binding, decisión vigente, evidencia B4 y capacidades. Captura el perfil designer
   del catálogo explícito dentro de la raíz autorizada y exige el checkpoint
   científico original. Devuelve DesignExecutionBinding con SHA de ambos contextos,
   capacidades, instrucciones, fixture del proveedor, etapa DESIGN y límites.
2. `authorize(binding, actor=..., authorization_ref=..., authorization_sha=...,
   expires_at_utc=...)` es una entrada del host confiable posterior a la decisión
   humana independiente. Persiste una autorización FAKE_DESIGN_ONLY_NO_ECONOMIC_AUTHORITY.
   La referencia externa identifica una única decisión: repetir el mismo contenido
   y caducidad recupera su referencia; un contenido incompatible se rechaza.
3. `execute(entry, reference, capabilities, provider)` vuelve a verificar entrada,
   contexto y autorización. Admite exactamente FakeDesignerProvider, fijando su
   versión, escenario y bytes de respuesta; no hay transporte, credenciales o fallback.
4. `DesignReviewHost.review_admitted` consume un testigo del intento autorizado.
   No fabrica recibos del Investigador. QuantStrategyDesigner.run sigue procesando
   petición/hipótesis originales y reutiliza parser, semántica y sellado existentes.
5. Se conserva el resultado para futura revisión Pre-Backtest, sin despacharlo.
   `inspect(execution_id)` consulta evidencia histórica; no otorga permisos nuevos.

El modo SIMULATED del recibo describe la invocación falsa del Diseñador, no una
reinterpretación de B4 como investigación legacy. El contexto conserva el SHA de
respuesta científica, el binding de origen y la autorización independiente.

## Persistencia y control de invocaciones

Solo se insertan eventos inmutables DESIGN_EXECUTION_* en agent_events existente.
Sin DDL, migración, nuevas tablas, modificaciones de permisos o segundo ledger.
AUTHORIZED registra la revisión; ATTEMPT fija input, autorización, capacidades y
contextos; INTENT persiste el paquete exacto antes de llamar al proveedor; RESULT
guarda resultado, snapshot del recibo y hashes; UNKNOWN conserva la interrupción.

La identidad del intento depende del workspace y del binding original de MVP-01.
Una autorización nueva o un contexto diferente no abre otro intento para esa entrada.
La comprobación e inserción de ATTEMPT se realizan en BEGIN IMMEDIATE; otro consumidor
del mismo Journal solo puede recuperar el resultado o recibir UNKNOWN sin invocar.
INTENT también se admite transaccionalmente una sola vez. No se depende de un lock
en memoria para excluir consumidores diferentes. La validación externa acreditó
la exclusión en el escenario de dos consumidores mediante threads y conexiones
independientes; no certifica concurrencia multiproceso o distribuida.

Un ATTEMPT/INTENT sin RESULT bloquea reinvocaciones incluso si no pudo persistirse
el evento UNKNOWN. No se infiere que el proveedor no fue llamado. No hay reparación
ni reintento automático, devolución de permisos ni entrega exactamente una vez remota.
Un RESULT válido se recupera sin proveedor; execute mantiene las comprobaciones de
vigencia y checkpoint. inspect es solo lectura de evidencia durable pasada.

## Resultado y límites

Se distinguen la terminación técnica y SPECIFICATION_PREPARED: esta última exige
especificación completa, manifiesto, mapeo y fingerprints coherentes, INTENT y una
invocación falsa observada. Un COMPLETE con especificación incompleta queda en
NEEDS_REVIEW. Errores y timeouts conservan BLOCKED o UNKNOWN. Se guardan SHA de la
especificación y del snapshot del manifiesto cuando existen.

La autoridad sigue dependiendo del host confiable; un SHA no autentica al operador.
No se amplía el permiso RESEARCH de B4. No se toca el ledger ni sus reservas o
conciliaciones y no se registra un supuesto precio operacional cero. Un proveedor
pagado requiere otra autoridad económica, fuera de esta entrega. Validador 03,
MVP-02C, backtesting, Telegram, scheduler y trading no se implementan ni ejecutan.

## Antecedente: verificación local bloqueada — 2026-12-13

Se prepararon **28 casos sintéticos**: válido, autorizaciones ausentes/caducadas/
incompatibles, etapa/proveedor incorrectos, cambios de fuente/contexto/capacidades,
resultados incompletos/contradictorios, reapertura, ámbito de permisos, dos consumidores
con Journals independientes y cinco puntos de interrupción.

Única selección funcional lanzada en aquel intento:

```powershell
python -B -m pytest tests/coordinator/test_design_execution.py::test_valid_prepared_design_persisted_without_economic_or_b4_changes -q --tb=short -p no:cacheprovider --basetemp=reports/mvp-02b-smoke-20261213 --junitxml=reports/mvp-02b-smoke-20261213.xml
```

Resultado: **1 error de preparación en 0,99 s**, código 1. Ninguna prueba funcional
MVP-02B aprobada, ningún fallo de aserción dentro del caso, sin entrada al adaptador.
Traceback: coordinator/conftest.py:22 → designer/conftest.py:139; el Investigador
del setup devuelve BLOCKED. La consulta de lectura al catálogo creado devuelve
Catalogue path identity could not be anchored. QueryDosDeviceW("C:") devuelve 0,
WinError 5. JUnit conservado en la ruta anterior, local e ignorada por Git.

La validación se detuvo sin reintentos, alternativas, elevación o cambios de guards.
Los otros 27 casos y las regresiones MVP-01/legacy no se ejecutaron en aquel intento.
Ese resultado no acreditó concurrencia, recuperación, especificación preparada ni
invariancia económica. La validación externa posterior se documenta a continuación.
Ruff check y format --check dirigidos: correctos en los cuatro Python afectados;
git diff --check sin incidencias. Son comprobaciones estáticas, no sustituyen pytest.

## Validación externa y auditoría — 2026-12-14

El bloqueo nativo se superó mediante ejecución autorizada desde PowerShell ordinario,
sin administrador ni cambios de guards: QueryDosDeviceW devolvió 25, WinError 0,
y el anclaje nativo del catálogo resultó satisfactorio. Esto no demuestra la causa
exacta de la denegación anterior dentro del sandbox ni modifica sus protecciones.

Un intento externo posterior se detuvo al importar tests/coordinator/conftest.py:
`ModuleNotFoundError: No module named 'tests'`. Pytest devolvió 4 y el procedimiento
1; se recogieron e iniciaron cero casos. `Colección no acreditada` era un error
secundario del verificador, no un fallo funcional del adaptador.
Expediente conservado:
`C:\Users\joshu\AppData\Local\TLV\MVP02B\20261213T214652Z-1c411d62`.
Se corrigió únicamente el lanzador: PYTHONPATH explícito con raíz del checkout y
src, manteniendo la lista permitida de entorno. La transmisión del procedimiento
por stdin se fijó en bytes UTF-8. Sin alterar imports, fixtures, pyproject.toml o
guards. Los intentos fallidos permanecen como antecedentes.

La ejecución funcional satisfactoria se conserva en:
`C:\Users\joshu\AppData\Local\TLV\MVP02B\20261214T064917Z-ab9a9e01`.

SHA-256 de pytest.log:
`0fb080f9b6f33523ba87df49eaaea50a16788cde73b1fa17499a23fd1850a45b`.

| Grupo | PASS |
|---|---:|
| MVP-02B | 28 |
| MVP-01 | 15 |
| Diseñador legacy | 18 |
| Coordinador | 5 |
| Barreras B4 | 4 |
| TOTAL | 70 |

Resultado: **70/70 PASS, 210/210 fases setup/call/teardown satisfactorias**,
8/8 casos críticos aprobados, sin fallos, errores, skips, xfails ni xpasses.
Inventario recogido, iniciado y acreditado coincidente con los 70 nodeids autorizados;
JUnit confirma los mismos casos. Pytest y procedimiento: código 0;
`acceptance_criteria_met=true`. No es la suite completa ni evidencia operacional.

Integridad acreditada: **12/12 controles**, seis SHA-256 aprobados conservados,
**973 rutas fuente**, **4.865 atributos Git conciliados** y **63 archivos de
evidencia identificados intactos**, incluidos los expedientes anteriores.
Índice, configuración, rama y HEAD preservados, sin staging ni bloqueos Git.

GUARDIAN emitió `MVP_02B_GUARDIAN_AUDIT_PASS` para
`TRADING_LAB_MVP_02B_INDEPENDENT_AUDIT_001`: cero defectos materiales y dos
hallazgos informativos no bloqueantes. El Arquitecto aceptó la auditoría y emitió
`MVP_02B_READY_FOR_TECHNICAL_CLOSURE`. Joshua aprobó expresamente el cierre
técnico limitado y esta actualización documental.

## Hallazgos informativos

- `MVP02B-INFO-01`: resuelto documentalmente. El estado ENVIRONMENT_BLOCKED se
  conserva solo como antecedente; implementación, validación, auditoría y aprobación
  humana quedan diferenciadas de la consolidación Git todavía pendiente.
- `MVP02B-INFO-02`: **18 advertencias legacy** de incompatibilidad entre
  `record_property` y `xunit2`, clasificación INFO, no bloqueante. Posible mejora
  futura si se requiere compatibilidad de esos metadatos. No se modifica la
  configuración pytest, las pruebas ni el formato JUnit.

## Alcance del cierre y riesgos residuales

Se acredita exclusivamente:
`DesignInput revalidado → autorización DESIGN independiente → ATTEMPT/INTENT durables → QuantStrategyDesigner + FakeDesignerProvider → RESULT/UNKNOWN sin replay ni despacho posterior`.

La validación acredita persistencia durable, idempotencia, exclusión concurrente y
recuperación sin reinvocación automática en los escenarios examinados, integridad de
SPECIFICATION_PREPARED y su manifiesto, invariancia económica y conservación de B4.
No concede autoridad económica ni habilita proveedores reales. No ejecuta al
Validador, backtesting, Telegram, scheduler o trading, ni completa el flujo hasta
Telegram. MVP-02C no está implementado ni autorizado por este cierre.

Límites aceptados dentro del alcance auditado:

- La autenticidad de la autorización humana depende de un host confiable; el SHA
  identifica el registro, pero no autentica al actor.
- La concurrencia probada utiliza threads y conexiones independientes. No se
  acredita concurrencia multiproceso o distribuida.
- Las interrupciones utilizan KeyboardInterrupt. No se acredita recuperación ante
  corte eléctrico o terminación forzada.
- El fallo al persistir UNKNOWN carece de una prueba específica; el bloqueo restante
  mediante ATTEMPT/INTENT se fundamenta estáticamente.
- No se certifica aislamiento de red mediante el sistema operativo.
- No se acredita entrega exactamente una vez a servicios externos.
- No se certifica íntegramente el entorno vivo del lanzador padre.
- La conservación histórica de evidencias se acredita desde los manifiestos
  disponibles.

Esta actualización no ejecuta pruebas adicionales. La revisión documental queda
pendiente del Arquitecto; staging, commit local y publicación requieren autorización
independiente. El cierre limitado no autoriza MVP-02C.
