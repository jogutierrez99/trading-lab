# Investigador — adaptador OpenAI Responses V1, 5.9C-A

Entrega local para revisión sobre `f59eaf14e49403c47376fc954272662f4ccf0336`,
Coordinador integrado mediante PR #13. No activa IA ni autoriza consumo. La rama
de desarrollo es `codex/researcher-openai-adapter-v1`, en un clon independiente;
el checkout histórico de auditoría y los cambios anteriores se preservan.

## Frontera implementada

`openai_researcher.py` codifica Requests de Responses y valida su envelope antes
de entregar ResearchHypothesis al Investigador existente. Reutiliza ResearchRequest,
ResearchHypothesis, CatalogContext, validate_proposal, ReceiptBook y las instrucciones
TLAgents.researcher/1.0. No altera HypothesisManifest/fingerprint ni contratos científicos.
No contiene SDK, conexión, descubrimiento de credenciales o fallback real.

`OpenAIResearchConfig` es estricta y congelada: modelo y revisión explícitos, timeout
de 1–60 segundos y salida de 128–4096 unidades de salida. No hay modelo por defecto.
Se registra tanto el modelo configurado como el devuelto; se exige coincidencia exacta.
La etiqueta model_revision es información del host, no una certificación del proveedor.
El piloto deberá seleccionar un identificador/snapshot verificado, no asumir que un
alias mantiene pesos o precio. Los nombres usados en tests son exclusivamente fixtures.

`mode=OFFLINE` es el único valor admitido. `from_environment` recibe un mapping explícito
y solo consulta TL_RESEARCH_OPENAI_MODEL, TL_RESEARCH_OPENAI_REVISION,
TL_RESEARCH_OPENAI_TIMEOUT, TL_RESEARCH_OPENAI_OUTPUT_TOKENS y TL_RESEARCH_OPENAI_MODE.
No lee .env, no importa un SDK ni valida credenciales mediante una llamada.
Un valor REAL se rechaza, no convierte un booleano en permiso.

El transporte admitido por `OpenAIResearcherProvider` es exactamente
OfflineResponsesTransport; no admite subclases, callables arbitrarios o transporte
HTTP. La interfaz ResponsesTransport documenta la dependencia futura, no concede
autoridad por cumplir un Protocol. FakeProvider sigue disponible y su ruta anterior
conserva sus entradas y recibos. QuantResearcher añade explícitamente el adaptador
offline concreto; los objetos arbitrarios continúan rechazados.

## HTTP implementado y deshabilitado en la integración

`openai_http.py` implementa un único POST acotado a api.openai.com/v1/responses,
con timeout, límite de lectura, cierre en finally, diagnóstico fijo de fallos y sin
redirecciones ni reintentos. Requiere SecretStr y una fábrica de conexión inyectada;
no existe fábrica de red por defecto. Las pruebas solo suministran conexiones en memoria.

Este transporte NO puede pasarse al Investigador o Coordinador en 5.9C-A. La vía
integrada lo rechaza antes de cualquier invocación. Un futuro host revisado tendrá
que acreditar permiso API real y presupuesto canónico antes de admitirlo. Un proceso
Python malicioso que llama directamente a primitivas HTTP ya está fuera del modelo
de host confiable; esta biblioteca no pretende aislar al operador de su propio proceso.

## Credenciales y privacidad

`credentials_from_environment(mapping)` solo resuelve OPENAI_API_KEY si el host lo
invoca expresamente; devuelve SecretStr y rechaza valores vacíos o con whitespace.
Las pruebas pasan únicamente claves sintéticas. La configuración offline no llama al
resolver y funciona sin clave. No se copian variables de entorno completas al contexto.
Las claves no participan en fingerprints, recibos, logs, mensajes o informes.

Las identidades de modelo se contrastan con public_data. Los controles numéricos de
transporte permanecen tipados fuera del contexto científico; no se debilita el filtro
de catálogo para admitir una clave que contenga la palabra token. Las credenciales
conocidas no pueden aparecer en packet o respuesta. La proyección de privacidad y la
validación científica común se ejecutan antes de devolver/persistir la propuesta.
La redacción por patrones no demuestra detectar todos los secretos semánticos.

## Solicitud y respuesta

La petición usa instrucciones fijas del host, input científico como datos no confiables,
tools=[], store=false, stream=false, truncation=disabled, service_tier=default y
text.format json_schema strict. No hay funciones o herramientas que ejecutar.
La transformación del esquema conserva estructura cerrada, required y uniones null;
las restricciones de tamaños/valores siguen siendo obligatorias en la validación local
original. No se cambia el contrato histórico para adaptarlo a JSON Schema remoto.

Se contrastó el formato con la documentación primaria de
[Responses](https://developers.openai.com/api/reference/resources/responses/methods/create)
y [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=responses).
Esta lectura documental no es una llamada al endpoint de modelos ni una certificación
de disponibilidad, costes o compatibilidad de un modelo elegido.

Límites: contexto 64 KiB, wire 128 KiB, envelope 64 KiB y propuesta 32 KiB. Excesos,
JSON inválido/duplicado/no finito, respuesta incompleta, modelo/tier distintos, refusal,
tool call, campos faltantes o consumo mal tipado bloquean. No se trunca ni reconstruye
una salida aceptable. La primera versión admite una sola respuesta textual assistant;
otros formatos de output requieren revisión, no se ignoran por analogía.

Usage null permanece desconocido, no cero. Los recuentos de consumo declarados por
el proveedor se separan de la factura independiente y nunca se convierten por sí
solos en un cargo SETTLED. En tests, usage se etiqueta OFFLINE_FIXTURE_NOT_REAL_BILLING.
La metadata acotada conserva versión, configuración, modelo, ID y SHA del envelope.

HTTP 401/403/429/5xx tiene códigos fijos; los cuerpos de error no llegan a logs.
Timeout/interrupción conservan incertidumbre y nunca provocan reenvío. La recepción
de una respuesta inválida no demuestra gasto cero. Se distinguen contexto, intención,
invocación offline observada y resultado. El historial de ReceiptBook conserva la
observación anterior aun cuando una recuperación utilice otra instancia del adaptador.
Cada instancia del adaptador admite como máximo una intención de invocación. Otra
instancia no abre una operación nueva para el mismo expediente; el diario conserva
la identidad y exige recuperación o conciliación. Un expediente diferente requiere
su propia dependencia explícita, permiso y admisión, sin compartir una instancia usada.

## Integración con el controlador único

`AgentCoordinator.research_openai_offline` delega en research_openai.py; no crea otro
controlador, diario, estado o ledger. Usa el mismo slot request_id/RESEARCH/revision=1,
AgentJournal.permission/reserve/intent/finish, el lock existente, _run y los recibos.
Cambiar representación, instancia, permiso o modelo no proporciona otro slot.

El host verifica el permiso externo antes de capturar contexto. Prepara fuentes,
catálogo y contexto saneado con max_pages=1; congela su SHA en los inputs antes de
reservar. El Investigador vuelve a comprobar ese contexto antes del transporte;
una diferencia bloquea. Una reserva ya existente recupera sus inputs congelados;
no recaptura para reactivar una llamada. La respuesta sigue pasando validate_proposal
con identidad, mercado, fuentes, limitaciones y ausencia de acreditación inventada.

Los resultados y recibos persistidos son estables; inspect genera una observación de
decisión con timestamp/decision_id nuevos. Eso no crea otra operación o autorización.
ReceiptBook sigue limitado a memoria; la recuperación durable pertenece al diario
existente. INTENT/UNKNOWN no se repiten. No se declara exactamente una vez remoto.

## Corrección local C-A-R-F01 — pendiente de revisión independiente

La revisión 5.9C-A-R reprodujo una credencial conocida escapada en response.id:
la comparación de bytes no la veía y la decodificación la incorporaba al recibo.
La corrección usa TLAgents.openai-researcher/1.1; ResearchRequest,
ResearchHypothesis y TLAgents.researcher/1.0 no cambian.

Se conserva la defensa sobre bytes y se comprueban también claves y valores de
texto del JSON decodificado, antes de copiar campos a observaciones. output_text
es otra capa reconocida: después de validar ResearchHypothesis se revisan sus
valores tipados. No se vuelve a interpretar arbitrariamente una cadena como JSON,
no se aplican desescapados genéricos y no se redacta para aceptar una respuesta.

La comprobación también cubre configuración, petición tipada, fuentes tipadas,
paquete previo a persistencia, metadatos, resultado y replay. Una petición con
identificador contaminado se descarta antes de construir el recibo de error.
La metadata fija se contrasta al configurar la dependencia, antes de admitirla.
Un rechazo posterior a invocación conserva únicamente observaciones seguras,
CREDENTIAL_CONTENT_FORBIDDEN, cero propuestas COMPLETE y el cargo financiero
UNKNOWN/actual_cents=null. El replay no reserva ni invoca de nuevo.

El incremento de versión participa en la misma identidad de admisión. No abre
otro slot RESEARCH ni autoriza reutilizar permisos; registros de versión anterior
incompatibles permanecen sujetos al conflicto/conciliación existente. No se migran,
redactan ni sobrescriben recibos o evidencias históricos.

Las regresiones permanentes cubren Unicode de uno o varios caracteres, JSON
equivalente, claves y valores anidados, contrato interno, recibos/SQLite/replay,
casos legítimos y estados inciertos. Los resultados anteriores de auditoría y los
fallos de desarrollo se conservan en expedientes externos. La aceptación conjunta
se informa únicamente tras ejecutar todos los identificadores requeridos.

## Presupuesto y barrera de ejecución real

La ruta offline reutiliza SimulationBudget y el ledger canónico api_calls/api_months
de cada workspace desechable. Su SyntheticQuote conserva significado SYNTHETIC_ONLY:
cinco céntimos NO son una garantía del precio de OpenAI. No se registran cargos reales.
Las pruebas demuestran reserva previa, 2.000 céntimos globales, agotamiento, UNKNOWN,
conciliación sintética y no duplicación por reinicio o concurrencia. D4-M01 sigue
bloqueando sobrecostes del protocolo sintético; no se redefine para protocolos legacy.

La vía real se bloquea mediante require_real_research_admission y por los tipos/modo
del adaptador. Esta entrega no proporciona una cota real acreditada ni un permiso API
real. No actualiza perfiles caducados de audit_openai/research_intake, no abre meses,
no resuelve saldos ni habilita un precio por configuración. Se inspeccionaron esos
mecanismos existentes: el intake legacy genera Selection/HypothesisManifest y sus
precios no equivalen al nuevo ResearchHypothesis ni a este contexto completo.

Diseño localizado requerido antes de un piloto real:

1. Resolver el único ledger canónico por configuración confiable del host; nunca
   aceptar rutas del modelo. Usar ExistingBudgetStore/Budget, no otra contabilidad.
2. Revisar modelo exacto, compatibilidad, precio y caducidad; calcular una cota con
   entrada completa, framing/esquema, máxima salida incluyendo razonamiento, FX,
   impuestos y multiplicadores aplicables. Un coste medio no es una cota garantizada.
3. Vincular la revisión de coste, sources/checkpoint, request/operación, modelo,
   propósito e instrucciones en inputs inmutables. Registrar modelo/quote y scope
   de facturación en la procedencia del ledger/recibo, sin nuevas tablas de saldo.
4. Resolver autorización API real con binding exacto mediante una frontera revisada
   del host. Los permisos SIMULATED_ONLY actuales no sirven. No fabricar un permiso
   a partir de JSON, SecretStr, configuración o un campo enabled.
5. Reutilizar Budget._available/reserve y el diario, con reserva antes de enviar y
   propósito canónico único. Budget bloquea RESERVED/UNKNOWN de cualquier mes; el
   host debe conservar cuotas por expediente y no crear otra investigación por modelo.
6. Guardar intención, observar un solo envío, respuesta/usage/errores y mantener el
   cargo UNKNOWN hasta conciliación independiente mediante billing existente. No
   presentar usage calculado como factura ni UNKNOWN como coste cero.
7. Definir el guard durable de exceso para el nuevo protocolo de precio real sin
   suponer que reserved_cents tiene el mismo significado en todo protocolo legacy.
   No desbloquear incidentes por mes/modelo o una cotización posterior.

Estos son prerrequisitos pendientes de revisión para admisión real, no capacidades
operativas certificadas. Si falta cualquiera, la ejecución real permanece bloqueada.

## R-LOW-01 y límites del primer piloto

La vía nueva permite una página por consulta paginada. Un next_cursor obliga a
CONTEXT_PAGE_LIMIT antes de reservar o invocar; no se sigue, sustituye ni reintenta.
Puede haber varias consultas coherentes, pero ninguna continuación multipágina.
El primer piloto solo puede prepararse con fuentes completas que quepan así.
Si necesita continuidad, detener y corregir R-LOW-01 en una fase independiente.
read_api/public_data permanecen intactos.

## Verificación y piloto futuro

Las pruebas nuevas bloquean sockets y usan únicamente catálogos, permisos, facturas,
credenciales y conexiones sintéticos. La selección dirigida y sus resultados finales
se entregan en el expediente local; no equivale a toda la suite ni a una llamada real.
La copia nativa del runtime añade research_openai.py al expediente sintético: el
índice completo tiene ahora 345 referencias, frente a las 344 del fixture anterior.
La aserción M03 de volumen fijo se sustituye por igualdad del conjunto completo del
índice con las referencias originales y contraste del SHA del nuevo módulo. No se
elimina evidencia para conservar el número anterior ni se altera el cleanup M03.
Los lotes previos a ese ajuste y sus fallos de aserción se conservan por separado.
Se conservan cuatro ensayos nativos de enlaces, selecciones históricas/legacy,
POSIX, SMA y dos incumplimientos globales de formato como pendientes ajenos al alcance.

No hay comando de piloto real habilitado en esta entrega. Tras auditoría independiente,
el operador deberá autorizar un alcance separado con esos prerrequisitos completos,
coste máximo acreditado y scope de facturación. Preparar y mostrar el expediente
antes de pedir esa autorización. No comprobar la API key llamando al proveedor.
5.9C-B, Flujos 1/2, frontend y Live Copilot no se inician aquí.
