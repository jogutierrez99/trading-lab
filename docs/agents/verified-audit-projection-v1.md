# Frontera de evidencia verificada — 5.9B.4C-E2 / E3-FIX

Implementación local, exclusivamente simulada. F01/F02 recibieron revisión
independiente favorable E3-R; el cierre global del Coordinador se verifica aparte.
No supone aceptación global C01–C17 ni integración de 5.9B.4C. El expediente
original permanece científicamente bloqueado: declara UNOBSERVED_DECLARED y el
catálogo sintético declara CONSUMED. No se altera ninguno para admitirlo.

## Dos niveles y frontera de confianza

`AgentCoordinator.verified_audit_projection(request_id)` llama exclusivamente a
la fábrica determinista del host. Exige operaciones BACKTEST y AUDIT_PRIMARY
completas, implementación registrada y sellada, manifiesto diseñado y puente
acreditado. Reutiliza los verificadores existentes; no ejecuta un runner ni crea
una auditoría nueva. El host Python, SQLite y el origen de sus registros son
confiables. Un hash acredita correspondencia de bytes, no autenticación de origen,
calidad científica o independencia estadística.

Nivel A conserva privadamente bytes originales, todos los documentos por clave
lógica, índice, cobertura y proyección. Antes de publicar el bundle se verifican
SHA, JSON estricto, registros de auditoría/ejecución/implementación, manifiesto,
historial congelado, configuración, anclajes, métricas originales, número de
trades, periodos, parámetros y procedencia del catálogo. No se reserializa el
veredicto para sustituir su identidad. La comprobación de la fuente registrada
no constituye una segunda auditoría de causalidad del código o de rentabilidad.

Nivel B transmite solamente la proyección, contexto auditor y obligaciones
consultivas. No contiene localizadores resolubles, archivos, SQL, recibos íntegros
ni objetos de Store. `public_data(value) == value` es obligatorio: si la política
de privacidad eliminaría información material, se bloquea. No se usa el filtrado
como transformación científica silenciosa.

## Contratos e identidades

Los modelos ejecutables están en
[verified_audit_models.py](../../src/trading_lab_agents/verified_audit_models.py).
Todos prohíben campos adicionales y coerción, usan versiones exactas y valores
finitos. El parser rechaza claves duplicadas y profundidad excesiva.

`VerifiedAuditProjection` contiene `projection_id`, `content_sha256` y `body`.
La identidad es `projection.` más SHA-256 del JSON canónico del body completo;
el digest no forma parte de su propio dominio.

Campos obligatorios de `body`:

| Campos | Significado |
|---|---|
| namespace, schema_version, contract_kind | TLAgents, 1.0, VerifiedAuditProjection |
| request_id, audit_id, run_id, experiment_id, candidate_id | Identidades exactas contrastadas con el host |
| original_verdict_sha256 | SHA de los bytes originales, sin normalizarlos |
| evidence_index_sha256, evidence_reference_count | Compromiso y número completo de referencias lógicas |
| verifier_version, transformation_version, verifier_code_sha256 | Versiones de reglas 1.1 y código efectivo de verificación/transformación |
| checkpoint, catalogue_graph_sha256 | Captura coherente y grafo exacto contrastado |
| primary | Historial, identidad del manifiesto, pins de dominios distintos, gates y limitaciones |
| cases, comparison | Todos los casos del grafo y comparación determinista; sin ganador inferido |
| source_details | Hallazgos de gates, clasificaciones, resumen, consumo y límites de la auditoría original |
| direct_document_anchors | Anclajes individuales de receipt, configuración y resultados |
| coverage_sha256, coverage_count | Compromiso del inventario privado de cobertura |
| conflicts | Lista explícita; esta versión solo emite capacidad si no hay contradicción bloqueante |
| review_state | HOST_SIMULATION_REVIEW_ONLY_NO_ECONOMIC_AUTHORITY |

Las secciones de datos JSON anidados proceden exclusivamente de la fábrica y sus
reglas cerradas; validar un JSON con el modelo público **no** acredita esas secciones.
`HostVerifiedAuditProjection` es otro tipo exacto e inmutable, emitido por la fábrica
después de la verificación, no una subclase ni una suplantación de PreparedAudit.
Su constructor exige una capacidad interna; no ofrece aislamiento frente a Python
malicioso con acceso al proceso confiable.

El índice privado usa dominio `TLAgents.AuditEvidenceIndex/1.0`, SHA original y
entradas ordenadas por clave lógica: `reference_key`, `document_sha256`,
`byte_length`. Claves únicas; alias de un mismo archivo/bytes conservan todas sus
entradas. No se confunde deduplicación de bytes con supresión de referencias.

## Cobertura y transformaciones

El bundle registra campos originales mediante segmentos JSON tipados, regla,
SHA del valor original y disposición EXPLICIT, TYPED_TRANSFORM, CONTAINER o
PRIVATE_COMMITTED. Los contenedores no afirman exposición completa de sus hijos;
los campos privados exigen justificación. No son rutas
de archivos. Los documentos auxiliares completos siguen cubiertos por el índice.
El digest de FieldOrigin corresponde al valor JSON canónico del campo; el del
texto semántico normalizado corresponde a sus bytes UTF-8 originales. Son dominios
documentados diferentes. El identificador privado de implementación se representa
por un compromiso de dominio explícito, sin transmitir el localizador operativo.
Se rechazan claves de observaciones sin regla conocida. Se preservan todos los
casos; no se seleccionan resultados favorables ni se recalculan métricas.

La única decodificación semántica admitida es el sobre exacto
TLAgents.semantic/1.0 del Diseñador en robustness_plan. `declared` se valida con
Evaluation; los datos científicos se contrastan con escenarios de la
StrategySpecification y los pins de capacidades/protocolo/dataset del puente.
El valor normalizado lleva TLAgents.semantic-value/1.0 y SHA del texto original.
Formatos desconocidos se bloquean. No se aplica desescapado genérico ni regex.

Los nombres api_input_tokens/api_output_tokens del consumo primario se representan
como api_input_units/api_output_units, conservando segmentos originales y valores;
no son tokens o facturación de una llamada nueva. `source` en clasificaciones se
proyecta como origin_reference_key. Estas transformaciones no autorizan acciones.
Los metadatos científicos de cada caso se transmiten íntegros como
experimental_conditions mediante NATIVE_CONDITIONS_NAME_MAPPING; el segmento
original metadata y el hash de su valor quedan en la cobertura privada. Se
conserva la guarda que excluye metadatos arbitrarios de las entradas legacy.

NO_DECISION, CONSUMED, RESET_PER_SEGMENT, escenarios alternativos, null/ausencia,
multiplicidad, selección retrospectiva y falta de significación conservan sus
obligaciones. La política común M01/M02/multifuente sigue vigente; los hallazgos
de gates B/C/D también son advertencias obligatorias. Más de veinte obligaciones,
texto no representable o contexto excesivo bloquean antes del proveedor.

## Entrada explícita e idempotencia

`QuantValidator.run_verified_projection(raw_request, sources=(capability,))`
revalida bundle, fuente original, código, checkpoint y grafo; reutiliza el contexto
auditor, política común, ValidationAssessment, ModelReview, ReceiptBook y la
frontera L01 de observación. La entrada legacy `run(...PreparedAudit...)` conserva
sus tipos y límites; no se intenta esta vía automáticamente al fallar aquella.

El host coordinado usa `verified_validation_inputs` y
`validate_verified_projection`, con permiso AUDIT externo ligado a la entrada
congelada. Se verifican gates, privacidad y tamaño antes de reservar presupuesto.
El contexto se comprueba de nuevo antes de invocar. Se conserva la misma clave
AUDIT/validator de expediente; otra representación o checkpoint no crea otra
investigación ni reutiliza un permiso consumido. Los quotes sintéticos son parte
de la identidad: no se sustituyen en un reintento.

El bundle se publica bajo verified-audits en el SimulationWorkspace y su digest
se registra en agent_events, sin nuevas tablas ni otro ledger. La publicación de
archivos y el commit SQLite no forman una transacción distribuida: un archivo
huérfano debe coincidir exactamente antes de continuar. Un bundle registrado
ausente/alterado no se regenera silenciosamente. La reapertura revalida originales;
el diario, no ReceiptBook, conserva los estados operativos. RESERVED/INTENT/UNKNOWN
exigen conciliación y nunca causan reenvío automático ni coste cero supuesto.

## Límites y entorno

| Recurso privado | Máximo V1 |
|---|---:|
| Veredicto original | 1 MiB |
| Referencias lógicas | 1000 |
| Documento | 2 MiB |
| Suma lógica de documentos, incluidos alias | 16 MiB |
| Profundidad JSON | 24 |

Los límites solo pueden reducirse mediante VerificationLimits. Se mantienen
40 casos, 50 referencias visibles, 20 obligaciones, 64 KiB de contexto y 32 KiB
de salida consultiva. No son límites de tokens. Puede bloquearse un estudio denso
legítimo; no hay partición ni aumento automático.
El verificador limita también sus aperturas a 1024 archivos y 2048 directorios.
Las métricas de consultas distinguen las tres consultas de cada verificación
privada de las tres del contexto común; las recapturas de solo lectura consumen
CPU/IO, nunca invocaciones pagadas. No se acredita optimización del SQL interno.

Solo Windows NTFS local confiable: reutiliza aperturas nativas sin reparse y
handles sin compartir escritura/borrado de archivos capturados. Los directorios
originales se leen sin crear anclas; la publicación privada protege su destino.
Falta de garantías nativas bloquea, sin fallback POSIX permisivo. No se modifican
ACL. Las cuatro pruebas nativas pendientes no se convierten en aprobaciones.

Los XML, mediciones, inventario SHA/blobs, esquemas y diffs de aceptación se
entregan fuera del checkout. E01–E32 usan únicamente fixtures sintéticos; el
fixture original se conserva como negativo. Quedan fuera proveedores reales,
persistencia remota exactamente una vez, auditoría económica nueva, trading,
integración global C01–C17 y fases 5.9C/6.0A/6.0B.

## Correcciones localizadas E3-F01/F02

La forma pública VerifiedAuditProjection/1.0 conserva su identidad de contrato;
las reglas audit-verifier y audit-projection pasan a 1.1. Una capacidad emitida
por código anterior no se readmite mediante una reinterpretación silenciosa.
Cambiar la representación no habilita otra operación AUDIT ni otro permiso.

### Declaraciones materiales y cobertura anidada

`TLAgents.audit-materials/1.0` representa cada declaración mediante tipo,
disponibilidad VALUE/NULL/ABSENT, valor exacto, ordinal, segmentos JSON de origen,
identidades audit/run/experiment, referencia y SHA original del veredicto. Para un
valor presente, original_value_sha256 compromete su JSON canónico; ABSENT no
inventa un valor ni un digest. NULL conserva el digest del null explícito.

DatasetIdentity.provenance_note llega íntegro a esa representación. No se infiere
un estado científico buscando palabras en la nota. Su contenido sigue siendo una
declaración de la fuente, sin elevar acreditación ni convertirse en instrucción.
Las rutas y provenance_files permanecen privados con justificación; sus bytes e
identidades siguen verificados mediante el índice completo.

RunnerPlan utiliza un esquema cerrado de simulación: synthetic_fixture=true,
no_calculation=true y material_limitations opcional, null o lista de hasta veinte
textos. Cada aparición conserva orden y multiplicidad, incluso textos repetidos.
Una estructura anidada nueva, campos desconocidos, tipos incompatibles o un plan
no reconocido producen PROJECTION_RUNNER_PLAN_UNSUPPORTED. Esta admisión no
certifica capacidades de otros runners. No hay saneamiento ni desescapado textual.

La cobertura marca dataset_identity y runner_plan como CONTAINER; cada campo
reconocido tiene una regla hija explícita, privada justificada o una transformación
tipada con destino. Una raíz conocida no basta para declarar su contenido EXPLICIT.
Un dato privado o excesivo que no pueda transmitirse fielmente bloquea antes de
invocar: PROJECTION_PRIVATE_MATERIAL o un diagnóstico de límite, sin truncamiento.

Las declaraciones ordenadas se integran, con su procedencia, en el testigo ya
obligatorio del gate B. Se conserva su hallazgo previo y todas las demás
obligaciones. La política común exige el testigo completo en la evaluación; omitir
o reescribir la declaración produce LIMITATION_DROPPED_OR_INVENTED. Agrupar
los datos de una misma fuente no elimina apariciones ni relaja el límite: siguen
vigentes veinte obligaciones, 4000 caracteres por obligación, 64 KiB de contexto
y 32 KiB de respuesta. Una obligación número veintiuno bloquea antes del proveedor.
Estos controles verifican conservación estructural, no comprensión de un LLM real.

### Recuperación con fuente no disponible

La revalidación normaliza únicamente fallos previstos de lectura/identidad mediante
VerifiedEvidenceDiagnostic/1.0: fase PRIVATE_BUNDLE u ORIGINAL_SOURCES, condición
UNAVAILABLE o CHANGED, identidades originales y acción REVIEW_REQUIRED_NO_RESEND.
Los códigos distinguen ORIGINAL_SOURCE_UNAVAILABLE, PRIVATE_BUNDLE_UNAVAILABLE
y PRIVATE_BUNDLE_CHANGED. No se incluyen localizadores privados en el diagnóstico.
Errores de programación no se convierten indiscriminadamente en fallos de lectura.

Un replay devuelve un diagnóstico separado de bloqueo y conserva el recibo y
resultado previo: no sustituye COMPLETE, INTENT o UNKNOWN por otro éxito, ni
regenera un bundle. Se añade el evento REVALIDATION_BLOCKED al historial existente;
la respuesta señala prior_status, prior_result_sha256 y new_invocation=false.
En la ruta coordinada se comprueban los inputs, quote y permiso originales antes
de aceptar el replay de una operación registrada. No hay nueva reserva ni llamada.
UNKNOWN conserva su contabilidad y exige conciliación. Si se restituye exactamente
la fuente desechable, el resultado previo puede recuperarse tras revalidación.

Esta versión exige revalidar los originales incluso con bundle íntegro; la copia
privada no basta por sí sola para el replay. Su pérdida bloquea con diagnóstico.
ReceiptBook continúa limitado a memoria; el diario conserva el estado persistido,
sin garantía distribuida de exactamente una vez. C01–C17 globales y 5.9B.4C siguen
sin aceptación, y estas correcciones recibieron revisión independiente favorable E3-R.
