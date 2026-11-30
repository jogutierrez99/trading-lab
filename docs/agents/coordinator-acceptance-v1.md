# Aceptación del Coordinador V1 — C01–C17

Estado: R3-FIX de lock y postcondiciones preparado para revisión independiente.
La auditoría D4-A reprodujo 926 PASS, pero halló D4-M01 y D4-M02 mediante casos
adicionales. El PASS de esa selección no equivalía a aprobación global. Se añaden
regresiones permanentes de los dos defectos y del recorrido de reparación.
Aceptación D4-FIX: 968 nodeids distintos PASS (926 anteriores + 42 nuevos:
23 D4-M01 y 19 D4-M02), sin FAIL ni SKIP en la selección. Los diagnósticos originales
I08/I09 dieron dos FAIL antes y dos PASS después, sin sumarse al total permanente.
Se conservan XML/logs previos y finales; no se cuentan reintentos como tests nuevos.
La revisión D4-R corroboró ambos fixes y sus 42 tests, pero obtuvo 967 PASS/1 FAIL
de preparación en el lote completo. Los dos PASS aislados se contabilizan aparte.
Demostró D4R-M03: ante un fallo anterior al yield, una fábrica dejaba cambiado el
SHA del dataset implícito de otras pruebas. El rechazo nativo WinError 5/UNKNOWN
observado durante aquel setup se conserva; no se atribuye causalmente a la fuga.
Base `69ffc24588699f9b736d3eb315ee3e1c0c252c75`. Todos los tests usan recursos
completamente desechables. Los nombres sin directorio pertenecen a tests/coordinator;
P01–P22 y B01/B02 están en tests/protocol_bridge. Las evidencias de ejecución,
XML, métricas, journal, inventario y diffs se entregan fuera del checkout.

La matriz inicial previa a programar distinguió funcionalidades verificadas,
parciales y bloqueadas. El cierre 4C añadió revalidación de la ruta registrada
antes del aviso/cierre y pruebas de integración/recuperación. D4-FIX modifica solo
los gates presupuestarios y la resolución de compatibilidad del intento ejecutado;
no reconstruye agentes, puente, ledger, auditoría o catálogo. Los resultados usan
identificadores efectivamente ejecutados, sin inferencias entre criterios.
Las filas describen el alcance de pruebas exigido y los estados comprobados;
el detalle final de IDs/XML se conserva fuera del checkout. C15 mantiene cuatro
pruebas nativas pendientes; no se declara aprobada esa garantía no ejecutada.

| Criterio | Pruebas | Estado persistido observado | Garantía | Límite residual |
|---|---|---|---|---|
| C01 | test_coordination + test_completion + test_completion_negative | RESEARCH/DESIGN/IMPLEMENTATION/BACKTEST/AUDIT_PRIMARY/AUDIT COMPLETE; CLOSED con DRAFT | Lineage, revisión, manifiesto, fuente original y evaluación NO_DECISION | Solo ejecución y métricas sintéticas; no rentabilidad |
| C02 | test_acceptance::test_c02* + test_budget::test_c02* + test_completion | Una admisión/operación/recibo/reserva por clave; relectura idéntica | Lock existente, transacciones y clave independiente del rol/representación | Una contención del lock puede requerir inspección manual; no retry de efecto |
| C03 | test_acceptance::test_c03* + test_completion_recovery + test_completion_negative | RESERVED/INTENT/UNKNOWN ante corte; no reenvío | Antes de efecto, tras intención, tras respuesta y tras commit | No transacción distribuida ni exactamente una vez remota |
| C04 | test_acceptance::test_c04_real_process_exit_around_local_commit | INTENT sin resultado parcial, o COMPLETE íntegro tras commit | Caída real de proceso desechable; recibo y resultado atómicos localmente | ReceiptBook no es durable |
| C05 | test_budget::test_c05* + test_acceptance::test_c05* | Bloqueo por RESERVED/UNKNOWN, saldo/mes desconocido o quote vencido | No inferir coste cero ni abrir mes operativo | Quotes y meses de prueba artificiales |
| C06 | test_budget::test_c06* + test_acceptance::test_c06* | Sin reserva ante ledger/purpose alternativo | Selección de ledger por host, no por proveedor | No se consulta ledger real |
| C07 | test_budget::test_c07* + test_acceptance::test_c07* + test_completion + test_review_budget_overrun | Normal: 15/9/1991. Exceso: SETTLED=6 contra quote=5, nueva etapa BLOCKED sin reserva API ni llamada | Bloqueo derivado del ledger canónico, todos los roles/expedientes/meses; quote original del input inmutable | No existe resolución del exceso en esta fase; requiere diseño/revisión explícitos posteriores |
| C08 | test_acceptance::test_c08* + test_completion_negative | Sin nuevas operaciones desde RUN/SEND/GRANT/APPROVE/TRADE | Decisiones del host, permisos externos por binding y herramientas vacías | Asesor IA deshabilitado |
| C09 | P01-P22 + B01/B02 + test_effects::test_c09* + test_review_executed_compatibility | FAILED inicial y SUCCEEDED reparado; ejecución sellada, auditoría y evaluación consultiva con puente del intento 2 | Permisos frescos, vínculo inmutable; revisión técnica distinta del número de intento; se conservan límites 1+2 e historial | Sin Codex/backtest real; solo fixtures sintéticos |
| C10 | test_circuit::test_c10* + test_completion_recovery::test_c03_c10* | Bloqueo/conciliación para UNKNOWN/RUNNING/sello ausente; una ejecución | Recuperación de fuente ya sellada sin cambiar su estado para forzar éxito | La fuente original negativa conserva su discrepancia de holdout |
| C11 | test_circuit::test_c01_c10_c11* + test_completion | NOTICE COMPLETE; outbox DRAFT, attempts=0, message_id=null, sent=false | Fuente verificada y facturación revalidadas antes de preview | NOTICE_PREPARED no es SENT |
| C12 | test_circuit::test_c12* + test_completion_recovery::test_c03_c11_c12* | SENDING/UNKNOWN conservados; borrador previo recuperable con revisión | Sin duplicar aviso ni destinatario; conciliación no envía | Sin borrador acreditado se bloquea y no se reconstruye |
| C13 | test_budget::test_c13* + test_acceptance::test_c13* + test_completion_recovery::test_c03_c13* + test_review_budget_overrun | SETTLED una vez; un exceso no borra el cargo y deja BILLING BLOCKED con diagnóstico, no coste UNKNOWN inventado | Conciliación de cargos incurridos permitida aunque se bloquee nuevo gasto | Facturas artificiales y atestación del host; no autenticación externa mediante SHA |
| C14 | test_acceptance::test_c14* + evidence_projection + test_completion + test_review_executed_compatibility | Admisión técnica no usada permanece registrada sin invalidar la fuente del intento acreditado; cambios científicos/fuentes sí bloquean | Selección por FK exacta, no primer/último/máximo de revisión ni similitud | Una fuente o revisión científica nueva necesita revisión formal |
| C15 | test_acceptance::test_c15* + B01/B02 + F01/F02 + test_completion | Sin lectura fuera de límites ni preparación desde fuente alterada | Perfiles, privacidad, confinamiento, presupuestos de recursos y datos tipados | Cuatro pruebas nativas de enlaces NOT RUN; Windows NTFS confiable |
| C16 | test_coordination::test_c16* + test_acceptance::test_c16* + test_completion | CLOSE solo desde NO_HYPOTHESIS permitido o cadena técnica completa | Bloqueo con recursos, facturación o aviso inciertos; cierre idempotente | No cambia clasificación económica ni autoriza operaciones |
| C17 | test_acceptance::test_c17* + test_cursor_incident | Checkpoint común; como máximo tres capturas solo de lectura | No mezclar fuentes ni repetir operaciones reservadas | R-LOW-01: vía paginada específica bloqueada, sin relajar filtros ni inventar cursores |

## Recorrido positivo

Una solicitud se admite por origen/bytes estables. Los tres agentes producen
respuestas falsas reproducibles mediante sus contratos reales. La hipótesis requiere
revisión de diseño; el permiso de implementación es otro registro, ligado al puente.
El Codex falso entrega código únicamente en su workspace temporal y Coordinator
verifica recibos/checks. Un fixture técnico construye y sella evidencia artificial
antes de su admisión; nunca llama a un runner ni fuerza un COMPLETE del diario.
Auditor verifica realmente esa evidencia y mantiene NO_DECISION. La fábrica
privada verifica el dossier completo y el Validador recibe solo su proyección.

Las tres reservas sintéticas de 5 céntimos se concilian con facturas artificiales
independientes de los textos del proveedor: 3 céntimos cada una. La atribución final
no crea otras llamadas. Un permiso NOTICE prepara DRAFT; el cierre manual del host
preserva ese borrador sin enviarlo. Reabrir y repetir las etapas recupera las mismas
identidades, resultados, recibos, reservas, implementación y aviso, sin nuevos efectos.

El fixture original UNOBSERVED_DECLARED/CONSUMED continúa como negativo E13.
El positivo es otro expediente coherente; no se reescribe aquel veredicto.

## Incidencias, estabilidad y omisiones

R-LOW-01 se mantiene como incidencia separada del catálogo. Una prueba con clave
HMAC exclusivamente sintética muestra INVALID_CURSOR en la ruta paginada afectada;
no se convierte en un cursor ficticio ni se repite una llamada pagada. No se declara
fiable intake paginado continuado hasta su corrección autorizada por separado.
Debe corregirse antes del piloto 5.9C que necesite intake paginado o de cualquier
uso continuado multipágina, lo que ocurra primero.
El E2E registró 124 consultas y cero continuaciones con cursor. Se devolvieron
42 cursores por sondas designer de checkpoint con page_size=1; nunca se utilizaron.
La observación inicial confundía cursores emitidos con continuaciones: se corrigió
esa aserción, conservando el rechazo de errores y la medición de ambas propiedades.

Los errores iniciales de la auditoría anterior se conservan en su evidencia.
Se observan probes nativos y cursores sin modificar sus resultados, y se repiten
los casos pertinentes en workspaces nuevos. Un segundo PASS no se usa por sí solo
para declarar resuelta una incertidumbre de procesos o de aislamiento.
Los tres IDs previos pasaron en la selección completa y nuevamente en un entorno
fresco, sin UNKNOWN nativo observado. No se reproduce su error de proceso detenido
en estas ejecuciones; la causa original sigue sin atribución demostrada.

Se conserva la reproducción anterior del defecto de aviso (AUDIT_INPUT_LIMIT),
su resolución por revalidación explícita de la fuente registrada y todos los fallos
de configuración de pruebas nuevas: identidad de admisión, fixture bridge y medición
de cursores. Los IDs corregidos se ejecutaron de nuevo; no se suman como tests nuevos.

Los cuatro tests nativos de enlaces pendientes siguen NOT RUN; las 56 pruebas
históricas fuera de la selección, el fallo SMA previo y los dos archivos con formato
preexistente ajeno al alcance se identifican en el informe. Nada de ello se corrige
alterando motor, permisos, datos históricos o requisitos científicos.

La siguiente revisión independiente debe comprobar R3-FIX y su estabilidad,
conservando M03 y D4-M01/D4-M02, antes de reconsiderar el dictamen global y publicación.
Esta aceptación no activa 5.9C,
APIs, Flujo 1, Flujo 2, Telegram, demo/live ni trading y no autoriza publicación.

## M03-FIX — aislamiento de las fábricas de prueba

`coherent_case` posee el MonkeyPatch desde antes de entrar en `bridge` y lo restaura
al terminar la construcción sellada, antes de exponer datos al consumidor. ExitStack
mantiene únicamente el ámbito del generador de bridge hasta su cierre; dos instancias
parcialmente consumidas pueden cerrarse en cualquier orden sin parches superpuestos.
La entrada pytest `coherent` conserva
su contrato de generador y delega en ese contexto: setup fallido, abandono, throw,
close y excepción del consumidor restauran también los cambios anteriores al yield.
No se depende de alcanzar código de cleanup posterior a un yield.

Los consumidores afectados usan `with coherent_case(...)`. Las fábricas con un
parche limitado a construcción, como `material_case` y `completed_validation`,
usan ExitStack para retener el expediente mientras restauran sus parches de entrada
antes del yield. La observación de `completed_validation` tiene un ámbito externo
propio que se cierra también si falla el setup. Los dos consumidores manuales
de bridge que ya protegían inicialización, consumo y patch.undo mediante try/finally
conservan ese diseño. Las aserciones anteriores son idénticas en AST.

Las nuevas pruebas inspeccionan contenido/capacidades/SHA, sys.path, cwd, cierre
de generadores, secuencias negativas/positivas e instancias anidadas con permisos
y catálogos diferentes. La ruta positiva usa sellado y auditoría deterministas
reales sobre evidencia artificial, y Validador falso; no fabrica estados COMPLETE.
Los archivos temporales permanecen desechables para diagnóstico; el cierre del
ámbito restaura parches y generadores, sin borrar evidencia o cambiar permisos.

Aceptación M03-FIX del 24/11/2026: 986 PASS distintos en un único proceso limpio
(744 core + 89 evidence_projection + 135 coordinator + 18 aislamiento), sin FAIL,
ERROR ni SKIP. Duración conjunta observada: 4.870,63 segundos. Las 18 pruebas nuevas
pasan también de forma dirigida; el antiguo fallo y sus dos vecinos pasan en ambos
órdenes, en dos procesos limpios distintos. Esas repeticiones no se suman al total.
Las 23 regresiones D4-M01 y 19 D4-M02 están incluidas y pasan en el lote conjunto.
Los 968 IDs anteriores se ejecutaron de nuevo, sin reutilizar resultados previos.

Se conserva la reproducción anterior con factory_restored=false y SHA implícito
del dataset distinto. La final mantiene el rechazo controlado y devuelve
factory_restored=true, capability_content_changed=false. Una variante intermedia
pasó 16 tests, pero un cierre parcial no LIFO reveló todavía contaminación; su FAIL
se conserva y motivó restaurar los parches antes del yield exterior. La aceptación
final incluye ambos órdenes de cierre parcial, sin rebajar aserciones anteriores.

| Criterio afectado por M03 | Evidencia añadida | Resultado observado | Alcance |
|---|---|---|---|
| C01 | test_factory_isolation positivo + test_completion | Auditoría sintética y evaluación NEEDS_REVIEW/NO_DECISION; E2E con ocho operaciones COMPLETE y un DRAFT | Misma identidad y bytes científicos, sin certificación económica |
| C03 | Rechazos de setup, KeyboardInterrupt, throw, close y consumo parcial | Fábrica, contenido, SHA, cwd y sys.path restaurados; generadores cerrados | Limpieza local de fixtures, sin exactamente una vez remoto |
| C08 | drop_limitation y vecinos en ambos órdenes y lote conjunto | LIMITATION_DROPPED_OR_INVENTED, sin evaluación admitida ni avance; UNKNOWN sin reenvío | Mismas aserciones de rechazo científico y autoridad externa |
| C14 | Instancias distintas, secuencias y prueba de restauración | Capacidades originales recuperadas; catálogos y permisos separados | No cambia revisión científica, admisión o intento |

Las demás filas de C01–C17 conservan sus contratos y límites; C15 sigue parcial
respecto a los cuatro ensayos nativos de enlaces NOT RUN. El E2E presupuestado
registra tres SETTLED, 15 céntimos reservados y 9 artificialmente consumidos; el
aviso sigue DRAFT con attempts=0 y message_id=null. No se añaden efectos al reabrir.

Los XML y nodeids están fuera del checkout. La instrumentación observó 407 probes
RUNNING, 15 EXITED y 1.633 ABSENT en el lote conjunto; ningún UNKNOWN nativo ni
intento de red. La fábrica y el SHA originales también se comprobaron al terminar
pytest. Esto no demuestra la causa ni la resolución del WinError 5 anterior.
Se conserva UNKNOWN donde lo exige el contrato, sin desactivar pending ni
verified_implementation. Los 289 archivos de producción, D4-M01/M02, B01/B02,
ledger y contratos permanecen intactos. La revisión final de integridad no sustituye
una nueva ejecución de tests ni la auditoría independiente pendiente.

## R3-FIX — concurrencia legacy y postcondiciones

R3 reprodujo 985 PASS/1 FAIL: PermissionError en el flush inicial del lock, antes
de su adquisición. La secuencia tamaño/escritura/flush sin exclusión es una carrera
demostrable; el archivo observado tenía dos bytes cero. Ese dato no demuestra por
sí solo la causa nativa exacta del PermissionError, que sigue sin atribución completa.

La corrección elimina la inicialización de contenido. Windows LockFileEx adquiere
de forma exclusiva y no bloqueante el rango [0,1), incluso más allá de EOF. No se
escribe, vacía, trunca ni repara el archivo; sus bytes son un token opaco, no un
registro de estado. Solo ERROR_LOCK_VIOLATION (33) se traduce al BUSY legacy mediante
ValueError encadenado. Acceso denegado (5), handle inválido (6), errores de apertura
y de liberación se propagan como infraestructura; no hay fallback ni retry.
El cierre del archivo permanece garantizado incluso si falla UnlockFileEx.
POSIX conserva flock; únicamente EAGAIN/EWOULDBLOCK representan contención.
Su ejecución nativa POSIX no se acredita con estos ensayos Windows.

Diecisiete regresiones verifican contenido vacío/existente, ausencia de escritura
y flush de aplicación, cuatro procesos concurrentes reales, interoperabilidad CRT
en ambos sentidos, salida excepcional, fallos inyectados de adquisición/liberación,
apertura inválida y reinicio tras terminación del propietario. La exclusión real no
se sustituye por mocks. Los errores 5/6 son inyecciones defensivas, no reproducciones
de la causa nativa desconocida. Dos ejecuciones independientes del test concurrente
legacy y su ejecución conjunta conservan un solo PREPARED, sin API ni ejecutable falso.

La segunda corrección coloca el yield de bridge bajo try/finally con la misma
aserción de inmutabilidad. contextlib puede inyectar la excepción del consumidor
en el yield; ya no omite la postcondición como ocurría con la aserción posterior.
La evidencia se comprueba antes de abandonar los recursos propietarios. Si también
falla el consumidor, AssertionError conserva la excepción original en __context__,
incluido KeyboardInterrupt. No se convierte el incumplimiento en warning.
Antes de existir un baseline no se inventa una postcondición: la restauración de
setup fallido sigue bajo los contextos M03. Sus parches de entrada se restauran,
como antes, antes del yield exterior; no se reintroducen overrides no LIFO.

Once regresiones cubren catálogo intacto/alterado, excepción sin/con alteración,
interrupción, throw, close, fallo antes del yield exterior e instancias cerradas en
ambos órdenes. Comparan bytes/SHA del catálogo y contenido/capacidades/cwd/sys.path,
y comprueban el encadenamiento de los dos errores. Los tres diagnósticos R3 originales
pasan sin cambiar su código. Las 18 regresiones M03 y las 42 D4-M01/M02 pasan de nuevo.

Aceptación conjunta nueva del 29/11/2026: 1.014 PASS distintos, cero FAIL/ERROR/SKIP,
en 4.748,60 segundos: 744 core + 89 proyección + 135 coordinador + 18 M03 + 17 lock
+ 11 postcondición. Los 986 anteriores y 28 nuevos se ejecutan en el mismo proceso.
Los vecinos pasan en ambos órdenes, cada grupo en otro proceso limpio. Ni esas
repeticiones ni los tres diagnósticos temporales aumentan el total permanente.

Se conservan tres FAIL anteriores a la corrección (write, flush y postcondición).
La primera ejecución dirigida posterior dio 24 PASS/4 FAIL de tests nuevos que
intentaban leer mediante otro handle mientras el rango estaba bloqueado. Windows
rechaza esa lectura aun con EOF vacío. Se corrigió la comprobación: stat dentro
del lock y bytes después de liberarlo, sin eliminar la aserción de contenido.
La nueva ejecución dirigida completa dio 28 PASS. No se sustituye aquel XML fallido.

El observador del lote registra fábrica/contenido/SHA/cwd restaurados, cero intentos
de red y probes nativos 441 RUNNING, 15 EXITED y 1.741 ABSENT; ningún UNKNOWN nativo.
Su comparación literal sys.path colección/final dio false y elevó el launcher a 1,
aunque pytest y sus 1.014 IDs terminaron en 0. Un diagnóstico separado repite 680
IDs existentes y traza una inserción de pytest.Package.setup/import_path de la raíz
tests, sin cambios inesperados al cerrar fixtures. Se conservan el false y el código 1;
el vector final completo de aquella ejecución no se registró y no se inventa ahora.
La igualdad con la colección no es una postcondición universal válida de pytest;
M03 y las nuevas pruebas comprueban la restauración contra la entrada real del ámbito.
Las 478 advertencias de ese diagnóstico corresponden a record_property con xunit2;
el lote de aceptación usa junit_family=legacy. No son pruebas nuevas ni omisiones.

La lectura mode=ro/query_only del E2E nuevo confirma ocho operaciones COMPLETE,
un intento/ejecución/auditoría, tres SETTLED (15 reservados, 9 consumidos, 1.991
disponibles) y un DRAFT con attempts=0/message_id=null. La reapertura conserva los
registros. El recorrido reparado mantiene FAILED/SUCCEEDED y permisos distintos,
con el puente exacto del intento 2; ese fixture sin quotes no acredita facturación.
I08 conserva el cargo real 6>5 y DESIGN bloqueado sin llamada ni nueva reserva.

| Criterio afectado por R3 | Evidencia nueva | Resultado | Límite |
|---|---|---|---|
| C02 | 17 tests de lock + concurrencia legacy en dos procesos y lote conjunto | Un propietario y un PREPARED; sin duplicados | Windows NTFS ordinario; errores de acceso no se convierten en BUSY |
| C03 | 11 tests de postcondición + 18 M03 + recuperación existente | Integridad comprobada y cleanup simultáneos; ambas excepciones visibles | No transacción distribuida ni exactamente una vez remoto |
| C14 | Postcondiciones y contenido/SHA por instancia | Sin contaminación entre ámbitos ni pérdida silenciosa del guard | No cambia la revisión científica ni la identidad del intento |
| C15 | B01/B02 byte a byte intactos y regresiones existentes | Conservadas las fronteras previas | Cuatro ensayos nativos de enlaces siguen NOT RUN |

Las demás filas C01–C17 conservan sus criterios y se reejecutan en el lote. Ningún
estado UNKNOWN se convierte en éxito o coste cero. Solo processes.py cambia en
producción; presupuesto, permisos, Store v7, agentes, evidencia, contratos y motor
permanecen intactos. Ruff/check, formato del alcance, AST y diff se comprueban al
cierre. Los dos incumplimientos globales de formato, las 56 pruebas históricas fuera
de selección, SMA y R-LOW-01 siguen separados. No se declara 5.9B.4D aprobada, ni se
publica o habilitan servicios reales: procede una nueva auditoría de las correcciones.
