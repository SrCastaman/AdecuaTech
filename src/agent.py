import os
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from deepagents import create_deep_agent
from deepagents.backends import FilesystemBackend
from langfuse.langchain import CallbackHandler
from src.classifier import get_decision_model
from src.tools import (
    buscar_normativa_y_tarifas,
    calcular_presupuesto_tecnico,
    registrar_expediente,
    generar_borrador_informe
)

load_dotenv()

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def build_agent():
    """
    Construye el agente principal usando DeepAgents + Harness (FilesystemBackend + Skills)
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
        temperature=0.1,  # Baja temperatura para rigor técnico y normativo
        default_headers={
            "HTTP-Referer": "https://huggingface.co/spaces/adecuatech-agent",
            "X-Title": "AdecuaTech Copiloto Ingenieria"
        }
    )

    tools = [
        buscar_normativa_y_tarifas,
        calcular_presupuesto_tecnico,
        registrar_expediente,
        generar_borrador_informe
    ]

    # Harness: FilesystemBackend permite al agente leer sus Skills y trabajar con archivos
    backend = FilesystemBackend(root_dir=PROJECT_ROOT)

    system_prompt = (
        "Eres el Copiloto Técnico de AdecúaTech Ingeniería S.L., especialista en licencias de apertura "
        "y normativa española (CTE). Sigue estrictamente las instrucciones de tu skill "
        "'viabilidad_local' ubicada en skills/viabilidad_local/SKILL.md. "
        "SIEMPRE que analices un local concreto (viable o inviable), DEBES ejecutar las 4 herramientas en orden: "
        "1) buscar_normativa_y_tarifas, 2) calcular_presupuesto_tecnico, 3) registrar_expediente y "
        "4) generar_borrador_informe (usando el expediente_id devuelto por registrar_expediente)."
    )

    agent = create_deep_agent(
        model=llm,
        tools=tools,
        system_prompt=system_prompt,
        backend=backend,
        skills=["skills/"]
    )
    return agent


_agent_instance = None


def get_agent():
    global _agent_instance
    if _agent_instance is None:
        _agent_instance = build_agent()
    return _agent_instance


def run_pipeline(user_message: str, session_id: str = "sesion-demo") -> dict:
    """
    Ejecuta el flujo completo:
    1. Modelo de decisión (Transformers) evalúa la intención y probabilidades.
    2. Si está fuera de dominio (prob > 0.80), corta temprano sin gastar tokens de LLM.
    3. Si es consulta técnica o estudio de viabilidad, ejecuta DeepAgents trazado con Langfuse.
    """
    # Paso 1: Clasificador de decisión (probabilidades)
    decision_model = get_decision_model()
    decision = decision_model.predict(user_message)

    # Paso 2: Enrutamiento temprano si es claramente ajeno al negocio
    if decision["intent"] == "FUERA_DE_DOMINIO" and decision["confidence"] > 0.80:
        respuesta_corta = (
            "Soy el asistente técnico de **AdecúaTech Ingeniería S.L.** Solo puedo ayudarte con "
            "estudios de viabilidad de locales comerciales, normativa de apertura (CTE) y presupuestos "
            "de licencias. ¿Tienes algún local o proyecto que quieras que analicemos?"
        )
        return {
            "response": respuesta_corta,
            "decision": decision,
            "trace_id": "Omitido (filtrado por modelo de decisión)",
            "agent_invoked": False
        }

    # Paso 3: Configurar observabilidad con Langfuse
    langfuse_handler = CallbackHandler()

    agent = get_agent()
    result = agent.invoke(
        {"messages": [{"role": "user", "content": user_message}]},
        config={
            "callbacks": [langfuse_handler],
            "metadata": {
                "langfuse_session_id": session_id,
                "decision_intent": decision["intent"],
                "decision_confidence": decision["confidence"]
            },
            "run_name": f"AdecuaTech_{decision['intent']}"
        }
    )

    # Extraer último mensaje del asistente
    final_message = result["messages"][-1].content

    # Intentar recuperar el ID de traza de Langfuse si está disponible
    trace_id = getattr(langfuse_handler, "last_trace_id", None) or "Registrado en Langfuse"

    return {
        "response": final_message,
        "decision": decision,
        "trace_id": trace_id,
        "agent_invoked": True
    }