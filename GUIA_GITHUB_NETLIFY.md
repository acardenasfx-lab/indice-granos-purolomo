# Guía Paso a Paso · Despliegue Automático en Netlify vía GitHub Actions

Con esta configuración, tu **Índice Compuesto de Granos v3.0** se actualiza **solo** (precios CBOT, reportes oficiales USDA WASDE, CFTC COT Managed Money y Curva CBOT M1–M5) y **Netlify publica la nueva versión en ~15 segundos** sin que tengas que tocar nada:

- **Todos los viernes a las 21:30 UTC** (tras el cierre semanal CBOT y la publicación del CFTC COT).
- **Los días 9, 10, 11 y 12 de cada mes a las 18:15 UTC** (descubre y descarga automáticamente el nuevo XML oficial WASDE del USDA).
- **En cualquier momento a demanda**, con 1 clic en el botón **Run workflow** de GitHub.

---

## Opción Rápida (Recomendada): Conectar GitHub aquí en Antigravity

Si conectas tu cuenta de GitHub usando la tarjeta **GitHub** en el chat, yo creo el repositorio directamente en tu cuenta y subo toda la carpeta `indice-granos` lista. Después solo haces los **3 clics en Netlify** del Paso 2 abajo.

---

## Paso 1 · Subir el proyecto a GitHub (si lo haces manualmente)

1. Crea una cuenta gratuita en [github.com](https://github.com) (si aún no tienes).
2. Haz clic en **`+` → New repository**.
   - **Repository name:** `indice-granos-purolomo` (o el nombre que prefieras).
   - Elige **Private** (si solo lo quieres interno) o **Public**.
   - Haz clic en **Create repository** (sin marcar README).
3. Sube todo el contenido de `/home/antigravity/indice-granos/` a ese repositorio (incluyendo la carpeta oculta `.github/workflows/update-indice.yml`, `netlify.toml`, `scripts/`, `data/` y `dist/`).
4. **Activar permisos de escritura para el Bot automático:**
   - En tu repositorio en GitHub ve a **Settings → Actions → General**.
   - Baja hasta **Workflow permissions**, selecciona **Read and write permissions** y haz clic en **Save**.

---

## Paso 2 · Conectar tu repositorio a Netlify (3 clics, solo una vez)

1. Entra a tu cuenta de [app.netlify.com](https://app.netlify.com).
2. Haz clic en **Add new site → Import an existing project → Deploy with GitHub**.
3. Autoriza GitHub y selecciona tu repositorio (`indice-granos-purolomo`).
4. Netlify leerá automáticamente el archivo `netlify.toml` que ya creamos y rellenará:
   - **Publish directory:** `dist`
   - **Build command:** *(déjalo vacío — GitHub Actions ya construye `dist/index.html`)*
5. Haz clic en **Deploy site**.

¡Listo! En ~20 segundos tendrás tu URL en vivo (y si ya tenías un sitio en Netlify, puedes conectarlo desde **Site configuration → Build & deploy → Link repository** para conservar exactamente la misma URL).

---

## Paso 3 · Cómo probar la actualización manual cuando quieras (por ejemplo, mañana con WASDE 678)

1. Entra a tu repositorio en GitHub → pestaña **Actions**.
2. A la izquierda selecciona **`Actualizar Índice Compuesto de Granos`**.
3. Haz clic en **Run workflow → Run workflow** (botón verde).
4. En ~25 segundos verás un check verde ✅, GitHub hará commit del nuevo `dist/index.html` y Netlify publicará el sitio actualizado automáticamente.
