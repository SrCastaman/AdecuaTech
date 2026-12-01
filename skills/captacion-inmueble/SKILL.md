---
name: captacion-inmueble
description: Extrae y analiza automáticamente las características técnicas de un local comercial a partir de una URL de un portal inmobiliario (Idealista, Fotocasa, inmobiliarias) para evaluar si es apto para abrir un negocio.
---

# Protocolo de Captación y Análisis de Local desde URL

Usa este protocolo siempre que el usuario te pase un enlace (`http://` o `https://`) de un local en alquiler o venta y pregunte si puede montar una actividad en él (ej. cafetería, clínica, tienda, gimnasio).

## Flujo de Trabajo Obligatorio
1. **Extracción Web:** Llama primero a `extraer_datos_url_local` pasando la URL proporcionada por el usuario.
2. **Evaluación del Resultado del Scraping:**
   - **Si la URL es un listado de búsqueda general** (ej. `/todas-las-zonas/`, múltiples anuncios distintos en lugar de un local concreto): advierte al usuario que ha pasado un listado general y pídele el enlace de un **anuncio concreto** o que pegue la descripción y precio del alquiler.
   - **Si la herramienta devuelve el texto de un anuncio concreto:** Extrae los parámetros técnicos clave del texto (superficie en m², precio de alquiler mensual si aparece, altura libre, menciones a salida de humos, escaparate, aseos, estado de reforma o escalones) y encadena inmediatamente con el protocolo de `viabilidad-local` (buscando en normativa CTE, calculando presupuesto, registrando expediente y generando informe).
   - **Si la herramienta indica bloqueo anti-bot (ej. Cloudflare/DataDome en Idealista/Fotocasa):** Informa con transparencia al usuario de que el portal inmobiliario bloquea el acceso automatizado desde servidores externos, y pídele que copie y pegue el texto de la descripción del anuncio para realizar el estudio al instante.
3. **Dato de Actividad:** Si el usuario pasó la URL pero no dijo qué negocio quiere abrir, pregúntale qué actividad desea implantar tras mostrarle los datos extraídos del local.