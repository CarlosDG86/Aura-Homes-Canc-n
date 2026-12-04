# Infra — Plataforma en un Mac mini propio

**Fecha:** 2026-12-04
**Periodo:** a petición del CEO
**Archivar en:** Aura/Reports/Infra/2026-12-04-mac-mini-plataforma.md

## 1. Resumen
Estado: **listo para que el CEO lo ejecute**. Nada se ha instalado, desplegado ni tocado en Cloudflare o Meta.
El Mac mini (Apple Silicon, 16 GB) corre la plataforma (`platform/`) 24/7 en `127.0.0.1:8000`; un túnel de Cloudflare la publica en `https://app.aurahomes.com.mx` sin abrir puertos del router. El sitio público (raíz y `www`, Worker `aura-homes-cancun`) no se toca.
**Mientras Legal no firme (D-016), el Mac corre en `DATA_MODE=mock`.** `live` exige `LEGAL_CLEARANCE_REF` y la app no arranca sin él.

> Ojo con WhatsApp en `mock`: el código no hace **ninguna** llamada de red a Meta (`docs/whatsapp/FASE_B_AGENTE.md`). Con `mock` el webhook puede darse de alta y verificarse, pero el bot no contestará por WhatsApp real. Conectar el número real de Meta también hace entrar teléfonos de personas reales: eso es dato personal y queda sujeto al mismo visto bueno de Legal.

## 2. Pasos para el CEO

### Paso 1 — Preparar el Mac
1. Configura macOS con tu cuenta de administrador. Luego, en **Ajustes del Sistema → Usuarios y grupos**, crea un usuario **estándar** llamado `aura`. La app corre con ese usuario, nunca con el tuyo.
2. **Ajustes → Privacidad y seguridad → FileVault: Activar.** Guarda la clave de recuperación fuera del Mac.
3. Con FileVault activo, macOS no permite el inicio de sesión automático. Tras un corte de luz, el Mac se queda en la pantalla de desbloqueo hasta que alguien escribe una contraseña frente a él. Después, la app y el túnel arrancan solos, sin abrir sesión, porque son servicios del sistema (pasos 3 y 4). Ese es el precio de cifrar el disco (ver §4).
4. En Terminal, desde tu cuenta de administrador, para que el Mac nunca se duerma y vuelva a encender solo tras un apagón:
```sh
sudo pmset -a sleep 0 disksleep 0 displaysleep 10 autorestart 1 womp 1
sudo systemsetup -setrestartfreeze on
pmset -g   # comprobar: sleep 0, autorestart 1
```
5. **Ajustes → General → Actualización de software:** deja activadas las actualizaciones de seguridad e instala las de macOS a mano, cuando puedas revisar que todo volvió a arrancar.

### Paso 2 — Python, repositorio y variables (como `aura`)
Instala Homebrew (desde tu cuenta de administrador, siguiendo las instrucciones de https://brew.sh). Después:
```sh
brew install python@3.12 git gh cloudflared
```
Luego entra como `aura` (`su - aura`, o inicia sesión con ese usuario):
```sh
gh auth login                       # el repositorio es privado; acceso de solo lectura basta
git clone https://github.com/CarlosDG86/Aura-Homes-Canc-n.git ~/aura-web
cd ~/aura-web
git checkout <rama aprobada>        # hoy el canal WhatsApp está en work/whatsapp-fase-b, aún no en main
cd platform
/opt/homebrew/bin/python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env && chmod 600 .env
.venv/bin/python -c "import secrets; print(secrets.token_urlsafe(48))"   # valor para SECRET_KEY
```
Edita `platform/.env` (`nano .env`). La app lo carga sola al arrancar. Valores mínimos:
```
APP_ENV=production
DATA_MODE=mock
SECRET_KEY=<el valor generado arriba, mínimo 32 caracteres>
SEED_ADMIN_EMAIL=<tu correo de administrador>
SEED_ADMIN_PASSWORD=<contraseña larga y única>
TRUST_PROXY=1
WHATSAPP_PHONE_NUMBER_ID=
WHATSAPP_TOKEN=
WHATSAPP_APP_SECRET=
WHATSAPP_VERIFY_TOKEN=<cadena aleatoria que inventes; se repite en Meta, paso 5>
WHATSAPP_DISPLAY_NUMBER=
WHATSAPP_MOCK_ALLOW_AI=0
```
- **No pongas `LEGAL_CLEARANCE_REF` ni `DATA_MODE=live`** hasta que Legal firme.
- Borra la línea `DATABASE_URL` de la plantilla. Sin ella, la app elige `data/platform-mock.db` en `mock` y `data/platform.db` en `live`.
- `TRUST_PROXY=1` es correcto solo porque la app escucha en `127.0.0.1` detrás del túnel.
- Con `APP_ENV=production`, la app se niega a arrancar si `SECRET_KEY` o `SEED_ADMIN_PASSWORD` siguen con el valor de ejemplo. Así está previsto.

### Paso 3 — Servicio `launchd`
Desde tu cuenta de administrador, crea `/Library/LaunchDaemons/mx.aurahomes.platform.plist` (`sudo nano …`). Es un servicio del sistema que corre como `aura`, sin necesidad de abrir sesión:
```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>mx.aurahomes.platform</string>
  <key>UserName</key><string>aura</string>
  <key>WorkingDirectory</key><string>/Users/aura/aura-web/platform</string>
  <key>ProgramArguments</key><array>
    <string>/Users/aura/aura-web/platform/.venv/bin/uvicorn</string>
    <string>app.main:app</string>
    <string>--host</string><string>127.0.0.1</string>
    <string>--port</string><string>8000</string>
    <string>--workers</string><string>1</string>
    <string>--proxy-headers</string>
    <string>--forwarded-allow-ips</string><string>127.0.0.1</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>/Users/aura/Library/Logs/aura-platform.log</string>
  <key>StandardErrorPath</key><string>/Users/aura/Library/Logs/aura-platform.log</string>
</dict></plist>
```
```sh
su - aura -c 'mkdir -p ~/Library/Logs'
sudo chown root:wheel /Library/LaunchDaemons/mx.aurahomes.platform.plist
sudo chmod 644 /Library/LaunchDaemons/mx.aurahomes.platform.plist
sudo launchctl bootstrap system /Library/LaunchDaemons/mx.aurahomes.platform.plist
curl -s http://127.0.0.1:8000/api/health    # debe responder {"status":"ok"}
```
Se usa un solo worker a propósito: SQLite no admite varios procesos escribiendo a la vez. `KeepAlive` lo vuelve a levantar si se cae.

### Paso 4 — Cloudflare Tunnel (sin abrir puertos)
En el panel de Cloudflare (lo haces tú):
1. **Zero Trust → Networks → Tunnels → Create a tunnel → Cloudflared**, nombre `aura-mac-mini`.
2. Elige **macOS** y copia el comando `sudo cloudflared service install <TOKEN>` que muestra el panel. Ejecútalo en el Mac desde tu cuenta de administrador. Queda como servicio del sistema y arranca solo.
3. En la pestaña **Public Hostname → Add**: subdominio `app`, dominio `aurahomes.com.mx`, servicio `HTTP` → `127.0.0.1:8000`. Cloudflare crea el registro DNS `app` (CNAME al túnel). **No toques los registros de la raíz ni de `www`.**
4. Comprueba desde tu teléfono con datos móviles: `https://app.aurahomes.com.mx/api/health` → `{"status":"ok"}`.

**Cloudflare Access (opcional, recomendado):** en **Zero Trust → Access → Applications → Add → Self-hosted**, crea una aplicación para `app.aurahomes.com.mx/admin` y otra para `app.aurahomes.com.mx/api/admin`, con política «Allow: emails = tu correo». Es gratis hasta 50 usuarios. Suma una barrera más al login y al TOTP del administrador. **Nunca** apliques Access a todo el subdominio ni a `/webhooks/whatsapp`: Meta no puede iniciar sesión y el webhook dejaría de recibir. Los propietarios e inquilinos entran por su propio login y tampoco deben pasar por Access.

### Paso 5 — Webhook de Meta
Cuando tengas la app de Meta y el número (requisitos del CEO en `FASE_B_AGENTE.md` §8):
1. En **Meta for Developers → tu app → WhatsApp → Configuration → Webhook → Edit**:
   - Callback URL: `https://app.aurahomes.com.mx/webhooks/whatsapp`
   - Verify token: el mismo `WHATSAPP_VERIFY_TOKEN` del `.env`
2. Pulsa **Verify and save** y suscribe el campo `messages`.
3. Antes, copia `WHATSAPP_APP_SECRET`, `WHATSAPP_TOKEN` y `WHATSAPP_PHONE_NUMBER_ID` al `.env` y reinicia el servicio (paso 6). Sin el App Secret, la firma de los avisos no se puede validar.

Recuerda que en `mock` nada sale hacia Meta (ver §1).

### Paso 6 — Actualizar y comprobar
```sh
su - aura -c 'cd ~/aura-web && git pull && platform/.venv/bin/pip install -r platform/requirements.txt'
sudo launchctl kickstart -k system/mx.aurahomes.platform
curl -s http://127.0.0.1:8000/api/health
tail -n 50 /Users/aura/Library/Logs/aura-platform.log    # si algo falla
```
- Las migraciones (`_ensure_*`) corren solas al arrancar.
- Antes de actualizar cuando ya haya datos reales: copia del archivo `.db` con el servicio detenido (`sudo launchctl bootout system/mx.aurahomes.platform`; para volver a levantarlo, repite el `bootstrap` del paso 3), y prueba previa con `cd platform && .venv/bin/python -m app.migrate --simular`.
- **Nunca hagas `git push` desde el Mac.** Un push a `main` republica el sitio público.

## 3. Decisión pendiente del CEO — copias de seguridad
La base SQLite y las fotos viven en `platform/data/` del disco del Mac, y hoy no hay ninguna copia. Opciones, sin recomendación:
- **A. Time Machine a un disco USB conectado al Mac.** Es automática y barata (solo el disco). Protege si falla el disco del Mac, no si hay robo, incendio o inundación en el mismo lugar.
- **B. Copia manual periódica a un disco externo que se guarda en otro lugar.** No cuesta nada recurrente, pero depende de que alguien la haga.
- **C. Copia cifrada a un almacenamiento en la nube** (iCloud Drive, Google Drive u otro). Queda fuera del lugar, pero puede tener costo y, con datos reales, implica sacar datos personales a un tercero, lo que Legal debe revisar.
- **D. Sin copias mientras sea `mock`** (los datos son ficticios) y decidir antes de pasar a `live`.

En cualquier opción, la copia de SQLite debe hacerse con el servicio detenido, o con `sqlite3 platform.db ".backup copia.db"`, nunca copiando el archivo en caliente.

## 4. Riesgos de alojar en casa u oficina
- **Luz:** en cada corte la plataforma cae. Con FileVault, no vuelve hasta que alguien escriba la contraseña frente al Mac. Un UPS pequeño cubre cortes breves.
- **Internet:** si cae la conexión, la plataforma no responde. Meta reintenta los avisos durante un tiempo limitado y después se pierden. No hay respaldo de conexión.
- **Una sola máquina:** no hay redundancia. Un fallo de hardware, una actualización de macOS o un cable suelto la dejan fuera hasta que alguien esté presente.
- **SQLite en ese disco:** toda la información está en un archivo. Si el disco falla o el Mac se pierde, sin copia (§3) se pierde todo. FileVault protege los datos ante robo, no ante pérdida.
- **Seguridad física:** quien tenga acceso al Mac encendido y con sesión abierta tiene acceso a todo. Pon bloqueo de pantalla y mantén el Mac en un lugar cerrado.
- **Velocidad de subida:** las fotos de tickets y los paquetes fiscales salen por la subida de tu internet doméstico.

## 5. Costo
- El Mac mini (ya decidido) y, opcionalmente, un UPS y un disco para copias.
- Cloudflare Tunnel y Access: gratis en el plan actual.
- Luz: unos pocos watts en reposo.
