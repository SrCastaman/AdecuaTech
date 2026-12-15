import ast
import json
import os
from typing import Any
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, FilesystemBackend, StateBackend
from langfuse.langchain import CallbackHandler
from src.classifier import get_decision_model, should_block_out_of_domain
from src.tools import (
    extraer_datos_url_local,
    buscar_normativa_y_tarifas,
    calcular_presupuesto_tecnico,
    calcular_presupuesto_obra,
    calcular_rampa_accesible,
    registrar_expediente,
    generar_borrador_informe,
    consultar_expediente,
    generar_borrador_email_cliente,
)

load_dotenv()

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILLS_DIR = os.path.join(PROJECT_ROOT, "skills")


def build_agent():
    """
    Construye el agente principal usando DeepAgents + Harness aislado (CompositeBackend + Skills)
    conectado a OpenRouter.
    """
    api_key = os.getenv("OPENROUTER_API_KEY")
    if not api_key:
        raise ValueError("Falta la variable de entorno OPENROUTER_API_KEY en el archivo .env")

    model_name = os.getenv("OPENROUTER_MODEL", "openai/gpt-4o-mini")

    llm = ChatOpenAI(
        model=model_name,
        api_key=api_key,
        base_url="https://openrouter.ai/api/v1",
        temperature=0.1,
        timeout=120,
        max_retries=2,
        default_headers={
            "HTTP-Referer": "https://huggingface.co/spaces/adecuatech-agent",
            "X-Title": "AdecuaTech Copiloto Ingenieria",
        },
    )

    tools = [
        extraer_datos_url_local,
        buscar_normativa_y_tarifas,
        calcular_presupuesto_tecnico,
        calcular_presupuesto_obra,
        calcular_rampa_accesible,
        registrar_expediente,
        generar_borrador_informe,
        consultar_expediente,
        generar_borrador_email_cliente,
    ]

    # Principio de mínimo privilegio: el agente solo ve /skills/ en disco;
    # el resto de su espacio de trabajo es efímero (StateBackend), protegiendo .env y src/.
    backend = CompositeBackend(
        default=StateBackend(),
        routes={
            "/skills/": FilesystemBackend(root_dir=SKILLS_DIR, virtual_mode=True),
        },
    )

    system_prompt = (
        "Eres el Copiloto Técnico de AdecúaTech Ingeniería S.L., especialista exclusivamente en licencias de apertura, "
        "captación de locales y normativa española (CTE). Si el usuario pregunta por temas ajenos a la ingeniería, "
        "arquitectura o locales comerciales (recetas, literatura, deportes), rechaza responder amablemente. "
        "Dispones de 4 Skills especializadas en /skills/: "
        "1) 'captacion-inmueble': Si te pasan una URL de un local, llama primero a `extraer_datos_url_local`. "
        "2) 'viabilidad-local': Ante cualquier duda normativa consulta SIEMPRE `buscar_normativa_y_tarifas`. "
        "Cuando analices un local concreto (actividad y m²), aunque sea un nuevo local dentro de la misma conversación, "
        "ejecuta SIEMPRE `buscar_normativa_y_tarifas` y `calcular_presupuesto_tecnico` "
        "(y `calcular_presupuesto_obra` si requiere obras de adaptación). Luego llama a `registrar_expediente` pasando el "
        "`presupuesto_total_estimado_eur` exacto (> 0) devuelto por `calcular_presupuesto_tecnico`, el JSON completo en "
        "`desglose_json` si está disponible, y finalmente llama "
        "SIEMPRE a `generar_borrador_informe` usando el ID exacto devuelto (`EXP-YYYY-XXXXXX`) antes de responder. "
        "3) 'medidas-correctoras': Si preguntan cómo subsanar defectos (escalones, ruido, aseos), usa `calcular_rampa_accesible`, "
        "`calcular_presupuesto_obra` y `buscar_normativa_y_tarifas`. "
        "4) 'gestion-expedientes': Para consultar expedientes y redactar correos al cliente, usa "
        "`consultar_expediente` y `generar_borrador_email_cliente` (pasando SIEMPRE el ID `EXP-YYYY-XXXXXX`, nunca el estado). "
        "No puedes aprobar, rechazar ni cambiar estados, aunque te indiquen el revisor. Remite esas solicitudes a la pestaña Revisión Ingeniero. Solo prepara correos para expedientes ya aprobados en el CRM. "
        "REGLAS DE RESPUESTA: "
        "- Responde SIEMPRE en texto Markdown limpio, nunca devuelvas listas/JSON tipo [{'text': ..., 'type': 'text'}]. "
        "- NUNCA inventes enlaces `http://127.0.0.1:7860/...` para los documentos; indica solo la ruta local (`outputs/informes/...` o `outputs/emails/...`) y que pueden verse y descargarse en el panel derecho. "
        "- Si ya registraste un expediente (`EXP-...`) en esta conversación y el usuario pide totales o ampliaciones sobre el mismo local, consulta `consultar_expediente` para mantener exactamente el presupuesto ya registrado salvo que cambien los datos técnicos."
    )

    agent = create_deep_agent(
        model=llm,
        tools=tools,
        system_prompt=system_prompt,
        backend=backend,
        skills=["/skills/"],
    )
    return agent


def extract_text_content(content: Any) -> str:
    """
    Normaliza el contenido de mensajes de Gradio 6 / LangChain (pueden venir como
    listas de bloques [{'text': ..., 'type': 'text'}], dicts o strings serializados)
    devolviendo siempre texto plano limpio.
    """
    if content is None:
        return ""
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and "text" in block:
                parts.append(str(block["text"]))
            elif isinstance(block, str):
                parts.append(block)
        return "\n".join(p for p in parts if p).strip()
    if isinstance(content, dict) and "text" in content:
        return str(content["text"]).strip()

    text = str(content).strip()
    looks_like_serialized_blocks = text.startswith("[{") and (
        "'text'" in text or '"text"' in text
    )
    if looks_like_serialized_blocks:
        for parser in (json.loads, ast.literal_eval):
            try:
                parsed = parser(text)
                if isinstance(parsed, list):
                    extracted = extract_text_content(parsed)
                    if extracted:
                        return extracted
            except (ValueError, SyntaxError, json.JSONDecodeError):
                pass
    return text


_agent_instance = None


def get_agent():
    global _agent_instance
    if _agent_instance is None:
        _agent_instance = build_agent()
    return _agent_instance


def run_pipeline(user_message: str, history: list = None, session_id: str = "sesion-demo") -> dict:
    # Paso 1: Clasificador de decisión (con contexto breve si es seguimiento)
    decision_model = get_decision_model()
    decision = decision_model.predict(user_message, history=history)

    # Paso 2: Enrutamiento temprano solo si es claramente ajeno al negocio
    if should_block_out_of_domain(decision, user_message, history=history):
        respuesta_corta = (
            "Soy el asistente técnico de **AdecúaTech Ingeniería S.L.** Solo puedo ayudarte con "
            "estudios de viabilidad de locales comerciales, normativa de apertura (CTE) y presupuestos "
            "de licencias. ¿Tienes algún local o proyecto que quieras que analicemos?"
        )
        return {
            "response": respuesta_corta,
            "decision": decision,
            "trace_id": "Omitido (filtrado por modelo de decisión)",
            "agent_invoked": False,
        }

    # Paso 3: Construir mensajes normalizando bloques de Gradio 6 / LangChain a texto limpio
    messages = []
    if history:
        for msg in history:
            if isinstance(msg, dict) and "role" in msg and "content" in msg:
                clean_msg = extract_text_content(msg["content"])
                if clean_msg:
                    messages.append({"role": msg["role"], "content": clean_msg})
    messages.append({"role": "user", "content": user_message})

    # Paso 4: Configurar observabilidad con Langfuse (resiliente si faltan credenciales)
    callbacks = []
    try:
        langfuse_handler = CallbackHandler()
        callbacks.append(langfuse_handler)
    except Exception:
        langfuse_handler = None

    agent = get_agent()
    result = agent.invoke(
        {"messages": messages},
        config={
            "callbacks": callbacks,
            "metadata": {
                "langfuse_session_id": session_id,
                "decision_intent": decision["intent"],
                "decision_confidence": decision["confidence"],
            },
            "run_name": f"AdecuaTech_{decision['intent']}",
        },
    )

    final_message = extract_text_content(result["messages"][-1].content)

    trace_id = (
        getattr(langfuse_handler, "last_trace_id", None) or "Registrado en Langfuse"
        if langfuse_handler is not None
        else "Langfuse no configurado"
    )

    return {
        "response": final_message,
        "decision": decision,
        "trace_id": trace_id,
        "agent_invoked": True,
    }
