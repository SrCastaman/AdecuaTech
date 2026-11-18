import os
import re
import json
import uuid
from patchright.sync_api import sync_playwright
from bs4 import BeautifulSoup
from datetime import datetime
from langchain_core.tools import tool
from src.rag import get_rag

OUTPUTS_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "outputs")
EXPEDIENTES_FILE = os.path.join(OUTPUTS_DIR, "expedientes.json")
INFORMES_DIR = os.path.join(OUTPUTS_DIR, "informes")
EMAILS_DIR = os.path.join(OUTPUTS_DIR, "emails")

os.makedirs(INFORMES_DIR, exist_ok=True)
os.makedirs(EMAILS_DIR, exist_ok=True)


@tool
def extraer_datos_url_local(url: str) -> str:
    """
    Extrae el título y la descripción técnica de un anuncio de local comercial
    renderizando la página mediante Patchright (Chromium) y limpiando el DOM con BeautifulSoup.
    """
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage"]
            )
            try:
                context = browser.new_context(locale="es-ES")
                page = context.new_page()
                page.goto(url.strip(), wait_until="domcontentloaded", timeout=20000)
                page.wait_for_timeout(2500)  # Esperar hidratación JS básica
                html = page.content()
            finally:
                browser.close()

        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "nav", "footer", "header", "noscript", "svg"]):
            tag.decompose()

        titulo = soup.title.string.strip() if soup.title and soup.title.string else "Sin título"
        texto_limpio = re.sub(r"\s+", " ", soup.get_text(separator=" ")).strip()

        if len(texto_limpio) < 200 or any(
            k in texto_limpio.lower() for k in ["captcha", "datadome", "verify you are human"]
        ):
            return (
                f"ACCESO_BLOQUEADO: El portal ({url}) requiere verificación interactiva. "
                "Solicita al usuario que copie y pegue el texto de la descripción del anuncio."
            )

        return (
            f"URL analizada: {url}\n"
            f"Título del anuncio: {titulo}\n"
            f"Contenido extraído:\n{texto_limpio[:4000]}"
        )
    except Exception as e:
        return f"ERROR_SCRAPING: No se pudo extraer la URL ({str(e)}). Pide al usuario pegar el texto del anuncio."

@tool
def buscar_normativa_y_tarifas(consulta: str) -> str:
    """
    Busca información oficial en la base documental (RAG) de AdecúaTech Ingeniería:
    - Ordenanza Municipal de Actividades Inocuas y Calificadas (alturas, humos, ventilación).
    - Normativa de Accesibilidad (CTE DB-SUA 9) y Seguridad contra Incendios (CTE DB-SI).
    - Normativa Acústica (CTE DB-HR y Decreto 6/2012).
    - Tarifario Oficial de Honorarios y Tasas 2026.
    - Precios Orientativos de Obra de Adaptación y Medidas Correctoras 2026.

    Args:
        consulta: Pregunta técnica o palabras clave sobre normativa, tarifas o precios de reforma.
    """
    rag = get_rag()
    return rag.search(consulta, n_results=6)


@tool
def calcular_presupuesto_tecnico(
    superficie_m2: float,
    tipo_actividad: str,
    requiere_estudio_acustico: bool = False,
    requiere_proyecto_electrico: bool = False
) -> str:
    """
    Calcula de forma exacta y determinista el presupuesto de honorarios de ingeniería,
    estudios complementarios, IVA (21%) y tasas municipales estimadas según el tarifario 2026.

    Args:
        superficie_m2: Superficie útil del local en metros cuadrados.
        tipo_actividad: Debe ser 'inocua' (Declaración Responsable) o 'calificada' (Licencia de Actividad).
        requiere_estudio_acustico: True si es hostelería/música/gimnasio con viviendas colindantes.
        requiere_proyecto_electrico: True si el aforo supera 50 personas o potencia > 10 kW.
    """
    tipo = tipo_actividad.strip().lower()
    if tipo not in ["inocua", "calificada"]:
        return "Error: tipo_actividad debe ser 'inocua' o 'calificada'."

    if tipo == "inocua":
        if superficie_m2 <= 100:
            honorarios_base = 650.0
        elif superficie_m2 <= 250:
            honorarios_base = 950.0
        else:
            honorarios_base = 1350.0
        tasas_municipales = 180.0
        plazo_dias = 5
    else:
        if superficie_m2 <= 100:
            honorarios_base = 1250.0
        elif superficie_m2 <= 250:
            honorarios_base = 1750.0
        else:
            honorarios_base = 2400.0
        tasas_municipales = 420.0 if superficie_m2 <= 150 else 680.0
        plazo_dias = 10

    coste_acustico = 450.0 if requiere_estudio_acustico else 0.0
    coste_electrico = 600.0 if requiere_proyecto_electrico else 0.0

    subtotal_imponible = honorarios_base + coste_acustico + coste_electrico
    iva = round(subtotal_imponible * 0.21, 2)
    total_con_iva_y_tasas = round(subtotal_imponible + iva + tasas_municipales, 2)

    desglose = {
        "tipo_tramite": "Declaración Responsable (Inocua)" if tipo == "inocua" else "Licencia de Actividad (Calificada)",
        "superficie_m2": superficie_m2,
        "honorarios_ingenieria_sin_iva": honorarios_base,
        "estudio_acustico_in_situ": coste_acustico,
        "proyecto_baja_tension": coste_electrico,
        "base_imponible_total": subtotal_imponible,
        "iva_21_por_ciento": iva,
        "tasas_municipales_exentas_iva": tasas_municipales,
        "presupuesto_total_estimado_eur": total_con_iva_y_tasas,
        "plazo_entrega_proyecto_dias_habiles": plazo_dias
    }
    return json.dumps(desglose, indent=2, ensure_ascii=False)


@tool
def calcular_rampa_accesible(altura_escalon_cm: float) -> str:
    """
    Calcula por geometría reglamentaria (CTE DB-SUA 9) si un desnivel/escalón en el acceso
    necesita rampa accesible, la pendiente máxima permitida, la longitud exacta en metros
    y el coste estimado de ejecución material.

    Args:
        altura_escalon_cm: Altura del escalón o desnivel en centímetros.
    """
    if altura_escalon_cm <= 0:
        return "Acceso a cota cero (0 cm): Cumple accesibilidad sin necesidad de rampa."

    if altura_escalon_cm <= 5.0:
        longitud_cm = round(altura_escalon_cm / 0.25, 1)
        return json.dumps({
            "desnivel_cm": altura_escalon_cm,
            "requiere_rampa": False,
            "solucion_cte": "Plano inclinado (pendiente máxima 25% admitida hasta 5 cm)",
            "longitud_minima_metros": round(longitud_cm / 100, 2),
            "anchura_minima_metros": 1.20,
            "coste_obra_estimado_eur": 350.0
        }, indent=2, ensure_ascii=False)

    altura_m = altura_escalon_cm / 100.0
    longitud_al_10 = altura_m / 0.10
    if longitud_al_10 < 3.0:
        pendiente = "10%"
        longitud_m = round(longitud_al_10, 2)
    else:
        pendiente = "8%"
        longitud_m = round(altura_m / 0.08, 2)

    coste_obra = max(600.0, round(longitud_m * 450.0, 2))

    return json.dumps({
        "desnivel_cm": altura_escalon_cm,
        "requiere_rampa": True,
        "pendiente_maxima_cte": pendiente,
        "longitud_rampa_metros": longitud_m,
        "anchura_libre_minima_metros": 1.20,
        "meseta_embarque_desembarque": "1,20 m x 1,20 m libre de barrido de puerta",
        "coste_obra_estimado_eur": coste_obra
    }, indent=2, ensure_ascii=False)


@tool
def registrar_expediente(
    actividad: str,
    superficie_m2: float,
    dictamen_preliminar: str,
    presupuesto_total_eur: float,
    riesgos_detectados: str
) -> str:
    """
    Acción autónoma: Registra un nuevo expediente de estudio previo en el CRM interno
    (outputs/expedientes.json) dejándolo en estado 'PENDIENTE_REVISION_INGENIERO'.

    Args:
        actividad: Descripción del negocio que se desea abrir.
        superficie_m2: Superficie del local en m².
        dictamen_preliminar: Debe ser 'VIABLE', 'VIABLE_CON_OBRAS' o 'INVIABLE_CRITICO'.
        presupuesto_total_eur: Importe total calculado del presupuesto en euros.
        riesgos_detectados: Resumen breve de los puntos críticos o incumplimientos normativos.
    """
    expediente_id = f"EXP-2026-{str(uuid.uuid4())[:6].upper()}"
    nuevo_registro = {
        "expediente_id": expediente_id,
        "fecha_creacion": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "actividad": actividad,
        "superficie_m2": superficie_m2,
        "dictamen_preliminar": dictamen_preliminar.upper(),
        "presupuesto_total_eur": presupuesto_total_eur,
        "riesgos_detectados": riesgos_detectados,
        "estado": "PENDIENTE_REVISION_INGENIERO",
        "revisado_por": None
    }

    expedientes = []
    if os.path.exists(EXPEDIENTES_FILE):
        try:
            with open(EXPEDIENTES_FILE, "r", encoding="utf-8") as f:
                expedientes = json.load(f)
        except json.JSONDecodeError:
            expedientes = []

    expedientes.append(nuevo_registro)

    with open(EXPEDIENTES_FILE, "w", encoding="utf-8") as f:
        json.dump(expedientes, f, indent=2, ensure_ascii=False)

    return f"Expediente registrado correctamente en CRM con ID: {expediente_id} (Estado: PENDIENTE_REVISION_INGENIERO)."


@tool
def generar_borrador_informe(
    expediente_id: str,
    actividad: str,
    superficie_m2: float,
    dictamen_preliminar: str,
    analisis_normativo_detallado: str,
    desglose_economico: str,
    puntos_revision_ingeniero: str
) -> str:
    """
    Acción autónoma: Genera y guarda el documento formal en Markdown con el borrador del
    Informe Técnico de Viabilidad para que el Ingeniero Director lo revise y firme.

    Args:
        expediente_id: El ID exacto devuelto por registrar_expediente.
        actividad: Negocio solicitado.
        superficie_m2: Metros cuadrados del local.
        dictamen_preliminar: 'VIABLE', 'VIABLE_CON_OBRAS' o 'INVIABLE_CRITICO'.
        analisis_normativo_detallado: Texto estructurado con el cumplimiento de alturas, humos, accesibilidad y acústica.
        desglose_economico: Resumen de honorarios, tasas y presupuesto total.
        puntos_revision_ingeniero: Lista de aspectos críticos que el ingeniero colegiado debe validar en visita técnica.
    """
    fecha_hoy = datetime.now().strftime("%d/%m/%Y")
    nombre_archivo = f"Borrador_{expediente_id}.md"
    ruta_archivo = os.path.join(INFORMES_DIR, nombre_archivo)

    contenido_md = f"""# INFORME PREVIO DE VIABILIDAD NORMATIVA Y PRESUPUESTO
**Referencia de Expediente:** `{expediente_id}`  
**Fecha de emisión:** {fecha_hoy}  
**Consultoría Técnica:** AdecúaTech Ingeniería S.L.  
**Estado del documento:** ⚠️ BORRADOR AUTOMATIZADO — PENDIENTE DE REVISIÓN Y FIRMA POR INGENIERO COLEGIADO

---

## 1. Datos Generales de la Actuación
- **Actividad solicitada:** {actividad}
- **Superficie del local:** {superficie_m2} m²
- **Dictamen Preliminar:** **{dictamen_preliminar}**

---

## 2. Análisis Técnico y Normativo (CTE y Ordenanzas Municipales)
{analisis_normativo_detallado}

---

## 3. Estimación Económica (Honorarios y Tasas)
{desglose_economico}

---

## 4. Puntos Críticos para Validación Humana (Human-in-the-Loop)
> *Nota interna para el Ingeniero Director antes de emitir documento definitivo al cliente:*

{puntos_revision_ingeniero}

---
*Documento generado automáticamente por el Copiloto Técnico de AdecúaTech Ingeniería S.L.*
"""

    with open(ruta_archivo, "w", encoding="utf-8") as f:
        f.write(contenido_md)

    return f"Borrador de informe técnico guardado en: outputs/informes/{nombre_archivo}"


@tool
def consultar_o_actualizar_expediente(
    expediente_id: str,
    nuevo_estado: str = "",
    ingeniero_revisor: str = "",
    notas_validacion: str = ""
) -> str:
    """
    Consulta un expediente en el CRM o actualiza su estado tras la revisión humana
    del ingeniero colegiado (ej. 'APROBADO_INGENIERO' o 'RECHAZADO_INVIABLE').

    Args:
        expediente_id: ID del expediente (ej. 'EXP-2026-52CFEA'). Si se pasa 'TODOS', lista todos.
        nuevo_estado: Opcional. Nuevo estado del expediente si se va a actualizar.
        ingeniero_revisor: Opcional. Nombre/colegiado del ingeniero que valida.
        notas_validacion: Opcional. Observaciones técnicas añadidas por el ingeniero.
    """
    if not os.path.exists(EXPEDIENTES_FILE):
        return "No hay expedientes registrados todavía en el CRM."

    with open(EXPEDIENTES_FILE, "r", encoding="utf-8") as f:
        expedientes = json.load(f)

    if expediente_id.strip().upper() == "TODOS":
        return json.dumps(expedientes, indent=2, ensure_ascii=False)

    for exp in expedientes:
        if exp["expediente_id"].upper() == expediente_id.strip().upper():
            if nuevo_estado:
                exp["estado"] = nuevo_estado.strip().upper()
                exp["fecha_revision"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if ingeniero_revisor:
                exp["revisado_por"] = ingeniero_revisor.strip()
            if notas_validacion:
                exp["notas_ingeniero"] = notas_validacion.strip()

            with open(EXPEDIENTES_FILE, "w", encoding="utf-8") as f:
                json.dump(expedientes, f, indent=2, ensure_ascii=False)

            return json.dumps(exp, indent=2, ensure_ascii=False)

    return f"No se encontró ningún expediente con ID {expediente_id}."


@tool
def generar_borrador_email_cliente(
    expediente_id: str,
    nombre_cliente: str,
    resumen_conclusiones: str
) -> str:
    """
    Acción autónoma: Redacta y guarda el borrador de correo electrónico comercial listo
    para enviar al cliente con los resultados del estudio previo y presupuesto.

    Args:
        expediente_id: ID del expediente asociado.
        nombre_cliente: Nombre del cliente o emprendedor (si no se conoce, usar 'Estimado/a cliente').
        resumen_conclusiones: Puntos clave de viabilidad, requisitos y presupuesto total.
    """
    nombre_archivo = f"Email_{expediente_id}.md"
    ruta_archivo = os.path.join(EMAILS_DIR, nombre_archivo)

    email_texto = f"""**Asunto:** Estudio Previo de Viabilidad y Presupuesto de Licencia — Ref. {expediente_id}

Hola {nombre_cliente},

Desde el departamento técnico de **AdecúaTech Ingeniería S.L.** hemos completado el análisis previo de viabilidad normativa (Código Técnico de la Edificación y Ordenanzas Municipales) para tu proyecto con referencia **{expediente_id}**.

### Resumen del Estudio Técnico y Económico
{resumen_conclusiones}

### Próximos pasos
Quedamos a tu disposición para agendar una visita técnica *in situ* al local, verificar medidas definitivas y arrancar la redacción del proyecto de apertura.

Un cordial saludo,  
**Departamento de Licencias y Proyectos**  
AdecúaTech Ingeniería S.L.
"""

    with open(ruta_archivo, "w", encoding="utf-8") as f:
        f.write(email_texto)

    return f"Borrador de correo comercial guardado en: outputs/emails/{nombre_archivo}"