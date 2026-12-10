# Pendientes — prioridades para la próxima sesión

**Actualizado:** 2026-11-26
**Estado general:** desarrollo local. La Fase 2.1 está **construida (E8–E14)** en la rama `work/feedback-usuarios`, sin publicar.

---

## 0. Contexto: qué está arriba y qué no

| | Estado |
|---|---|
| Sitio público (`aurahomes.com.mx`, Worker `aura-homes-cancun`) | 🟡 Arriba en modo **«Próximamente»** (D-035) — verificado el 2026-11-26 |
| Plataforma (Fly `aura-homes-plataforma`) | 🔴 **No responde** — verificado HTTP 000 el 2026-10-10 |
| Plataforma en local | 🟢 `http://127.0.0.1:8010`, base de simulación |
| Respaldos automáticos | ⚫ Cancelados por el CEO |
| Suite de pruebas | 🟢 831 comprobaciones en 17 suites |
| Rama de trabajo | `work/feedback-usuarios`, **igual a `main`** desde el 2026-11-26 (más el trabajo sin guardar de la página de planes) |

> ⚠️ Un `push` a `main` **republica el sitio público**: Cloudflare está conectado al
> repositorio. Para trabajar sin publicar, usar una rama.

> ⚠️ La rama `docs/architecture-and-phase2` está **9 commits atrasada y no contiene la suite de
> pruebas**. No trabajar ahí.

---

## 0a. Sitio público: «Próximamente» en aurahomes.com.mx (2026-11-26, D-034 y D-035)

`aurahomes.com.mx` y `www` ya abren el sitio (dominio conectado al Worker el 2026-11-24). Desde el
2026-11-26 el dominio muestra **solo** la página «Muy pronto» / «Coming soon», con WhatsApp, correo
y una nota de privacidad. Todo lo demás —fichas, páginas legales, demo— está en el repositorio y
vuelve con `comingSoon.enabled: false` en `data/site.json`.

Ya publicado antes de «Próximamente» (D-034): fichas ficticias fuera, correo `@aurahomes.com.mx`,
afirmaciones sin respaldo reescritas, seis páginas legales preliminares, aviso de cookies,
accesibilidad, responsable del aviso con C.P. 52600, portada marcada como IA.

| # | Qué falta para quitar «Próximamente» |
|---|---|
| A | **Precios de los planes** — hay una página de planes a medio hacer, sin guardar, de la sesión «Página de precios y planes» (respaldo en `stash@{0}`) |
| B | **Revisión legal** de los seis textos preliminares — no hay abogado todavía; paquete en `docs/legal/MARCO_LEGAL.md` |
| C | Infra: confirmar que Bot Fight Mode y la instalación automática de Web Analytics están apagados |

## 0b. Pendientes de tu parte (CEO)

Revisado contra Google Drive el **2026-11-04**. Varias cosas que esta lista te pedía ya
las habías decidido en Drive el 14 y el 29 de octubre; están registradas en
[`docs/decisions/DECISION_LOG.md`](decisions/DECISION_LOG.md) y **salen de aquí**.

| # | Qué necesito de ti | Qué desbloquea |
|---|---|---|
| 1 | ✅ Dominio conectado (2026-11-24) y Email Routing activo. **Falta «enviar como» con Brevo** | La recuperación de contraseña y el aviso al proveedor de D-017 |
| 2 | **¿Los propietarios de `platform.db` son ficticios o hay clientes reales?** D-020 dice ficticios; tu nota a Marketing habla de 2 clientes pequeños reales | Si son ficticios, puedo reasignarlos a plan estándar y dejar de tratar esa base como intocable |
| 3 | **Llenar la ficha de captura** de tu casa (está en Drive) | Publicar la primera propiedad real y retirar AUR-001, que es ficticia |
| 4 | **Conseguir abogado** y enviarle el paquete del 29-oct y `docs/legal/MARCO_LEGAL.md`. Datos del responsable ya completos (persona física, C.P. 52600) | El paso a datos reales de inquilinos y proveedores, y el aviso de privacidad del sitio |
| 5 | **Confirmar el documento vigente de los planes.** Finanzas habla de «tres planes», tu orden del 14-oct lista cuatro, el código tiene cinco (con la prueba) | Que la matriz de planes y el material comercial digan lo mismo |
| 6 | **¿`enterprise` conserva el agente?** D-031 lo reserva a los planes «+», lo que devuelve la asimetría que el encargo a Finanzas pide eliminar | Es una celda de `plans.py`; hoy está aplicado tal como lo escribiste |
| 7 | ✅ Publicado el 2026-11-24 | — |
| 8 | **¿Se reactiva Fly?** | Es lo único que separa «pruebo yo en mi máquina» de «lo prueba alguien más» |
| 9 | **D-011** nombre de la matriz y **D-012** dónde vive el demo | Material comercial |
| 10 | **D-025 a D-030** (menos D-030a) | Valores por defecto que solo esperan tu visto bueno; ninguno frena la construcción |

**Ya no te pido** contratos de arrendamiento (D-024: se trabaja con datos de prueba),
ni el proveedor de correo (D-023: Brevo), ni cómo termina el punto 7.4 (D-017: aprobar
notifica al proveedor y mueve el ticket).

---

## 0c. Trabajo que esas órdenes dejaron pendiente

| Qué | De dónde sale | Estado |
|---|---|---|
| **Tramos de plan 3 / 7 / 20 / sin tope** | D-018 | ✅ Hecho (2026-11-04) |
| **Agente de IA solo en planes «+»** | D-031 | ✅ Hecho (2026-11-04) |
| **Panel por pestañas, tablero kanban y paleta** | Orden del 14-oct, §2 | ✅ Hecho (2026-11-04) |
| **Aprobar cotización notifica al proveedor** | D-017 | ⏳ Bloqueado por el correo (dominio + Brevo) |
| **Pantalla de reseteo forzado por el admin, con historial** | D-022 | ✅ Hecho (2026-11-04) |
| **Validar con Finanzas la documentación fiscal del paquete** | D-021 | ⏳ Depende de Finanzas |
| **Reasignar propietarios a cuenta estándar** | D-020 | ⛔ Detenido: ver el punto 2 de arriba |
| **Agente de WhatsApp (Fase B)** | D-036, D-037 · `docs/whatsapp/FASE_B_AGENTE.md` | ✅ Construido y probado en simulación (2026-12-03; QA: `docs/reports/qa/2026-12-03-whatsapp-fase-b.md`). **D-037 aplicado (2026-12-08):** solo recibe fotos de reportes; un documento o una foto fuera de un reporte no se guarda y se contesta con el enlace a «Documentos» (`PUBLIC_BASE_URL`); aviso corto de privacidad antes de la primera foto. Pendiente: aprobación del CEO de los textos, de la emergencia sin confirmación y **del aviso corto (CEO + abogado)**; QA de D-037. Para operar faltan: número nuevo, Meta Business verificada, plantillas aprobadas, webhook público y Legal (spec §9) |
| **Documentos compartidos propietario ↔ inquilino** | D-037, D-038 · `docs/documentos/MODULO_DOCUMENTOS.md` | ✅ Construido y probado en simulación (2026-12-04). **D-037 aplicado (2026-12-08):** se suben solo en la web, con opción de tomar la foto con la cámara; conservación de 5 años desde el fin del contrato (también fotos de tickets), bytes fuera y fila conservada, al arrancar. **D-038 aplicado (2026-12-08):** cada documento es de un contrato o «Solo para mí»; cada inquilino ve solo su contrato activo (cierra A1/A2 de QA); el propietario ve por casa «Inquilino actual», «Solo para mí» e «Inquilinos anteriores»; las filas viejas se clasifican al arrancar (ante la duda, privadas); lo privado nunca se purga. **Tope por contrato (CEO, 2026-12-09):** 100 por contrato y 100 «Solo para mí» por casa, aparte. Reporte: `docs/reports/dev/2026-12-08-d038-expediente-por-contrato.md`. QA de D-038: GO en simulación (2026-12-08). Pendiente: visto bueno del CEO a la pantalla; abierto: plazo a confirmar por el abogado; criterio de fotos de tickets (supuesto, ver `docs/reports/dev/2026-12-08-d037-documentos.md`); comprobantes fiscales siguen en D-026 |

---

## 1. Prioridad alta

### 1.1 ~~El agujero de acceso por la API~~ — etapa E8 ✅ HECHA (2026-09-08)

Las tres rutas de `/api/auth/*` quedan retiradas tras `LEGACY_JSON_AUTH_ENABLED`
(apagada por omisión) y devuelven 404. La resolución de sesión vive ahora en una sola
función, `security.resolve_session_user`, que usan tanto las páginas HTML como la API.

Verificado: las dos pruebas de concepto que demostraron el agujero ya no lo reproducen, y
`tests/test_e8.py` añade **22 comprobaciones** que lo mantienen cerrado — incluida la que
antes fallaba en silencio: *revocar la sesión ahora sí cierra la API*.

Detalle y evidencia: [`docs/phase2.1/HALLAZGOS_SEGURIDAD.md`](phase2.1/HALLAZGOS_SEGURIDAD.md).

### 1.1b ~~E9 — cuentas, aislamiento y migración~~ ✅ HECHA (2026-09-08)

Tablas `accounts` y `account_plan_events`, `users.account_id`, `properties.account_id`,
migración con relleno idempotente, matriz de planes (D-018) y escritor único de cuenta.

`scoping.py` **no cambió de predicado**, a propósito: un `account_id` en NULL cae en la
rama heredada, que es más estrecha. `test_scoping.py` se ejecuta sin tocar una línea y
mantiene sus 27 comprobaciones — el contrato de la etapa.

Ensayo en seco contra la base real: pasa dos veces con diff vacío la segunda, y el hash
del archivo original queda idéntico. Ejecutarlo antes de cualquier arranque real:

```
cd platform && python -m app.migrate --simular
```

> ⚠️ El primer arranque contra `platform.db` **no es «añadir account_id»**: descarga de
> golpe la deuda de E1 y E5 — 8 tablas, ~19 columnas y 20 índices. Ese es el momento
> delicado, no la migración de cuentas. Hacer la instantánea antes.

### 1.1c ~~E10 — recuperación de contraseña y ver contraseña~~ ✅ HECHA (2026-09-15)

Nueve rutas de recuperación, botón «ver contraseña» en cinco pantallas, buzón de salida,
mínimo de contraseña unificado en 12, obligación de cambiar la clave temporal (D-030a) y
`scripts/restablecer_admin.py` como vía de rescate del administrador (D-022).

**El hallazgo H-2 queda cerrado**: la guarda del modo simulación vive ahora dentro de
`email_utils`. Ya se puede configurar el SMTP de producción sin riesgo de que salga una
contraseña en claro desde el modo de pruebas.

### 1.1d ~~E11 — panel del propietario, filtros y reportes~~ ✅ HECHA (2026-09-16)

Ocho indicadores (los cuatro del CEO más cuatro de salud operativa), cada uno con su
definición impresa debajo; bloque «Datos por revisar»; filtros por zona, recámaras,
tamaño y ocupación; selección efímera por URL; y descarga de la cartera en CSV.

**Ocupación = contratos vigentes ÷ total**, no el estatus publicado. Ese estatus lo
sobrescribe la sincronización del sitio en cada corrida y el propietario no tiene ninguna
pantalla para cambiarlo: un indicador que su dueño no puede mover no es un indicador.
Cuando los dos no coinciden, el panel **avisa y no reconcilia** — escribir `status` desde
aquí lo revertiría la siguiente sincronización.

El panel **no escribe ni una fila** y **ningún CSV lleva datos del inquilino**. Las dos
cosas tienen prueba.

### 1.1e ~~E12 — proveedores, archivos de ticket y cámara en móvil~~ ✅ HECHA (2026-09-16)

Directorio de proveedores con alta, archivado, borrado y supresión de contacto; asignación
a tickets; fotos del trabajo y del cierre con la cámara del teléfono; y comprobantes en
PDF, XML, JPG o PNG.

El proveedor es **un dato de la cuenta, nunca una fila en `users`**: `users.email` es único
global, así que dos administradoras no podrían registrar al mismo plomero.

**El inquilino no ve ningún comprobante**, ni de su propia vivienda. Ve las fotos del
trabajo terminado; lo que costó y a quién se le pagó es asunto del propietario.

### 1.1f ~~E13 — gastos desglosados y libro fiscal~~ ✅ HECHA (2026-09-16)

Catálogo de 15 categorías con doble mapeo SAT / IRS Schedule E, libro de gastos por
propiedad y por ticket, tipos de cambio manuales, cierre y reapertura de año fiscal, y
reporte CSV.

**Regla que gobierna todo:** sin tipo de cambio, el importe convertido queda **vacío y no
suma**. No se inventa una conversión. Un reporte visiblemente incompleto es mejor que uno
silenciosamente falso, porque el segundo se entrega sin que nadie lo revise.

Un gasto **no se borra: se anula con motivo**. Borrar la fila destruiría la constancia de
que existió, que es justo lo que un auditor viene a revisar.

**Pendiente de D-027:** el texto del descargo legal está escrito y en pantalla, pero espera
la aprobación del CEO y la revisión de su abogado.

### 1.1g ~~E14 — paquete para el contador, cotizaciones y planes con efecto~~ ✅ HECHA (2026-09-16)

**Paquete fiscal (D-015, la «Auditors View»).** Un ZIP por año y por casa o por cuenta con
`gastos.csv`, `resumen_por_categoria.csv` (SAT e IRS lado a lado), `tickets.csv`, los
comprobantes originales, `MANIFIESTO.json`, `LEEME.txt` y `SHA256SUMS.txt`. Se escribe a
disco (`data/exports-mock/` o `data/exports/`), nunca se arma en memoria, y tiene tope de
tamaño (`EXPORT_MAX_BYTES`, 200 MB).

- **Pantalla intermedia obligatoria**: un POST sin confirmar vuelve a ella.
- **Fotos del interior fuera por omisión.** La casilla nace desmarcada y, si se marca, queda
  en `fiscal_exports.includes_ticket_photos` y con registro propio en la bitácora.
- **El inquilino sale como «Inquilino #contrato».** La prueba busca su nombre, correo y
  teléfono en todos los archivos de texto del ZIP. Tampoco sale la descripción del ticket:
  es texto libre y ahí aparece de todo.
- En modo pruebas el nombre del ZIP y el `LEEME` dicen `DATOS-DE-PRUEBA`, y las filas
  nacidas en otro modo se excluyen y se cuentan.

**Cotizaciones manuales** en la ficha del ticket: registrar, aprobar, rechazar. Aprobar solo
sella el estado — ver D-017 en el registro de decisiones. La automática responde 403 sin
plan Enterprise+ y 501 con él.

**Planes con efecto** (D-018):

| Situación | Qué se bloquea | Qué NO se bloquea nunca |
|---|---|---|
| Casas por encima del límite | Dar de alta otra casa (409), en las tres puertas | Leer, reportes, tickets |
| Prueba vencida o cuenta suspendida | Altas de casa, inquilino, proveedor, gasto y cotización (403) | Leer, resolver tickets, descargar y generar el paquete fiscal, **que un inquilino reporte una avería** |

- El reloj de 90 días arranca al dar de alta la **primera casa**, no al crear la cuenta.
- `PLAN_LIMITS_ENFORCED=false` apaga los bloqueos comerciales (nunca el aislamiento) y deja
  una fila en la bitácora por cada alta que habría bloqueado.
- **«Plan y cuenta»** (`/owner/cuenta`): plan, uso frente al límite, días de prueba y qué
  pasa al terminar. Sin precios.
- **«Cuentas y planes»** (`/admin/cuentas`): único escritor de `accounts.plan`, con nota
  obligatoria y evento en el historial. Extender la prueba solo hacia adelante y hasta 180 días.

> ⚠️ **Un propietario dado de alta desde ahora nace en prueba, con una sola casa.** Para darle
> más, hay que asignarle plan en «Cuentas y planes». Los propietarios que ya existían quedaron
> en `enterprise_plus` sin reloj (D-020) y no notan nada.

**Lo que quedó fuera de E14**, del diseño del área A: alta de cuentas vacías, mover usuarios
entre cuentas, transferir casas entre cuentas desde pantalla, «solicitar cambio de plan» y la
banda de aviso en todas las páginas.

`tests/test_e14.py`: 139 comprobaciones. Suite completa: **712 en 17 suites**. Ensayo de
migración contra la base real: pasa, idempotente, hash del original sin cambios.

**Con E14 termina la construcción de la Fase 2.1.** Lo que queda son decisiones del CEO
(D-017, D-025 a D-030) y dependencias externas (correo, Legal).

### 1.2 El sitio público enlaza a un host caído — ⏸️ PREPARADO, SIN PUBLICAR (2026-10-14)

El menú «Ingresar» ofrecía «Soy Propietario» y «Soy Inquilino» en **22 páginas**, y ambos
apuntaban a la plataforma de Fly, que no responde: quien pulsaba recibía un error del
navegador, que no explica nada y no deja forma de contactar.

**Ya está arreglado en la rama, sin publicar.** «Ingresar» es ahora un enlace a una página
del propio sitio —`/es/acceso.html` y `/en/access.html`— que dice que la plataforma es por
invitación, explica qué hacer según seas propietario o inquilino, y ofrece WhatsApp y correo.
Un error de navegador se convierte en un contacto.

Cuando la plataforma vuelva a estar en línea, esa página pasa a enlazarla y **el encabezado
no se vuelve a tocar**.

> ⚠️ **Falta tu aprobación para publicarlo**, porque un `push` a `main` republica el sitio:
> ```
> git checkout main && git merge work/feedback-usuarios && git push
> ```
### 1.3 Cinco decisiones del CEO bloquean cuatro etapas

[`docs/phase2.1/DECISIONES_PENDIENTES.md`](phase2.1/DECISIONES_PENDIENTES.md).

Las dos con más efecto por unidad de esfuerzo:
- **D-024** — cargar los contratos de arrendamiento. Hoy hay 3 propiedades y **0 arrendamientos**;
  sin ellos el panel del punto 2.1 dirá «Ocupación 0 %».
- **D-023** — buzón de correo de producción. Única dependencia externa; su plazo no lo controla
  Desarrollo.

### 1.4 El correo del sitio no existe

Actualizado el 2026-11-04: el dominio **ya está comprado** (`aurahomes.com.mx`, D-033) y el pie de todas las páginas dice ya `hola@aurahomes.com.mx`. Falta conectarlo: mientras no haya Email Routing, ese correo no recibe nada. El texto siguiente queda como registro de cómo estaba.

Sin cambios desde agosto. `hola@aurahomescancun.com` aparecía en el pie de todas las páginas y el
dominio no está registrado. Ahora bloquea además el punto 3.2 de la Fase 2.1: el mismo registro
resuelve las dos cosas.

---

## 2. Prioridad media

### 2.1 El modo simulación no bloquea el correo en todas las rutas

Se puede enviar una contraseña **en claro** a una dirección real. Lo único que lo detiene hoy es
que `SMTP_PASSWORD` está vacío. **Se activa al construir el punto 3.2.** Se corrige en E10.

### 2.2 ~~CI: las pruebas no corren solas~~ ✅ ARREGLADO (2026-10-14)

`test_migrate.py` ya no copia la base real desde una ruta absoluta de Windows: **fabrica una
base vieja desde cero**, con el esquema anterior a E1 y filas dentro, y comprueba que arrancar
encima no pierde ni una. Corre en cualquier máquina, imprime su línea `RESULTADO:` y sus **31
comprobaciones** ya suman al total.

Que una prueba automática abriera la base de producción era, además, un error de tecleo de
distancia del desastre. El ensayo contra la base real sigue existiendo donde debe: como algo
que una persona lanza a mano antes de arrancar en real (`python -m app.migrate --simular`).

Y el trabajo «Sitio público» del flujo de publicación **ahora depende de las pruebas**. Antes
corrían en paralelo: una suite en rojo no impedía nada y el sitio salía igual.

Total hoy: **753 comprobaciones en 17 suites.** A mano: `cd platform && python tests/run_all.py`

### 2.3 Seis de siete fichas no son inventario real

Sin cambios. `build.py` ya respeta un campo `placeholder` para ocultarlas sin borrarlas.

### 2.4 Aviso de privacidad y términos — 🟡 BORRADOR (2026-11-23)

Hay texto preliminar bilingüe en la rama (D-034), con franja de «pendiente de revisión por un
abogado». Falta la revisión y el nombre legal y domicilio del responsable. Paquete para el
abogado: `docs/legal/MARCO_LEGAL.md`.

### 2.5 Lighthouse nunca se ha medido

El plan pide 90+ en móvil. Se quitaron los frenos evidentes, pero eso no es haberlo comprobado.

---

## 3. Prioridad baja

- Nueve clases de CSS que las plantillas usan **no existen** en `platform.css` (incluida
  `.btn-danger`, que viste acciones destructivas).
- La plataforma no sigue el sistema visual del sitio público, y es el producto que se va a vender.
- Tres archivos de logo conviviendo: `logo.png`, `logo1.png`, `logoold.png`.
- `banner.jpg` pesa 280 KB.
- Agente de IA de tickets: construido y probado, desconectado, sin llave de API.
- Google SSO: construido y probado, sin credenciales.
- `CLAUDE.md` describe un producto que ya no es el que se construye (dice «no user accounts, no
  payments» y «Next.js»). No se tocó: su sección de producto requiere aprobación del CEO.

---

## 4. Cómo retomar en local

Dos terminales, desde `C:\Aura\claude-code`:

```
cd platform && .venv\Scripts\Activate.ps1 && uvicorn app.main:app --reload --port 8010
```

```
python build.py --serve
```

- Plataforma: `http://127.0.0.1:8010` — usa `data/platform-mock.db` (`DATA_MODE` por defecto es
  `mock`), sin segundo factor.
- Sitio: `http://localhost:8000/es/`

**Acceso:** el usuario admin es `admin@aura-homes-cancun.local`. La contraseña **no es la de
siembra** — se cambió y bcrypt no permite recuperarla. Para poner una nueva:

```
cd platform && python scripts/reset_local_password.py admin@aura-homes-cancun.local
```

La pide por teclado (no se muestra ni queda en el historial) y hace una copia de la base antes
de escribir.

---

## 5. Documentación de referencia

| Tema | Archivo |
|---|---|
| **Fase 2.1 — índice** | `docs/phase2.1/README.md` |
| Plan y secuencia de entrega | `docs/phase2.1/PLAN.md` |
| Esquema y migración | `docs/phase2.1/DB_SCHEMA.md` |
| Decisiones abiertas | `docs/phase2.1/DECISIONES_PENDIENTES.md` |
| Hallazgos de seguridad | `docs/phase2.1/HALLAZGOS_SEGURIDAD.md` |
| **Registro de decisiones** | `docs/decisions/DECISION_LOG.md` |
| Diseño de la Fase 2 (anterior) | `docs/phase2/DESIGN.md` |
| Seguridad | `docs/phase2/SECURITY.md` |
| Despliegue | `docs/phase2/DEPLOY.md` |
| Reportes por departamento | `docs/reports/` y Google Drive `Aura/Reports/` |
| Grafo de conocimiento | `graphify-out/graph.html` (943 nodos) |
