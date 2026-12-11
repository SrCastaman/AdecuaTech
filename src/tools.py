import ipaddress
import json
import os
import re
import socket
import sqlite3
import uuid
from datetime import datetime
from typing import Literal
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from curl_cffi import requests as cffi_requests
from langchain_core.tools import tool
from patchright.sync_api import sync_playwright
from pydantic import BaseModel, Field, field_validator

from src.db import (
    EXPEDIENTES_DB_FILE,
    OUTPUTS_DIR,
    get_expediente,
    insert_expediente,
    list_expedientes,
    update_expediente,
)
from src.rag import get_rag

EXPEDIENTES_FILE = EXPEDIENTES_DB_FILE
INFORMES_DIR = os.path.join(OUTPUTS_DIR, "informes")
EMAILS_DIR = os.path.join(OUTPUTS_DIR, "emails")

os.makedirs(INFORMES_DIR, exist_ok=True)
os.makedirs(EMAILS_DIR, exist_ok=True)

EXPEDIENTE_ID_PATTERN = re.compile(r"^EXP-\d{4}-[A-Z0-9]{6}$")
VALID_DICTAMENES = {"VIABLE", "VIABLE_CON_OBRAS", "INVIABLE_CRITICO"}
VALID_ESTADOS = {
    "PENDIENTE_REVISION_INGENIERO",
    "APROBADO_INGENIERO",
    "RECHAZADO_INVIABLE",
    "EN_SUBSANACION",
}
ANTI_BOT_KEYWORDS = ("captcha", "datadome", "verify you are human", "attention required! | cloudflare")
MAX_REDIRECTS = 5
MAX_SCRAPE_CHARS = 4000
ESTADO_DOCUMENTO_TEXTO = {
    "PENDIENTE_REVISION_INGENIERO": "⚠️ BORRADOR PRELIMINAR AUTOMATIZADO — PENDIENTE DE REVISIÓN Y FIRMA POR INGENIERO COLEGIADO",
    "APROBADO_INGENIERO": "✅ APROBADO POR INGENIERO COLEGIADO — Documento validado",
    "EN_SUBSANACION": "⚠️ EN SUBSANACIÓN — Pendiente de correcciones",
    "RECHAZADO_INVIABLE": "❌ RECHAZADO — Inviable según revisión del ingeniero",
}


def validate_public_url(url: str) -> str:
    """
    Valida que la URL use http/https y no apunte a hosts internos o IPs privadas (protección SSRF).
    """
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Solo se permiten URLs con esquema http:// o https://.")
    if not parsed.hostname:
        raise ValueError("La URL no contiene un nombre de host válido.")

    hostname = parsed.hostname.lower()
    if hostname in ("localhost", "localhost.localdomain") or hostname.endswith((".local", ".internal")):
        raise ValueError("Acceso bloqueado a host interno o local.")

    try:
        addr_info = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror as exc:
        raise ValueError(f"No se pudo resolver el host '{hostname}': {exc}") from exc

    for info in addr_info:
        ip_str = info[4][0].split("%")[0]
        ip_obj = ipaddress.ip_address(ip_str)
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_reserved
            or ip_obj.is_multicast
            or ip_obj.is_unspecified
        ):
            raise ValueError(f"Acceso bloqueado por política SSRF a IP no pública ({ip_str}).")

    return cleaned


def _extract_clean_text_from_html(html: str) -> tuple[str, str]:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header", "noscript", "svg"]):
        tag.decompose()
    titulo = soup.title.string.strip() if soup.title and soup.title.string else "Sin título"
    texto_limpio = re.sub(r"\s+", " ", soup.get_text(separator=" ")).strip()
    return titulo, texto_limpio


def _is_blocked_or_empty(texto_limpio: str) -> bool:
    lowered = texto_limpio.lower()
    return len(texto_limpio) < 200 or any(k in lowered for k in ANTI_BOT_KEYWORDS)


@tool
def extraer_datos_url_local(url: str) -> str:
    """
    Extrae el título y la descripción técnica de un anuncio de local comercial.
    Valida la URL frente a SSRF, intenta una descarga ligera con curl_cffi y recurre
    a Patchright (Chromium) si la página requiere renderizado JavaScript.
    """
    try:
        safe_url = validate_public_url(url)
    except ValueError as e:
        return f"URL_INVALIDA: {e}"

    # Paso 1: Intento rápido sin levantar Chromium.
    # Se siguen las redirecciones manualmente para validar cada destino ANTES de
    # solicitar la siguiente URL y evitar SSRF por redirect.
    try:
        current_url = safe_url
        resp = None
        for _ in range(MAX_REDIRECTS + 1):
            resp = cffi_requests.get(
                current_url,
                impersonate="chrome",
                timeout=10,
                allow_redirects=False,
            )
            if resp.status_code in (301, 302, 303, 307, 308):
                location = resp.headers.get("location")
                if not location:
                    break
                current_url = urljoin(current_url, location)
                validate_public_url(current_url)
                continue
            break

        if resp is not None and resp.status_code == 200 and resp.text:
            titulo, texto_limpio = _extract_clean_text_from_html(resp.text)
            if not _is_blocked_or_empty(texto_limpio):
                return (
                    f"URL analizada: {safe_url}\n"
                    f"Título del anuncio: {titulo}\n"
                    f"Contenido extraído:\n{texto_limpio[:MAX_SCRAPE_CHARS]}"
                )
    except ValueError as e:
        return f"URL_INVALIDA: {e}"
    except Exception:
        pass

    # Paso 2: Fallback con Chromium headless para SPAs o hidratación JS.
    # Se interceptan todas las peticiones del navegador y se abortan las que
    # apunten a hosts no públicos, incluidas redirecciones y subrecursos.
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            try:
                context = browser.new_context(locale="es-ES")
                validated_hosts: set[str] = set()

                def _guardar_ruta(route):
                    request_url = route.request.url
                    parsed_request = urlparse(request_url)
                    if parsed_request.scheme not in ("http", "https"):
                        route.continue_()
                        return
                    host = (parsed_request.hostname or "").lower()
                    if host and host in validated_hosts:
                        route.continue_()
                        return
                    try:
                        validate_public_url(request_url)
                    except ValueError:
                        route.abort()
                        return
                    if host:
                        validated_hosts.add(host)
                    route.continue_()

                context.route("**/*", _guardar_ruta)
                page = context.new_page()
                page.goto(safe_url, wait_until="domcontentloaded", timeout=20000)
                page.wait_for_timeout(2500)
                validate_public_url(page.url)
                html = page.content()
            finally:
                browser.close()

        titulo, texto_limpio = _extract_clean_text_from_html(html)
        if _is_blocked_or_empty(texto_limpio):
            return (
                f"ACCESO_BLOQUEADO: El portal ({safe_url}) requiere verificación interactiva o anti-bot. "
                "Solicita al usuario que copie y pegue el texto de la descripción del anuncio."
            )

        return (
            f"URL analizada: {safe_url}\n"
            f"Título del anuncio: {titulo}\n"
            f"Contenido extraído:\n{texto_limpio[:MAX_SCRAPE_CHARS]}"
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
    """
    rag = get_rag()
    return rag.search(consulta, n_results=6)


class PresupuestoTecnicoInput(BaseModel):
    superficie_m2: float = Field(gt=0, le=50000, description="Superficie útil del local en m².")
    tipo_actividad: Literal["inocua", "calificada"] = Field(
        description="Debe ser 'inocua' (Declaración Responsable) o 'calificada' (Licencia de Actividad)."
    )
    requiere_estudio_acustico: bool = Field(
        default=False,
        description="True si es actividad Tipo 2 o 3 (hostelería/música/gimnasio) con viviendas colindantes.",
    )
    requiere_proyecto_electrico: bool = Field(
        default=False,
        description="True si el aforo supera 50 personas o potencia > 10 kW.",
    )

    @field_validator("tipo_actividad", mode="before")
    @classmethod
    def _normalizar_tipo_actividad(cls, value: object) -> object:
        return str(value).strip().lower() if value is not None else value


@tool(args_schema=PresupuestoTecnicoInput)
def calcular_presupuesto_tecnico(
    superficie_m2: float,
    tipo_actividad: str,
    requiere_estudio_acustico: bool = False,
    requiere_proyecto_electrico: bool = False,
) -> str:
    """
    Calcula de forma exacta y determinista el presupuesto de honorarios de ingeniería,
    estudios complementarios, IVA (21%) y tasas municipales estimadas según el tarifario 2026.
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
        "superficie_m2": round(superficie_m2, 2),
        "honorarios_ingenieria_sin_iva": honorarios_base,
        "estudio_acustico_in_situ": coste_acustico,
        "proyecto_baja_tension": coste_electrico,
        "base_imponible_total": subtotal_imponible,
        "iva_21_por_ciento": iva,
        "tasas_municipales_exentas_iva": tasas_municipales,
        "presupuesto_total_estimado_eur": total_con_iva_y_tasas,
        "plazo_entrega_proyecto_dias_habiles": plazo_dias,
    }
    return json.dumps(desglose, indent=2, ensure_ascii=False)


class PresupuestoObraInput(BaseModel):
    longitud_rampa_m: float = Field(default=0.0, ge=0.0, description="Longitud de rampa accesible en metros (450 €/m, mín. 600 €).")
    incluir_plano_inclinado: bool = Field(default=False, description="True si el escalón ≤ 5 cm se resuelve con plano inclinado (350 €).")
    sustituir_puerta_entrada: bool = Field(default=False, description="True si requiere puerta con paso libre ≥ 0,80 m (550 €).")
    reforma_aseo_pmr: bool = Field(default=False, description="True si requiere adaptar aseo a PMR (2.800 €).")
    incluir_extraccion_humos: bool = Field(default=False, description="True si requiere instalar conducto de extracción de humos a cubierta con campana y extractor (4.200 €).")
    m2_trasdosado_acustico: float = Field(default=0.0, ge=0.0, description="Superficie en m² de trasdosado acústico en medianeras (65 €/m²).")
    m2_techo_acustico: float = Field(default=0.0, ge=0.0, description="Superficie en m² de techo acústico suspendido (85 €/m²).")
    incluir_limitador_acustico: bool = Field(default=False, description="True si es actividad Tipo 3 con música (1.450 €).")
    incluir_kit_incendios: bool = Field(default=False, description="True para incluir kit básico de extintores, emergencia y señalización (380 €).")


@tool(args_schema=PresupuestoObraInput)
def calcular_presupuesto_obra(
    longitud_rampa_m: float = 0.0,
    incluir_plano_inclinado: bool = False,
    sustituir_puerta_entrada: bool = False,
    reforma_aseo_pmr: bool = False,
    incluir_extraccion_humos: bool = False,
    m2_trasdosado_acustico: float = 0.0,
    m2_techo_acustico: float = 0.0,
    incluir_limitador_acustico: bool = False,
    incluir_kit_incendios: bool = False,
) -> str:
    """
    Calcula de forma determinista el Presupuesto de Ejecución Material (PEM) orientativo
    de las obras de adaptación y medidas correctoras según el tarifario de obra 2026.
    """
    partidas: list[dict[str, float | str]] = []

    if longitud_rampa_m > 0:
        coste_rampa = max(600.0, round(longitud_rampa_m * 450.0, 2))
        partidas.append({"concepto": f"Rampa accesible ({longitud_rampa_m:.2f} ml)", "importe_eur": coste_rampa})
    elif incluir_plano_inclinado:
        partidas.append({"concepto": "Plano inclinado acceso (escalón ≤ 5 cm)", "importe_eur": 350.0})

    if sustituir_puerta_entrada:
        partidas.append({"concepto": "Sustitución puerta entrada paso ≥ 0,80 m", "importe_eur": 550.0})
    if reforma_aseo_pmr:
        partidas.append({"concepto": "Reforma integral aseo accesible PMR", "importe_eur": 2800.0})
    if incluir_extraccion_humos:
        partidas.append({"concepto": "Instalación extracción de humos a cubierta (conducto EI-30, campana y extractor)", "importe_eur": 4200.0})
    if m2_trasdosado_acustico > 0:
        partidas.append({
            "concepto": f"Trasdosado acústico ({m2_trasdosado_acustico:.1f} m²)",
            "importe_eur": round(m2_trasdosado_acustico * 65.0, 2),
        })
    if m2_techo_acustico > 0:
        partidas.append({
            "concepto": f"Techo acústico suspendido ({m2_techo_acustico:.1f} m²)",
            "importe_eur": round(m2_techo_acustico * 85.0, 2),
        })
    if incluir_limitador_acustico:
        partidas.append({"concepto": "Limitador-controlador acústico homologado", "importe_eur": 1450.0})
    if incluir_kit_incendios:
        partidas.append({"concepto": "Kit básico seguridad contra incendios (CTE DB-SI)", "importe_eur": 380.0})

    total_pem = round(sum(float(p["importe_eur"]) for p in partidas), 2)
    return json.dumps(
        {
            "partidas": partidas,
            "pem_total_estimado_sin_iva_eur": total_pem,
            "nota": "Precios orientativos de ejecución material (sin IVA ni beneficio industrial).",
        },
        indent=2,
        ensure_ascii=False,
    )


class RampaInput(BaseModel):
    altura_escalon_cm: float = Field(ge=0, le=500, description="Altura del escalón o desnivel en centímetros.")


@tool(args_schema=RampaInput)
def calcular_rampa_accesible(altura_escalon_cm: float) -> str:
    """
    Calcula por geometría reglamentaria (CTE DB-SUA 9) si un desnivel/escalón en el acceso
    necesita rampa accesible, la pendiente máxima permitida, la longitud exacta en metros
    y el coste estimado de ejecución material.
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
            "coste_obra_estimado_eur": 350.0,
        }, indent=2, ensure_ascii=False)

    altura_m = altura_escalon_cm / 100.0
    longitud_al_10 = altura_m / 0.10
    longitud_al_8 = altura_m / 0.08

    if longitud_al_10 < 3.0:
        pendiente = "10%"
        longitud_m = round(longitud_al_10, 2)
    elif longitud_al_8 <= 6.0:
        pendiente = "8%"
        longitud_m = round(longitud_al_8, 2)
    else:
        pendiente = "6%"
        longitud_m = round(altura_m / 0.06, 2)

    coste_obra = max(600.0, round(longitud_m * 450.0, 2))

    resultado = {
        "desnivel_cm": altura_escalon_cm,
        "requiere_rampa": True,
        "pendiente_maxima_cte": pendiente,
        "longitud_rampa_metros": longitud_m,
        "anchura_libre_minima_metros": 1.20,
        "meseta_embarque_desembarque": "1,20 m x 1,20 m libre de barrido de puerta",
        "coste_obra_estimado_eur": coste_obra,
    }
    if altura_escalon_cm > 55.0 or longitud_m > 9.0:
        resultado["advertencia_cte"] = (
            "Desnivel > 55 cm o tramo > 9 m: exige mesetas intermedias de descanso (1,50 m) "
            "o valorar plataforma elevadora accesible si no hay desarrollo espacial suficiente."
        )

    return json.dumps(resultado, indent=2, ensure_ascii=False)


class RegistrarExpedienteInput(BaseModel):
    actividad: str = Field(min_length=2, description="Descripción del negocio que se desea abrir.")
    superficie_m2: float = Field(gt=0, le=50000, description="Superficie del local en m².")
    dictamen_preliminar: Literal["VIABLE", "VIABLE_CON_OBRAS", "INVIABLE_CRITICO"] = Field(
        description="Debe ser 'VIABLE', 'VIABLE_CON_OBRAS' o 'INVIABLE_CRITICO'."
    )
    presupuesto_total_eur: float = Field(gt=0, description="Importe total de licencia calculado (> 0 €).")
    riesgos_detectados: str = Field(min_length=3, description="Resumen breve de puntos críticos o incumplimientos.")
    municipio: str = Field(default="", description="Municipio donde se ubica el local (si se conoce).")
    presupuesto_obra_eur: float = Field(default=0.0, ge=0.0, description="PEM estimado de obra de adaptación si aplica.")
    desglose_json: str = Field(
        default="",
        description="JSON exacto devuelto por calcular_presupuesto_tecnico (opcional, para guardar el desglose).",
    )

    @field_validator("dictamen_preliminar", mode="before")
    @classmethod
    def _normalizar_dictamen(cls, value: object) -> object:
        return str(value).strip().upper() if value is not None else value


@tool(args_schema=RegistrarExpedienteInput)
def registrar_expediente(
    actividad: str,
    superficie_m2: float,
    dictamen_preliminar: str,
    presupuesto_total_eur: float,
    riesgos_detectados: str,
    municipio: str = "",
    presupuesto_obra_eur: float = 0.0,
    desglose_json: str = "",
) -> str:
    """
    Acción autónoma: Registra un nuevo expediente de estudio previo en el CRM interno (SQLite)
    dejándolo en estado 'PENDIENTE_REVISION_INGENIERO'.
    """
    dictamen = dictamen_preliminar.strip().upper()
    if dictamen not in VALID_DICTAMENES:
        return f"Error: dictamen_preliminar debe ser uno de {sorted(VALID_DICTAMENES)}."

    desglose_presupuesto = None
    if desglose_json.strip():
        try:
            parsed_desglose = json.loads(desglose_json)
        except json.JSONDecodeError:
            return "Error: desglose_json no contiene un JSON válido."
        if not isinstance(parsed_desglose, dict):
            return "Error: desglose_json debe ser un objeto JSON."
        desglose_presupuesto = parsed_desglose

    expediente_id = ""
    ultimo_error: Exception | None = None
    for _ in range(5):
        candidato = f"EXP-{datetime.now().year}-{str(uuid.uuid4())[:6].upper()}"
        try:
            insert_expediente(
                expediente_id=candidato,
                actividad=actividad.strip(),
                superficie_m2=superficie_m2,
                dictamen_preliminar=dictamen,
                presupuesto_total_eur=presupuesto_total_eur,
                riesgos_detectados=riesgos_detectados,
                municipio=municipio,
                presupuesto_obra_eur=presupuesto_obra_eur,
                desglose_presupuesto=desglose_presupuesto,
            )
            expediente_id = candidato
            break
        except sqlite3.IntegrityError as exc:
            ultimo_error = exc

    if not expediente_id:
        return (
            "Error: no se pudo generar un identificador de expediente único tras varios intentos. "
            f"Detalle: {ultimo_error}"
        )

    # Crear borrador base inmediato para garantizar sincronía con el CRM aunque el LLM omita el paso final
    fecha_hoy = datetime.now().strftime("%d/%m/%Y")
    nombre_archivo = f"Borrador_{expediente_id}.md"
    ruta_archivo = os.path.join(INFORMES_DIR, nombre_archivo)
    municipio_linea = f"- **Municipio:** {municipio.strip()}\n" if municipio.strip() else ""
    obra_linea = (
        f"- **PEM estimado de obra de adaptación (sin IVA):** {presupuesto_obra_eur:.2f} €\n"
        if presupuesto_obra_eur > 0
        else ""
    )
    borrador_base = f"""# INFORME PREVIO DE VIABILIDAD NORMATIVA Y PRESUPUESTO
**Referencia de Expediente:** `{expediente_id}`  
**Fecha de emisión:** {fecha_hoy}  
**Consultoría Técnica:** AdecúaTech Ingeniería S.L.  
**Estado del documento:** ⚠️ BORRADOR PRELIMINAR AUTOMATIZADO — PENDIENTE DE REVISIÓN Y FIRMA POR INGENIERO COLEGIADO

---

## 1. Datos Generales de la Actuación
- **Actividad solicitada:** {actividad.strip()}
- **Superficie del local:** {superficie_m2} m²
{municipio_linea}- **Dictamen Preliminar:** **{dictamen}**

---

## 2. Resumen Técnico y Riesgos Detectados
{riesgos_detectados.strip()}

---

## 3. Estimación Económica
- **Presupuesto total estimado de licencia (honorarios + IVA + tasas):** {presupuesto_total_eur:.2f} €
{obra_linea}
---
*Borrador preliminar generado automáticamente al registrar el expediente.*
"""
    with open(ruta_archivo, "w", encoding="utf-8") as f:
        f.write(borrador_base)

    return (
        f"Expediente registrado correctamente en CRM con ID: {expediente_id} "
        f"(Estado: PENDIENTE_REVISION_INGENIERO, Presupuesto licencia: {presupuesto_total_eur:.2f} €). "
        f"SIGUIENTE PASO OBLIGATORIO: Llama ahora a `generar_borrador_informe` con "
        f"expediente_id='{expediente_id}' para completar el informe técnico detallado."
    )


class GenerarBorradorInformeInput(BaseModel):
    expediente_id: str = Field(description="El ID exacto devuelto por registrar_expediente (ej. EXP-2026-52CFEA).")
    actividad: str = Field(min_length=2, description="Negocio solicitado.")
    superficie_m2: float = Field(gt=0, description="Metros cuadrados del local.")
    dictamen_preliminar: Literal["VIABLE", "VIABLE_CON_OBRAS", "INVIABLE_CRITICO"]
    analisis_normativo_detallado: str = Field(min_length=10, description="Análisis de alturas, humos, accesibilidad y acústica.")
    desglose_economico: str = Field(min_length=5, description="Resumen de honorarios, IVA, tasas y presupuesto total.")
    puntos_revision_ingeniero: str = Field(min_length=5, description="Lista de aspectos críticos a validar en visita técnica.")

    @field_validator("dictamen_preliminar", mode="before")
    @classmethod
    def _normalizar_dictamen(cls, value: object) -> object:
        return str(value).strip().upper() if value is not None else value


@tool(args_schema=GenerarBorradorInformeInput)
def generar_borrador_informe(
    expediente_id: str,
    actividad: str,
    superficie_m2: float,
    dictamen_preliminar: str,
    analisis_normativo_detallado: str,
    desglose_economico: str,
    puntos_revision_ingeniero: str,
) -> str:
    """
    Acción autónoma: Genera y guarda el documento formal en Markdown con el borrador del
    Informe Técnico de Viabilidad para que el Ingeniero Director lo revise y firme.
    """
    clean_id = expediente_id.strip().upper()
    if not EXPEDIENTE_ID_PATTERN.match(clean_id):
        return f"ERROR: '{expediente_id}' no es un ID válido (formato esperado: EXP-YYYY-XXXXXX)."

    expediente = get_expediente(clean_id)
    if not expediente:
        return f"ERROR: El expediente '{clean_id}' no existe en el CRM. Llama primero a registrar_expediente."

    fecha_hoy = datetime.now().strftime("%d/%m/%Y")
    nombre_archivo = f"Borrador_{clean_id}.md"
    ruta_archivo = os.path.join(INFORMES_DIR, nombre_archivo)
    municipio_linea = f"- **Municipio:** {expediente['municipio']}\n" if expediente.get("municipio") else ""

    contenido_md = f"""# INFORME PREVIO DE VIABILIDAD NORMATIVA Y PRESUPUESTO
**Referencia de Expediente:** `{clean_id}`  
**Fecha de emisión:** {fecha_hoy}  
**Consultoría Técnica:** AdecúaTech Ingeniería S.L.  
**Estado del documento:** ⚠️ BORRADOR AUTOMATIZADO — PENDIENTE DE REVISIÓN Y FIRMA POR INGENIERO COLEGIADO

---

## 1. Datos Generales de la Actuación
- **Actividad solicitada:** {actividad}
- **Superficie del local:** {superficie_m2} m²
{municipio_linea}- **Dictamen Preliminar:** **{dictamen_preliminar}**

---

## 2. Análisis Técnico y Normativo (CTE y Ordenanzas Municipales)
{analisis_normativo_detallado}

---

## 3. Estimación Económica (Honorarios, Tasas y Obras)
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


def actualizar_estado_informe(
    expediente_id: str,
    estado: str,
    ingeniero_revisor: str,
    notas_validacion: str = "",
) -> str | None:
    """
    Refleja en el borrador Markdown el resultado de la validación humana.
    No regenera el contenido técnico: actualiza la cabecera de estado y añade
    un bloque de trazabilidad con revisor, fecha y notas.
    Devuelve la ruta actualizada o None si el informe no existe.
    """
    clean_id = expediente_id.strip().upper()
    if not EXPEDIENTE_ID_PATTERN.match(clean_id):
        return None

    ruta_archivo = os.path.join(INFORMES_DIR, f"Borrador_{clean_id}.md")
    if not os.path.exists(ruta_archivo):
        return None

    estado_norm = estado.strip().upper()
    estado_texto = ESTADO_DOCUMENTO_TEXTO.get(
        estado_norm, f"ESTADO: {estado_norm or 'NO INDICADO'}"
    )
    fecha = datetime.now().strftime("%d/%m/%Y %H:%M")

    with open(ruta_archivo, "r", encoding="utf-8") as f:
        contenido = f.read()

    contenido = re.sub(
        r"\*\*Estado del documento:\*\*.*",
        f"**Estado del documento:** {estado_texto}",
        contenido,
        count=1,
    )
    contenido = re.sub(
        r"\n---\n\n## Validación del Ingeniero Colegiado.*$",
        "",
        contenido,
        flags=re.DOTALL,
    )
    contenido = contenido.rstrip() + (
        "\n\n---\n\n"
        "## Validación del Ingeniero Colegiado\n"
        f"- **Estado:** `{estado_norm}`\n"
        f"- **Revisor:** {ingeniero_revisor.strip() or 'No indicado'}\n"
        f"- **Fecha:** {fecha}\n"
        f"- **Notas:** {notas_validacion.strip() or 'Sin notas adicionales.'}\n"
    )

    with open(ruta_archivo, "w", encoding="utf-8") as f:
        f.write(contenido)
    return ruta_archivo


@tool
def consultar_o_actualizar_expediente(
    expediente_id: str,
    nuevo_estado: str = "",
    ingeniero_revisor: str = "",
    notas_validacion: str = "",
) -> str:
    """
    Consulta un expediente en el CRM o actualiza su estado tras la revisión humana
    del ingeniero colegiado (ej. 'APROBADO_INGENIERO', 'RECHAZADO_INVIABLE' o 'EN_SUBSANACION').
    Si se pasa 'TODOS', lista todos los expedientes.
    """
    clean_id = expediente_id.strip().upper()
    if clean_id == "TODOS":
        expedientes = list_expedientes()
        if not expedientes:
            return "No hay expedientes registrados todavía en el CRM."
        return json.dumps(expedientes, indent=2, ensure_ascii=False)

    if nuevo_estado.strip():
        estado_norm = nuevo_estado.strip().upper()
        if estado_norm not in VALID_ESTADOS:
            return f"Error: nuevo_estado debe ser uno de {sorted(VALID_ESTADOS)}."
        if not ingeniero_revisor.strip():
            return (
                "ERROR: Para cambiar el estado de un expediente es obligatorio indicar "
                "`ingeniero_revisor` (nombre o nº de colegiado). La validación es Human-in-the-Loop."
            )
        updated = update_expediente(
            expediente_id=clean_id,
            nuevo_estado=estado_norm,
            ingeniero_revisor=ingeniero_revisor,
            notas_validacion=notas_validacion,
        )
        if not updated:
            return f"No se encontró ningún expediente con ID {expediente_id}."
        return json.dumps(updated, indent=2, ensure_ascii=False)

    exp = get_expediente(clean_id)
    if not exp:
        return f"No se encontró ningún expediente con ID {expediente_id}."
    return json.dumps(exp, indent=2, ensure_ascii=False)


class GenerarEmailClienteInput(BaseModel):
    expediente_id: str = Field(description="ID exacto del expediente (ej. EXP-2026-52CFEA), NO su estado.")
    nombre_cliente: str = Field(default="Estimado/a cliente", description="Nombre del cliente o emprendedor.")
    resumen_conclusiones: str = Field(min_length=10, description="Puntos clave de viabilidad, requisitos y presupuesto total.")


@tool(args_schema=GenerarEmailClienteInput)
def generar_borrador_email_cliente(
    expediente_id: str,
    nombre_cliente: str,
    resumen_conclusiones: str,
) -> str:
    """
    Acción autónoma: Redacta y guarda el borrador de correo electrónico comercial listo
    para enviar al cliente con los resultados del estudio previo y presupuesto.
    """
    clean_id = expediente_id.strip().upper()
    if not EXPEDIENTE_ID_PATTERN.match(clean_id):
        return (
            f"ERROR: '{expediente_id}' no es un ID de expediente válido (ej. EXP-2026-52CFEA). "
            "No pases el estado ni otro texto como expediente_id."
        )

    expediente = get_expediente(clean_id)
    if not expediente:
        return f"ERROR: No existe el expediente {clean_id} en el CRM."

    estado_actual = expediente["estado"]
    if estado_actual != "APROBADO_INGENIERO":
        return (
            f"BLOQUEO HITL: No se puede generar el borrador de email para el expediente {clean_id} "
            f"porque su estado actual es '{estado_actual}'. "
            "Debe ser aprobado primero por un ingeniero colegiado (estado 'APROBADO_INGENIERO') "
            "desde la pestaña 'Revisión Ingeniero (HITL)'."
        )
    aviso_revision = ""

    nombre_archivo = f"Email_{clean_id}.md"
    ruta_archivo = os.path.join(EMAILS_DIR, nombre_archivo)

    cliente_limpio = nombre_cliente.strip() or "Estimado/a cliente"
    saludo = (
        f"{cliente_limpio},"
        if cliente_limpio.lower().startswith(("estimado", "estimada"))
        else f"Hola {cliente_limpio},"
    )

    if expediente["dictamen_preliminar"] == "INVIABLE_CRITICO":
        proximos_pasos = (
            "Dado que el local presenta limitaciones críticas para la actividad solicitada, quedamos a tu "
            "disposición para valorar actividades alternativas compatibles (p. ej. sin cocción de grasas) "
            "o analizar otro local candidato que cumpla con los requisitos del CTE."
        )
    else:
        proximos_pasos = (
            "Quedamos a tu disposición para agendar una visita técnica *in situ* al local, verificar "
            "medidas definitivas y arrancar la redacción del proyecto de apertura."
        )

    email_texto = f"""{aviso_revision}**Asunto:** Estudio Previo de Viabilidad y Presupuesto de Licencia — Ref. {clean_id}

{saludo}

Desde el departamento técnico de **AdecúaTech Ingeniería S.L.** hemos completado el análisis previo de viabilidad normativa (Código Técnico de la Edificación y Ordenanzas Municipales) para tu proyecto con referencia **{clean_id}** ({expediente['actividad']}, {expediente['superficie_m2']} m²).

### Resumen del Estudio Técnico y Económico
{resumen_conclusiones}

### Próximos pasos
{proximos_pasos}

Un cordial saludo,  
**Departamento de Licencias y Proyectos**  
AdecúaTech Ingeniería S.L.
"""

    with open(ruta_archivo, "w", encoding="utf-8") as f:
        f.write(email_texto)

    return f"Borrador de correo comercial guardado en: outputs/emails/{nombre_archivo} (Estado CRM: {estado_actual})"
