import os
import json
import glob
import uuid
import gradio as gr
from src.agent import run_pipeline
from src.tools import EXPEDIENTES_FILE, INFORMES_DIR

SESSION_ID = f"demo-{str(uuid.uuid4())[:8]}"


def cargar_expedientes_md() -> str:
    """Lee el archivo JSON de expedientes y lo formatea para verlo en la interfaz."""
    if not os.path.exists(EXPEDIENTES_FILE):
        return "*Aún no hay expedientes registrados en el CRM.*"
    try:
        with open(EXPEDIENTES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not data:
            return "*Aún no hay expedientes registrados en el CRM.*"
        return f"```json\n{json.dumps(data, indent=2, ensure_ascii=False)}\n```"
    except Exception as e:
        return f"Error leyendo expedientes: {e}"


def cargar_ultimo_informe() -> str:
    """Lee el último borrador de informe generado en outputs/informes/."""
    archivos = sorted(glob.glob(os.path.join(INFORMES_DIR, "*.md")), key=os.path.getmtime, reverse=True)
    if not archivos:
        return "*Aún no se ha generado ningún borrador de informe técnico.*"
    with open(archivos[0], "r", encoding="utf-8") as f:
        return f.read()

def cargar_ultimo_email() -> str:
    """Lee el último borrador de correo generado en outputs/emails/."""
    from src.tools import EMAILS_DIR
    archivos = sorted(glob.glob(os.path.join(EMAILS_DIR, "*.md")), key=os.path.getmtime, reverse=True)
    if not archivos:
        return "*Aún no se ha generado ningún correo comercial para cliente.*"
    with open(archivos[0], "r", encoding="utf-8") as f:
        return f.read()


def procesar_mensaje(mensaje: str, historial: list):
    """Callback principal de Gradio."""
    if not mensaje or not mensaje.strip():
        return historial, "", {}, cargar_expedientes_md(), cargar_ultimo_informe()

    resultado = run_pipeline(mensaje, history=historial, session_id=SESSION_ID)

    # Añadir turno al historial (formato messages de Gradio)
    historial = historial + [
        {"role": "user", "content": mensaje},
        {"role": "assistant", "content": resultado["response"]}
    ]

    # Formatear probabilidades para gr.Label
    probs = resultado["decision"]["probabilities"]

    return (
        historial,
        "",
        probs,
        cargar_expedientes_md(),
        cargar_ultimo_informe()
    )


# Casos de prueba realistas para hacer clic directo en la demo
EJEMPLOS = [
    [
        "Hola, un cliente quiere abrir una cafetería con cocina (plancha y freidora) en un local de 85 m². Tiene altura libre de 2,40 m, un escalón de 12 cm en la entrada, viviendas arriba y NO tiene salida de humos a cubierta. ¿Es viable y cuánto costaría?"
    ],
    [
        "Queremos montar una tienda de ropa de 75 m² a pie de calle (sin escalones), con altura libre de 2,70 m y aseo estándar ya instalado. ¿Cumple normativa y cuál sería el presupuesto de licencia?"
    ],
    [
        "¿Qué aislamiento acústico exige el CTE para un gimnasio con música si hay viviendas encima?"
    ],
    [
        "¿Cuál es la mejor receta para hacer gazpacho andaluz?"
    ]
]


with gr.Blocks(title="AdecúaTech Ingeniería - Copiloto de Licencias") as demo:    
    gr.Markdown(
        """
        # 🏗️ AdecúaTech Ingeniería S.L. — Copiloto de Viabilidad y Licencias
        **Asistente inteligente para estudios previos de apertura de locales (CTE + Ordenanzas Municipales)**  
        *Arquitectura: Modelo de Decisión (Transformers) + RAG (ChromaDB) + DeepAgents (OpenRouter) + Observabilidad (Langfuse)*
        """
    )

    with gr.Row():
        # Columna izquierda: Chat principal
        with gr.Column(scale=3):
            chatbot = gr.Chatbot(
            label="Consulta Técnica / Estudio de Viabilidad",
            height=500
            )
            with gr.Row():
                txt_input = gr.Textbox(
                    placeholder="Describe el local (actividad, m², altura, salida de humos, acceso...) o pregunta una duda normativa...",
                    show_label=False,
                    scale=4
                )
                btn_enviar = gr.Button("Analizar", variant="primary", scale=1)

            gr.Examples(
                examples=EJEMPLOS,
                inputs=txt_input,
                label="Casos de prueba rápidos (haz clic para rellenar)"
            )

        # Columna derecha: Telemetría, Decisión y Acciones Autónomas (Human-in-the-Loop)
        with gr.Column(scale=2):
            gr.Markdown("### 🧠 1. Modelo de Decisión (Triaje Inicial)")
            lbl_decision = gr.Label(
                label="Distribución de Probabilidad (mDeBERTa-v3)",
                num_top_classes=3
            )

            gr.Markdown("### 📂 2. Acciones Autónomas y Revisión Humana")
            with gr.Tabs():
                with gr.Tab("📄 Último Borrador de Informe"):
                    out_informe = gr.Markdown(value=cargar_ultimo_informe)
                with gr.Tab("🗄️ CRM Expedientes (JSON)"):
                    out_crm = gr.Markdown(value=cargar_expedientes_md)

            btn_refrescar = gr.Button("🔄 Refrescar archivos generados", size="sm")

    # Eventos
    btn_enviar.click(
        fn=procesar_mensaje,
        inputs=[txt_input, chatbot],
        outputs=[chatbot, txt_input, lbl_decision, out_crm, out_informe]
    )
    txt_input.submit(
        fn=procesar_mensaje,
        inputs=[txt_input, chatbot],
        outputs=[chatbot, txt_input, lbl_decision, out_crm, out_informe]
    )
    btn_refrescar.click(
        fn=lambda: (cargar_expedientes_md(), cargar_ultimo_informe()),
        inputs=[],
        outputs=[out_crm, out_informe]
    )

if __name__ == "__main__":
    demo.launch(theme=gr.themes.Soft())