# Desarrollo — Reporte de estado

**Date:** 2026-11-26
**Reporting period:** 2026-11-23 a 2026-11-26
**Filed to:** Aura/Reports/Dev/2026-11-26.md

## 1. Status summary (3 lines max)
Overall: **On track**. `aurahomes.com.mx` funciona y muestra solo «Próximamente» (D-035).
El sitio completo, sin fichas ficticias y con textos legales preliminares, ya está en el repositorio y vuelve con un interruptor.
Para quitar «Próximamente» faltan los precios de los planes y la revisión legal.

## 2. Completed since last report
- **Dominio conectado** al Worker desde el panel de Cloudflare (2026-11-24); también `www`.
- **Publicado D-034** (2026-11-24): sin fichas ficticias, correo `@aurahomes.com.mx`, seis páginas
  legales preliminares, aviso de cookies, accesibilidad, guardias de compilación.
- **Ajustes** (2026-11-25): C.P. 52600 del responsable, portada marcada «generada con IA», demo sin
  «Borrador de Marketing», menú activo en mayúsculas, salto a secciones bajo el encabezado, botón de
  WhatsApp de 48 px.
- **Modo «Próximamente»** (D-035, publicado el 2026-11-26): solo `/es/` y `/en/`, con WhatsApp,
  correo y nota de privacidad; cualquier otra ruta, demo y fotos viejas caen en la misma página (404).

## 3. In progress
- Página de planes y precios: sesión aparte, cambios sin guardar en la rama.

## 4. Blockers
- Precios de los planes (CEO / Finanzas).
- Revisión legal: no hay abogado todavía.

## 5. Decisions awaiting the CEO
- Cuándo apagar «Próximamente»: al tener precios y revisión legal, o antes con textos preliminares.
- Domicilio público: el aviso muestra el domicilio particular; ¿conviene uno comercial?

## 6. Next steps (before next report)
- Integrar la página de planes cuando tenga precios.
- Publicar la casa real del CEO cuando llegue la ficha de captura (`photoRights` obligatorio).

## 7. Budget/cost impact (if any)
- Ninguno.
