import os
import json
import uuid
from datetime import datetime
from langchain_core.tools import tool
from src.rag import get_rag

OUTPUTS_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "outputs")
EXPEDIENTES_FILE = os.path.join(OUTPUTS_DIR, "expedientes.json")
INFORMES_DIR = os.path.join(OUTPUTS_DIR, "informes")

# Asegurar que existan las carpetas de salida
os.makedirs(INFORMES_DIR, exist_ok=True)


@tool
def buscar_normativa_y_tarifas(consulta: str) -> str:
    """
    Busca información oficial en la base documental (RAG) de AdecúaTech Ingeniería:
    - Ordenanza Municipal de Actividades Inocuas y Calificadas (alturas, humos, ventilación).
    - Normativa de Accesibilidad (CTE DB-SUA 9) y Seguridad contra Incendios (CTE DB-SI).
    - Normativa Acústica (CTE DB-HR y Decreto 6/2012).
    - Tarifario Oficial de Honorarios y Tasas 2026.

    Args:
        consulta: Pregunta técnica o palabras clave sobre el requisito normativo o tarifa a consultar.
    """
    rag = get_rag()
    return rag.search(consulta, n_results=4)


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

    # 1. Honorarios base según tramo
    if tipo == "inocua":
        if superficie_m2 <= 100:
            honorarios_base = 650.0
        elif superficie_m2 <= 250:
            honorarios_base = 950.0
        else:
            honorarios_base = 1350.0
        tasas_municipales = 180.0
        plazo_dias = 5
    else:  # calificada
        if superficie_m2 <= 100:
            honorarios_base = 1250.0
        elif superficie_m2 <= 250:
            honorarios_base = 1750.0
        else:
            honorarios_base = 2400.0
        tasas_municipales = 420.0 if superficie_m2 <= 150 else 680.0
        plazo_dias = 10

    # 2. Estudios complementarios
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
        actividad: Descripción del negocio que se desea abrir (ej. 'Cafetería con cocina').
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
        expediente_id: El ID del expediente generado previamente (el ID exacto devuelto por registrar_expediente).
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