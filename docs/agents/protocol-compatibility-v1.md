# Puente de compatibilidad V1 — 5.9B.4B

Implementación local, exclusivamente simulada. B01/B02 recibieron revisión favorable;
la corrección de selección D4-M02 permanece pendiente de nueva revisión independiente.
Base: `69ffc24588699f9b736d3eb315ee3e1c0c252c75`.
Rama: `codex/multiagent-coordinator-v1`.
No constituye aceptación global de 5.9B.4 ni habilita 5.9C o los flujos operativos.

## Problema y frontera elegida

El Diseñador conserva `runner_protocol=ohlcv_design_subset_v1`.
El `review_runner` histórico sigue rechazándolo. Sustituir el nombre cambia el
fingerprint y el Diseñador rechaza esa sustitución. La reproducción previa se
ejecutó con componentes originales y un proveedor falso.

Se implementa B con A: `Coordinator.prepare_with_compatibility` acepta una
referencia emitida por el host, después de resolver y verificar evidencia por
expediente. C sigue bloqueando capacidades que no se puedan acreditar.
No hay alias global, protocolo de reemplazo ni callback de validación del proveedor.

La preparación legacy conserva su frontera anterior. La vía explícita requiere
un confinamiento NTFS nativo activo antes de reservar o crear artefactos; si no
está disponible, bloquea. Ambas entradas comparten las comprobaciones
de repositorio, tarea, manifiesto, plan, bloqueos activos, presupuesto de intentos,
workspace y recibos. La excepción histórica del RMM no cambia y el Issue #3
conserva sus gates. La nueva vía no acepta autorizaciones históricas.

## Contrato e identidades

`protocol_compatibility.ProtocolCompatibility` es TLAgents/1.0, con
`contract_kind=ProtocolCompatibility`, modo SIMULATED_ONLY y alcance
IMPLEMENTATION_PREPARATION_ONLY. Su estado PREPARATION_COMPATIBLE no significa
que la estrategia esté implementada, validada económicamente o autorizada a ejecutarse.

Facts enlaza:

- Request y SHA de admisión; candidata científica; revisión del diseño y revisión
  de admisión, sin inferir el número del intento.
- Bytes del manifiesto congelado, SHA del snapshot y fingerprint científico.
- Especificación congelada, fingerprint, respuesta original del Diseñador y sus hashes.
- Protocolo de origen 1.0, fingerprint de DesignCapabilities y revisión inspeccionada.
- Protocolo de destino `StudyBackend v1 / lab_experiment_v1`, base Git efectiva,
  fuentes fijadas y procedencia explícita de repositorio desechable.
- SHA de ImplementationPlan, checkpoint del catálogo y proyección de configuración.
- Datos Parquet sintéticos, número de filas, hash del archivo y formato verificado.
- Reglas de correspondencia, limitaciones, versión/hash del checker y versiones
  de Python, pandas, numpy, pyarrow y Pydantic.

La referencia y facts_sha256 derivan de canonicalización e identidad existentes.
No se incluye la propia referencia en su preimagen. Las fuentes se ordenan para
evitar diferencias entre procesos. Los contadores de novelty permanecen en los
bytes completos, aunque el fingerprint histórico no incluya todos esos metadatos.
El SHA de archivo no se presenta como dataset ID ni hash de un manifiesto de datos.

El contrato usa Pydantic estricto, extras prohibidos, JSON sin duplicados/no finitos,
profundidad máxima 24 y límite de 64 KiB. Evidencia privada, separada del contrato
público, tiene límite 512 KiB. No hay truncamiento silencioso ni eval/exec.

## Host, persistencia y permisos

`issue(owner,...)` solo consume una especificación preparada y su resultado/recibo
del host. Verifica la revisión DESIGN existente y la vincula a las capacidades.
La referencia no autoriza implementación: se necesita además una aprobación
SIMULATED_ONLY de IMPLEMENTATION resuelta en AgentJournal y ligada a los facts.

La extensión de simulación pasa explícitamente a `TLAgents.coordination/1.1`.
Añade `agent_compatibility` y `agent_compatibility_attempts`, con registros
inmutables y FK. El vínculo intento/referencia/permiso se inserta dentro de la
misma transacción que reserva el intento; el permiso es único por intento reservado.
No hay segundo ledger, modificación del core Store v7 ni migración implícita
de una extensión anterior. Solo se crean recursos desechables nuevos; abrir
una extensión no compatible bloquea y requiere revisión.

El resolver exige la ruta de cola canónica del workspace de simulación;
una copia alternativa no puede resolver compatibilidades ni permisos.
El sidecar `compatibility.json` entra en los controles sellados. `_request`
vuelve a comprobar vínculo, bytes, fuente, base, plan, revisión, checkpoint y
permiso. Contrasta además las bases de facts, intento, petición y workspace,
con controles y referencias Git fijados mientras se leen. Borrar el sidecar o perder el vínculo no degrada la petición a legacy.
Las reparaciones mantienen la base y el plan históricos y necesitan un permiso
de simulación nuevo. El límite sigue siendo un intento inicial más dos reparaciones.

`Coordinator.run` rechaza los intentos del puente. La entrada separada
`run_simulated_with_compatibility` exige el tipo exacto SimulatedCodex, valida
sus bytes y usa el adaptador CLI existente con ese ejecutable falso. No habilita
el lanzamiento real de Codex. El host Python sigue siendo confiable; sus métodos
privados no constituyen aislamiento contra código Python malicioso.

## Matriz realmente admitida

La evidencia combina pins del código integrado, modelos ejecutables y fixtures.
No equivale a una prueba de fidelidad de cualquier estrategia futura.

| Dimensión | Correspondencia admitida / bloqueo |
|---|---|
| Activos | BTCUSDT/ETHUSDT por Market; otros bloqueados |
| Mercados | spot/synthetic; perpetual bloqueado |
| Timeframe | 1h/4h/1d; sin MTF/HTF |
| Dirección | Una dirección; spot LONG_ONLY; synthetic puede SHORT_ONLY |
| Fórmulas | PRICE/SMA/ROLLING_MAX/MIN/ATR_SMA declarados, ventana/shift y parámetros congelados |
| Disponibilidad | CANDLE_CLOSE y NEXT_OPEN; nunca SAME_CLOSE |
| Warmup | Sin recortar; máximo 10000, suficiente para ventana, shift y TR previo |
| NaN/gaps | BLOCK_ENTRY y REJECT_DISCONTINUITIES |
| Stops/target | ATR aritmético sin shift; múltiplo; R/R sin trailing; time-stop conservado |
| Sizing | stop_risk, una posición y límites de entrada, no garantía de exposición futura |
| Costes | BASE/ADVERSE exactos; porcentajes; ambos lados y slippage + medio spread |
| Fills | Código fijado: stop-gap al open, target-gap al target, stop primero intrabar |
| Filtros | Sintéticos fijados: quantity_step/min_quantity/min_notional y floor |
| Capital | RESET_PER_SEGMENT y capital explícito; sin concatenar escenarios |
| Dataset | Parquet sintético acotado, UTC, continuidad, cobertura y OHLCV finito válido |
| Motor | Fuentes LF y contenido Git fijados; base distinta o código alterado bloquean |
| Implementación | NEW_STRATEGY propuesta; NEW_EXPERIMENT bloqueado hasta un gate de reutilización revisado |

La proyección valida Market, RiskConfig, CostsConfig y ExecutionConfig originales.
No genera un HypothesisManifest alternativo ni una orden al runner. Las reglas
de señales siguen siendo datos declarativos: el backend recibe Signals y no
interpreta esas fórmulas automáticamente.

El dataset del Diseñador inicial era texto opaco: no pasa el nuevo checker.
El caso positivo usa Parquet real de velas artificiales. Se limita a 64 KiB
comprimidos, 20000 filas, seis columnas incluyendo índice UTC y 8 MiB declarados
sin comprimir. Se comprueban precios, volumen, rangos OHLC y cobertura incluyendo
warmup. Esto no acredita un bundle lab completo, disponibilidad real ni un permiso
para ejecutar. El Executor operativo permanece fuera de la intervención.

El simulador de entrega solo implementa el fixture explícito prior-high 1h
ROLLING_MAX(high, window, shift=1), ATR_SMA(14) y los predicados declarados.
Otros diseños pueden ser compatibles para preparación y quedar bloqueados por
este simulador limitado; no existe fallback ni generación arbitraria de código.

## Recuperación

AgentJournal reserva antes de la preparación, conservando la revisión. La
intención de llamada se registra después de preparar un intento concreto.
Una interrupción demostrada antes de reservar un intento conserva RESERVED y
exige `resume_preparation=True` explícito. La recuperación revalida el mismo
input, permiso y revisión; no crea una aprobación nueva.

Si ya hay un intento, aunque no tenga PID, la recuperación no lo sustituye:
exige conciliación. PREPARED/RUNNING/UNKNOWN y las reservas activas conservan los
gates existentes. Si se alcanza INTENT o hay incertidumbre, repetir recupera el
estado sin otra llamada. Una revisión número 2 puede producir el intento real
número 1 si no existía ninguno; no hay igualdad impuesta entre ambas identidades.

Un error de confinamiento o identidad después de reservar conserva el intento
en UNKNOWN y exige conciliación; no se atribuye rollback a archivos o worktrees.
Los cierres de proceso que impiden registrar ese estado conservan la reserva
no terminal existente, que también bloquea una segunda preparación.

SQLite y archivos no forman una transacción distribuida. Las pruebas de cierre
real de proceso comprueban atomicidad del vínculo con el intento; no prometen
exactly-once de servicios externos. ReceiptBook sigue en memoria: esta extensión
no lo convierte en almacenamiento durable universal.

## Correcciones B01/B02, con revisión independiente favorable posterior

La auditoría identificó dos defectos reproducibles: la entrada pública permitía
artifacts fuera de la raíz marcada y un cambio de HEAD podía validar una base
y preparar otra. Se conservan las reproducciones anteriores y posteriores
fuera del checkout; no se sustituyen por afirmaciones de seguridad.

compatibility_boundary.py reutiliza las primitivas NTFS existentes. Valida rutas
canónicas, bloquea escapes y reparse points, mantiene handles sin compartir
escritura/borrado y crea directorios nuevos sin seguir enlaces. No cambia ACL.
Git recibe un directorio vacío cuya identidad ya está fijada antes del checkout.
La pequeña extensión opcional de workspaces.create_workspace permite ese paso;
el camino legacy no usa la guarda y conserva su comportamiento anterior.

La base capturada se compara con facts.target_base antes de reservar. Una nueva
lectura de HEAD solo corrobora esa vinculación inmutable. Antes del scaffold se
verifican el commit real del workspace y los archivos acreditados. Los inputs
comprometidos se mantienen abiertos sin compartir escritura; los tres archivos
nuevos de entrega permanecen fuera de esas protecciones para el simulador.
En la relectura se fijan controles, HEAD y su referencia simbólica, no solo el
archivo HEAD. Una referencia simbólica sin archivo ordinario accesible bloquea:
no se crea un fallback para refs empaquetadas ni un permiso nuevo.

La suite nueva test_boundary_corrections.py cubre entrada directa, rutas
hermanas y ambiguas, metadatos de enlaces, sustituciones de directorios con
handles reales, errores pre/post reserva, cambios de base durante admisión y
checkout, reparaciones, relectura, reinicio UNKNOWN y preparación válida.
Los casos simulados de symlink/junction/reparse no resuelven los cuatro ensayos
nativos pendientes; las comprobaciones reales de rename/sharing se distinguen.

Se repite el conjunto de 709 pruebas de referencia (52 del puente/C09, 632 de
componentes anteriores y 25 legacy), los 12 adversariales temporales disponibles
y el diagnóstico original. Cierre local: 709 de referencia y 32 nuevas aprobadas
(741 permanentes distintas), más 12 adversariales temporales y un diagnóstico:
754 casos distintos aprobados en la aceptación final, sin duplicar repeticiones.
Antes de corregir, A01 y A02 fallaban; después pasan. Los XML, inventario y diffs
se entregan fuera del checkout, separando reproducción previa, resultados finales,
deseleccionadas y no ejecutadas. No se reanuda globalmente C01–C17.
Las 16 adversariales temporales antiguas de 5.9B.3 no se cuentan como suite nueva.

## Límites y siguiente gate

- Correspondencia para preparación, no certificación científica del código futuro.
- Host/SQLite confiables; hashes no autentican al operador.
- La entrada del puente bloquea fuera de Windows NTFS o sin handles suficientes.
  La preparación legacy conserva sus límites de plataforma previos.
- El host/volumen deben permitir mantener las referencias ordinarias y los inputs
  fijados; no se rebajan protecciones para tolerar una herramienta concurrente.
- Riesgos heredados de servicios/fases posteriores quedan fuera de este cierre;
  no se cambian ACL ni se certifica el resto del circuito.
- Conservadurismo ante cambios de checkpoint: requieren revisión nueva, sin recaptura silenciosa.
- No hay recuperación automática de reservas inciertas ni transacción distribuida.
- El destino operativo, los datos reales, la revisión de reutilización y C01–C17
  completos quedan pendientes de encargos independientes.
- Sin APIs, backtests, Telegram, OKX, scheduling, descarga, publicación ni presupuestos reales.

Revisar independientemente este puente antes de reanudar el resto de 5.9B.4.

## Selección de evidencia D4-M02 — corrección local posterior

La auditoría global D4-A detectó que la fábrica de proyección exigía un único
registro agent_compatibility por request_id. Esa condición bloqueaba una fuente
válida al añadir otra admisión técnica, aunque no existiese otro intento.

La fábrica resuelve ahora executions.attempt_id y el vínculo exacto de
agent_compatibility_attempts. Comprueba fila real SUCCEEDED, tarea, base, revisión
del registro/operación, revisión del diseño, input y resultado inmutables, permiso
y binding, manifiesto original y fingerprint. También contrasta el request_id
de la fila de compatibilidad con su contenido. No usa orden de consulta, primera
admisión, última ni revisión máxima. Ausencia o contradicción bloquea.

La verificación completa de ImplementationRequest, workspace y recibos se sigue
realizando por los resolvers existentes durante verify_execution, con B01/B02.
La clave primaria del vínculo impide dos asociaciones para un mismo intento;
se conserva además la comprobación de cardinalidad. No se altera Store v7,
ProtocolCompatibility 1.0, HypothesisManifest o la máquina de autorizaciones.

La revisión técnica y el número de intento son identidades distintas: una admisión
revision=2 puede producir el primer intento real. Una reparación requiere otro
permiso, mantiene el intento fallido y usa el puente realmente ligado al intento
SUCCEEDED. Las admisiones no usadas permanecen registradas, sin invalidar por sí
solas la fuente acreditada ni consumir otro permiso, reserva o llamada.

Las nuevas pruebas usan Codex falso y construcción explícita de evidencia técnica
sintética sellada. El Auditor determinista y la fábrica verifican realmente esa
evidencia; el Validador falso devuelve NEEDS_REVIEW/NO_DECISION/demo_authorized=false.
No se ejecuta un backtest. El SHA del veredicto se conserva durante recapturas y replay.

Los negativos de corrupción actúan solo sobre SQLite/archivos desechables, restauran
los triggers y asociaciones, y nunca sustituyen un verificador por aceptación
simulada. Las pruebas de identidad científica, permiso, base, sello y UNKNOWN
siguen bloqueando. La huella del código del verificador identifica esta corrección;
no se reescriben bundles antiguos ni se abre otra operación por cambiar representación.
Pendiente nueva revisión independiente de D4-M01/D4-M02; no aprobación global.
