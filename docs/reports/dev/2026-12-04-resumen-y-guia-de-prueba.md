# Resumen 2026-12-03/04 y guía de prueba — WhatsApp y documentos

## Qué se construyó (solo en simulación, rama `work/whatsapp-fase-b`)
1. **Canal de WhatsApp de la plataforma (D-036)**. Usa un número nuevo, separado del del sitio. El inquilino vincula su teléfono, reporta problemas con fotos, ve sus tickets y escribe al dueño. El propietario recibe avisos de ticket nuevo, emergencia y mensajes, y responde citando el aviso. En una emergencia salen primero los pasos de seguridad. Está guardado en el commit a648905.
2. **Módulo de documentos compartidos**. Es un expediente por casa entre el propietario y el inquilino: los dos suben, ven y descargan, por la web y por WhatsApp. Un documento se retira con motivo y la fila no se borra. Está separado de los comprobantes fiscales, que el inquilino no ve. Todavía no está guardado en git.
3. **Guía de Infra para la Mac mini**: `docs/reports/infra/2026-12-04-mac-mini-plataforma.md`.

## Decisiones pendientes del CEO
- **A1/A2: qué documentos ve un inquilino nuevo.**
  - Opción A, que es como está construido: todo el expediente de la casa, incluido lo de inquilinos anteriores.
  - Opción B: solo lo de su contrato, más lo que el propietario marque «de la casa».
  - QA recomienda la B.
- La emergencia crea el ticket sin pedir confirmación.
- La etiqueta «Escribir al dueño».
- Los textos de las 7 plantillas de Meta.
- Los valores del módulo de documentos:
  - las categorías;
  - solo PDF, JPG y PNG;
  - topes de 5 MB por archivo y 100 documentos por casa;
  - el ex inquilino pierde acceso;
  - quién puede retirar documentos.
- Las copias de seguridad de la Mac mini.

## Para operar con datos reales faltan
- La Mac mini y el subdominio (guía de Infra).
- El número nuevo de WhatsApp.
- La cuenta de Meta Business verificada.
- Las plantillas aprobadas por Meta.
- El visto bueno de Legal (D-016), sobre todo por las identificaciones.

## Guía de prueba (mañana)
1. **Arrancar:** en la app de Claude, configuración `plataforma-simulacion`, o en la terminal:
   `cd platform` y luego `.venv\Scripts\python.exe -m uvicorn app.main:app --port 8010` con `DATA_MODE=mock` y `APP_ENV=dev`. Después abre `http://localhost:8010`.
2. **Credenciales**, solo en tu computadora y nunca en Drive:
   - administrador: `platform/data/ADMIN_SIMULACION.txt`, más tu código de 6 dígitos;
   - Juan (propietario), Fulanito (su inquilino), Manuel y TenantM1 (otra cuenta): `platform/data/CREDENCIALES_PRUEBA.txt`.
3. **Web, documentos:**
   - Entra como Juan, ve a Documentos y sube un PDF al expediente de «Casa en La Rioja».
   - Entra como Fulanito en otra ventana privada: debe verlo y poder descargarlo. Sube tú otro desde ahí.
   - Juan debe recibir el aviso en su bandeja.
   - Prueba retirar un documento con motivo.
4. **Aislamiento:** entra como Manuel o TenantM1. No deben ver nada de la casa de Juan.
5. **WhatsApp:** como admin, abre Simulador de WhatsApp y usa el teléfono de Fulanito, `+52 555 0123 4567` (ya vinculado).
   - Envía una foto desde el menú: debe preguntar si es para guardar el documento o para reportar.
   - Prueba un reporte normal y una emergencia («huele a gas»).
   - Mira el teléfono de Juan, `+52 555 0100 0004`, para ver los avisos y responder citándolos.
6. **Anota** cualquier texto que quieras cambiar.
