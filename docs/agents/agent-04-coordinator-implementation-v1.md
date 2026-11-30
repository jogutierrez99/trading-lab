# Coordinador Multiagente V1 — cierre local 5.9B.4C

Implementación exclusivamente simulada, verificada localmente el 24/11/2026
y preparada para auditoría independiente. No publicada ni
integrada. Base `69ffc24588699f9b736d3eb315ee3e1c0c252c75`, rama
`codex/multiagent-coordinator-v1`. La revisión global posterior es 5.9B.4D.
No activa 5.9C, los Flujos 1/2, proveedores, backtests, Telegram o trading.

## Arquitectura realmente utilizada

El controlador determinista extiende trading_lab_orchestration y reutiliza
Store v7, Coordinator, ImplementationRequest/ModelDelivery, Auditor, Budget,
Outbox y las primitivas de locking existentes. No hay otro motor, servidor,
scheduler, ledger por agente ni asesor IA activo.

| Componente | Responsabilidad |
|---|---|
| agent_store | Admisión estable, permisos externos de simulación, intenciones, resultados y eventos |
| agent_coordinator | Contratos, handoffs, revisiones, controles de contexto, presupuesto y recuperación |
| agent_context | Consultas coordinator con checkpoint común y recapturas limitadas de lectura |
| agent_effects | Puente explícito a implementación falsa y preview de Outbox, sin transporte |
| agent_evidence | Admisión de ejecución sintética sellada y auditoría determinista real |
| agent_evidence_projection | Verificación privada completa y proyección auditada |
| agent_budget | Guards sobre el ledger canónico existente dentro del workspace desechable |
| agent_receipts | Rehidratación explícita de recibos persistidos, sin volver a invocar al agente |

Los perfiles researcher/designer/auditor usan CatalogReader y sus allowlists.
El proveedor recibe bytes saneados, tools=[] y ningún Store, resolver privado,
credencial, SQL o permiso. Los proveedores son exclusivamente falsos.

## Recorrido y autorización

1. admit conserva origen, bytes, versiones, fuentes e identidad de solicitud.
2. research consulta antecedentes por researcher, valida ResearchHypothesis y
   guarda respuesta/recibo. NO_HYPOTHESIS y NEEDS_REVIEW no autorizan diseño.
3. Una revisión externa SIMULATED_ONLY vincula candidato, hipótesis, recibo y
   capacidades. design reutiliza DesignReviewHost y StrategySpecification.
4. El [puente aprobado](protocol-compatibility-v1.md) conserva manifiesto y
   fingerprint originales. El permiso IMPLEMENTATION es independiente; nunca
   se acepta un alias global de protocolo ni una autorización autodeclarada.
5. SimulatedCodex genera exclusivamente el fixture técnico admitido en un
   repositorio/workspace desechable. Coordinator comprueba entrega, checks,
   recibo y presupuesto inicial más dos reparaciones. No hay Codex real anidado.
6. accept_execution resuelve una ejecución artificial ya construida y sellada.
   Reutiliza Executor._load y resolve_implementation; no llama a su runner.
   La inserción de ese registro y sus métricas pertenece a la construcción
   explícita del fixture, antes de admitirlo; no se fuerza un éxito del diario.
7. audit_primary invoca realmente Auditor en DETERMINISTIC_ONLY. Preserva
   AuditVerdict, métricas, denominadores, referencias y SHA originales.
8. La [frontera verificada](verified-audit-projection-v1.md), revisada en E3-R,
   produce una capacidad del host y el contexto limitado. El Validador utiliza
   run_verified_projection, política común y ValidationAssessment 1.0.
9. La facturación sintética se concilia con referencias independientes y el
   mismo ledger; el estado UNKNOWN no se supone coste cero.
10. Un permiso NOTICE específico permite Outbox.preview. El resultado es DRAFT,
    sent=false, attempts=0 y message_id=null; NOTICE_PREPARED no significa SENT.
11. close solo registra el cierre supervisado permitido cuando evidencia,
    facturación, operaciones y borrador cumplen sus gates. No concede permisos.

No se genera una orden automática al terminar una etapa: cada acción protegida
requiere una autorización externa con binding exacto. Las decisiones de Python
son WAIT_FOR_OPERATOR, PREPARE_HANDOFF, BLOCK, RECONCILE o CLOSE. No hay
RUN/SEND/GRANT/APPROVE/TRADE del modelo ni reutilización de permisos del Issue #3.

## Continuidad Auditor → Validador → borrador/cierre

El antiguo fixture se bloqueó por AUDIT_INPUT_LIMIT en PreparedAudit. Se conserva
como negativo: UNOBSERVED_DECLARED contradice CONSUMED en su catálogo. No se
recorta, reescribe ni convierte en positivo.

El recorrido positivo usa el fixture independiente y coherente de E2/F01/F02.
No ejecuta un backtest: sus resultados son artificiales y se identifican como tales.
El Auditor verifica artefactos reales de ese fixture. El dictamen económico sigue
NO_DECISION; la evaluación consultiva no crea SOURCE_AUDITED ni demo_authorized.

recheck_validation es una relectura del host previa a borrador, conciliación del
borrador y cierre. Reconoce la forma cerrada de los inputs ya persistidos: la vía
VerifiedAuditProjection exige frozen_context_sha256 y el marcador de bundle
registrado. Reabre/revalida íntegramente esa misma fuente, compara snapshots,
contexto congelado, identidades y fingerprint de la evaluación. No crea otro slot,
no invoca al proveedor y no publica un bundle sin registro previo.

La vía PreparedAudit pequeña se conserva separadamente. No hay fallback entre
rutas ante errores: cada una debe corresponder a su admisión ya registrada.
AuditVerdict, PreparedAudit, QuantValidator.run, ModelReview, HypothesisManifest y
sus fingerprints no se modifican para completar este recorrido.

La fábrica y reglas audit-verifier/1.1 y audit-projection/1.1 se conservan.
M01/multifuente, M02, L01 y F01/F02 siguen vigentes: declaraciones materiales y
procedencia obligatorias, formatos anidados cerrados, límites sin truncamiento,
revalidación con diagnóstico y preservación del resultado previo.

## Persistencia y estados

SimulationWorkspace.create exige un directorio nuevo exclusivo. Reabrir comprueba
identidad, esquema y paths, sin inicializar/migrar una base existente. La extensión
TLAgents.coordination/1.1 usa la SQLite del coordinador, sobre user_version=7:
agent_requests, agent_permissions, agent_operations, agent_events y referencias
de compatibilidad. No hay cambios de esquema en este cierre.

Las operaciones tienen clave estable de expediente/etapa/revisión y estados
RESERVED → INTENT → COMPLETE/BLOCKED/UNKNOWN. AUDIT_PRIMARY es una subetapa
interna, proyectada como AUDIT. CLOSED es una decisión persistida; no un nuevo
estado científico del catálogo. La revisión del diseño no depende del intento.

La transacción local sella input, contexto, resultado, recibo y evento. Una caída
durante commit no deja un COMPLETE parcial. Una reserva o intención incierta
se inspecciona y requiere conciliación externa; nunca se vuelve a ejecutar para
averiguar el resultado. No se atribuye atomicidad distribuida a SQLite separadas,
Git, archivos, proveedor o transporte. ReceiptBook sigue siendo solo memoria;
el diario puede rehidratar sus bytes, no convertirlo en persistencia remota.

| Incertidumbre | Recuperación permitida |
|---|---|
| RESEARCH/DESIGN/AUDIT sin resultado acreditado | Inspección/conciliación o abandono explícito; no reenvío |
| BACKTEST reservado/INTENT con sello ya existente | reconcile_execution verifica la evidencia original; no lanza otro ejecutor |
| AUDIT_PRIMARY incierto | reconcile_primary verifica una auditoría existente; no crea otra |
| BILLING tras liquidar pero antes del commit | reconcile_billing_receipt comprueba filas SETTLED y los mismos proofs |
| NOTICE sin borrador acreditado | Bloqueo/revisión; no se inventa ni se reenvía un mensaje |
| NOTICE con DRAFT íntegro ya existente | reconcile_notice recupera solo ese borrador con permiso independiente |
| Outbox SENDING/UNKNOWN | Mantener incertidumbre, bloquear cierre y nunca cambiar destinatario ni duplicar aviso |
| Fuente/bundle ausente o alterado | Diagnóstico/bloqueo; conservar resultado, recibo y cargos anteriores |

## Presupuesto simulado

Se reutiliza Budget canónico bajo el workspace temporal, con máximo global
2000 céntimos por mes UTC; margen preventivo de 400 (admisión ordinaria 1600),
5 por quote, 15 reservados por investigación y tres llamadas entre todos los roles.
Cambiar de rol, revisión, reinicio o mes no reinicia esos límites. Un RESERVED o
UNKNOWN de cualquier propósito/mes bloquea nuevas llamadas.

El fixture completo registra una llamada de investigación, una de diseño y una
de validación, cada una con reserva sintética de 5 céntimos. Entre etapas hay
revisión/conciliación independiente de la factura artificial; el cierre de BILLING
atribuye todas las filas. Las cuotas de Codex y API permanecen separadas. Estos
números no son precios reales, no certifican viabilidad económica y no actualizan
perfiles caducados, credenciales ni saldos operativos.

## Contextos, seguridad y estabilidad

Los contextos compuestos requieren checkpoint común, hasta dos recapturas completas
adicionales de lectura y límites de páginas/consultas/bytes. Un cambio no vuelve a
reservar una operación ni sustituye una revisión previa. Se conservan los dominios
separados de manifiesto, configuración, dataset y ejecución.

B01/B02 conservan sus bytes y guardas: confinamiento NTFS, código/base inmutables,
permisos, intentos y UNKNOWN. No se añaden accesos permisivos ni cambios de ACL.
Falta de garantías nativas bloquea. La confianza se limita al host Python/SQLite
y Windows NTFS local; no es aislamiento frente a un host malicioso.

R-LOW-01 permanece abierto: public_data puede redactar un cursor HMAC válido.
No se corrige el catálogo ni se relajan filtros. La prueba permanente específica
muestra bloqueo de la vía paginada y ausencia de operaciones/reservas. El recorrido
positivo registra 124 consultas, cero continuaciones con cursor y 42 cursores
devueltos únicamente por sondas de checkpoint designer de una página. Esas sondas
no consumen sus cursores; no acreditan intake paginado continuado. No hay retries
o cursores inventados.
Debe revisarse separadamente antes de depender de intake paginado continuado.

La auditoría previa observó un INVALID_CURSOR y dos errores de fixture en el gate
de proceso detenido. No se asume una causa OS concreta ni se borran esos resultados.
Las nuevas ejecuciones conservan observaciones delegadas de los probes nativos,
redacciones de cursor, orden, filas y recibos. Las observaciones no sustituyen
verificadores ni cambian sus resultados. Los XML e informes externos separan cada
fallo, repetición y resultado de estabilidad de la aceptación por identificador.

## Aceptación y límites pendientes

La [matriz C01–C17](coordinator-acceptance-v1.md) vincula cada criterio a pruebas,
estado persistido, garantías y limitaciones. La aceptación completa se registra
solo después de ejecutar la selección actual, sin sumar identificadores repetidos.
Los inventarios de tamaños/SHA/blobs y diffs se entregan fuera del checkout.

Resultado: 926 identificadores permanentes distintos con PASS final: 812 de la
selección base, 89 de proyección E2/F01/F02 y 25 de finalización (20 nuevos y cinco
downstream existentes). Las primeras ejecuciones de pruebas nuevas detectaron
aserciones incorrectas de identidad/paginación y una dependencia de fixture no
declarada; se corrigieron las pruebas y se verificaron esos mismos IDs. Los XML
iniciales se conservan y no se presentan como una única ejecución limpia.

El E2E positivo conserva 344 referencias, 156553 bytes del veredicto, 2447575 bytes
de documentos y una proyección de 20968 bytes. Termina con ocho operaciones
COMPLETE, tres reservas de 5 céntimos conciliadas a 9 céntimos sintéticos totales,
un único DRAFT y decisión CLOSE. Reabrir/repetir no crea efectos, eventos ni cargos.
Los tres IDs inestables comunicados por E3-R pasaron en la selección y en una
ejecución adicional con workspaces nuevos; los probes observados no devolvieron
UNKNOWN. Es una reproducción acotada, no prueba de ausencia universal de carreras.

Cuatro pruebas nativas de enlaces siguen NOT RUN sin elevar privilegios. Las 56
históricas fuera de selección, el fallo SMA comunicado y los dos incumplimientos
globales de formato ajenos al alcance no se convierten en PASS ni se corrigen aquí.
Los proveedores reales, Telegram real, backtesting real, scheduling, trading,
Flujos 1/2 completos y fases 5.9C/6.0A/6.0B/7.0/8.0 permanecen fuera de alcance.
