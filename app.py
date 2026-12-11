import glob
import json
import os
import subprocess
import uuid
import gradio as gr

try:
    subprocess.run(["patchright", "install", "chromium"], check=False)
except Exception:
    pass

from src.agent import extract_text_content, run_pipeline
from src.db import get_expediente, list_expedientes, update_expediente
from src.tools import EMAILS_DIR, INFORMES_DIR, actualizar_estado_informe



def _new_session_id() -> str:
    return f"demo-{str(uuid.uuid4())[:8]}"


def cargar_expedientes_md() -> str:
    """Lee los expedientes desde SQLite y los formatea para la interfaz."""
    try:
        data = list_expedientes()
        if not data:
            return "*Aún no hay expedientes registrados en el CRM.*"
        return f"```json\n{json.dumps(data, indent=2, ensure_ascii=False)}\n```"
    except Exception as e:
        return f"Error leyendo expedientes: {e}"


def listar_ids_expedientes() -> list[str]:
    try:
        return [exp["expediente_id"] for exp in list_expedientes()]
    except Exception:
        return []


def _ruta_ultimo_archivo(directorio: str) -> str | None:
    archivos = sorted(
        glob.glob(os.path.join(directorio, "*.md")),
        key=os.path.getmtime,
        reverse=True,
    )
    return archivos[0] if archivos else None


def _ruta_primer_informe_disponible(ids: list[str]) -> str | None:
    """Busca el informe más reciente que exista realmente en disco."""
    for expediente_id in ids:
        ruta = os.path.join(INFORMES_DIR, f"Borrador_{expediente_id}.md")
        if os.path.exists(ruta):
            return ruta
    return _ruta_ultimo_archivo(INFORMES_DIR)


def cargar_ruta_ultimo_informe() -> str | None:
    """Devuelve la ruta del borrador más reciente que exista en disco."""
    return _ruta_primer_informe_disponible(listar_ids_expedientes())


def cargar_ultimo_informe() -> str:
    """Lee el borrador más reciente disponible (SQLite o último .md generado)."""
    ruta = _ruta_primer_informe_disponible(listar_ids_expedientes())
    if not ruta:
        return "*Aún no se ha generado ningún borrador de informe técnico.*"
    with open(ruta, "r", encoding="utf-8") as f:
        return f.read()


def cargar_ultimo_email() -> str:
    """Lee el último borrador de correo generado en outputs/emails/."""
    ruta = _ruta_ultimo_archivo(EMAILS_DIR)
    if not ruta:
        return "*Aún no se ha generado ningún correo comercial para cliente.*"
    with open(ruta, "r", encoding="utf-8") as f:
        return f.read()


def cargar_informe_por_id(expediente_id: str | None) -> tuple[str, str | None]:
    """Devuelve el Markdown y la ruta de descarga del informe asociado a un expediente."""
    if expediente_id:
        ruta = os.path.join(INFORMES_DIR, f"Borrador_{expediente_id}.md")
        if os.path.exists(ruta):
            with open(ruta, "r", encoding="utf-8") as f:
                return f.read(), ruta
        return (
            f"*El expediente `{expediente_id}` todavía no tiene un archivo de borrador en `outputs/informes/`.*",
            None,
        )
    ruta_ultimo = _ruta_ultimo_archivo(INFORMES_DIR)
    if ruta_ultimo:
        with open(ruta_ultimo, "r", encoding="utf-8") as f:
            return f.read(), ruta_ultimo
    return "*Aún no se ha generado ningún borrador de informe técnico.*", None


def _estado_panel_hitl(selected_id: str | None = None):
    ids = listar_ids_expedientes()
    valor = selected_id if selected_id in ids else (ids[0] if ids else None)
    informe_md, informe_path = cargar_informe_por_id(valor)
    return (
        cargar_expedientes_md(),
        informe_md,
        cargar_ultimo_email(),
        gr.update(choices=ids, value=valor),
        informe_path,
    )


def procesar_mensaje(mensaje: str, historial: list, session_id: str):
    """Callback principal de Gradio con session_id aislado por usuario."""
    historial = historial or []
    if not mensaje or not mensaje.strip():
        crm_md, inf_md, mail_md, dd_upd, inf_file = _estado_panel_hitl()
        return historial, "", {}, crm_md, inf_md, mail_md, dd_upd, inf_file

    resultado = run_pipeline(mensaje, history=historial, session_id=session_id)
    respuesta_limpia = extract_text_content(resultado["response"])

    historial = historial + [
        {"role": "user", "content": mensaje},
        {"role": "assistant", "content": respuesta_limpia},
    ]
    probs = resultado["decision"]["probabilities"]

    crm_md, inf_md, mail_md, dd_upd, inf_file = _estado_panel_hitl()
    return historial, "", probs, crm_md, inf_md, mail_md, dd_upd, inf_file


def limpiar_chat():
    """Reinicia el chat y genera un nuevo session_id para empezar otro caso."""
    return [], "", {}, _new_session_id()


def guardar_validacion_hitl(
    expediente_id: str | None,
    nuevo_estado: str,
    ingeniero: str,
    notas: str,
):
    """Permite al ingeniero colegiado aprobar o rechazar un expediente desde la UI."""
    if not expediente_id:
        crm_md, inf_md, mail_md, dd_upd, inf_file = _estado_panel_hitl()
        return "⚠️ Selecciona un expediente válido.", crm_md, inf_md, mail_md, dd_upd, inf_file

    if not ingeniero or not ingeniero.strip():
        crm_md, inf_md, mail_md, dd_upd, inf_file = _estado_panel_hitl(expediente_id)
        return "⚠️ Indica el nombre o nº de colegiado del ingeniero revisor.", crm_md, inf_md, mail_md, dd_upd, inf_file

    actualizado = update_expediente(
        expediente_id=expediente_id,
        nuevo_estado=nuevo_estado,
        ingeniero_revisor=ingeniero,
        notas_validacion=notas,
    )
    if not actualizado:
        crm_md, inf_md, mail_md, dd_upd, inf_file = _estado_panel_hitl()
        return f"❌ No se encontró el expediente {expediente_id}.", crm_md, inf_md, mail_md, dd_upd, inf_file

    ruta_informe = actualizar_estado_informe(
        expediente_id=expediente_id,
        estado=actualizado["estado"],
        ingeniero_revisor=actualizado["revisado_por"] or ingeniero,
        notas_validacion=notas,
    )
    detalle_informe = (
        f" El borrador `{os.path.basename(ruta_informe)}` también refleja la validación."
        if ruta_informe
        else " No se encontró un borrador Markdown que actualizar."
    )

    crm_md, inf_md, mail_md, dd_upd, inf_file = _estado_panel_hitl(expediente_id)
    return (
        f"✅ Expediente **{expediente_id}** actualizado a `{actualizado['estado']}` por "
        f"**{actualizado['revisado_por']}**.{detalle_informe}",
        crm_md,
        inf_md,
        mail_md,
        dd_upd,
        inf_file,
    )


def seleccionar_expediente(expediente_id: str | None):
    informe_md, informe_path = cargar_informe_por_id(expediente_id)
    exp = get_expediente(expediente_id) if expediente_id else None
    resumen = (
        f"Estado actual: `{exp['estado']}` | Dictamen: **{exp['dictamen_preliminar']}** | "
        f"Licencia: **{exp['presupuesto_total_eur']:.2f} €**"
        if exp
        else ""
    )
    return informe_md, informe_md, informe_path, resumen


EJEMPLOS = [
    [
        "Analiza este local para abrir una cafetería con cocina (plancha y freidora): https://www.tecnocasa.es/venta/local-comercial/cadiz/cadiz/678797.html"
    ],
    [
        "Queremos abrir un gimnasio de 240 m² en un local a pie de calle con viviendas encima. Tiene un escalón de 14 cm en la entrada y no sabemos si tiene aseo adaptado ni salida de humos. ¿Es viable y cuánto costaría?"
    ],
    [
        "¿Qué aislamiento acústico (dBA) y requisitos de accesibilidad exige el CTE para un local comercial de más de 100 m²?"
    ],
    [
        "¿Cuál es la mejor receta para hacer gazpacho andaluz?"
    ],
]


with gr.Blocks(title="AdecúaTech Ingeniería - Copiloto de Licencias") as demo:
    session_state = gr.State(_new_session_id)

    gr.Markdown(
        """
        # 🏗️ AdecúaTech Ingeniería S.L. — Copiloto de Viabilidad y Licencias
        **Asistente inteligente para estudios previos de apertura de locales (CTE + Ordenanzas Municipales)**  
        *Arquitectura: Modelo de Decisión (mDeBERTa-v3) + RAG Híbrido (ChromaDB) + DeepAgents (OpenRouter) + CRM SQLite + Langfuse*
        """
    )

    with gr.Tabs():
        with gr.Tab("💬 Copiloto de Viabilidad"):
            with gr.Row():
                # Columna izquierda: Chat principal
                with gr.Column(scale=3):
                    chatbot = gr.Chatbot(
                        label="Consulta Técnica / Estudio de Viabilidad",
                        height=520,
                    )
                    with gr.Row():
                        txt_input = gr.Textbox(
                            placeholder="Describe el local (actividad, m², altura, salida de humos, acceso...) o pega una URL...",
                            show_label=False,
                            scale=4,
                        )
                        btn_enviar = gr.Button("Analizar", variant="primary", scale=1)
                        btn_limpiar = gr.Button("🗑️ Nueva", scale=1)

                    gr.Examples(
                        examples=EJEMPLOS,
                        inputs=txt_input,
                        label="Casos de prueba rápidos (haz clic para rellenar)",
                    )

                # Columna derecha: Telemetría del modelo y vista rápida del borrador
                with gr.Column(scale=2):
                    gr.Markdown("### 🧠 Modelo de Decisión (Triaje Inicial)")
                    lbl_decision = gr.Label(
                        label="Distribución de Probabilidad (mDeBERTa-v3)",
                        num_top_classes=3,
                    )
                    gr.Markdown("### 📄 Borrador de Informe Activo")
                    out_informe = gr.Markdown(value=cargar_ultimo_informe)
                    file_informe = gr.File(
                        label="Descargar Borrador (.md)",
                        value=cargar_ruta_ultimo_informe,
                        interactive=False,
                    )

        with gr.Tab("✅ Revisión Ingeniero (HITL)"):
            with gr.Row():
                dd_expedientes = gr.Dropdown(
                    label="Seleccionar Expediente",
                    choices=listar_ids_expedientes(),
                    value=listar_ids_expedientes()[0] if listar_ids_expedientes() else None,
                    scale=3,
                )
                btn_refrescar = gr.Button("🔄 Refrescar datos", size="sm", scale=1)
            lbl_exp_info = gr.Markdown(value="")

            with gr.Row():
                with gr.Column(scale=3):
                    gr.Markdown("### 📄 Borrador del Expediente Seleccionado")
                    out_informe_hitl = gr.Markdown(value=cargar_ultimo_informe)
                with gr.Column(scale=2):
                    gr.Markdown("### ✍️ Resolución del Ingeniero Colegiado")
                    radio_estado = gr.Radio(
                        label="Resolución",
                        choices=["APROBADO_INGENIERO", "EN_SUBSANACION", "RECHAZADO_INVIABLE"],
                        value="APROBADO_INGENIERO",
                    )
                    txt_ingeniero = gr.Textbox(
                        label="Ingeniero Revisor (Nombre / Nº Colegiado)",
                        placeholder="Ej. Laura Gómez - Colegiada nº 4821",
                    )
                    txt_notas = gr.Textbox(
                        label="Notas técnicas de validación",
                        placeholder="Observaciones tras revisión o visita in situ...",
                        lines=3,
                    )
                    btn_validar = gr.Button("Guardar Resolución en CRM", variant="primary")
                    lbl_validacion_msg = gr.Markdown(value="")

        with gr.Tab("🗄️ CRM y Emails"):
            with gr.Row():
                with gr.Column(scale=1):
                    gr.Markdown("### 🗄️ CRM Expedientes (SQLite)")
                    out_crm = gr.Markdown(value=cargar_expedientes_md)
                with gr.Column(scale=1):
                    gr.Markdown("### ✉️ Último Email Comercial")
                    out_email = gr.Markdown(value=cargar_ultimo_email)

    outputs_panel = [
        chatbot,
        txt_input,
        lbl_decision,
        out_crm,
        out_informe,
        out_email,
        dd_expedientes,
        file_informe,
    ]

    btn_enviar.click(
        fn=procesar_mensaje,
        inputs=[txt_input, chatbot, session_state],
        outputs=outputs_panel,
    ).then(
        fn=lambda inf: inf,
        inputs=[out_informe],
        outputs=[out_informe_hitl],
    )
    txt_input.submit(
        fn=procesar_mensaje,
        inputs=[txt_input, chatbot, session_state],
        outputs=outputs_panel,
    ).then(
        fn=lambda inf: inf,
        inputs=[out_informe],
        outputs=[out_informe_hitl],
    )
    btn_limpiar.click(
        fn=limpiar_chat,
        inputs=[],
        outputs=[chatbot, txt_input, lbl_decision, session_state],
    )
    btn_validar.click(
        fn=guardar_validacion_hitl,
        inputs=[dd_expedientes, radio_estado, txt_ingeniero, txt_notas],
        outputs=[lbl_validacion_msg, out_crm, out_informe, out_email, dd_expedientes, file_informe],
    ).then(
        fn=lambda inf: inf,
        inputs=[out_informe],
        outputs=[out_informe_hitl],
    )
    dd_expedientes.change(
        fn=seleccionar_expediente,
        inputs=[dd_expedientes],
        outputs=[out_informe, out_informe_hitl, file_informe, lbl_exp_info],
    )
    btn_refrescar.click(
        fn=lambda: _estado_panel_hitl(),
        inputs=[],
        outputs=[out_crm, out_informe, out_email, dd_expedientes, file_informe],
    ).then(
        fn=lambda inf: inf,
        inputs=[out_informe],
        outputs=[out_informe_hitl],
    )

def _launch_kwargs() -> dict:
    """
    Configura autenticación y red por variables de entorno.
    Si se expone la app fuera de localhost, exigir credenciales para evitar
    que el CRM y los informes queden accesibles sin autenticación.
    """
    kwargs = {"theme": gr.themes.Soft()}

    auth_user = os.getenv("GRADIO_AUTH_USER", "").strip()
    auth_password = os.getenv("GRADIO_AUTH_PASSWORD", "").strip()
    if auth_user and auth_password:
        kwargs["auth"] = (auth_user, auth_password)

    server_name = os.getenv("GRADIO_SERVER_NAME", "").strip()
    if server_name:
        kwargs["server_name"] = server_name

    server_port = os.getenv("GRADIO_SERVER_PORT", "").strip()
    if server_port.isdigit():
        kwargs["server_port"] = int(server_port)

    if server_name not in ("", "127.0.0.1", "localhost") and "auth" not in kwargs:
        raise RuntimeError(
            "Configura GRADIO_AUTH_USER y GRADIO_AUTH_PASSWORD antes de exponer "
            "la aplicación fuera de localhost."
        )

    return kwargs


if __name__ == "__main__":
    demo.launch(**_launch_kwargs())
